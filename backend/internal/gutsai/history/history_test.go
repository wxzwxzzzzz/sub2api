package history

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"testing"
)

const (
	usageRow = `{"kind":"usage","at":"2024-01-01T00:00:00Z","sources":["legacy","lite"],"model":"demo-v2","input":"9007199254740993","output":"0","cache_read":"","cache_write":"2","amount":"0.0000000001","currency":"USD","status":""}`
	orderRow = `{"kind":"payment","at":"2024-01-01T00:00:00.000001Z","sources":["lite"],"model":"","input":"","output":"","cache_read":"","cache_write":"","amount":"0","currency":"CNY","status":"COMPLETED"}`
)

func payload(rows ...string) string {
	return `{"schema":"gutsai-history-view-v1","items":[` + strings.Join(rows, ",") + `]}`
}

func fileFixture(t *testing.T, body string) string {
	t.Helper()
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("private history files require Linux or macOS")
	}
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "view.json")
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(FileEnv, path)
	return path
}

func TestSnapshotLifecycleAndExactValues(t *testing.T) {
	t.Setenv(FileEnv, "")
	unset := LoadSnapshot()
	path := fileFixture(t, payload(usageRow, orderRow))
	snapshot := LoadSnapshot()
	if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	for state, s := range map[string]Snapshot{"not_configured": unset, "invalid": LoadSnapshot()} {
		page, ok := s.Query("page=2&page_size=10&timezone=UTC")
		if !ok || page.State != state || page.Page != 2 || page.PageSize != 10 ||
			page.Scope != "archive_only" || page.Total != 0 || page.Items == nil || len(page.Items) != 0 {
			t.Fatalf("unexpected empty page for %s", state)
		}
	}
	page, ok := snapshot.Query("")
	if !ok || page.State != "ready" || page.Page != 1 || page.PageSize != 20 ||
		page.Total != 2 || len(page.Items) != 2 || page.Items[0].Kind != "payment" {
		t.Fatal("loaded view changed or lost fractional timestamp ordering")
	}
	wire, err := json.Marshal(page.Items)
	if err != nil || string(wire) != "["+orderRow+","+usageRow+"]" {
		t.Fatal("unexpected fields, numeric conversion or changed UTC timestamps")
	}
	page.Items[1].Sources[0] = "changed"
	again, _ := snapshot.Query("source=legacy")
	if again.Total != 1 || again.Items[0].Sources[0] != "legacy" {
		t.Fatal("page escaped the immutable snapshot")
	}
}

func TestFiltersAndPagination(t *testing.T) {
	legacy := strings.Replace(usageRow, `["legacy","lite"]`, `["legacy"]`, 1)
	rows := []string{usageRow, orderRow}
	for i := range 20 {
		rows = append(rows, strings.Replace(legacy, "demo-v2", fmt.Sprintf("model-%02d", i), 1))
	}
	fileFixture(t, payload(rows...))
	snapshot := LoadSnapshot()
	for _, c := range []struct {
		query        string
		total, count int
		first        string
	}{
		{"page=1&page_size=10&source=all&kind=all", 22, 10, ""},
		{"page=2&page_size=10&source=legacy&kind=usage", 21, 10, "model-09"},
		{"page=3&page_size=10&source=legacy", 21, 1, "model-19"},
		{"page=4&page_size=10&timezone=Etc%2FGMT%2B8", 22, 0, ""},
		{"page_size=20&source=lite", 2, 2, ""},
		{"page_size=50&source=lite&kind=usage", 1, 1, "demo-v2"},
		{"source=legacy&kind=payment&timezone=Asia%2FShanghai", 0, 0, ""},
		{"page=" + strconv.Itoa(int(^uint(0)>>1)), 22, 0, ""},
	} {
		t.Run(c.query, func(t *testing.T) {
			page, ok := snapshot.Query(c.query)
			if !ok || page.State != "ready" || page.Total != c.total || page.Items == nil ||
				len(page.Items) != c.count || (c.count > 0 && page.Items[0].Model != c.first) {
				t.Fatal("incorrect filter, tie order or page boundary")
			}
		})
	}
}

func TestInvalidQuery(t *testing.T) {
	for _, raw := range []string{
		"page=0", "page=-1", "page=01", "page=1.5", "page=+1", "page=18446744073709551615",
		"page_size=0", "page_size=100", "limit=10", "source=other", "source=", "kind=key_ref",
		"kind=usage&kind=payment", "file=fixture", "path=fixture", "timezone=UTC&timezone=UTC",
		"source=lite&%73ource=legacy", "page_size=%ZZ", "page=1;source=lite", "timezone=../x",
		"source=" + strings.Repeat("x", 600),
	} {
		if _, ok := (Snapshot{}).Query(raw); ok {
			t.Fatalf("accepted malformed query %q", raw)
		}
	}
}

