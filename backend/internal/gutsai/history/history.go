// Package history serves an immutable, already reconciled archive projection.
// It does not open a database or consult live billing or account records.
package history

import (
	"net/url"
	"os"
	"regexp"
	"slices"
	"strconv"
	"time"
)

const (
	FileEnv      = "GUTSAI_HISTORY_FILE"
	maxFileBytes = 4 << 20
	maxItems     = 10_000
)

// Item deliberately has no source keys, user identity or continuation handles.
// Decimal strings preserve both large integers and the difference between
// missing measurements and measured zero.
type Item struct {
	Kind       string   `json:"kind"`
	At         string   `json:"at"`
	Sources    []string `json:"sources"`
	Model      string   `json:"model"`
	Input      string   `json:"input"`
	Output     string   `json:"output"`
	CacheRead  string   `json:"cache_read"`
	CacheWrite string   `json:"cache_write"`
	Amount     string   `json:"amount"`
	Currency   string   `json:"currency"`
	Status     string   `json:"status"`
	instant    time.Time
}

type Page struct {
	State    string `json:"state"`
	Scope    string `json:"scope"`
	Page     int    `json:"page"`
	PageSize int    `json:"page_size"`
	Total    int    `json:"total"`
	Items    []Item `json:"items"`
}

type Snapshot struct {
	state string
	items []Item
}

// LoadSnapshot reads at registration time only. A rejected file never exposes
// partial rows, the configured path, or a decoder or filesystem error.
func LoadSnapshot() Snapshot {
	path := os.Getenv(FileEnv)
	if path == "" {
		return Snapshot{state: "not_configured"}
	}
	raw, ok := readPrivateFile(path)
	if !ok {
		return Snapshot{state: "invalid"}
	}
	items, ok := decode(raw)
	if !ok {
		return Snapshot{state: "invalid"}
	}
	return Snapshot{state: "ready", items: items}
}

// The web client attaches a timezone even to UTC-only views. Never resolve it
// through the filesystem or use it to reinterpret the timestamps.
var zoneName = regexp.MustCompile(`^[A-Za-z0-9_+:-]+(/[A-Za-z0-9_+:-]+)*$`)

// Query accepts only the public filters, exactly once each. Page comparison
// works on a bounded result count even when the requested page is very large.
func (s Snapshot) Query(raw string) (Page, bool) {
	if len(raw) > 512 {
		return Page{}, false
	}
	params, err := url.ParseQuery(raw)
	if err != nil {
		return Page{}, false
	}
	out := Page{State: s.state, Scope: "archive_only", Page: 1, PageSize: 20, Items: []Item{}}
	source, kind := "all", "all"
	for key, values := range params {
		if len(values) != 1 || values[0] == "" {
			return Page{}, false
		}
		value := values[0]
		switch key {
		case "page":
			n, err := strconv.Atoi(value)
			if err != nil || n < 1 || strconv.Itoa(n) != value {
				return Page{}, false
			}
			out.Page = n
		case "page_size":
			if value != "10" && value != "20" && value != "50" {
				return Page{}, false
			}
			out.PageSize, _ = strconv.Atoi(value)
		case "source":
			if value != "all" && value != "legacy" && value != "lite" {
				return Page{}, false
			}
			source = value
		case "kind":
			if value != "all" && value != "usage" && value != "payment" {
				return Page{}, false
			}
			kind = value
		case "timezone":
			if len(value) > 96 || !zoneName.MatchString(value) {
				return Page{}, false
			}
		default:
			return Page{}, false
		}
	}
	for _, item := range s.items {
		if kind != "all" && item.Kind != kind {
			continue
		}
		if source != "all" && !slices.Contains(item.Sources, source) {
			continue
		}
		if out.Total/out.PageSize == out.Page-1 {
			item.Sources = slices.Clone(item.Sources)
			out.Items = append(out.Items, item)
		}
		out.Total++
	}
	return out, true
}
