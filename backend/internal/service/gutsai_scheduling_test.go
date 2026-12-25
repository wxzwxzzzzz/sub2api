//go:build unit

package service

import (
	"context"
	"testing"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/scheduling"
	"github.com/stretchr/testify/require"
)

func gutsaiTestPlan() (OpenAIAccountScheduleRequest, []openAIAccountCandidateScore, *AccountSelectionResult) {
	group := int64(5)
	cfg := DefaultPrioritySchedulingConfig()
	cfg.Enabled = true
	var order []openAIAccountCandidateScore
	for i, ttft := range []float64{250, 1200, 500, 900} {
		item := priorityCandidate(int64(i+1), 1, 0)
		item.account.GroupIDs = []int64{group}
		item.account.Concurrency = 100
		item.loadInfo.CurrentConcurrency = []int{40, 49, 46, 42}[i]
		item.loadInfo.LoadRate = item.loadInfo.CurrentConcurrency
		signal := withAccountPerformanceFixture(PrioritySchedulingSignal{QualityPassed: 20, QualitySamples: 20, P90TTFTMs: ttft, Samples: 20})
		applyPriorityCandidate(cfg, &item, signal, time.Now())
		order = append(order, item)
	}
	req := OpenAIAccountScheduleRequest{Platform: PlatformOpenAI, GroupID: &group, RequestedModel: "synthetic-model"}
	selected := &AccountSelectionResult{Account: order[1].account, Acquired: true}
	return req, order, selected
}

func TestGutsAIComparisonUsesAcquiredPositionWithoutReordering(t *testing.T) {
	req, order, result := gutsaiTestPlan()
	result.ReleaseFunc = func() { t.Fatal("observer touched slot lifecycle") }
	before := scheduling.Snapshot()
	got := gutsaiPriorityComparison(req, order, result)
	require.Equal(t, scheduling.Fallback, got.Actual)
	require.Equal(t, scheduling.Advice{Position: 2, Reason: scheduling.LowerLatency}, got.Stable)
	require.Equal(t, scheduling.Advice{Position: 3, Reason: scheduling.LowerPressure}, got.Dynamic)
	for i, item := range order {
		require.Equal(t, int64(i+1), item.account.ID)
	}
	require.Equal(t, int64(2), result.Account.ID)
	require.Equal(t, before.Evaluated, scheduling.Snapshot().Evaluated, "a comparison is not a final selection")
}

func TestGutsAIComparisonRejectsIneligibleOrBoundSelections(t *testing.T) {
	for name, change := range map[string]func(*OpenAIAccountScheduleRequest){
		"unknown group":     func(r *OpenAIAccountScheduleRequest) { r.GroupID = nil },
		"other group":       func(r *OpenAIAccountScheduleRequest) { *r.GroupID = 6 },
		"hard continuation": func(r *OpenAIAccountScheduleRequest) { r.PreviousResponseID = "synthetic" },
		"sticky":            func(r *OpenAIAccountScheduleRequest) { r.StickyAccountID = 2 },
		"guardian":          func(r *OpenAIAccountScheduleRequest) { r.GuardianParentAccountID = 2 },
		"strict":            func(r *OpenAIAccountScheduleRequest) { r.StrictSessionAffinity = true },
		"compact":           func(r *OpenAIAccountScheduleRequest) { r.RequireCompact = true },
		"image":             func(r *OpenAIAccountScheduleRequest) { r.RequiredImageCapability = OpenAIImagesCapabilityNative },
	} {
		t.Run(name, func(t *testing.T) {
			req, order, result := gutsaiTestPlan()
			change(&req)
			require.Equal(t, scheduling.Unassessed, gutsaiPriorityComparison(req, order, result).Actual)
		})
	}
	req, order, result := gutsaiTestPlan()
	require.Equal(t, scheduling.Unassessed, gutsaiPriorityComparison(req, order, nil).Actual)
	result.Acquired = false
	require.Equal(t, scheduling.Unassessed, gutsaiPriorityComparison(req, order, result).Actual)
	result.Acquired = true
	order[1].loadKnown = false
	require.Equal(t, scheduling.Unassessed, gutsaiPriorityComparison(req, order, result).Actual)
}

func TestGutsAIComparisonRespectsCohortAndCost(t *testing.T) {
	for name, change := range map[string]func(*openAIAccountCandidateScore){
		"not a member":        func(p *openAIAccountCandidateScore) { p.account.GroupIDs = []int64{6} },
		"unhealthy":           func(p *openAIAccountCandidateScore) { p.priorityUnhealthy = true },
		"cold":                func(p *openAIAccountCandidateScore) { p.score = 250 },
		"standby":             func(p *openAIAccountCandidateScore) { p.priorityAPIStandby = true },
		"recovery":            func(p *openAIAccountCandidateScore) { p.priorityLatencyRecovery = true },
		"priority":            func(p *openAIAccountCandidateScore) { p.account.Priority++ },
		"price":               func(p *openAIAccountCandidateScore) { p.account.Extra[AccountCostMultiplierExtraKey] = 2.0 },
		"upstream cost order": func(p *openAIAccountCandidateScore) { p.account.Extra["upstream_pool_id"] = 1 },
		"full":                func(p *openAIAccountCandidateScore) { p.loadInfo.CurrentConcurrency = p.account.Concurrency },
		"rpm":                 func(p *openAIAccountCandidateScore) { p.rpmEnabled = true; p.rpmLimit = 10; p.rpmCurrent = 10 },
		"wait queue":          func(p *openAIAccountCandidateScore) { p.loadInfo.WaitingCount = 1 },
		"no load":             func(p *openAIAccountCandidateScore) { p.loadInfo = nil },
	} {
		t.Run(name, func(t *testing.T) {
			req, order, result := gutsaiTestPlan()
			for i := 2; i < len(order); i++ {
				change(&order[i])
			}
			got := gutsaiPriorityComparison(req, order, result)
			require.Equal(t, scheduling.Retain, got.Stable.Reason)
			require.Equal(t, scheduling.Retain, got.Dynamic.Reason)
		})
	}
}

