// Package scheduling compares two read-only V4 policies against a completed
// upstream selection. It owns no routing, account, session or billing state.
package scheduling

import (
	"os"
	"sync/atomic"
)

const (
	Env = "GUTSAI_SCHEDULER_OBSERVE"
	// Skip larger pools rather than silently treating a prefix as the whole pool.
	MaxCandidates = 64
)

// Candidate is an identity-free projection of one upstream slot. The adapter
// admits only peers of the winner from the same filtered pool and cost class.
type Candidate struct {
	Eligible      bool
	Pressure      float64 // max of concurrent and RPM utilization, in [0,1)
	LatencyFactor float64 // existing upstream latency preference, higher is better
}

type Reason string

const (
	Unassessed    Reason = "insufficient_evidence"
	FirstChoice   Reason = "upstream_first"
	Fallback      Reason = "upstream_fallback"
	Retain        Reason = "retain"
	LowerLatency  Reason = "lower_latency"
	LowerPressure Reason = "lower_pressure"
)

// Advice positions are local to one call. Never publish or store these indices.
type Advice struct {
	Position int
	Reason   Reason
}

type Comparison struct {
	Actual  Reason
	Stable  Advice
	Dynamic Advice
}

func (c Candidate) usable() bool {
	return c.Eligible && c.Pressure >= 0 && c.Pressure < 1 &&
		c.LatencyFactor > 0 && c.LatencyFactor <= 1
}

// Compare uses the acquired position, not the first position in a ranking.
// Never suggest an earlier candidate: it already lost admission or a slot.
// Stable prefers a better measured latency at no greater pressure. Dynamic
// prefers more headroom in the upstream-approved cohort. Ties keep the winner.
func Compare(order []Candidate, acquired int) Comparison {
	if len(order) > MaxCandidates || acquired < 0 || acquired >= len(order) || !order[acquired].usable() {
		return Comparison{Actual: Unassessed}
	}
	actual := order[acquired]
	result := Comparison{Actual: FirstChoice, Stable: Advice{acquired, Retain}, Dynamic: Advice{acquired, Retain}}
	if acquired > 0 {
		result.Actual = Fallback
	}
	for i := acquired + 1; i < len(order); i++ {
		peer := order[i]
		if !peer.usable() || peer.Pressure > actual.Pressure {
			continue
		}
		if peer.LatencyFactor > order[result.Stable.Position].LatencyFactor {
			result.Stable = Advice{i, LowerLatency}
		}
		if peer.Pressure < order[result.Dynamic.Position].Pressure {
			result.Dynamic = Advice{i, LowerPressure}
		}
	}
	return result
}

// Stats is assignment-compatible with the read-only Core status payload.
type Stats = struct {
	Enabled   bool   `json:"enabled"`
	Evaluated uint64 `json:"evaluated"`
	Changed   uint64 `json:"changed"`
}

// Observer is bound once when the scheduler is initialized. A nil observer
// keeps the selection path free of configuration reads and candidate copies.
type Observer func(Comparison)

func NewObserver() Observer {
	if os.Getenv(Env) != "1" {
		return nil
	}
	return record
}

// Each selection increments exactly one counter, even if both templates differ.
// No per-account or per-group labels, histories, or request-derived keys.
var counters struct {
	retained atomic.Uint64
	changed  atomic.Uint64
}

func record(c Comparison) {
	if c.Actual != FirstChoice && c.Actual != Fallback {
		return
	}
	if c.Stable.Reason == LowerLatency || c.Dynamic.Reason == LowerPressure {
		counters.changed.Add(1)
	} else {
		counters.retained.Add(1)
	}
}

// Snapshot reports process-local decisions. Changed counts suggestions only.
func Snapshot() Stats {
	changed := counters.changed.Load()
	return Stats{Enabled: NewObserver() != nil, Evaluated: counters.retained.Load() + changed, Changed: changed}
}
