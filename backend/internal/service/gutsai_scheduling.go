package service

import (
	"math"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/scheduling"
)

// gutsaiPriorityComparison reads one final, cost-ordered plan and its actual
// slot winner. Nothing is inferred from a client-supplied session identifier.
func gutsaiPriorityComparison(req OpenAIAccountScheduleRequest, order []openAIAccountCandidateScore, result *AccountSelectionResult) scheduling.Comparison {
	skip := scheduling.Comparison{Actual: scheduling.Unassessed}
	if req.Platform != PlatformOpenAI ||
		req.GroupID == nil || *req.GroupID <= 0 || req.RequireCompact || req.RequiredImageCapability != "" ||
		priorityLatencyOwnershipBound(req) || req.StrictSessionAffinity || req.StickyAccountID != 0 ||
		req.StickyPreviousAccountID != 0 || result == nil || !result.Acquired || result.Account == nil {
		return skip
	}
	winner := result.Account
	if len(order) == 0 || len(order) > scheduling.MaxCandidates || winner.ID <= 0 ||
		winner.Platform != PlatformOpenAI || !winner.matchesSchedulingGroup(req.GroupID) || IsUpstreamPoolAccount(winner) {
		return skip
	}

	var samples [scheduling.MaxCandidates]scheduling.Candidate
	cost := winner.CostMultiplier()
	acquired := -1
	for i := range order {
		item := &order[i]
		account := item.account
		if account == nil || account.ID <= 0 {
			continue
		}
		if account.ID == winner.ID {
			// A refreshed concurrency cap invalidates the original load ratio.
			if acquired >= 0 || account.Concurrency != winner.Concurrency {
				return skip
			}
			acquired = i
		}
		if acquired < 0 || account.Type != winner.Type || account.Priority != winner.Priority ||
			account.Platform != PlatformOpenAI || !account.matchesSchedulingGroup(req.GroupID) ||
			IsUpstreamPoolAccount(account) || account.CostMultiplier() != cost {
			continue
		}
		// The upstream priority path adds 400 only for eligible, fully measured
		// candidates. Leave exploration, penalties and quota standby untouched.
		load := item.loadInfo
		if !(item.score >= 400 && item.score <= 500) || prioritySelectionCategory(*item) != 0 ||
			item.priorityExploration || item.priorityAPIStandby || !item.loadKnown || load == nil ||
			load.AccountID != account.ID || load.WaitingCount != 0 || load.CurrentConcurrency < 0 ||
			account.Concurrency <= load.CurrentConcurrency {
			continue
		}
		if priorityCapacityBand(*item) != priorityCapacityBand(order[acquired]) ||
			(item.priorityOAuthSpare > 0) != (order[acquired].priorityOAuthSpare > 0) {
			continue
		}
		pressure := float64(load.CurrentConcurrency) / float64(account.Concurrency)
		if item.rpmEnabled {
			if item.rpmCurrent < 0 || item.rpmLimit <= item.rpmCurrent {
				continue
			}
			pressure = math.Max(pressure, float64(item.rpmCurrent)/float64(item.rpmLimit))
		}
		samples[i] = scheduling.Candidate{Eligible: true, Pressure: pressure, LatencyFactor: item.priorityLatencyFactor}
	}
	return scheduling.Compare(samples[:len(order)], acquired)
}
