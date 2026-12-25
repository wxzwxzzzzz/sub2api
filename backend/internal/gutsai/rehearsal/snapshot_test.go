//go:build linux || darwin

package rehearsal

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

const ready = `{"state":"succeeded","reason":"","last_confirmed_version":"demo-v2-success","remaining":{"known":true,"http":0,"sse":0,"ws":0,"queued":0,"settling":0,"async":0},"mode":"rehearsal","enabled":false,"scenario":"success","request_id":"demo-success","current_version":"demo-v1","candidate_version":"demo-v2-success","terminal":true,"updated_at":"2026-02-03T04:05:06.123456789Z"}`

func tempDir(t *testing.T) string {
	t.Helper()
	d, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func TestLoadSnapshot(t *testing.T) {
	t.Setenv(FileEnv, "")
	if s := LoadSnapshot(); s.State != "not_configured" || s.Report != nil {
		t.Fatal(s)
	}
	path := filepath.Join(tempDir(t), "synthetic.json")
	if err := os.WriteFile(path, []byte(ready+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(FileEnv, path)
	s := LoadSnapshot()
	if s.State != "ready" || s.Report == nil {
		t.Fatal(s)
	}
	if err := os.Chmod(path, 0400); err != nil {
		t.Fatal(err)
	}
	if got := LoadSnapshot(); got.State != "ready" {
		t.Fatal("read-only file rejected")
	}
	b, err := json.Marshal(s.Report)
	if err != nil || string(b) != ready {
		t.Fatal(err, string(b))
	}
}

func TestSupportedScenarios(t *testing.T) {
	for _, tc := range []struct {
		name, phase, why, active, pending string
		terminal, known                   bool
		remaining                         int
	}{
		{"not-ready", "failed", "not_ready", "demo-v1", "", true, false, 0},
		{"rollback", "rolled_back", "", "demo-v1", "", true, true, 0},
		{"success", "draining", "active_work", "demo-v2-success", "", false, true, 1},
		{"success", "paused", "interrupted", "demo-v1", "promote", false, false, 0},
		{"rollback", "rolling_back", "", "demo-v2-rollback", "revert", false, true, 0},
		{"success", "retiring", "", "demo-v2-success", "retire_blue", false, true, 0},
		{"success", "checking", "", "", "", false, false, 0},
	} {
		t.Run(tc.phase, func(t *testing.T) {
			var src map[string]any
			if err := json.Unmarshal([]byte(ready), &src); err != nil {
				t.Fatal(err)
			}
			src["scenario"] = tc.name
			src["candidate_version"] = "demo-v2-" + tc.name
			src["request_id"] = "job_12"
			src["state"] = tc.phase
			src["terminal"] = tc.terminal
			src["reason"] = tc.why
			src["last_confirmed_version"] = tc.active
			src["remaining"].(map[string]any)["known"] = tc.known
			src["remaining"].(map[string]any)["sse"] = tc.remaining
			if tc.pending != "" {
				src["pending"] = tc.pending
			}
			raw, err := json.Marshal(src)
			if err != nil {
				t.Fatal(err)
			}
			if _, ok := parse(raw); !ok {
				t.Fatal("expected a valid synthetic state")
			}
		})
	}
}

func TestRejectInvalidReport(t *testing.T) {
	for name, mut := range map[string][2]string{
		"steps":                  {`"state":`, `"steps":[],"state":`},
		"duplicate":              {`"state":`, `"state":"failed","state":`},
		"escaped duplicate":      {`"state":`, `"sta\u0074e":"failed","state":`},
		"duplicate nested":       {`"sse":0`, `"sse":1,"sse":0`},
		"extra nested":           {`"sse":0`, `"extra":"untrusted","sse":0`},
		"mixed case":             {`"enabled"`, `"Enabled"`},
		"missing false":          {`"enabled":false,`, ""},
		"missing reason":         {`"reason":"",`, ""},
		"null false":             {`"enabled":false`, `"enabled":null`},
		"null zero":              {`"async":0`, `"async":null`},
		"non rehearsal":          {`"rehearsal"`, `"production"`},
		"enabled":                {`"enabled":false`, `"enabled":true`},
		"unknown scenario":       {`"success"`, `"test"`},
		"nested counter missing": {`"async":0`, `"tenant":1`},
		"negative":               {`"sse":0`, `"sse":-1`},
		"overflow":               {`"sse":0`, `"sse":9007199254740992`},
		"unconfirmed":            {`"known":true`, `"known":false`},
		"unfinished success":     {`"ws":0`, `"ws":1`},
		"invalid state":          {`"succeeded"`, `"healthy"`},
		"terminal mismatch":      {`"terminal":true`, `"terminal":false`},
		"unrecognized reason":    {`"reason":""`, `"reason":"untrusted"`},
		"untrusted version":      {"demo-v1", "other"},
		"wrong color":            {`"last_confirmed_version":"demo-v2-success"`, `"last_confirmed_version":"demo-v1"`},
		"mismatched scenario":    {`"candidate_version":"demo-v2-success"`, `"candidate_version":"demo-v2-rollback"`},
		"untrusted request id":   {"demo-success", "../untrusted"},
		"bad timestamp":          {"2026-02-03", "2026-02-31"},
		"not UTC":                {"789Z", "789+01:00"},
		"pending blocked":        {`"state":`, `"pending":"promote","state":`},
		"empty pending":          {`"state":`, `"pending":"","state":`},
	} {
		t.Run(name, func(t *testing.T) {
			raw := strings.Replace(ready, mut[0], mut[1], 1)
			if raw == ready {
				t.Fatal("no mutation")
			}
			if _, ok := parse([]byte(raw)); ok {
				t.Fatal("accepted unexpected data")
			}
		})
	}
	for _, raw := range []string{"", "null", "[]", "{}", ready + " null", ready + "{}", "{", ready + strings.Repeat(" ", maxBytes), ready + "\xff"} {
		if _, ok := parse([]byte(raw)); ok {
			t.Fatal("invalid input accepted")
		}
	}
}

func TestUnsafeFileNeverExposed(t *testing.T) {
	for _, name := range []string{"relative", "unclean", "wrong-suffix", "missing", "symlink", "parent-link", "hardlink", "directory", "writable", "public", "unreadable", "fifo", "oversized", "empty", "invalid", "parent-writable"} {
		t.Run(name, func(t *testing.T) {
			d := tempDir(t)
			path := filepath.Join(d, "sample.json")
			data := []byte(ready)
			var err error
			switch name {
			case "relative":
				path = "sample.json"
			case "unclean":
				path = d + "/../sample.json"
			case "wrong-suffix":
				path = filepath.Join(d, "report.txt")
				err = os.WriteFile(path, data, 0600)
			case "missing":
			case "directory":
				err = os.Mkdir(path, 0700)
			case "fifo":
				err = unix.Mkfifo(path, 0600)
			case "oversized":
				err = os.WriteFile(path, bytes.Repeat([]byte(" "), maxBytes+1), 0600)
			case "empty":
				err = os.WriteFile(path, nil, 0600)
			case "invalid":
				err = os.WriteFile(path, []byte(`{"injected":"do-not-expose"}`), 0600)
			default:
				if err = os.WriteFile(path, data, 0600); err != nil {
					t.Fatal(err)
				}
				link := filepath.Join(d, "alias.json")
				switch name {
				case "public":
					err = os.Chmod(path, 0644)
				case "unreadable":
					err = os.Chmod(path, 0000)
				case "writable":
					err = os.Chmod(path, 0660)
				case "parent-writable":
					err = os.Chmod(d, 0777)
				case "symlink":
					err = os.Symlink(path, link)
					path = link
				case "parent-link":
					err = os.Symlink(d, link)
					path = filepath.Join(link, "sample.json")
				case "hardlink":
					err = os.Link(path, link)
				}
			}
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv(FileEnv, path)
			response, err := json.Marshal(LoadSnapshot())
			if err != nil || string(response) != `{"state":"invalid","report":null}` {
				t.Fatal(string(response), err)
			}
		})
	}
}
