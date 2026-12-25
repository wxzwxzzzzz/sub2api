package status

import (
	"encoding/json"
	"reflect"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/scheduling"
)

func TestCoreStatusPayload(t *testing.T) {
	data := New(" v1.2.3-test\n", Scheduler{Enabled: true, Evaluated: 13, Changed: 2})
	raw, err := json.Marshal(data)
	if err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	if err := json.Unmarshal(raw, &got); err != nil {
		t.Fatal(err)
	}
	want := map[string]any{
		"profile":   "core",
		"version":   "v1.2.3-test",
		"update":    map[string]any{"state": "not_configured", "enabled": false, "reason": "controller_not_connected"},
		"scheduler": map[string]any{"enabled": true, "evaluated": float64(13), "changed": float64(2)},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("unexpected status: %s", raw)
	}
}

func TestCoreStatusMissingVersion(t *testing.T) {
	for _, version := range []string{"", " \t\n"} {
		if got := New(version, Scheduler{}).Version; got != "unknown" {
			t.Errorf("version %q: got %q, want unknown", version, got)
		}
	}
}

func TestCoreStatusSchedulerSnapshot(t *testing.T) {
	for _, flag := range []string{"", "1"} {
		t.Setenv(scheduling.Env, flag)
		snapshot := scheduling.Snapshot()
		got := New("", snapshot)
		if got.Scheduler != snapshot || got.Scheduler.Enabled != (flag == "1") {
			t.Fatalf("scheduler snapshot mismatch: %+v", got.Scheduler)
		}
	}
}
