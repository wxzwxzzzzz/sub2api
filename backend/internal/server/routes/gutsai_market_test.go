//go:build unit

package routes

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/market"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

const marketPath = "/api/v1/admin/gutsai-core/market"

func TestGutsAIMarketRegistration(t *testing.T) {
	t.Setenv(market.FileEnv, "")
	for _, profile := range []string{"", "core ", "other", "core"} {
		t.Setenv("GUTSAI_PROFILE", profile)
		router := buildPolicyRouteTree(t, func(c *gin.Context) { c.Abort() })
		var methods []string
		for _, route := range router.Routes() {
			if route.Path == marketPath {
				methods = append(methods, route.Method)
			}
		}
		if profile == "core" {
			require.Equal(t, []string{http.MethodGet}, methods)
		} else {
			require.Empty(t, methods)
		}
	}
}

func TestGutsAIMarketAdminSnapshot(t *testing.T) {
	t.Setenv("GUTSAI_PROFILE", "core")
	t.Setenv(market.FileEnv, "")
	role := service.RoleAdmin
	var audited bool
	auth := func(c *gin.Context) {
		c.Set(string(middleware.ContextKeyUserRole), role)
		c.Next()
	}
	audit := func(c *gin.Context) {
		require.Equal(t, role, c.GetString(string(middleware.ContextKeyUserRole)))
		audited = true
		c.Next()
	}
	tree := func() *gin.Engine {
		return buildPolicyRouteTreeWithAuth(t, func(c *gin.Context) { c.Next() }, auth, audit, policyStepUp)
	}
	get := func(r *gin.Engine, params string) *httptest.ResponseRecorder {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest(http.MethodGet, marketPath+params, nil))
		return w
	}
	offline := tree()
	require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"not_configured","reports":[]}}`, get(offline, "").Body.String())

	dir, err := filepath.EvalSymlinks(t.TempDir())
	require.NoError(t, err)
	path := filepath.Join(dir, "market.json")
	require.NoError(t, os.WriteFile(path, []byte(`[{
		"product":"chatgpt-plus","shop":12345,"series":54321,"at":"2024-02-29T00:00:00+08:00",
		"interval_minutes":15,"price":12.5,"currency":"CNY","stock":null,"available":true
	}]`), 0600))
	t.Setenv(market.FileEnv, path)
	configured := tree()
	// Neither an environment change nor a file replacement affects an existing router.
	require.NoError(t, os.WriteFile(path, []byte(`[{"notes":"hidden"}]`), 0600))
	require.Contains(t, get(offline, "").Body.String(), "not_configured")
	require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"invalid","reports":[]}}`, get(tree(), "").Body.String())

	role = service.RoleUser
	require.Equal(t, http.StatusForbidden, get(configured, "").Code)
	role = service.RoleAdmin
	audited = false
	w := get(configured, "?timezone=UTC")
	require.True(t, audited)
	require.Equal(t, http.StatusOK, w.Code)
	require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
	require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"ready","reports":[{
		"product":"chatgpt-plus","from":"2024-02-29","to":"2024-02-29","history":[],
		"market":[{"at":"2024-02-29T00:00:00+08:00","interval_minutes":15,"samples":1,"shops":1,
			"low":12.5,"median":12.5,"stock":null,"stock_samples":0,"up":0,"down":0,"flat":0}]
	}]}}`, w.Body.String())
	for _, query := range []string{"?path=hidden", "?timezone=UTC&file=hidden", "?series=12345", "?timezone=x&timezone=y"} {
		w := get(configured, query)
		require.Equal(t, http.StatusBadRequest, w.Code)
		require.NotContains(t, w.Body.String(), "hidden")
	}
}
