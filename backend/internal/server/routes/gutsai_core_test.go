//go:build unit

package routes

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/scheduling"
	"github.com/Wei-Shaw/sub2api/internal/handler"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

const coreStatusPath = "/api/v1/admin/gutsai-core/status"

func TestGutsAICoreStatusRegistration(t *testing.T) {
	for _, profile := range []string{"", "other", "CORE", "core ", "core"} {
		t.Run(profile, func(t *testing.T) {
			t.Setenv("GUTSAI_PROFILE", profile)
			r := buildPolicyRouteTree(t, func(c *gin.Context) { c.Abort() })
			var endpoints []string
			for _, route := range r.Routes() {
				if strings.Contains(route.Path, "/gutsai-core/status") {
					endpoints = append(endpoints, route.Method+" "+route.Path)
				}
			}
			if profile == "core" {
				require.Equal(t, []string{"GET " + coreStatusPath}, endpoints)
			} else {
				require.Empty(t, endpoints)
			}
		})
	}
}

func TestGutsAICoreStatusAdminChain(t *testing.T) {
	t.Setenv("GUTSAI_PROFILE", "core")
	t.Setenv(scheduling.Env, "1")
	gin.SetMode(gin.TestMode)
	repo := &mcpRouteSettingsRepo{values: map[string]string{}}
	settings := service.NewSettingService(repo, nil)
	handlers := policyHandlers()
	handlers.Setting = handler.ProvideSettingHandler(settings, handler.BuildInfo{Version: "v1.2.3-test"}, nil)
	role := service.RoleAdmin
	auth := func(c *gin.Context) {
		c.Set(string(middleware.ContextKeyUser), middleware.AuthSubject{UserID: 7})
		c.Set(string(middleware.ContextKeyUserRole), role)
		c.Next()
	}
	audited := false
	audit := func(c *gin.Context) {
		require.Equal(t, role, c.GetString(string(middleware.ContextKeyUserRole)))
		audited = true
		c.Next()
	}
	r := gin.New()
	RegisterAdminRoutes(r.Group("/api/v1"), handlers, auth, audit, policyStepUp, settings, nil)
	get := func() *httptest.ResponseRecorder {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest(http.MethodGet, coreStatusPath, nil))
		return w
	}
	require.Equal(t, http.StatusLocked, get().Code)
	repo.values["admin_compliance_acknowledgement:7"] = fmt.Sprintf(`{"version":%q}`, service.AdminComplianceVersion)
	role = service.RoleUser
	require.Equal(t, http.StatusForbidden, get().Code)
	role = service.RoleAdmin
	audited = false
	snapshot := scheduling.Snapshot()
	w := get()
	require.True(t, audited)
	require.Equal(t, http.StatusOK, w.Code)
	require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
	require.JSONEq(t, fmt.Sprintf(`{
		"code":0,"message":"success","data":{
			"profile":"core","version":"v1.2.3-test",
			"update":{"state":"not_configured","enabled":false,"reason":"controller_not_connected"},
			"scheduler":{"enabled":true,"evaluated":%d,"changed":%d}
		}
	}`, snapshot.Evaluated, snapshot.Changed), w.Body.String())
}
