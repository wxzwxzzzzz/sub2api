//go:build unit

package server

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/handler"
	"github.com/Wei-Shaw/sub2api/internal/managementmcp"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
)

// Use the application's registrar, but stop every retained protected request
// at its existing authentication/audit boundary. No services or sockets.
func gutsAIProfileRouter(t *testing.T, value string) *gin.Engine {
	t.Helper()
	t.Setenv(profile.Env, value)
	gin.SetMode(gin.TestMode)
	r := gin.New()
	h := &handler.Handlers{
		Admin:         &handler.AdminHandlers{},
		Gateway:       &handler.GatewayHandler{},
		OpenAIGateway: &handler.OpenAIGatewayHandler{},
		MCPOAuth:      &handler.MCPOAuthHandler{},
		Team:          &handler.TeamHandler{},
		Subsite:       &handler.SubsiteHandler{},
		QQBot:         &handler.QQBotHandler{},
		Lottery:       &handler.LotteryHandler{},
		Catfk:         &handler.CatfkHandler{},
	}
	stop := func(name string) func(*gin.Context) {
		return func(c *gin.Context) {
			c.Header("X-Test-Guard", name)
			c.AbortWithStatus(http.StatusUnauthorized)
		}
	}
	cfg := &config.Config{}
	cfg.Pricing.DataDir = t.TempDir()
	registerRoutes(r, h, stop("jwt"), stop("optional"), stop("admin"), stop("key"), stop("audit"), stop("step-up"),
		nil, nil, nil, nil, nil, cfg, nil)
	return r
}

func TestGutsAIProfileInvalidEvenOnGateway(t *testing.T) {
	t.Setenv(profile.Env, "core ")
	r := gin.New()
	defer func() {
		err, ok := recover().(error)
		if !ok || !strings.Contains(err.Error(), profile.Env) || len(r.Routes()) != 0 {
			t.Fatalf("expected configuration failure before route registration, got %v", err)
		}
	}()
	cfg := &config.Config{Runtime: config.RuntimeConfig{Role: config.RuntimeRoleGateway}}
	registerRoutes(r, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, cfg, nil)
}

func TestGutsAIProfileGate(t *testing.T) {
	original := gutsAIProfileRouter(t, "")
	core := gutsAIProfileRouter(t, "core")
	t.Setenv(profile.Env, "") // a running router must not change its policy
	for _, tc := range []struct{ method, path, guard string }{
		{"POST", "/api/v1/auth/register", "audit"},
		{"POST", "/api/v1/auth/oauth/oidc/create-account", "audit"},
		{"POST", "/api/v1/auth/oauth/github/complete-registration", "audit"},
		{"POST", "/api/v1/auth/oauth/dingtalk/create-account", "audit"},
		{"POST", "/api/v1/auth/oauth/dingtalk/complete-registration", "audit"},
		{"POST", "/api/v1/auth/oauth/pending/create-account", "audit"},
		{"GET", "/api/v1/auth/oauth/wechat/payment/callback", "audit"},
		{"POST", "/api/v1/payment/orders", "jwt"},
		{"POST", "/api/v1/catfk/redeem", "jwt"},
		{"POST", "/api/v1/redeem", "jwt"},
		{"POST", "/api/v1/user/aff/transfer", "jwt"},
		{"POST", "/api/v1/my-sites", "jwt"},
		{"GET", "/api/v1/user/qqbot/binding", "jwt"},
		{"POST", "/api/v1/lottery/pools/3/draw", "jwt"},
		{"PATCH", "/api/v1/teams/3/members/1", "jwt"},
		{"POST", "/api/v1/admin/users/3/team-deposit-review", "admin"},
		{"POST", "/api/v1/admin/users/3/balance", "admin"},
		{"PUT", "/api/v1/admin/collaboration/settings", "admin"},
		{"POST", "/api/v1/admin/redeem-codes/create-and-redeem", "admin"},
		{"GET", "/api/v1/admin/payment/dashboard", "admin"},
		{"GET", "/api/v1/admin/affiliates/invites", "admin"},
		{"GET", "/api/v1/admin/system/check-updates", "admin"},
		{"GET", "/api/v1/admin/system/check-updates?force=true", "admin"},
		{"GET", "/api/v1/admin/system/rollback-versions", "admin"},
		{"GET", "/api/v1/admin/system/load-balancer/releases", "admin"},
		{"POST", "/api/v1/admin/system/update", "admin"},
		{"POST", "/api/v1/admin/system/rollback", "admin"},
		{"POST", "/api/v1/admin/system/restart", "admin"},
		{"POST", "/api/v1/admin/system/load-balancer/refresh", "admin"},
		{"POST", "/api/v1/admin/system/load-balancer/tasks", "admin"},
		{"POST", "/api/v1/admin/system/load-balancer/tasks/3/cancel", "admin"},
		{"POST", "/api/v1/admin/system/load-balancer/tasks/3/drain-decision", "admin"},
		{"POST", "/api/v1/admin/system/load-balancer/tasks/3/reconcile", "admin"},
		{"POST", "/api/v1/qqbot/webhook", ""},
		{"POST", "/api/v1/payment/public/orders/verify", ""},
		{"GET", "/api/v1/payment/webhook/5fbao", ""},
		{"GET", "/api/v1/payment/webhook/qufu?fixture=1", ""},
		{"POST", "/api/v1/%70ayment/webhook/easypay", ""},
	} {
		t.Run(tc.method+tc.path, func(t *testing.T) {
			w := httptest.NewRecorder()
			core.ServeHTTP(w, httptest.NewRequest(tc.method, tc.path, nil))
			if w.Code != http.StatusNotFound || !strings.Contains(w.Body.String(), "MODULE_DISABLED") || w.Header().Get("X-Test-Guard") != "" {
				t.Fatalf("expected profile denial, got %d %s", w.Code, w.Body.String())
			}
			// Do not invoke unguarded webhook handlers in the original profile.
			if tc.guard != "" {
				checkGutsAIGuard(t, original, tc.method, tc.path, tc.guard)
			}
		})
	}
}

