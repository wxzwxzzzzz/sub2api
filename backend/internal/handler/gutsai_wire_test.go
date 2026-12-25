//go:build unit

package handler

import (
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/service"
)

func TestGutsAICoreBuildVersion(t *testing.T) {
	for _, profile := range []string{"", "core"} {
		t.Run(profile, func(t *testing.T) {
			t.Setenv("GUTSAI_PROFILE", profile)
			settings := service.NewSettingService(nil, nil)
			settings.SetVersion("existing")
			h := ProvideSettingHandler(settings, BuildInfo{Version: "v1.2.3-test"}, nil)
			empty := ProvideSettingHandler(settings, BuildInfo{}, nil)
			if got := h.BuildVersion(); got != "v1.2.3-test" {
				t.Fatalf("unexpected build version %q", got)
			}
			if empty.BuildVersion() != "" || (*SettingHandler)(nil).BuildVersion() != "" {
				t.Fatal("missing build info must not supply a version")
			}
			if got := settings.ServerlessVersion(); got != "existing" {
				t.Fatalf("provider changed shared settings version to %q", got)
			}
		})
	}
}
