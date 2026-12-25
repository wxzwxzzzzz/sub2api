package service

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/accounting"
	"github.com/gin-gonic/gin"
)

func TestGutsAIAccountingConvertedCacheWriteRemainsUnknown(t *testing.T) {
	for _, tc := range []struct {
		name      string
		fields    string
		present   bool
		converted int
	}{
		{"zero plus TTL fallback", `"cache_creation_input_tokens":0,"cache_creation":{"ephemeral_1h_input_tokens":200}`, true, 200},
		{"negative clamped", `"cache_creation_input_tokens":-1`, true, 0},
		{"string coerced", `"cache_creation_input_tokens":"bad"`, true, 0},
		{"fraction truncated", `"cache_creation_input_tokens":0.5`, true, 0},
		{"native positive", `"cache_creation_input_tokens":9`, true, 9},
		{"native zero", `"cache_creation_input_tokens":0`, true, 0},
		{"TTL only", `"cache_creation":{"ephemeral_1h_input_tokens":200}`, false, 200},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, _ := gin.CreateTestContext(httptest.NewRecorder())
			c.Request = httptest.NewRequest(http.MethodPost, "/v1/messages", nil)
			body := `{"type":"message","usage":{"input_tokens":10,"output_tokens":1,` + tc.fields + `}}`
			resp := &http.Response{
				StatusCode: http.StatusOK, Header: http.Header{},
				Body: io.NopCloser(strings.NewReader(body)),
			}
			defer resp.Body.Close()
			r, err := (&OpenAIGatewayService{}).handleNativeAnthropicBufferedResponse(
				t.Context(), resp, c, &Account{}, "fixture", "fixture", "fixture", nil, time.Now(),
			)
			if err != nil {
				t.Fatal(err)
			}
			if r == nil || r.UsageUnavailable || r.Stream || r.OpenAIWSMode || r.UpstreamTerminalEvent != "" {
				t.Fatalf("unexpected buffered conversion result: %+v", r)
			}
			if r.Usage.cacheCreationInputTokensPresent != tc.present || r.Usage.CacheCreationInputTokens != tc.converted {
				t.Fatalf("conversion fixture did not reach the expected cache-write state: %+v", r.Usage)
			}
			before := r.Usage
			got, ok := GutsAIOpenAIAccounting(r, err)
			if !ok || got != (accounting.Record{}) {
				t.Fatalf("converted cache-write fields became reported evidence: %+v, accepted=%v", got, ok)
			}
			if r.Usage != before {
				t.Fatal("accounting mutated converted billing usage")
			}
			summary, err := accounting.Aggregate([]accounting.Usage{got.Usage})
			if err != nil || summary.CacheWrite != (accounting.Tally{Unreported: 1}) {
				t.Fatalf("converted cache write must remain unreported: %+v, %v", summary.CacheWrite, err)
			}
		})
	}
}

type gutsaiAccountingDisconnectWriter struct {
	gin.ResponseWriter
	cancel    context.CancelFunc
	failWrite bool
}

func (w *gutsaiAccountingDisconnectWriter) Write(p []byte) (int, error) {
	if w.failWrite {
		return 0, io.ErrClosedPipe
	}
	n, err := w.ResponseWriter.Write(p)
	w.cancel()
	return n, err
}

func gutsaiAccountingRelayResult(observed *streamingResult, stream bool) *ForwardResult {
	return &ForwardResult{
		Stream: stream, UpstreamHTTPStatus: http.StatusOK,
		Usage: *observed.usage, UsageUnavailable: observed.usageUnavailable,
		PassthroughUsage: observed.passthroughUsage,
		UsageIncomplete:  !observed.passthroughUsage.complete(),
		ClientDisconnect: observed.clientDisconnect,
	}
}

