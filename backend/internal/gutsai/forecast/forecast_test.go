package forecast

import (
	"encoding/json"
	"math"
	"testing"
	"time"
)

var now = time.Date(2025, 2, 10, 8, 0, 0, 0, time.UTC) // 16:00 Beijing

func point(hoursAgo int, used float64, reset time.Time) Sample {
	return Sample{
		Source: "quota", WindowMinutes: 10080, UsedPercent: &used,
		ObservedAt: now.Add(-time.Duration(hoursAgo) * time.Hour), ResetAt: reset,
	}
}

func series(reset time.Time) []Sample {
	return []Sample{point(24, 28, reset), point(16, 44, reset), point(8, 60, reset), point(0, 76, reset)}
}

func TestCardContract(t *testing.T) {
	history := series(now.Add(48 * time.Hour))
	card := Predict(now, history)
	*history[3].UsedPercent = 0 // The card must not retain references to the input.
	got, err := json.Marshal(card)
	const want = `{"actual":{"observed_at":"2025-02-10T08:00:00Z","week_used_pct":76,"reset_at":"2025-02-12T08:00:00Z"},"daily_used_pct":32,"forecast":{"projected_week_pct":336,"projected_month_pct":1440,"exhaust_at":"2025-02-10T20:00:00Z","sufficient":false},"samples":4}`
	if err != nil || string(got) != want {
		t.Fatalf("unexpected card: %s, %v", got, err)
	}
}

func TestNoInventedCrossing(t *testing.T) {
	reset := now.Add(48 * time.Hour)
	for _, tc := range []struct {
		name       string
		samples    []Sample
		sufficient bool
	}{
		{"crosses at reset", series(now.Add(12 * time.Hour)), false},
		{"crosses after reset", series(now.Add(time.Hour)), false},
		{"crossing already passed", []Sample{point(25, 51, reset), point(17, 67, reset), point(9, 83, reset), point(1, 99, reset)}, false},
		{"already full", []Sample{point(24, 52, reset), point(16, 68, reset), point(8, 84, reset), point(0, 100, reset)}, false},
		{"full horizon fits", []Sample{point(24, 1, reset), point(16, 2, reset), point(8, 3, reset), point(0, 4, reset)}, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			p := Predict(now, tc.samples).Forecast
			if p == nil || p.ExhaustAt != nil || p.Sufficient != tc.sufficient {
				t.Fatalf("unexpected projection: %+v", p)
			}
		})
	}
}

func TestUnknownDoesNotOverrideActual(t *testing.T) {
	reset := now.Add(time.Hour)
	if Predict(now, nil) != (Card{}) || Predict(time.Time{}, series(reset)) != (Card{}) {
		t.Fatal("missing data or clock must be unknown")
	}
	if card := Predict(now, []Sample{point(400, 5, now.Add(-390*time.Hour)), point(0, 10, reset)}); card.Samples != 1 {
		t.Fatalf("retained out-of-range history: %+v", card)
	}
	for _, used := range []float64{0, 27, 100} {
		card := Predict(now, []Sample{point(0, used, reset)})
		if card.Actual == nil || card.Actual.WeekUsedPct != used || card.DailyUsedPct != nil || card.Forecast != nil {
			t.Fatalf("one observation of %v: %+v", used, card)
		}
	}
	for name, samples := range map[string][]Sample{
		"short span":    {point(3, 1, reset), point(2, 2, reset), point(1, 3, reset), point(0, 4, reset)},
		"long gap":      {point(25, 1, reset), point(17, 2, reset), point(8, 3, reset), point(0, 4, reset)},
		"poor coverage": {point(60, 1, reset), point(52, 2, reset), point(16, 3, reset), point(8, 4, reset), point(0, 5, reset)},
		"old intervals": {point(33, 1, reset), point(25, 2, reset), point(17, 3, reset), point(9, 4, reset), point(0, 5, reset)},
	} {
		card := Predict(now, samples)
		if card.Forecast != nil || card.Actual == nil {
			t.Errorf("%s: %+v", name, card)
		}
	}
}

