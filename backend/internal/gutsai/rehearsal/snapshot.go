// Package rehearsal reads a single operator-supplied CLI status export at
// startup. It has no controller, journal, or mutation entry points.
package rehearsal

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rollout"
)

const (
	FileEnv  = "GUTSAI_REHEARSAL_REPORT"
	maxBytes = 16 << 10
)

var requestID = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`)

type Snapshot struct {
	State  string  `json:"state"`
	Report *Report `json:"report"`
}

// Report mirrors the synthetic CLI's status output, never its run trace.
type Report struct {
	State         rollout.Phase    `json:"state"`
	Reason        rollout.Reason   `json:"reason"`
	LastConfirmed string           `json:"last_confirmed_version"`
	Remaining     rollout.Activity `json:"remaining"`
	Mode          string           `json:"mode"`
	Enabled       bool             `json:"enabled"`
	Scenario      string           `json:"scenario"`
	RequestID     string           `json:"request_id"`
	Current       string           `json:"current_version"`
	Candidate     string           `json:"candidate_version"`
	Terminal      bool             `json:"terminal"`
	Pending       rollout.Action   `json:"pending,omitempty"`
	UpdatedAt     time.Time        `json:"updated_at"`
}

// LoadSnapshot is called once when the admin route group is built. All file
// and decoder errors are deliberately collapsed into a fixed state.
func LoadSnapshot() Snapshot {
	path := os.Getenv(FileEnv)
	if path == "" {
		return Snapshot{State: "not_configured"}
	}
	invalid := Snapshot{State: "invalid"}
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || filepath.Ext(path) != ".json" ||
		strings.ContainsAny(path, "\x00\r\n\\") {
		return invalid
	}
	raw, ok := readPrivate(path)
	if !ok {
		return invalid
	}
	report, ok := parse(raw)
	if !ok {
		return invalid
	}
	return Snapshot{State: "ready", Report: &report}
}

// Decode only exact keys, once each. Plain struct decoding also accepts
// case aliases and silently converts missing or null booleans to false.
func fields(raw []byte, required map[string]any, pending *rollout.Action) bool {
	d := json.NewDecoder(bytes.NewReader(raw))
	if t, err := d.Token(); err != nil || t != json.Delim('{') {
		return false
	}
	if pending != nil {
		required["pending"] = pending
	}
	for d.More() {
		t, err := d.Token()
		key, ok := t.(string)
		if err != nil || !ok || required[key] == nil {
			return false
		}
		var value json.RawMessage
		if d.Decode(&value) != nil || bytes.Equal(value, []byte("null")) || json.Unmarshal(value, required[key]) != nil {
			return false
		}
		if key == "pending" && *pending == "" {
			return false
		}
		delete(required, key)
	}
	delete(required, "pending")
	if t, err := d.Token(); err != nil || t != json.Delim('}') || len(required) != 0 {
		return false
	}
	_, err := d.Token()
	return err == io.EOF
}

func parse(raw []byte) (Report, bool) {
	var r Report
	var counters json.RawMessage
	var stamp string
	if len(raw) == 0 || len(raw) > maxBytes || !utf8.Valid(raw) || !fields(raw, map[string]any{
		"mode": &r.Mode, "enabled": &r.Enabled, "scenario": &r.Scenario, "request_id": &r.RequestID,
		"current_version": &r.Current, "candidate_version": &r.Candidate, "last_confirmed_version": &r.LastConfirmed,
		"state": &r.State, "reason": &r.Reason, "terminal": &r.Terminal, "remaining": &counters, "updated_at": &stamp,
	}, &r.Pending) {
		return Report{}, false
	}
	a := &r.Remaining
	if !fields(counters, map[string]any{
		"known": &a.Known, "http": &a.HTTP, "sse": &a.SSE, "ws": &a.WS, "queued": &a.Queued,
		"settling": &a.Settling, "async": &a.Async,
	}, nil) {
		return Report{}, false
	}
	for _, n := range []int{a.HTTP, a.SSE, a.WS, a.Queued, a.Settling, a.Async} {
		if n < 0 || int64(n) > 1<<53-1 || (!a.Known && n != 0) {
			return Report{}, false
		}
	}
	t, err := time.Parse(time.RFC3339Nano, stamp)
	if err != nil || t.IsZero() || stamp != t.UTC().Format(time.RFC3339Nano) {
		return Report{}, false
	}
	r.UpdatedAt = t.UTC()
	if r.Mode != "rehearsal" || r.Enabled || !requestID.MatchString(r.RequestID) ||
		r.Current != "demo-v1" || r.Candidate != "demo-v2-"+r.Scenario {
		return Report{}, false
	}
	switch r.Scenario {
	case "success", "rollback", "not-ready":
	default:
		return Report{}, false
	}
	if r.LastConfirmed != "" && r.LastConfirmed != r.Current && r.LastConfirmed != r.Candidate {
		return Report{}, false
	}
	return r, r.consistent()
}

func (r Report) consistent() bool {
	if r.Terminal != (rollout.Job{Phase: r.State}).Terminal() {
		return false
	}
	empty := r.Remaining == (rollout.Activity{Known: true})
	current, candidate := r.LastConfirmed == r.Current, r.LastConfirmed == r.Candidate
	switch r.Pending {
	case "", rollout.Prepare, rollout.Promote, rollout.Revert, rollout.RetireBlue, rollout.RetireGreen:
	default:
		return false
	}
	switch r.State {
	case rollout.Succeeded:
		return r.Scenario == "success" && candidate && empty && r.Pending == "" && (r.Reason == "" || r.Reason == rollout.Reconciled)
	case rollout.RolledBack:
		return r.Scenario == "rollback" && current && empty && r.Pending == "" && (r.Reason == "" || r.Reason == rollout.Reconciled)
	case rollout.Failed:
		return current && r.Pending == "" && (r.Reason == rollout.NotReady || r.Reason == rollout.Rejected || r.Reason == rollout.Reconciled)
	case rollout.Blocked:
		if r.Pending != "" || candidate {
			return false
		}
		switch r.Reason {
		case rollout.Drift, rollout.NoCapacity, rollout.UnsafeSchema, rollout.UnsafeWriter,
			rollout.UnsafeRollback, rollout.NotReady, rollout.Unobserved:
			return true
		}
	case rollout.Paused:
		switch r.Reason {
		case rollout.Unobserved, rollout.Interrupted, rollout.Drift, rollout.NoCapacity, rollout.UnsafeSchema,
			rollout.UnsafeWriter, rollout.UnsafeRollback, rollout.NotReady, rollout.Rejected:
			return true
		}
	case rollout.Draining:
		return r.Pending == "" && r.Reason == rollout.Waiting && r.Remaining.Known && !empty &&
			(candidate || (current && r.Scenario == "rollback"))
	case rollout.Checking:
		return r.Pending == "" && r.Reason == "" && r.LastConfirmed == ""
	case rollout.Preparing:
		return current && r.Pending == rollout.Prepare && r.Reason == ""
	case rollout.Switching:
		return current && r.Pending == rollout.Promote && r.Reason == ""
	case rollout.Verifying:
		return current && r.Pending == "" && r.Reason == ""
	case rollout.Reverting:
		return candidate && r.Pending == rollout.Revert && r.Reason == "" && r.Scenario == "rollback"
	case rollout.Retiring:
		return empty && r.Reason == "" && ((candidate && r.Pending == rollout.RetireBlue) ||
			(current && r.Pending == rollout.RetireGreen && r.Scenario == "rollback"))
	}
	return false
}
