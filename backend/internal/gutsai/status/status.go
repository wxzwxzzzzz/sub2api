// Package status describes the read-only Core dashboard payload.
package status

import (
	"strings"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
)

type Data struct {
	Profile   profile.Profile `json:"profile"`
	Version   string          `json:"version"`
	Update    Update          `json:"update"`
	Scheduler Scheduler       `json:"scheduler"`
}

type Update struct {
	State   string `json:"state"`
	Enabled bool   `json:"enabled"`
	Reason  string `json:"reason"`
}

// Scheduler exposes only process-wide counts, never individual decisions.
type Scheduler struct {
	Enabled   bool   `json:"enabled"`
	Evaluated uint64 `json:"evaluated"`
	Changed   uint64 `json:"changed"`
}

func New(version string, scheduler Scheduler) Data {
	version = strings.TrimSpace(version)
	if version == "" {
		version = "unknown"
	}
	return Data{
		Profile:   profile.Core,
		Version:   version,
		Update:    Update{State: "not_configured", Enabled: false, Reason: "controller_not_connected"},
		Scheduler: scheduler,
	}
}