func TestDayAndWindowBoundaries(t *testing.T) {
	reset := now.Add(-8 * time.Hour)
	next := reset.Add(week)
	history := []Sample{
		point(17, 50, reset), point(15, 50, reset.Add(time.Second)), // carried over midnight
		point(14, 60, reset), point(11, 70, reset), point(9, 73, reset),
		point(7, 7, next), point(5, 11, next), point(0, 18, next),
	}
	card := Predict(now.In(time.FixedZone("fixture", -10*3600)), history)
	if card.DailyUsedPct == nil || *card.DailyUsedPct != 24 || card.Actual.WeekUsedPct != 18 || card.Forecast != nil {
		t.Fatalf("want 13 + 11 observed points across reset: %+v", card)
	}
	// A confirmed reset may preserve prior rate evidence, never a delta
	// from the old window's final percentage to the new window's first.
	prevReset := now.Add(-time.Hour)
	card = Predict(now, []Sample{
		point(26, 20, prevReset), point(18, 36, prevReset), point(10, 52, prevReset),
		point(2, 68, prevReset), point(0, 6, prevReset.Add(week)),
	})
	if card.Forecast == nil || card.Forecast.ProjectedWeekPct != 336 || card.Actual.WeekUsedPct != 6 {
		t.Fatalf("bad reset transition: %+v", card)
	}
}

func TestBreaksDoNotDoubleCount(t *testing.T) {
	reset := now.Add(24 * time.Hour)
	for _, end := range []Sample{point(0, 40, reset), point(0, 65, reset.Add(time.Hour))} {
		history := []Sample{point(25, 12, reset), point(17, 28, reset), point(9, 44, reset), point(1, 60, reset), end}
		card := Predict(now, history)
		if card.DailyUsedPct != nil || card.Forecast != nil || card.Actual == nil {
			t.Fatalf("correction or unconfirmed reset: %+v", card)
		}
	}
	drifting := series(reset)
	for i := range drifting {
		drifting[i].ResetAt = reset.Add(time.Duration(i) * 2 * time.Minute)
	}
	if card := Predict(now, drifting); card.Forecast != nil || card.DailyUsedPct != nil {
		t.Fatalf("cumulative drift treated as a single window: %+v", card)
	}
	broken := point(4, 70, reset)
	broken.UsedPercent = nil
	card := Predict(now, []Sample{point(9, 40, reset), point(8, 42, reset), broken, point(0, 60, reset)})
	if card.DailyUsedPct == nil || *card.DailyUsedPct != 2 {
		t.Fatalf("bridged a missing observation: %+v", card)
	}
}

func TestUpstreamEvidenceAndReplay(t *testing.T) {
	const evidence = `{"window_minutes":10080,"used_percent":12,"observed_at":"2025-02-10T08:00:00Z","reset_after_seconds":3600}`
	s := Sample{Source: "business"}
	if err := json.Unmarshal([]byte(evidence), &s); err != nil {
		t.Fatal(err)
	}
	reset := now.Add(time.Hour)
	card := Predict(now, []Sample{point(1, 12, reset), s})
	if card.Actual == nil || !card.Actual.ResetAt.Equal(reset) || card.DailyUsedPct == nil || *card.DailyUsedPct != 0 {
		t.Fatalf("corroborated zero: %+v", card)
	}
	duplicate := point(0, 12, reset)
	duplicate.ObservedAt = duplicate.ObservedAt.Add(-500 * time.Nanosecond)
	if card := Predict(now, []Sample{duplicate, s}); card.Samples != 1 || card.DailyUsedPct != nil {
		t.Fatalf("duplicate: %+v", card)
	}
	if card := Predict(now, []Sample{point(3, 12, reset), point(0, 12, reset)}); card != (Card{}) {
		t.Fatalf("replay refreshed an old reading: %+v", card)
	}
}

func TestRejectBadCurrentObservation(t *testing.T) {
	r := now.Add(time.Hour)
	noValue := point(0, 10, r)
	noValue.UsedPercent = nil
	wrongWindow := point(0, 10, r)
	wrongWindow.WindowMinutes = 300
	untrusted := point(0, 10, r)
	untrusted.Source = "estimate"
	mismatch := point(0, 10, r)
	seconds := 3603
	mismatch.ResetAfterSeconds = &seconds
	invalidDelay := point(0, 10, r)
	invalidDelay.ResetAfterSeconds = new(int)
	for name, bad := range map[string]Sample{
		"zero delay": invalidDelay,
		"missing":    noValue, "5h": wrongWindow, "source": untrusted, "reset mismatch": mismatch,
		"future": point(-1, 10, r.Add(time.Hour)), "stale": point(2, 10, r), "expired": point(1, 10, now),
		"missing reset": point(0, 10, time.Time{}), "too long": point(0, 10, now.Add(week+6*time.Minute)),
		"nan": point(0, math.NaN(), r), "inf": point(0, math.Inf(1), r),
		"negative": point(0, -1, r), "over": point(0, 101, r),
		"out of order": point(5, 10, r), "conflicting duplicate": point(3, 10, r),
	} {
		if card := Predict(now, []Sample{point(3, 6, r), bad}); card != (Card{}) {
			t.Errorf("%s: %+v", name, card)
		}
	}
}