func TestGutsAIProfilePreservesAuthentication(t *testing.T) {
	r := gutsAIProfileRouter(t, "core")
	checkGutsAIGuard(t, r, "POST", "/api/v1/auth/login", "audit")
	checkGutsAIGuard(t, r, "POST", "/api/v1/auth/login/2fa", "audit")
	checkGutsAIGuard(t, r, "GET", "/api/v1/auth/me", "jwt")
	checkGutsAIGuard(t, r, "GET", "/api/v1/teams/3", "jwt")
	checkGutsAIGuard(t, r, "GET", "/api/v1/admin/users/3/team-deposit-review", "admin")
	checkGutsAIGuard(t, r, "GET", "/api/v1/admin/users/3/balance-history", "admin")
	checkGutsAIGuard(t, r, "GET", "/api/v1/admin/settings", "admin")
	checkGutsAIGuard(t, r, "GET", "/api/v1/admin/gutsai-core/status", "admin")
	for _, path := range []string{"version", "load-balancer", "mihomo"} {
		checkGutsAIGuard(t, r, "GET", "/api/v1/admin/system/"+path, "admin")
	}
	checkGutsAIGuard(t, r, "POST", "/api/v1/admin/system/mihomo", "admin")
	checkGutsAIGuard(t, r, "GET", "/v1/models", "key")
	checkGutsAIGuard(t, r, "POST", "/v1/responses", "key")
	w := httptest.NewRecorder()
	r.ServeHTTP(w, httptest.NewRequest("GET", "/health", nil))
	if w.Code != http.StatusOK {
		t.Fatalf("health returned %d", w.Code)
	}
}

func TestGutsAIProfileMCPDispatch(t *testing.T) {
	// Exercise the dispatch templates from the actual catalog without a client,
	// OAuth grant or live transport.
	for _, p := range []profile.Profile{profile.Original, profile.Core} {
		r := gin.New()
		audits := 0
		r.Use(gin.HandlerFunc(gutsAIMCPAudit(p, func(c *gin.Context) {
			audits++
			c.Next()
		})))
		for _, tool := range managementmcp.ToolCatalog() {
			if tool.Name != "admin_update_user_balance" && tool.Name != "admin_get_user" {
				continue
			}
			called := false
			r.Handle(tool.Method, tool.Path, func(c *gin.Context) {
				called = true
				c.Status(http.StatusNoContent)
			})
			w := httptest.NewRecorder()
			r.ServeHTTP(w, httptest.NewRequest(tool.Method, strings.ReplaceAll(tool.Path, ":id", "7"), nil))
			wantCall := p == profile.Original || tool.Name == "admin_get_user"
			if called != wantCall || (!wantCall && w.Code != http.StatusNotFound) {
				t.Errorf("profile %q: %s called=%v status=%d", p, tool.Name, called, w.Code)
			}
		}
		if audits != 2 {
			t.Errorf("expected both dispatches audited, got %d", audits)
		}
	}
}

func checkGutsAIGuard(t *testing.T, r *gin.Engine, method, path, guard string) {
	t.Helper()
	w := httptest.NewRecorder()
	r.ServeHTTP(w, httptest.NewRequest(method, path, nil))
	if w.Code != http.StatusUnauthorized || w.Header().Get("X-Test-Guard") != guard {
		t.Errorf("%s %s did not reach %s: %d", method, path, guard, w.Code)
	}
}

type gutsAISettings struct{ service.SettingRepository }

func (gutsAISettings) GetValue(_ context.Context, key string) (string, error) {
	if key == service.SettingKeyRegistrationEnabled {
		return "true", nil
	}
	return "false", nil
}

func TestGutsAIProfileOAuthContext(t *testing.T) {
	settings := service.NewSettingService(gutsAISettings{}, nil)
	for _, p := range []profile.Profile{profile.Core, profile.Original} {
		r := gin.New()
		r.Use(gutsAIProfileGate(p, settings))
		for _, path := range []string{
			"/api/v1/auth/oauth/linuxdo/callback", "/api/v1/auth/oauth/oidc/callback",
			"/api/v1/auth/oauth/github/callback", "/api/v1/auth/oauth/google/callback",
			"/api/v1/auth/oauth/dingtalk/callback", "/api/v1/admin/users",
		} {
			r.GET(path, func(c *gin.Context) {
				wantEnabled := p == profile.Original || path == "/api/v1/admin/users"
				if settings.IsRegistrationEnabled(c.Request.Context()) != wantEnabled {
					t.Errorf("profile %q: incorrect registration policy for %s", p, path)
				}
				c.Status(http.StatusNoContent)
			})
			w := httptest.NewRecorder()
			r.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
			if w.Code != http.StatusNoContent {
				t.Errorf("profile %q: %s: got %d", p, path, w.Code)
			}
		}
	}
}

func TestGutsAIProfileNoSignupWithoutSettings(t *testing.T) {
	r := gutsAIProfileRouter(t, "core")
	for _, provider := range []string{"linuxdo", "oidc"} {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest("GET", "/api/v1/auth/oauth/"+provider+"/callback", nil))
		if w.Code != http.StatusNotFound || !strings.Contains(w.Body.String(), "MODULE_DISABLED") {
			t.Errorf("%s: mixed login/signup callback admitted without a registration policy", provider)
		}
	}
}