func TestGutsAIAccountingPayloadRelayClientExitIsAmbiguous(t *testing.T) {
	const start = "data: {\"type\":\"message_start\",\"message\":{\"usage\":{\"input_tokens\":5,\"cache_read_input_tokens\":3,\"cache_creation_input_tokens\":2}}}\n\n"
	const final = "data: {\"type\":\"message_delta\",\"usage\":{\"output_tokens\":7}}\n\n"
	for _, tc := range []struct {
		name      string
		failWrite bool
		wantErr   error
	}{
		{"context canceled after first write", false, context.Canceled},
		{"client write failed", true, io.ErrClosedPipe},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			c, _ := gin.CreateTestContext(httptest.NewRecorder())
			c.Request = httptest.NewRequest(http.MethodPost, "/v1/messages", nil).WithContext(ctx)
			c.Writer = &gutsaiAccountingDisconnectWriter{ResponseWriter: c.Writer, cancel: cancel, failWrite: tc.failWrite}
			// The complete final usage remains available in the next upstream read.
			body := io.NopCloser(io.MultiReader(strings.NewReader(start), strings.NewReader(final)))
			defer body.Close()
			resp := &http.Response{StatusCode: http.StatusOK, Header: http.Header{}, Body: body}
			observed, forwardErr := (&GatewayService{}).relayAnthropicPayload(ctx, resp, c, &Account{}, true, time.Now())
			if !errors.Is(forwardErr, tc.wantErr) {
				t.Fatalf("unexpected client exit error: got %v, want %v", forwardErr, tc.wantErr)
			}
			if observed == nil || observed.passthroughUsage == nil || !observed.clientDisconnect ||
				observed.usageUnavailable || observed.passthroughUsage.OutputFinal || observed.passthroughUsage.Invalid ||
				observed.passthroughUsage.Input == nil || *observed.passthroughUsage.Input != 5 {
				t.Fatalf("expected provisional usage after client exit: %+v", observed)
			}
			remaining, err := io.ReadAll(body)
			if err != nil || string(remaining) != final {
				t.Fatalf("upstream final usage must remain readable: %q, %v", remaining, err)
			}
			got, ok := GutsAIAnthropicAccounting(gutsaiAccountingRelayResult(observed, true), forwardErr)
			if ok || got != (accounting.Record{}) {
				t.Fatalf("client exit became accounting evidence: %+v, accepted=%v", got, ok)
			}
		})
	}
}

func TestGutsAIAccountingPayloadRelayPreservesNativeCacheWrite(t *testing.T) {
	for _, stream := range []bool{false, true} {
		for _, tokens := range []int{0, 9} {
			t.Run(fmt.Sprintf("stream=%v/tokens=%d", stream, tokens), func(t *testing.T) {
				c, _ := gin.CreateTestContext(httptest.NewRecorder())
				c.Request = httptest.NewRequest(http.MethodPost, "/v1/messages", nil)
				usage := fmt.Sprintf(`{"input_tokens":10,"output_tokens":7,"cache_read_input_tokens":0,"cache_creation_input_tokens":%d}`, tokens)
				body := `{"type":"message","usage":` + usage + `}`
				if stream {
					body = "data: {\"type\":\"message_start\",\"message\":{\"usage\":" + usage + "}}\n\n" +
						"data: {\"type\":\"message_delta\",\"usage\":{\"output_tokens\":7}}\n\n"
				}
				resp := &http.Response{
					StatusCode: http.StatusOK, Header: http.Header{},
					Body: io.NopCloser(strings.NewReader(body)),
				}
				defer resp.Body.Close()
				observed, forwardErr := (&GatewayService{}).relayAnthropicPayload(t.Context(), resp, c, &Account{}, stream, time.Now())
				if forwardErr != nil {
					t.Fatal(forwardErr)
				}
				got, ok := GutsAIAnthropicAccounting(gutsaiAccountingRelayResult(observed, stream), forwardErr)
				want := accounting.Record{Usage: accounting.Usage{
					Basis: accounting.ExcludesCache, Input: accounting.Reported(10), Output: accounting.Reported(7),
					CacheRead: accounting.Reported(0), CacheWrite: accounting.Reported(int64(tokens)),
				}}
				if !ok || got != want {
					t.Fatalf("native cache-write evidence was lost: got %+v, accepted=%v, want %+v", got, ok, want)
				}
			})
		}
	}
}
