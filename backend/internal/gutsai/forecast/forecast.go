// Package forecast builds a read-only weekly quota card. It does not collect
// samples, fetch accounts, persist history or make scheduling decisions.
package forecast

import (
	"math"
	"time"
)

const (
	week       = 7 * 24 * time.Hour
	maxAge     = 2 * time.Hour
	maxGap     = 8 * time.Hour
	resetDrift = 5 * time.Minute
)

// Sample matches a single upstream weekly observation, not a merged account
// snapshot. The caller supplies Source ("quota" or "business") after checking
// identity, field versions and invalidation. Never use a 5h update's timestamp.
type Sample struct {
	Source            string    `json:"-"`
	ObservedAt        time.Time `json:"observed_at"`
	WindowMinutes     int       `json:"window_minutes"`
	UsedPercent       *float64  `json:"used_percent"`
	ResetAt           time.Time `json:"reset_at"`
	ResetAfterSeconds *int      `json:"reset_after_seconds"`
}

// Card separates the upstream reading from measured daily increments and
// extrapolations. Null means unknown, never zero or exhausted.
type Card struct {
	Actual       *Reading    `json:"actual"`
	DailyUsedPct *float64    `json:"daily_used_pct"`
	Forecast     *Projection `json:"forecast"`
	Samples      int         `json:"samples"`
}

type Reading struct {
	ObservedAt  time.Time `json:"observed_at"`
	WeekUsedPct float64   `json:"week_used_pct"`
	ResetAt     time.Time `json:"reset_at"`
}

// Projection reports 7 and 30 days of demand in weekly percentage points,
// not percentages of two different caps. ExhaustAt is only a future crossing
// in this window. A null crossing does not by itself imply sufficient quota.
type Projection struct {
	ProjectedWeekPct  float64    `json:"projected_week_pct"`
	ProjectedMonthPct float64    `json:"projected_month_pct"`
	ExhaustAt         *time.Time `json:"exhaust_at"`
	Sufficient        bool       `json:"sufficient"`
}

func (s Sample) reading(now time.Time) (Reading, bool) {
	if (s.Source != "quota" && s.Source != "business") || s.WindowMinutes != 7*24*60 ||
		s.ObservedAt.IsZero() || s.ObservedAt.After(now) || s.UsedPercent == nil ||
		math.IsNaN(*s.UsedPercent) || *s.UsedPercent < 0 || *s.UsedPercent > 100 {
		return Reading{}, false
	}
	reset := s.ResetAt
	if seconds := s.ResetAfterSeconds; seconds != nil {
		if *seconds <= 0 || *seconds > int((week+resetDrift)/time.Second) {
			return Reading{}, false
		}
		relative := s.ObservedAt.Add(time.Duration(*seconds) * time.Second)
		if reset.IsZero() {
			reset = relative
		} else if reset.Sub(relative).Abs() > 2*time.Second {
			return Reading{}, false
		}
	}
	if !reset.After(s.ObservedAt) || reset.Sub(s.ObservedAt) > week+resetDrift || reset.UTC().Year() > 9999 {
		return Reading{}, false
	}
	return Reading{ObservedAt: s.ObservedAt.UTC(), WeekUsedPct: *s.UsedPercent, ResetAt: reset.UTC()}, true
}

type trend struct {
	first, last time.Time
	covered     time.Duration
	increase    float64
	intervals   int
}

func (t *trend) add(a, b Reading) {
	if t.intervals == 0 {
		t.first = a.ObservedAt
	}
	t.last = b.ObservedAt
	t.covered += b.ObservedAt.Sub(a.ObservedAt)
	t.increase += b.WeekUsedPct - a.WeekUsedPct
	t.intervals++
}

