package market

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const sampleJSON = `{"product":"chatgpt-plus","shop":72831,"series":93742,"at":"2024-02-28T16:00:00Z","interval_minutes":15,"currency":"CNY","price":16.5,"stock":null,"available":true}`

func snapshotFile(t *testing.T, data string) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "sample.json")
	if err := os.WriteFile(path, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(FileEnv, path)
	return path
}

func TestSnapshotIsolation(t *testing.T) {
	t.Setenv(FileEnv, "")
	if got := LoadSnapshot(); got.State != "not_configured" || len(got.Reports) != 0 {
		t.Fatal("no implicit source allowed")
	}
	snapshotFile(t, "[]")
	if got := LoadSnapshot(); got.State != "empty" || len(got.Reports) != 0 {
		t.Fatal("empty data is distinct from an unconfigured file")
	}
	previous := strings.Replace(sampleJSON, "16:00:00Z", "15:59:59Z", 1)
	other := strings.Replace(sampleJSON, "chatgpt-plus", "chatgpt-plus-recharge", 1)
	path := snapshotFile(t, "["+strings.Join([]string{previous, other, sampleJSON}, ",")+"]")
	got := LoadSnapshot()
	if got.State != "ready" || len(got.Reports) != 3 {
		t.Fatalf("unexpected snapshot: %+v", got)
	}
	if got.Reports[0].Product != "chatgpt-plus" || got.Reports[0].From != day ||
		got.Reports[1].Product != "chatgpt-plus-recharge" || got.Reports[2].From != "2024-02-28" {
		t.Fatalf("unexpected daily scopes: %+v", got.Reports)
	}
	for _, report := range got.Reports {
		if report.From != report.To || len(report.Market) != 1 || report.Market[0].Samples != 1 ||
			report.Market[0].Flat != 0 || len(report.History) != 0 {
			t.Fatal("raw quotes or cross-day data in market report")
		}
	}
	wire, err := json.Marshal(got)
	if err != nil || strings.Contains(string(wire), path) || strings.Contains(string(wire), "72831") ||
		strings.Contains(string(wire), "93742") {
		t.Fatal("unexpected identifying information")
	}
}

func TestSnapshotRejectsWholeInvalidFile(t *testing.T) {
	for name, invalid := range map[string]string{
		"field":       `"merchant":"hidden"`,
		"case alias":  `"Price":1`,
		"duplicate":   `"price":1`,
		"escaped key": `"pr\u0069ce":2`,
	} {
		t.Run(name, func(t *testing.T) {
			second := strings.Replace(sampleJSON, "93742", "2", 1)
			snapshotFile(t, "["+sampleJSON+","+strings.Replace(second, "{", "{"+invalid+",", 1)+"]")
			if got := LoadSnapshot(); got.State != "invalid" || len(got.Reports) != 0 {
				t.Fatal("invalid fields must reject the entire file")
			}
		})
	}
	for _, data := range []string{
		"null", "[] []", "[] trailing", "[null]", "{}", "[", "[" + sampleJSON, "[" + sampleJSON + "," + sampleJSON + "]",
		"[" + strings.Replace(sampleJSON, "true", "null", 1) + "]",
		"[" + strings.Replace(sampleJSON, "CNY", "USD", 1) + "]",
		"[" + strings.Replace(sampleJSON, "72831", `"hidden"`, 1) + "]",
		"[" + strings.Replace(sampleJSON, "chatgpt-plus", "unknown", 1) + "]",
		"[" + strings.Replace(sampleJSON, "16.5", "-3", 1) + "]",
		"[" + strings.Replace(sampleJSON, "16:00:00Z", "99:00:00Z", 1) + "]",
		"[" + strings.Replace(sampleJSON, `"stock":null,`, "", 1) + "]",
		"[" + strings.Repeat(sampleJSON+",", maxRows) + sampleJSON + "]",
	} {
		if reports, err := decodeReports([]byte(data)); err == nil || reports != nil {
			t.Fatal("invalid input accepted")
		}
	}
}

func TestSnapshotRejectsUncontrolledFiles(t *testing.T) {
	path := snapshotFile(t, "[]")
	link := filepath.Join(filepath.Dir(path), "link.json")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(filepath.Dir(path), "directory.json")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"relative.json", path + ".txt", path + ".missing.json", link, dir} {
		t.Setenv(FileEnv, bad)
		if got := LoadSnapshot(); got.State != "invalid" || len(got.Reports) != 0 {
			t.Fatal("uncontrolled file accepted")
		}
	}
	t.Setenv(FileEnv, path)
	if err := os.Chmod(path, 0o660); err != nil {
		t.Fatal(err)
	}
	if got := LoadSnapshot(); got.State != "invalid" {
		t.Fatal("group-writable file accepted")
	}
	snapshotFile(t, "[]"+strings.Repeat(" ", maxFileBytes))
	if got := LoadSnapshot(); got.State != "invalid" {
		t.Fatal("oversized file accepted")
	}
}
