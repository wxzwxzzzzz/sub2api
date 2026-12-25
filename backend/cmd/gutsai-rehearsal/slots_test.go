//go:build linux || darwin

package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rollout"
)

// This fixture only exists in the test binary. Both the local test and
// Compose exercise exactly one stream and a request to the new slot.
func slotHandler(color string) http.Handler {
	mux := http.NewServeMux()
	var active atomic.Int32
	var once sync.Once
	finish := make(chan struct{})
	mux.HandleFunc("GET /ready", func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, color) })
	if color == "blue" {
		mux.HandleFunc("GET /events", func(w http.ResponseWriter, r *http.Request) {
			active.Add(1)
			defer active.Add(-1)
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprint(w, "data: blue-open\n\n")
			w.(http.Flusher).Flush()
			select {
			case <-finish:
				fmt.Fprint(w, "data: blue-finished\n\n")
			case <-r.Context().Done():
			}
		})
		mux.HandleFunc("GET /active", func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, active.Load()) })
		mux.HandleFunc("POST /finish", func(w http.ResponseWriter, r *http.Request) {
			once.Do(func() { close(finish) })
			w.WriteHeader(http.StatusNoContent)
		})
	}
	return mux
}

func exerciseSlots(t *testing.T, blue, green string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 12*time.Second)
	defer cancel()
	// Plain loopback only, no environment proxy or redirects.
	client := http.Client{Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	defer client.CloseIdleConnections()
	request := func(method, url string, status int) *http.Response {
		t.Helper()
		req, err := http.NewRequestWithContext(ctx, method, url, nil)
		if err != nil {
			t.Fatal(err)
		}
		resp, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		if resp.StatusCode != status {
			resp.Body.Close()
			t.Fatalf("fixture status: %d", resp.StatusCode)
		}
		return resp
	}
	expect := func(url, want string) {
		t.Helper()
		resp := request(http.MethodGet, url, http.StatusOK)
		defer resp.Body.Close()
		b, err := io.ReadAll(io.LimitReader(resp.Body, 128))
		if err != nil || string(b) != want {
			t.Fatalf("slot mismatch: %q, %v", b, err)
		}
	}
	dir := filepath.Join(t.TempDir(), "state")
	store, err := rollout.Create(dir)
	if err != nil {
		t.Fatal(err)
	}
	q, err := plan("success", "synthetic-stream")
	if err != nil {
		t.Fatal(err)
	}
	sim := simulation(q, true)
	ingress := func() string {
		obs := sim.Snapshot()
		if obs.Blue.Admitting == obs.Green.Admitting {
			t.Fatal("admission must be exclusive")
		}
		if obs.Green.Admitting {
			return green
		}
		return blue
	}
	expect(ingress()+"/ready", "blue")
	resp := request(http.MethodGet, ingress()+"/events", http.StatusOK)
	defer resp.Body.Close()
	reader := bufio.NewReader(resp.Body)
	prefix, err := reader.ReadString('\n')
	if err != nil || prefix != "data: blue-open\n" {
		t.Fatal(prefix, err)
	}
	expect(blue+"/active", "1")
	expect(green+"/ready", "green")
	job, err := store.Run(ctx, q, sim)
	if err != nil || job.Phase != rollout.Draining || job.Remaining.SSE != 1 || job.Active != q.Candidate {
		t.Fatal(job, err)
	}
	if !sim.Snapshot().Green.Admitting || sim.Snapshot().Blue.Admitting {
		t.Fatal("admission did not move")
	}
	expect(ingress()+"/ready", "green")
	expect(blue+"/active", "1")
	finish := request(http.MethodPost, blue+"/finish", http.StatusNoContent)
	finish.Body.Close()
	rest, err := io.ReadAll(io.LimitReader(reader, 128))
	if err != nil || string(rest) != "\ndata: blue-finished\n\n" {
		t.Fatal("old stream truncated")
	}
	expect(blue+"/active", "0")
	obs := sim.Snapshot()
	obs.Blue.Activity.SSE = 0
	sim.SetObservation(obs)
	job, err = store.CheckDrain(ctx, q.ID, sim)
	if err != nil || job.Phase != rollout.Succeeded {
		t.Fatal(job, err)
	}
	read, err := rollout.ReadStatus(dir, q.ID)
	if err != nil || read != job {
		t.Fatal("missing durable final state")
	}
}

func TestLoopbackSlots(t *testing.T) {
	blue := httptest.NewServer(slotHandler("blue"))
	defer blue.Close()
	green := httptest.NewServer(slotHandler("green"))
	defer green.Close()
	exerciseSlots(t, blue.URL, green.URL)
}
