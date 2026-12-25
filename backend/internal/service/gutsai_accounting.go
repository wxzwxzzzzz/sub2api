package service

import (
	"errors"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/accounting"
	openaiwsv2 "github.com/Wei-Shaw/sub2api/internal/service/openai_ws_v2"
)

// Project one finished upstream attempt, before billing adjustments. Pass the
// result and error of the SAME attempt, not a session or retry aggregate.
// False means the source is unsupported, invalid or ambiguous; skip that row.
// True can still mean unreported counters. No source here attests to a shared
// internal attempt key: leave Record.Attempt unset, even for matching IDs.
// UsageLog and the compatibility counters have already lost field presence.

// GutsAIAnthropicAccounting reads the native payload observer's disjoint
// counters. It never uses the mutable ClaudeUsage billing buckets as evidence.
// Forwarding errors leave the upstream final-frame status ambiguous.
func GutsAIAnthropicAccounting(r *ForwardResult, forwardErr error) (accounting.Record, bool) {
	if r == nil || forwardErr != nil || r.PassthroughUsage == nil ||
		r.UpstreamHTTPStatus < 200 || r.UpstreamHTTPStatus >= 300 || r.Usage.compaction != nil {
		return accounting.Record{}, false
	}

	// Reuse the observer's consistency checks on a copy. Do not reconstruct
	// the write aggregate from TTL details or add them to an explicit total.
	u := *r.PassthroughUsage
	for _, v := range []*int{u.Input, u.Output, u.CacheRead, u.CacheCreation, u.CacheCreation5m, u.CacheCreation1h} {
		if v != nil && *v < 0 {
			return accounting.Record{}, false
		}
	}
	check := anthropicPayloadObserver{observed: u}
	check.checkNativeTotals()
	if check.observed.Invalid || (u.OutputFinal && u.Output == nil) {
		return accounting.Record{}, false
	}
	if r.UsageUnavailable {
		return accounting.Record{}, true
	}
	// OutputFinal denotes measured output in message_delta (or JSON), not
	// message_stop. Missing deltas, UsageIncomplete and ClientDisconnect do
	// not prove upstream interruption or zero usage. Skip provisional data.
	if !u.OutputFinal && (r.Stream || u.Output != nil) {
		return accounting.Record{}, false
	}
	counter := func(value *int) accounting.Count {
		if value == nil {
			return accounting.Count{}
		}
		return accounting.Reported(int64(*value))
	}
	return accounting.Record{Usage: accounting.Usage{
		Basis: accounting.ExcludesCache,
		Input: counter(u.Input), Output: counter(u.Output),
		CacheRead: counter(u.CacheRead), CacheWrite: counter(u.CacheCreation),
	}}, true
}

// GutsAIOpenAIAccounting reads the explicit cache-read evidence.
// Cache creation presence survives coercion and TTL synthesis, so its counters
// remain unreported along with input and output.
func GutsAIOpenAIAccounting(r *OpenAIForwardResult, forwardErr error) (accounting.Record, bool) {
	if forwardErr != nil {
		var lost *OpenAIWSSSEIncompleteError
		if errors.As(forwardErr, &lost) && lost != nil && lost.RequestWritten &&
			lost.Stage == "awaiting_terminal" && lost.TerminalEventCount == 0 &&
			(r == nil || (r.OpenAIWSMode && r.Stream && r.streamReadIncomplete && r.UpstreamTerminalEvent == "")) {
			return accounting.Record{Usage: accounting.Usage{MissingFinal: true}}, true
		}
		return accounting.Record{}, false
	}
	// The generic incomplete flag is also set on quota/error paths. A blank
	// terminal on a streaming result cannot distinguish those paths from EOF.
	if r == nil || r.streamReadIncomplete || r.ObservedUsageOnError ||
		len(r.TurnUsages) != 0 || r.anthropicCompactionTop != nil {
		return accounting.Record{}, false
	}
	switch r.UpstreamTerminalEvent {
	case "response.completed", "response.done":
	case "":
		if r.Stream || r.OpenAIWSMode {
			return accounting.Record{}, false
		}
	default:
		return accounting.Record{}, false
	}

	var row accounting.Record
	if !r.UsageUnavailable && r.Usage.CacheReadKnown && !r.Usage.cacheReadMediaObserved {
		if r.Usage.CacheReadInputTokens < 0 {
			return accounting.Record{}, false
		}
		row.Usage.CacheRead = accounting.Reported(int64(r.Usage.CacheReadInputTokens))
	}
	return row, true
}

// GutsAIUnfinishedRelayAccounting reads the post-join active turn only. A
// pending submission alone is insufficient; require an observed upstream
// event. Never borrow the session's terminal or usage from earlier turns.
func GutsAIUnfinishedRelayAccounting(relay *openaiwsv2.RelayResult) (accounting.Record, bool) {
	if relay == nil || relay.UnfinishedTurn == nil {
		return accounting.Record{}, false
	}
	turn := relay.UnfinishedTurn
	if turn.TerminalEventType != "" || turn.FirstUpstreamEventMs == nil || *turn.FirstUpstreamEventMs < 0 {
		return accounting.Record{}, false
	}
	return accounting.Record{Usage: accounting.Usage{MissingFinal: true}}, true
}
