package service

import (
	"errors"
	"fmt"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/accounting"
	openaiwsv2 "github.com/Wei-Shaw/sub2api/internal/service/openai_ws_v2"
)

// Exercise the existing observer without a server, transport or billing path.
func gutsaiAccountingPayload(stream bool, data string) *ForwardResult {
	var observer anthropicPayloadObserver
	if stream {
		observer.feed([]byte(data))
		observer.finish()
	} else {
		observer.observe([]byte(data), false)
	}
	return &ForwardResult{
		Stream: stream, UpstreamHTTPStatus: 200, RequestID: "synthetic",
		PassthroughUsage: &observer.observed, Usage: observer.usage,
		UsageIncomplete: !observer.observed.complete(), UsageUnavailable: !observer.observed.any(),
	}
}

func TestGutsAIAccountingPayloadPresence(t *testing.T) {
	r := gutsaiAccountingPayload(false, `{"usage":{"input_tokens":23,"output_tokens":0,"cache_read_input_tokens":0,"cache_creation_input_tokens":9,"cache_creation":{"ephemeral_5m_input_tokens":4,"ephemeral_1h_input_tokens":5}}}`)
	// Compatibility or billing adjustments must not leak into observations.
	r.Usage.CacheReadInputTokens = 999
	got, ok := GutsAIAnthropicAccounting(r, nil)
	want := accounting.Record{Usage: accounting.Usage{
		Basis: accounting.ExcludesCache, Input: accounting.Reported(23), Output: accounting.Reported(0),
		CacheRead: accounting.Reported(0), CacheWrite: accounting.Reported(9),
	}}
	if !ok || got != want || r.Usage.CacheReadInputTokens != 999 || *r.PassthroughUsage.CacheRead != 0 {
		t.Fatal("native fields not preserved")
	}
	*r.PassthroughUsage.CacheCreation = 12
	s, err := accounting.Aggregate([]accounting.Usage{got.Usage})
	if err != nil || s.Total.ReportedTokens == nil || *s.Total.ReportedTokens != 32 || s.CacheRead.ReportedZero != 1 {
		t.Fatal("copied total should count cache creation once")
	}
	partial := gutsaiAccountingPayload(false, `{"usage":{"cache_creation_input_tokens":0,"cached_tokens":42}}`)
	row, ok := GutsAIAnthropicAccounting(partial, nil)
	if !ok || row.Usage.CacheWrite != accounting.Reported(0) || row.Usage.CacheRead != (accounting.Count{}) {
		t.Fatal("missing native read or explicit zero write misclassified")
	}
	ttl := gutsaiAccountingPayload(false, `{"usage":{"input_tokens":8,"output_tokens":1,"cache_read_input_tokens":4,"cache_creation":{"ephemeral_5m_input_tokens":3,"ephemeral_1h_input_tokens":0}}}`)
	row, ok = GutsAIAnthropicAccounting(ttl, nil)
	if !ok || row.Usage.CacheWrite != (accounting.Count{}) || row.Usage.CacheRead != accounting.Reported(4) {
		t.Fatal("TTL details invented a cache write aggregate")
	}
}

func TestGutsAIAccountingPayloadDrain(t *testing.T) {
	const start = "data: {\"type\":\"message_start\",\"message\":{\"usage\":{\"input_tokens\":5,\"output_tokens\":1,\"cache_read_input_tokens\":0}}}\n\n"
	r := gutsaiAccountingPayload(true, start)
	r.ClientDisconnect = true
	if _, ok := GutsAIAnthropicAccounting(r, nil); ok {
		t.Fatal("provisional message_start treated as a final observation")
	}
	r = gutsaiAccountingPayload(true, start+
		"data: {\"type\":\"message_delta\",\"usage\":{\"output_tokens\":7}}\n\n"+
		"data: {\"type\":\"message_stop\"}\n\n")
	r.ClientDisconnect = true
	row, ok := GutsAIAnthropicAccounting(r, nil)
	if !ok || row.Usage.MissingFinal || row.Usage.Output != accounting.Reported(7) ||
		row.Usage.CacheRead != accounting.Reported(0) || row.Usage.CacheWrite != (accounting.Count{}) {
		t.Fatal("successfully drained usage was lost or zero-filled")
	}
	if _, ok := GutsAIAnthropicAccounting(r, errors.New("read failed")); ok {
		t.Fatal("generic read failure is not evidence of the final frame")
	}
}

func TestGutsAIAccountingRejectsUnprovenPayload(t *testing.T) {
	n := -1
	for _, r := range []*ForwardResult{
		nil, {Usage: ClaudeUsage{CacheReadInputTokens: 12}},
		{UpstreamHTTPStatus: 503, PassthroughUsage: &AnthropicPayloadUsage{}},
		{UpstreamHTTPStatus: 200, PassthroughUsage: &AnthropicPayloadUsage{CacheRead: &n}},
		gutsaiAccountingPayload(false, `{"usage":{"cache_read_input_tokens":0.5}}`),
		gutsaiAccountingPayload(false, `{"usage":{"cache_creation_input_tokens":2,"cache_creation":{"ephemeral_1h_input_tokens":9}}}`),
		gutsaiAccountingPayload(false, `{"usage":{"input_tokens":1,"iterations":[{"type":"compaction","input_tokens":5}]}}`),
	} {
		if _, ok := GutsAIAnthropicAccounting(r, nil); ok {
			t.Fatal("unverified payload accepted")
		}
	}
	r := gutsaiAccountingPayload(false, `{"usage":{}}`)
	got, ok := GutsAIAnthropicAccounting(r, nil)
	if !ok || got != (accounting.Record{}) {
		t.Fatal("empty payload must retain unreported evidence")
	}
}

