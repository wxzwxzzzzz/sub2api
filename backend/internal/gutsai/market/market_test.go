package market

import (
	"encoding/json"
	"math"
	"reflect"
	"testing"
	"time"
)

const (
	product = "chatgpt-pro-5x"
	day     = "2024-02-29"
)

func observation(at time.Time, shop, series uint32, price float64) Observation {
	return Observation{
		Product: product, Shop: shop, Series: series,
		PricePoint: PricePoint{At: at, IntervalMinutes: 15, Price: &price, Currency: "CNY", Available: true},
	}
}

func TestCatalogAndProductIsolation(t *testing.T) {
	want := []Product{
		{"chatgpt-plus", "account"}, {"chatgpt-plus-recharge", "recharge"},
		{"chatgpt-pro-5x", "recharge"}, {"chatgpt-pro-20x", "recharge"},
		{"chatgpt-pro-5x-account", "account"}, {"chatgpt-pro-20x-account", "account"},
		{"gemini-pro-account", "gemini"}, {"gemini-ultra-5x-account", "gemini"},
		{"gemini-ultra-20x-account", "gemini"}, {"openai-phone-verification", "phone"},
	}
	Products()[0].ID = "changed"
	if got := Products(); !reflect.DeepEqual(got, want) {
		t.Fatalf("unexpected catalog: %v", got)
	}
	at := time.Date(2024, 2, 29, 1, 0, 0, 0, time.UTC)
	var rows []Observation
	for i, p := range want {
		row := observation(at, 1, 1, float64(i+1))
		row.Product = p.ID
		rows = append(rows, row)
	}
	for i, p := range want {
		got, err := Build(Query{Product: p.ID, From: day, To: day, Series: 1}, rows)
		if err != nil || len(got.History) != 1 || len(got.Market) != 1 ||
			got.Market[0].Samples != 1 || *got.History[0].Price != float64(i+1) || *got.Market[0].Low != float64(i+1) {
			t.Fatalf("%s: unexpected report %+v, %v", p.ID, got, err)
		}
	}
}

func TestInclusiveLocalDatesAndReadOnlyReport(t *testing.T) {
	start := time.Date(2024, 2, 28, 16, 0, 0, 0, time.UTC)
	end := start.Add(48 * time.Hour)
	other := observation(start, 1, 1, 1)
	other.Currency = "USD"
	zero := int64(0)
	first := observation(start, 1, 1, 12.25)
	first.Stock = &zero
	rows := []Observation{
		observation(end, 1, 1, 9), observation(end.Add(-1), 1, 1, 14), other,
		observation(start.Add(-1), 1, 1, 13), first,
	}
	got, err := Build(Query{Product: product, From: day, To: "2024-03-01", Series: 1}, rows)
	if err != nil || len(got.Market) != 2 || len(got.History) != 2 {
		t.Fatalf("unexpected range: %+v, %v", got, err)
	}
	if !got.History[0].At.Equal(start) || !got.History[1].At.Equal(end.Add(-1)) ||
		got.Market[0].Down != 0 || got.Market[1].Up != 1 || got.Market[0].Samples != 1 {
		t.Fatalf("incorrect bounds, order or comparisons: %+v", got)
	}
	*got.History[0].Price = 99
	*got.History[0].Stock = 55
	if *first.Price != 12.25 || zero != 0 || *got.Market[0].Low != 12.25 || *got.Market[0].Stock != 0 ||
		rows[0].At != end || rows[4].At != start {
		t.Fatal("result aliases input, aliases aggregate or modified input")
	}
}

func TestMarketUsesOneAvailableMinimumPerShop(t *testing.T) {
	a := time.Date(2024, 2, 29, 1, 0, 0, 0, time.UTC)
	b := a.Add(15 * time.Minute)
	c := b.Add(15 * time.Minute)
	d := c.Add(15 * time.Minute)
	missing := observation(c, 1, 1, 1)
	missing.Price = nil
	out := observation(a, 5, 5, 1)
	out.Available = false
	rows := []Observation{
		observation(a, 1, 1, 50), observation(a.In(marketZone), 1, 2, 10),
		observation(a, 2, 3, 22), observation(a, 3, 4, 30), out,
		observation(b, 1, 2, 15), observation(b, 2, 3, 20), observation(b, 3, 4, 30),
		observation(b, 4, 6, 40), missing, observation(d, 1, 1, 28),
	}
	stock1, stock2 := int64(0), int64(8)
	rows[0].Stock, rows[2].Stock = &stock1, &stock2
	got, err := Build(Query{Product: product, From: day, To: day, Series: 1}, rows)
	if err != nil || len(got.Market) != 4 || len(got.History) != 3 {
		t.Fatalf("unexpected report: %+v, %v", got, err)
	}
	if *got.History[0].Price != 50 || got.History[1].Price != nil || !got.History[1].At.Equal(c) {
		t.Fatalf("mixed price series: %+v", got.History)
	}
	first, next, gap, last := got.Market[0], got.Market[1], got.Market[2], got.Market[3]
	if first.Samples != 5 || first.Shops != 3 || *first.Low != 10 || *first.Median != 22 ||
		first.StockSamples != 2 || *first.Stock != 8 {
		t.Fatalf("incorrect shop weighting or stock: %+v", first)
	}
	if next.Up != 1 || next.Down != 1 || next.Flat != 1 || *next.Median != 25 || next.Stock != nil {
		t.Fatalf("incorrect movement or median: %+v", next)
	}
	if gap.Shops != 0 || gap.Low != nil || gap.Median != nil || last.Up+last.Down+last.Flat != 0 {
		t.Fatal("missing data must not become a price or bridge a trend")
	}
}

