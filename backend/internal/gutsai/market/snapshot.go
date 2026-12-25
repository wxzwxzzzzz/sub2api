package market

import (
	"bytes"
	"cmp"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// FileEnv is an operator-only startup setting. There is no default path,
// directory scan, request-time read, or fallback to another data source.
const FileEnv = "GUTSAI_MARKET_FILE"

const (
	maxFileBytes = 1 << 20
	maxRows      = 4096
)

// Snapshot contains one aggregate per observed product and business date.
// Neither input paths nor individual quote histories are exposed by this view.
type Snapshot struct {
	State   string   `json:"state"`
	Reports []Report `json:"reports"`
}

// LoadSnapshot is called once when registering the Core admin routes.
// Invalid files are rejected as a whole; never return decoder or OS errors.
func LoadSnapshot() Snapshot {
	path := os.Getenv(FileEnv)
	if path == "" {
		return Snapshot{State: "not_configured", Reports: []Report{}}
	}
	invalid := Snapshot{State: "invalid", Reports: []Report{}}
	data, ok := readFile(path)
	if !ok {
		return invalid
	}
	reports, err := decodeReports(data)
	if err != nil {
		return invalid
	}
	state := "ready"
	if len(reports) == 0 {
		state = "empty"
	}
	return Snapshot{State: state, Reports: reports}
}

func readFile(path string) ([]byte, bool) {
	if !filepath.IsAbs(path) || strings.HasPrefix(path, `\\`) ||
		filepath.Clean(path) != path || filepath.Ext(path) != ".json" {
		return nil, false
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil || resolved != path {
		return nil, false
	}
	before, err := os.Lstat(path)
	if err != nil || !before.Mode().IsRegular() || before.Mode().Perm()&0o022 != 0 ||
		before.Size() == 0 || before.Size() > maxFileBytes {
		return nil, false
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, false
	}
	defer file.Close()
	opened, err := file.Stat()
	if err != nil || !os.SameFile(before, opened) || opened.Mode() != before.Mode() {
		return nil, false
	}
	data, err := io.ReadAll(io.LimitReader(file, maxFileBytes+1))
	return data, err == nil && int64(len(data)) == before.Size()
}

// A flat JSON array with exactly these fields. Shop and series are positive
// anonymous numbers, not strings. Only price and stock may be null. Consume
// each key once: ordinary struct decoding also accepts aliases and duplicates.
func decodeRow(dec *json.Decoder) (Observation, error) {
	var row Observation
	var available *bool
	fields := map[string]any{
		"product": &row.Product, "shop": &row.Shop, "series": &row.Series,
		"at": &row.At, "interval_minutes": &row.IntervalMinutes,
		"currency": &row.Currency, "price": &row.Price,
		"stock": &row.Stock, "available": &available,
	}
	if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
		return Observation{}, ErrSample
	}
	for dec.More() {
		key, err := dec.Token()
		name, ok := key.(string)
		if err != nil || !ok || fields[name] == nil || dec.Decode(fields[name]) != nil {
			return Observation{}, ErrSample
		}
		delete(fields, name)
	}
	if tok, err := dec.Token(); err != nil || tok != json.Delim('}') || len(fields) != 0 ||
		available == nil || row.At.IsZero() || row.Currency != "CNY" || row.IntervalMinutes > 1440 {
		return Observation{}, ErrSample
	}
	row.Available = *available
	return row, nil
}

func decodeReports(data []byte) ([]Report, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	if tok, err := dec.Token(); err != nil || tok != json.Delim('[') {
		return nil, ErrSample
	}
	type scope struct{ product, day string }
	groups := make(map[scope][]Observation)
	for i := 0; dec.More(); i++ {
		if i >= maxRows {
			return nil, ErrSample
		}
		row, err := decodeRow(dec)
		if err != nil {
			return nil, ErrSample
		}
		key := scope{row.Product, row.At.In(marketZone).Format(time.DateOnly)}
		groups[key] = append(groups[key], row)
	}
	if tok, err := dec.Token(); err != nil || tok != json.Delim(']') {
		return nil, ErrSample
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, ErrSample
	}

	reports := make([]Report, 0, len(groups))
	for key, rows := range groups {
		report, err := Build(Query{Product: key.product, From: key.day, To: key.day}, rows)
		if err != nil {
			return nil, ErrSample
		}
		reports = append(reports, report)
	}
	order := make(map[string]int)
	for i, product := range Products() {
		order[product.ID] = i
	}
	slices.SortFunc(reports, func(a, b Report) int {
		if a.From != b.From {
			return cmp.Compare(b.From, a.From)
		}
		return cmp.Compare(order[a.Product], order[b.Product])
	})
	return reports, nil
}