func TestGutsAIAccountingOpenAIReadPresence(t *testing.T) {
	for _, tc := range []struct {
		details string
		want    accounting.Count
	}{
		{`{}`, accounting.Count{}},
		{`{"cached_tokens":null}`, accounting.Count{}},
		{`{"cached_tokens":"0"}`, accounting.Count{}},
		{`{"cached_tokens":0}`, accounting.Reported(0)},
		{`{"cached_tokens":3}`, accounting.Reported(3)},
	} {
		var usage OpenAIUsage
		parseOpenAIWSResponseUsageFromCompletedEvent([]byte(`{"type":"response.completed","response":{"usage":{"input_tokens":12,"output_tokens":1,"cache_creation_input_tokens":4,"input_tokens_details":`+tc.details+`}}}`), &usage)
		r := &OpenAIForwardResult{Stream: true, OpenAIWSMode: true, UpstreamTerminalEvent: "response.completed",
			RequestID: "synthetic", ResponseID: "synthetic", Usage: usage}
		row, ok := GutsAIOpenAIAccounting(r, nil)
		if !ok || row != (accounting.Record{Usage: accounting.Usage{CacheRead: tc.want}}) {
			t.Fatalf("unexpected projection for %s", tc.details)
		}
		pairs, err := accounting.Reconcile([]accounting.Record{row}, []accounting.Record{row})
		if err != nil || len(pairs.Pairs) != 0 || pairs.Core.Unkeyed != 1 || pairs.Gateway.Unkeyed != 1 {
			t.Fatal("response identifiers must not establish attempt identity")
		}
		r.UsageUnavailable = true
		if got, ok := GutsAIOpenAIAccounting(r, nil); !ok || got != (accounting.Record{}) {
			t.Fatal("unavailable usage leaked a numeric value")
		}
	}
}

func TestGutsAIAccountingRequiresPositiveInterruptionEvidence(t *testing.T) {
	lost := &OpenAIWSSSEIncompleteError{RequestWritten: true, Stage: "awaiting_terminal"}
	r := &OpenAIForwardResult{Stream: true, OpenAIWSMode: true, streamReadIncomplete: true,
		Usage: OpenAIUsage{CacheReadKnown: true, CacheReadInputTokens: 31}}
	want := accounting.Record{Usage: accounting.Usage{MissingFinal: true}}
	for _, partial := range []*OpenAIForwardResult{nil, r} {
		if got, ok := GutsAIOpenAIAccounting(partial, fmt.Errorf("wrapped: %w", lost)); !ok || got != want {
			t.Fatal("missing terminal must not publish progressive counters")
		}
	}
	for _, err := range []error{
		nil, errors.New(lost.Error()), &OpenAIWSSSEIncompleteError{Stage: "awaiting_terminal"},
		&OpenAIWSSSEIncompleteError{RequestWritten: true, Stage: "awaiting_terminal", TerminalEventCount: 1},
	} {
		if _, ok := GutsAIOpenAIAccounting(r, err); ok {
			t.Fatal("ambiguous stream termination classified")
		}
	}
	r.UpstreamTerminalEvent = "response.failed"
	if _, ok := GutsAIOpenAIAccounting(r, lost); ok {
		t.Fatal("failure terminal contradicts missing terminal")
	}
	for _, other := range []*OpenAIForwardResult{
		nil, {Stream: true, ClientDisconnect: true}, {OpenAIWSMode: true},
		{UpstreamTerminalEvent: "response.incomplete"}, {TurnUsages: []OpenAIUsage{{}}},
	} {
		if _, ok := GutsAIOpenAIAccounting(other, nil); ok {
			t.Fatal("unsupported result treated as a final measurement")
		}
	}
}

func TestGutsAIAccountingRelaySeparatesTurns(t *testing.T) {
	relay := &openaiwsv2.RelayResult{TerminalEventType: "response.completed",
		Usage: openaiwsv2.Usage{InputTokens: 88, CacheReadKnown: true}}
	if _, ok := GutsAIUnfinishedRelayAccounting(relay); ok {
		t.Fatal("session totals used for absent unfinished turn")
	}
	relay.UnfinishedTurn = &openaiwsv2.RelayTurnResult{}
	if _, ok := GutsAIUnfinishedRelayAccounting(relay); ok {
		t.Fatal("pending submission treated as interrupted upstream")
	}
	relay.UnfinishedTurn.FirstUpstreamEventMs = new(int)
	relay.UnfinishedTurn.UsageObserved = true
	relay.UnfinishedTurn.Usage.OutputTokens = 7
	got, ok := GutsAIUnfinishedRelayAccounting(relay)
	if !ok || got != (accounting.Record{Usage: accounting.Usage{MissingFinal: true}}) {
		t.Fatal("unfinished turn inherited partial or earlier usage")
	}
}
