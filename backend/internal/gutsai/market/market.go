// Package market builds read-only reports from authorized offline observations.
// Callers assign batch-local numbers, never names, URLs or external identifiers.
package market

import (
	"errors"
	"maps"
	"math"
	"slices"
	"time"
)

type Product struct {
	ID   string `json:"id"`
	Kind string `json:"kind"`
}

// Products returns a fresh catalog in display order. A recharge and an
// account with the same tier must never share a price series.
func Products() []Product {
	return []Product{
		{"chatgpt-plus", "account"},
		{"chatgpt-plus-recharge", "recharge"},
		{"chatgpt-pro-5x", "recharge"},
		{"chatgpt-pro-20x", "recharge"},
		{"chatgpt-pro-5x-account", "account"},
		{"chatgpt-pro-20x-account", "account"},
		{"gemini-pro-account", "gemini"},
		{"gemini-ultra-5x-account", "gemini"},
		{"gemini-ultra-20x-account", "gemini"},
		{"openai-phone-verification", "phone"},
	}
}

// Query covers inclusive calendar dates (YYYY-MM-DD, UTC+08:00).
// Series selects a single anonymous price history; zero requests only the market.
type Query struct {
	Product string `json:"product"`
	From    string `json:"from"`
	To      string `json:"to"`
	Series  uint32 `json:"-"`
}

type PricePoint struct {
	At              time.Time `json:"at"`
	IntervalMinutes int       `json:"interval_minutes"`
	Price           *float64  `json:"price"`
	Currency        string    `json:"currency"`
	Stock           *int64    `json:"stock"`
	Available       bool      `json:"available"`
}

// Observation is one quote in a synchronized snapshot. Shop and Series
// are positive, product-local numbers. A shop may have several series.
type Observation struct {
	Product string `json:"product"`
	Shop    uint32 `json:"-"`
	Series  uint32 `json:"-"`
	PricePoint
}

type MarketPoint struct {
	At              time.Time `json:"at"`
	IntervalMinutes int       `json:"interval_minutes"`
	Samples         int       `json:"samples"`
	Shops           int       `json:"shops"`
	Low             *float64  `json:"low"`
	Median          *float64  `json:"median"`
	Stock           *int64    `json:"stock"`
	StockSamples    int       `json:"stock_samples"`
	Up              int       `json:"up"`
	Down            int       `json:"down"`
	Flat            int       `json:"flat"`
}

type Report struct {
	Product string        `json:"product"`
	From    string        `json:"from"`
	To      string        `json:"to"`
	History []PricePoint  `json:"history"`
	Market  []MarketPoint `json:"market"`
}

var (
	ErrProduct = errors.New("unknown market product")
	ErrRange   = errors.New("invalid market date range")
	ErrSample  = errors.New("invalid or ambiguous market observation")
	marketZone = time.FixedZone("UTC+08:00", 8*60*60)
)

// Build filters before aggregation, including before computing price movements.
// Only CNY observations are comparable. Output is chronological and detached
// from the input. A missing price or stock is not a zero price or stock.
func Build(q Query, rows []Observation) (Report, error) {
	if !slices.ContainsFunc(Products(), func(p Product) bool { return p.ID == q.Product }) {
		return Report{}, ErrProduct
	}
	start, err := time.ParseInLocation(time.DateOnly, q.From, marketZone)
	last, endErr := time.ParseInLocation(time.DateOnly, q.To, marketZone)
	if err != nil || endErr != nil || start.Year() < 1 || last.Before(start) {
		return Report{}, ErrRange
	}
	end := last.AddDate(0, 0, 1)
	report := Report{Product: q.Product, From: q.From, To: q.To, History: []PricePoint{}, Market: []MarketPoint{}}
	snapshots := make(map[time.Time][]Observation)
	for _, row := range rows {
		if row.Product != q.Product || row.Currency != "CNY" || row.At.Before(start) || !row.At.Before(end) {
			continue
		}
		row.At = row.At.In(marketZone)
		snapshots[row.At] = append(snapshots[row.At], row)
	}

	var previous map[uint32]float64
	var selectedShop uint32
	for _, at := range slices.SortedFunc(maps.Keys(snapshots), time.Time.Compare) {
		batch := snapshots[at]
		point, best, err := aggregate(batch)
		if err != nil {
			return Report{}, err
		}
		for _, row := range batch {
			if row.Series == q.Series {
				if selectedShop != 0 && row.Shop != selectedShop {
					return Report{}, ErrSample
				}
				selectedShop = row.Shop
				quote := row.PricePoint
				quote.Price = clone(quote.Price)
				quote.Stock = clone(quote.Stock)
				report.History = append(report.History, quote)
				break
			}
		}
		point.summarize(best, previous)
		report.Market = append(report.Market, point)
		previous = best
	}
	return report, nil
}

func aggregate(batch []Observation) (MarketPoint, map[uint32]float64, error) {
	point := MarketPoint{At: batch[0].At, IntervalMinutes: batch[0].IntervalMinutes, Samples: len(batch)}
	best := make(map[uint32]float64)
	seen := make(map[uint32]bool)
	var stock int64
	for _, row := range batch {
		if row.Shop == 0 || row.Series == 0 || seen[row.Series] ||
			row.IntervalMinutes <= 0 || row.IntervalMinutes != point.IntervalMinutes {
			return MarketPoint{}, nil, ErrSample
		}
		seen[row.Series] = true
		if row.Stock != nil {
			// The JSON consumer must be able to represent the total exactly.
			if *row.Stock < 0 || *row.Stock > (1<<53-1)-stock {
				return MarketPoint{}, nil, ErrSample
			}
			stock += *row.Stock
			point.StockSamples++
		}
		if row.Price == nil {
			continue
		}
		price := *row.Price
		if price <= 0 || math.IsNaN(price) || math.IsInf(price, 0) {
			return MarketPoint{}, nil, ErrSample
		}
		if old, ok := best[row.Shop]; row.Available && (!ok || price < old) {
			best[row.Shop] = price
		}
	}
	if point.StockSamples > 0 {
		point.Stock = &stock
	}
	return point, best, nil
}

// Give each shop one vote, even when it has several quotes. Compare only
// shops priced in both adjacent snapshots; a missing quote breaks the trend.
func (p *MarketPoint) summarize(best, previous map[uint32]float64) {
	if len(best) == 0 {
		return
	}
	prices := slices.Sorted(maps.Values(best))
	p.Shops = len(prices)
	low, median := prices[0], prices[p.Shops/2]
	if p.Shops%2 == 0 {
		left := prices[p.Shops/2-1]
		median = left + (median-left)/2
	}
	p.Low, p.Median = &low, &median
	for shop, price := range best {
		if old, ok := previous[shop]; ok {
			switch {
			case price > old:
				p.Up++
			case price < old:
				p.Down++
			default:
				p.Flat++
			}
		}
	}
}

func clone[T any](v *T) *T {
	if v == nil {
		return nil
	}
	value := *v
	return &value
}