func TestStrictProjectionRejectsEntireFile(t *testing.T) {
	legacyOnly := strings.Replace(usageRow, `["legacy","lite"]`, `["legacy"]`, 1)
	for name, bad := range map[string]string{
		"empty": payload(), "single source": payload(orderRow), "missing lite": payload(legacyOnly),
		"trailing": payload(usageRow) + "{}", "null document": "null", "null row": payload(usageRow, "null"),
		"unsupported schema": strings.Replace(payload(usageRow), "v1", "v2", 1),
		"wrong shape":        `{"schema":"gutsai-history-view-v1","items":{}}`,
		"duplicate items":    strings.Replace(payload(usageRow), "{", `{"items":[],`, 1),
		"unknown outer key":  strings.Replace(payload(usageRow), "{", `{"subject":"x",`, 1),
		"case alias":         strings.Replace(payload(usageRow), `"model"`, `"Model"`, 1),
		"malformed unicode":  strings.Replace(payload(usageRow), "demo-v2", string([]byte{0xff}), 1),
		"missing key":        strings.Replace(payload(usageRow), `"model":"demo-v2",`, "", 1),
		"last row extra":     payload(usageRow, strings.Replace(orderRow, "{", `{"event_key":"x",`, 1)),
		"alias duplicate":    payload(usageRow, strings.Replace(orderRow, "{", `{"amou\u006et":"1",`, 1)),
	} {
		t.Run(name, func(t *testing.T) {
			if result, ok := decode([]byte(bad)); ok || result != nil {
				t.Fatal("unsafe file produced partial results")
			}
		})
	}
	for _, pair := range [][2]string{
		{`"usage"`, `"unknown"`}, {`"9007199254740993"`, `1`}, {`"9007199254740993"`, `null`},
		{`"9007199254740993"`, `"-1"`}, {`"9007199254740993"`, `"4.2"`},
		{`"0.0000000001"`, `"1e-10"`}, {`"0.0000000001"`, `"1.2.3"`},
		{`"USD"`, `"hidden"`}, {`"demo-v2"`, `"user-99"`}, {`"demo-v2"`, `"name@example.invalid"`},
		{`"demo-v2"`, `"` + strings.Repeat("a", 64) + `"`}, {`"status":""`, `"status":"free form"`},
		{`"legacy","lite"`, `"lite","legacy"`}, {`"legacy","lite"`, `"legacy","legacy"`},
		{`"legacy","lite"`, `"legacy","lite","lite"`}, {`"legacy","lite"`, `"other"`},
		{`["legacy","lite"]`, `null`}, {`["legacy","lite"]`, `[]`},
		{"00:00:00Z", "00:00:00+07:00"}, {"2024-01-01", "2024-02-31"}, {"00:00:00Z", "00:00:00.1234567891Z"},
	} {
		body := payload(usageRow, strings.Replace(usageRow, pair[0], pair[1], 1))
		if result, ok := decode([]byte(body)); ok || result != nil {
			t.Fatalf("unexpected projection accepted for %q", pair[1])
		}
	}
}

func TestSnapshotLimits(t *testing.T) {
	valid := payload(usageRow)
	path := fileFixture(t, valid+strings.Repeat(" ", maxFileBytes-len(valid)))
	if got := LoadSnapshot(); got.state != "ready" {
		t.Fatal("exact file limit rejected")
	}
	if err := os.Truncate(path, maxFileBytes+1); err != nil {
		t.Fatal(err)
	}
	if got := LoadSnapshot(); got.state != "invalid" || len(got.items) != 0 {
		t.Fatal("file above size limit accepted")
	}
	rows := strings.Repeat(usageRow+",", maxItems-1) + usageRow
	if got, ok := decode([]byte(payload(rows))); !ok || len(got) != maxItems {
		t.Fatal("exact item limit rejected")
	}
	if got, ok := decode([]byte(payload(rows, orderRow))); ok || got != nil {
		t.Fatal("partial result for too many events")
	}
}

func TestPrivateStartupFile(t *testing.T) {
	path := fileFixture(t, payload(usageRow))
	dir := filepath.Dir(path)
	link := filepath.Join(dir, "alias")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	dirLink := filepath.Join(dir, "directory-link")
	if err := os.Symlink(dir, dirLink); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"relative", path + ".missing", dir, link, filepath.Join(dirLink, "view.json")} {
		t.Setenv(FileEnv, bad)
		if got := LoadSnapshot(); got.state != "invalid" {
			t.Fatal("unsafe file type accepted")
		}
	}
	t.Setenv(FileEnv, path)
	for _, mode := range []os.FileMode{0o644, 0o660, 0o666, 0o700, 0o200} {
		if err := os.Chmod(path, mode); err != nil {
			t.Fatal(err)
		}
		if got := LoadSnapshot(); got.state != "invalid" {
			t.Fatalf("unsafe file permissions accepted %o", mode)
		}
	}
	if err := os.Chmod(path, 0o400); err != nil {
		t.Fatal(err)
	}
	if got := LoadSnapshot(); got.state != "ready" {
		t.Fatal("private read-only snapshot rejected")
	}
	if err := os.Link(path, filepath.Join(dir, "other-link")); err != nil {
		t.Fatal(err)
	}
	if got := LoadSnapshot(); got.state != "invalid" {
		t.Fatal("hardlink accepted")
	}
}

func TestConcurrentReadersDoNotShareMutableItems(t *testing.T) {
	fileFixture(t, payload(usageRow))
	snapshot := LoadSnapshot()
	var workers sync.WaitGroup
	for range 12 {
		workers.Go(func() {
			for range 40 {
				page, ok := snapshot.Query("source=legacy&kind=usage")
				if !ok || len(page.Items) != 1 || page.Items[0].Sources[0] != "legacy" {
					t.Error("shared snapshot changed")
					return
				}
				page.Items[0].Sources[0] = "changed"
			}
		})
	}
	workers.Wait()
}