// Start with an exhausted snapshot when testing the fresh-load path. A
// comparison with that stale order must not be reported as a real selection.
type gutsaiLoadCache struct {
	schedulerTestConcurrencyCache
	refresh bool
	reads   int
}

func (c *gutsaiLoadCache) GetAccountsLoadBatch(ctx context.Context, accounts []AccountWithConcurrency) (map[int64]*AccountLoadInfo, error) {
	c.reads++
	if c.refresh && c.reads == 1 {
		loads := make(map[int64]*AccountLoadInfo, len(accounts))
		for _, a := range accounts {
			loads[a.ID] = &AccountLoadInfo{AccountID: a.ID, CurrentConcurrency: a.MaxConcurrency, LoadRate: 100}
		}
		return loads, nil
	}
	return c.schedulerTestConcurrencyCache.GetAccountsLoadBatch(ctx, accounts)
}

func TestGutsAIObservationAfterSlotRace(t *testing.T) {
	for _, tc := range []struct {
		name    string
		flag    string
		refresh bool
		deny    bool
		wait    bool
	}{
		{name: "default off"},
		{name: "enabled", flag: "1"},
		{name: "refreshed load", flag: "1", refresh: true},
		{name: "rejected at final review", flag: "1", deny: true},
		{name: "wait only", flag: "1", wait: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv(scheduling.Env, tc.flag)
			cfg := DefaultPrioritySchedulingConfig()
			cfg.Enabled = true
			req, order, _ := gutsaiTestPlan()
			req.UseUpstreamTokenCost = true
			ctx := context.Background()
			if tc.deny {
				// Existing guard rejects this conflicting recovery only after acquisition.
				ctx = context.WithValue(ctx, openAIAgentRecoveryContextKey{}, &openAIAgentRecoveryRequest{mixedOwners: true})
			}
			var accounts []Account
			loads := make(map[int64]*AccountLoadInfo)
			signals := make(map[int64]PrioritySchedulingSignal)
			for i, item := range order {
				item.account.Status = StatusActive
				item.account.Schedulable = true
				accounts = append(accounts, *item.account)
				loads[item.account.ID] = item.loadInfo
				// Strictly decreasing upstream score within one capacity band.
				signals[item.account.ID] = withAccountPerformanceFixture(PrioritySchedulingSignal{
					QualityPassed: 20, QualitySamples: 20, Samples: 20, P90TTFTMs: float64(i+1) * 500,
				})
			}
			var acquired, released []int64
			cache := &gutsaiLoadCache{refresh: tc.refresh, schedulerTestConcurrencyCache: schedulerTestConcurrencyCache{
				loadMap:        loads,
				acquireResults: map[int64]bool{1: false, 2: !tc.wait, 3: !tc.wait, 4: !tc.wait},
				acquiredIDs:    &acquired, releasedIDs: &released,
			}}
			svc := priorityGateway(cfg, &priorityReaderStub{signal: signals})
			svc.accountRepo = schedulerTestOpenAIAccountRepo{accounts: accounts}
			svc.concurrencyService = NewConcurrencyService(cache)
			svc.cache = &schedulerTestGatewayCache{}
			svc.cfg = newSchedulerTestOpenAIWSV2Config()
			require.Eventually(t, func() bool { return svc.priorityHistory(req, cfg, order).ready() }, 2*time.Second, time.Millisecond)
			scheduler := newDefaultOpenAIAccountScheduler(svc, nil)
			before := scheduling.Snapshot()
			selected, decision, err := scheduler.Select(ctx, req)
			after := scheduling.Snapshot()
			if tc.wait {
				require.NoError(t, err)
				require.NotNil(t, selected)
				require.False(t, selected.Acquired)
				require.NotNil(t, selected.WaitPlan)
				require.Equal(t, before, after)
				require.Empty(t, released)
				return
			}
			require.Equal(t, []int64{1, 2}, acquired)
			if tc.refresh {
				require.Equal(t, 2, cache.reads)
			} else {
				require.Equal(t, 1, cache.reads)
			}
			if tc.deny {
				require.ErrorIs(t, err, errOpenAIAgentRecoveryUnavailable)
				require.Nil(t, selected)
				require.Zero(t, decision.SelectedAccountID)
				require.Equal(t, []int64{2}, released)
				require.Equal(t, before, after)
				return
			}
			require.NoError(t, err)
			require.NotNil(t, selected)
			require.True(t, selected.Acquired)
			require.Equal(t, int64(2), selected.Account.ID)
			require.Equal(t, selected.Account.ID, decision.SelectedAccountID)
			require.Equal(t, openAIAccountScheduleLayerLoadBalance, decision.Layer)
			require.Empty(t, released)
			selected.ReleaseFunc()
			require.Equal(t, []int64{2}, released)
			if tc.flag == "1" {
				require.Equal(t, before.Evaluated+1, after.Evaluated)
				require.Equal(t, before.Changed+1, after.Changed)
			} else {
				require.Equal(t, before, after)
			}
		})
	}
}
