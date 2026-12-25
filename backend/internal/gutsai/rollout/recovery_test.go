//go:build linux || darwin

package rollout

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestMissingPeerCannotProveDrained(t *testing.T) {
	for _, back := range []bool{false, true} {
		t.Run(fmt.Sprintf("rollback=%t", back), func(t *testing.T) {
			s, q, r := fixture(t)
			x := r.Snapshot()
			x.Blue.Activity = Activity{Known: true, SSE: 1, Settling: 1}
			r.SetObservation(x)
			last, err := s.Run(t.Context(), q, r)
			if err != nil || last.Phase != Draining {
				t.Fatal(last, err)
			}
			if back {
				x = r.Snapshot()
				x.Green.Ready = false
				x.Green.Activity = Activity{Known: true, WS: 1, Async: 1}
				r.SetObservation(x)
				last, err = s.CheckDrain(t.Context(), q.ID, r)
				if err != nil || last.Phase != Draining || last.Active != q.Current {
					t.Fatal(last, err)
				}
			}
			reopened, err := Open(s.dir)
			if err != nil {
				t.Fatal(err)
			}
			x = r.Snapshot()
			if back {
				x.Green = Slot{}
			} else {
				x.Blue = Slot{}
			}
			r.SetObservation(x)
			j, err := reopened.Reconcile(t.Context(), q.ID, r)
			if !errors.Is(err, ErrUnconfirmed) || j.Phase != Paused || j.Remaining != last.Remaining {
				t.Fatal(j, err)
			}
			if got, err := reopened.Status(""); err != nil || got != j {
				t.Fatal(got, err)
			}
			q.ID = "another"
			if _, err = reopened.Run(t.Context(), q, r); !errors.Is(err, ErrUnconfirmed) {
				t.Fatal(err)
			}
			if back {
				wantActions(t, r, Prepare, Promote, Revert)
			} else {
				wantActions(t, r, Prepare, Promote)
			}
		})
	}
}

func TestMissingBaselineIsNeverBackfilled(t *testing.T) {
	s, q, r := fixture(t)
	x := r.Snapshot()
	x.WriterEpoch = 0
	r.SetObservation(x)
	j, err := s.Run(t.Context(), q, r)
	if !errors.Is(err, ErrUnconfirmed) || j.Phase != Paused || j.WriterEpoch != 0 {
		t.Fatal(j, err)
	}
	x.Green = x.Blue
	x.Green.Image = q.Candidate
	x.Blue = Slot{}
	x.WriterEpoch = 27
	r.SetObservation(x)
	current, err := s.Reconcile(t.Context(), q.ID, r)
	if !errors.Is(err, ErrUnconfirmed) || current != j {
		t.Fatal(current, err)
	}
	wantActions(t, r)
}

func TestOnlyConfirmedRetirementCanResolveLostAcknowledgement(t *testing.T) {
	for _, a := range []Action{RetireBlue, RetireGreen} {
		t.Run(string(a), func(t *testing.T) {
			s, q, r := fixture(t)
			x := r.Snapshot()
			x.Blue.Activity.SSE = 1
			r.SetObservation(x)
			if _, err := s.Run(t.Context(), q, r); err != nil {
				t.Fatal(err)
			}
			x = r.Snapshot()
			x.Blue.Activity.SSE = 0
			x.Green.Ready = a == RetireBlue
			r.SetObservation(x)
			d := hooked{r, func(ctx context.Context, q Request, act Action, o Observation) (bool, error) {
				ok, err := r.apply(ctx, q, act, o)
				if ok && act == a {
					return false, context.Canceled
				}
				return ok, err
			}}
			lost, err := s.execute(t.Context(), recheck, Request{ID: q.ID}, d)
			if !errors.Is(err, ErrUnconfirmed) || lost.Pending != a || !lost.Remaining.idle() {
				t.Fatal(lost, err)
			}
			next, err := Open(s.dir)
			if err != nil {
				t.Fatal(err)
			}
			fresh := NewRehearsal(r.Snapshot(), true)
			if _, err = next.Reconcile(t.Context(), q.ID, fresh); !errors.Is(err, ErrUnconfirmed) {
				t.Fatal(err)
			}
			// Even the same observer cannot use the receipt of a different job.
			r.state.retired.Plan.ID = "another"
			if _, err = next.Reconcile(t.Context(), q.ID, r); !errors.Is(err, ErrUnconfirmed) {
				t.Fatal(err)
			}
			r.state.retired.Plan.ID = q.ID
			done, err := next.Reconcile(t.Context(), q.ID, r)
			if err != nil || done.Reason != Reconciled || done.Pending != "" {
				t.Fatal(done, err)
			}
			if a == RetireBlue {
				if done.Phase != Succeeded {
					t.Fatal(done)
				}
				wantActions(t, r, Prepare, Promote, RetireBlue)
			} else {
				if done.Phase != RolledBack {
					t.Fatal(done)
				}
				wantActions(t, r, Prepare, Promote, Revert, RetireGreen)
			}
		})
	}
}

func TestJournalAdmissionReservesRecoverySpace(t *testing.T) {
	s, q, r := fixture(t)
	q.Candidate.Version = strings.Repeat("g", 96)
	q.ID = strings.Repeat("r", 64)
	j := Job{Request: q, Active: q.Candidate, Pending: RetireGreen, WriterEpoch: math.MaxUint64,
		Phase: Paused, Reason: Drift, Instance: strings.Repeat("a", 64),
		Remaining: Activity{HTTP: math.MinInt, SSE: math.MinInt, WS: math.MinInt, Queued: math.MinInt, Settling: math.MinInt, Async: math.MinInt},
		UpdatedAt: time.Date(2026, 1, 1, 0, 0, 0, 123456789, time.UTC)}
	encode := func(v any) []byte {
		b, err := json.Marshal(v)
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	// Deliberately overestimate every field's serialized length at once,
	// including pending action, pause reason and all six signed counters.
	worst := j
	worst.Request.Current.Version = strings.Repeat("b", 96)
	worst.Phase = Reverting
	if len(encode(worst)) > jobBudget {
		t.Fatal("job budget cannot cover maximum fields")
	}
	j = Job{Request: q, Active: q.Current, Phase: Blocked, Reason: NoCapacity, WriterEpoch: 1, UpdatedAt: j.UpdatedAt}
	j.Request.ID = "j000000"
	empty := history{Format: 1, Jobs: []Job{}}
	unit := len(encode(j)) + 1
	n := (maxState-len(encode(empty))-jobBudget)/unit + 1
	h := history{Format: 1, Jobs: make([]Job, n)}
	for i := range h.Jobs {
		j.Request.ID = fmt.Sprintf("j%06d", i)
		h.Jobs[i] = j
	}
	raw := encode(h)
	if len(raw)+jobBudget <= maxState || len(raw)+len(encode(Job{Request: q, Phase: Checking}))+1 > maxState {
		t.Fatal("fixture must allow initial intent but lack the full job reserve")
	}
	name := filepath.Join(s.dir, stateFile)
	if err := os.WriteFile(name, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Run(t.Context(), q, r); !errors.Is(err, ErrJournalFull) || !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
	wantActions(t, r)
	preserved, err := os.ReadFile(name)
	if err != nil || !bytes.Equal(preserved, raw) {
		t.Fatal("history was evicted or changed")
	}
}