func TestReportWireContract(t *testing.T) {
	row := observation(time.Date(2024, 2, 28, 16, 0, 0, 0, time.UTC), 7913, 8624, 12.5)
	q := Query{Product: product, From: day, To: day, Series: row.Series}
	got, err := Build(q, []Observation{row})
	if err != nil {
		t.Fatal(err)
	}
	wire, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	// Only the public projection crosses the boundary, never the local keys.
	want := `{
		"product":"chatgpt-pro-5x","from":"2024-02-29","to":"2024-02-29",
		"history":[{"at":"2024-02-29T00:00:00+08:00","interval_minutes":15,"price":12.5,
			"currency":"CNY","stock":null,"available":true}],
		"market":[{"at":"2024-02-29T00:00:00+08:00","interval_minutes":15,"samples":1,"shops":1,
			"low":12.5,"median":12.5,"stock":null,"stock_samples":0,"up":0,"down":0,"flat":0}]
	}`
	var projection, expected map[string]any
	if json.Unmarshal(wire, &projection) != nil || json.Unmarshal([]byte(want), &expected) != nil ||
		!reflect.DeepEqual(projection, expected) {
		t.Fatalf("unexpected public report: %s", wire)
	}
	q.Series = 0
	marketOnly, err := Build(q, []Observation{row})
	if err != nil || len(marketOnly.History) != 0 || !reflect.DeepEqual(marketOnly.Market, got.Market) {
		t.Fatal("market-only view must not pick an arbitrary series")
	}
	empty, err := Build(q, nil)
	if err != nil || empty.History == nil || empty.Market == nil || len(empty.Market) != 0 {
		t.Fatal("empty reports must contain arrays")
	}
}

func TestRejectInvalidScopeAndAmbiguousData(t *testing.T) {
	for _, id := range []string{"", "unknown", "chatgpt-plus ", "gemini-ultra"} {
		if _, err := Build(Query{Product: id, From: day, To: day}, nil); err != ErrProduct {
			t.Fatal("unknown product accepted or echoed")
		}
	}
	for _, dates := range [][2]string{{"", day}, {day, "2024-02-30"}, {"2024-03-01", day}, {day, day + "T01:00:00Z"}} {
		if _, err := Build(Query{Product: product, From: dates[0], To: dates[1]}, nil); err != ErrRange {
			t.Fatal("invalid range accepted or echoed")
		}
	}
	q := Query{Product: product, From: day, To: day, Series: 1}
	a := observation(time.Date(2024, 2, 29, 0, 0, 0, 0, time.UTC), 1, 1, 5)
	for name, change := range map[string]func(*Observation){
		"no shop":         func(r *Observation) { r.Shop = 0 },
		"no series":       func(r *Observation) { r.Series = 0 },
		"duplicate":       func(r *Observation) { r.Series = 1 },
		"reused series":   func(r *Observation) { r.Series = 1; r.At = r.At.Add(time.Hour) },
		"mixed intervals": func(r *Observation) { r.IntervalMinutes++ },
		"nan":             func(r *Observation) { *r.Price = math.NaN() },
		"infinite":        func(r *Observation) { *r.Price = math.Inf(1) },
		"negative":        func(r *Observation) { *r.Price = -1 },
		"invalid stock":   func(r *Observation) { n := int64(-1); r.Stock = &n },
		"unsafe stock":    func(r *Observation) { n := int64(1 << 53); r.Stock = &n },
	} {
		t.Run(name, func(t *testing.T) {
			b := observation(a.At, 2, 2, 6)
			change(&b)
			if got, err := Build(q, []Observation{a, b}); err != ErrSample || got.Market != nil || got.History != nil {
				t.Fatalf("expected rejection without partial data, got %+v, %v", got, err)
			}
		})
	}
}
