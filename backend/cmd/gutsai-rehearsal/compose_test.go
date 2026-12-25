//go:build linux && gutsai_rehearsal_compose

package main

import (
	"io"
	"net"
	"net/http"
	"os"
	"testing"
	"time"
)

// Compose services share only a network namespace with no external
// interface. Refuse to serve outside that namespace.
func TestComposeSlots(t *testing.T) {
	role := os.Getenv("SYNTHETIC_SLOT_TEST")
	interfaces, err := net.Interfaces()
	if err != nil || len(interfaces) != 1 || interfaces[0].Flags&net.FlagLoopback == 0 {
		t.Fatal("Compose fixture requires an isolated loopback-only network")
	}
	const blue, green = "127.0.0.1:18001", "127.0.0.1:18002"
	switch role {
	case "blue", "green":
		addr := blue
		if role == "green" {
			addr = green
		}
		server := http.Server{Addr: addr, Handler: slotHandler(role), ReadHeaderTimeout: 3 * time.Second, IdleTimeout: 15 * time.Second}
		t.Fatal(server.ListenAndServe())
	case "check":
		exerciseSlots(t, "http://"+blue, "http://"+green)
	default:
		t.Fatal("unrecognized fixture role")
	}
}

func TestComposeSlotHealth(t *testing.T) {
	role := os.Getenv("SYNTHETIC_SLOT_TEST")
	var addr string
	switch role {
	case "blue":
		addr = "127.0.0.1:18001"
	case "green":
		addr = "127.0.0.1:18002"
	default:
		t.Fatal("only a fake slot may be probed")
	}
	interfaces, err := net.Interfaces()
	if err != nil || len(interfaces) != 1 || interfaces[0].Flags&net.FlagLoopback == 0 {
		t.Fatal("health probe requires isolated loopback")
	}
	client := http.Client{Timeout: time.Second, Transport: &http.Transport{},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	defer client.CloseIdleConnections()
	resp, err := client.Get("http://" + addr + "/ready")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, 32))
	if err != nil || resp.StatusCode != http.StatusOK || string(b) != role {
		t.Fatal("slot not ready")
	}
}
