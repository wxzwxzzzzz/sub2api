package server

import (
	"strings"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/web"
)

func TestGutsAIBuildRoles(t *testing.T) {
	accepted := func(role string) (ok bool) {
		defer func() {
			if v := recover(); v != nil {
				if err, valid := v.(error); !valid || !strings.Contains(err.Error(), profile.Env) {
					t.Fatalf("unexpected startup panic: %v", v)
				}
			}
		}()
		mustMatchGutsAIBuild(role)
		return true
	}
	panels := 0
	for _, p := range []profile.Profile{profile.Original, profile.Core} {
		t.Setenv(profile.Env, string(p))
		if !accepted(config.RuntimeRoleGateway) {
			t.Fatalf("gateway checked unused console for profile %q", p)
		}
		full := accepted(config.RuntimeRoleFull)
		if full != accepted("") {
			t.Fatal("implicit and explicit full roles must agree")
		}
		if full {
			panels++
		}
	}
	want := 2 // An API-only development binary has no frontend to pair.
	if web.HasEmbeddedFrontend() {
		want = 1
	}
	if panels != want {
		t.Fatalf("accepted %d panel profiles, want %d", panels, want)
	}
}

func TestGutsAIBuildRejectsInvalidProfileBeforeRouterSetup(t *testing.T) {
	for _, role := range []string{config.RuntimeRoleFull, config.RuntimeRoleGateway} {
		t.Run(role, func(t *testing.T) {
			t.Setenv(profile.Env, "bad-profile")
			defer func() {
				err, ok := recover().(error)
				if !ok || !strings.Contains(err.Error(), profile.Env) || strings.Contains(err.Error(), "bad-profile") {
					t.Fatal("expected profile rejection before middleware setup without logging its value")
				}
			}()
			cfg := &config.Config{Runtime: config.RuntimeConfig{Role: role}}
			SetupRouter(nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, cfg, nil)
		})
	}
}
