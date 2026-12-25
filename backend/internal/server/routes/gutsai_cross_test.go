//go:build unit

package routes

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/history"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/market"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/rehearsal"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

func clearGutsAISnapshotSources(t *testing.T) {
	t.Helper()
	for _, key := range []string{history.FileEnv, market.FileEnv, rehearsal.FileEnv} {
		t.Setenv(key, "")
	}
}

func TestGutsAICrossRegistration(t *testing.T) {
	clearGutsAISnapshotSources(t)
	for _, value := range []string{"", "CORE", "core ", "core"} {
		t.Setenv(profile.Env, value)
		router := buildPolicyRouteTree(t, func(c *gin.Context) { c.Abort() })
		var got []string
		for _, route := range router.Routes() {
			if strings.Contains(route.Path, "/gutsai-core") {
				got = append(got, route.Method+" "+route.Path)
			}
		}
		if value != "core" {
			require.Empty(t, got, "profile %q", value)
			continue
		}
		require.ElementsMatch(t, []string{
			"GET /api/v1/admin/gutsai-core/history",
			"GET /api/v1/admin/gutsai-core/market",
			"GET /api/v1/admin/gutsai-core/rehearsal",
			"GET /api/v1/admin/gutsai-core/status",
		}, got)
	}
}

// The authentication contract exercises real admission up to the audit hook.
// Continue past that hook to exercise compliance, AdminOnly and the read-only
// response with all snapshot sources explicitly disconnected.
func TestGutsAICrossAdminChain(t *testing.T) {
	clearGutsAISnapshotSources(t)
	t.Setenv(profile.Env, "core")
	gin.SetMode(gin.TestMode)
	repo := &mcpRouteSettingsRepo{values: map[string]string{}}
	settings := service.NewSettingService(repo, nil)
	role := service.RoleAdmin
	auth := func(c *gin.Context) {
		c.Set(string(middleware.ContextKeyUser), middleware.AuthSubject{UserID: 7})
		c.Set(string(middleware.ContextKeyUserRole), role)
		c.Next()
	}
	var audited []string
	audit := func(c *gin.Context) {
		require.Equal(t, role, c.GetString(string(middleware.ContextKeyUserRole)))
		audited = append(audited, c.Request.Method+" "+c.FullPath())
		c.Next()
	}
	router := gin.New()
	RegisterAdminRoutes(router.Group("/api/v1"), policyHandlers(), auth, audit, policyStepUp, settings, nil)
	check := func(want int) {
		t.Helper()
		for _, name := range []string{"history", "rehearsal"} {
			path := "/api/v1/admin/gutsai-core/" + name
			audited = nil
			w := httptest.NewRecorder()
			router.ServeHTTP(w, httptest.NewRequest(http.MethodGet, path, nil))
			require.Equal(t, []string{"GET " + path}, audited)
			require.Equal(t, want, w.Code, path)
			if want == http.StatusOK {
				require.Equal(t, "no-store", w.Header().Get("Cache-Control"), path)
				var result struct {
					Data struct {
						State string `json:"state"`
					} `json:"data"`
				}
				require.NoError(t, json.Unmarshal(w.Body.Bytes(), &result))
				require.Equal(t, "not_configured", result.Data.State, path)
			}
		}
	}
	check(http.StatusLocked)
	repo.values["admin_compliance_acknowledgement:7"] = fmt.Sprintf(`{"version":%q}`, service.AdminComplianceVersion)
	role = service.RoleUser
	check(http.StatusForbidden)
	role = service.RoleAdmin
	check(http.StatusOK)
}