func (t trend) project(now time.Time, current Reading) *Projection {
	if t.intervals < 3 || t.covered < 24*time.Hour || t.covered*2 < t.last.Sub(t.first) || now.Sub(t.last) > maxGap {
		return nil
	}
	rate := t.increase / t.covered.Hours()
	p := &Projection{ProjectedWeekPct: rate * 7 * 24, ProjectedMonthPct: rate * 30 * 24}
	remaining := 100 - current.WeekUsedPct
	if remaining == 0 {
		return p // Already exhausted is an observation, not a forecast timestamp.
	}
	if rate > 0 && remaining/rate < current.ResetAt.Sub(current.ObservedAt).Hours() {
		crossing := current.ObservedAt.Add(time.Duration(math.Ceil(remaining / rate * float64(time.Hour))))
		if crossing.After(now) && crossing.Before(current.ResetAt) {
			p.ExhaustAt = &crossing
		}
		return p
	}
	// Only make the stronger "sufficient" claim when the entire seven-day
	// projection fits and includes the reset.
	p.Sufficient = current.ResetAt.Sub(now) <= week && p.ProjectedWeekPct < remaining
	return p
}

// Predict takes ascending observations of one OpenAI OAuth primary meter
// since its last identity change, including the latest reading. Include the
// final sample before Beijing midnight to detect carry-over. History before
// the preceding 14 days is ignored. The input is never modified or retained.
func Predict(now time.Time, samples []Sample) Card {
	if now.IsZero() {
		return Card{}
	}
	const offset = 8 * time.Hour
	day := now.UTC().Add(offset).Truncate(24 * time.Hour).Add(-offset)
	start := day.Add(-2 * week)
	var card Card
	var rate trend
	var prev Reading
	var anchor time.Time
	var daily float64
	var linked, carried, measured, corrected bool
	for i, sample := range samples {
		if i > 0 && sample.ObservedAt.Before(samples[i-1].ObservedAt) {
			return Card{}
		}
		if sample.ObservedAt.Before(start) {
			continue
		}
		curr, ok := sample.reading(now)
		if !ok {
			if i == len(samples)-1 {
				return Card{} // Do not substitute a prior reading for bad current data.
			}
			linked = false
			continue
		}
		if card.Samples == 0 {
			anchor, prev, linked = curr.ResetAt, curr, true
			card.Samples++
			continue
		}
		gap := curr.ObservedAt.Sub(prev.ObservedAt)
		delta := curr.WeekUsedPct - prev.WeekUsedPct
		drift := curr.ResetAt.Sub(prev.ResetAt)
		// Timestamp precision can differ between a snapshot and its journal.
		if gap <= time.Microsecond {
			if delta != 0 || drift.Abs() > time.Microsecond {
				return Card{}
			}
			continue
		}
		if delta == 0 && drift == 0 && sample.ResetAfterSeconds == nil {
			continue // Replays cannot refresh the observation or prove zero usage.
		}
		// Bound drift both per interval and against the original reset.
		same := prev.ResetAt.After(curr.ObservedAt) && drift.Abs() <= min(resetDrift, gap+3*time.Second) &&
			curr.ResetAt.Sub(anchor).Abs() <= resetDrift
		if same && delta >= 0 {
			// A copy across midnight is not today's baseline. Start with
			// the first distinct reading and never interpolate at midnight.
			awaitingBaseline := carried || prev.ObservedAt.Before(day)
			carried = delta == 0 && awaitingBaseline
			if linked && gap <= maxGap {
				rate.add(prev, curr)
				if !awaitingBaseline {
					daily += delta
					measured = true
				}
			}
		} else {
			// A confirmed reset preserves historical rates but contributes
			// no guessed usage. An early reset or correction breaks history.
			if prev.ResetAt.After(curr.ObservedAt) || drift <= resetDrift {
				rate = trend{}
				if !prev.ObservedAt.Before(day) {
					corrected = true
				}
			}
			anchor = curr.ResetAt
			carried = false
		}
		prev, linked = curr, true
		card.Samples++
	}
	if card.Samples == 0 || now.Sub(prev.ObservedAt) >= maxAge || !prev.ResetAt.After(now) {
		return Card{}
	}
	card.Actual = &prev
	if measured && !corrected {
		card.DailyUsedPct = &daily
	}
	card.Forecast = rate.project(now, prev)
	return card
}
