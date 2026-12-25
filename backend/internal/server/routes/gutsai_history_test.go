//go:build unit

package routes

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/history"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

func TestGutsAIHistoryAdminOnly(t *testing.T) {
	t.Setenv(history.FileEnv, "")
	var chain []string
	var role string
	router := gin.New()
	admin := router.Group("/api/v1/admin")
	admin.Use(func(c *gin.Context) {
		chain = append(chain, "auth")
		if role != "" {
			c.Set(string(middleware.ContextKeyUserRole), role)
		}
		c.Next()
	})
	admin.Use(func(c *gin.Context) {
		chain = append(chain, "audit")
		c.Next()
	})
	registerGutsAIHistoryRoutes(admin)
	const path = "/api/v1/admin/gutsai-core/history"
	registered := router.Routes()
	require.Len(t, registered, 1)
	require.Equal(t, http.MethodGet, registered[0].Method)
	require.Equal(t, path, registered[0].Path)
	for _, test := range []struct {
		role string
		code int
	}{{"", http.StatusUnauthorized}, {service.RoleUser, http.StatusForbidden}, {service.RoleAdmin, http.StatusOK}} {
		role, chain = test.role, nil
		w := httptest.NewRecorder()
		router.ServeHTTP(w, httptest.NewRequest(http.MethodGet, path, nil))
		require.Equal(t, test.code, w.Code)
		require.Equal(t, []string{"auth", "audit"}, chain)
		if test.code == http.StatusOK {
			require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
			require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"not_configured","scope":"archive_only","page":1,"page_size":20,"total":0,"items":[]}}`, w.Body.String())
		} else {
			require.NotContains(t, w.Body.String(), "archive_only")
		}
	}
}

func TestGutsAIHistoryImmutableView(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("private history files require Linux or macOS")
	}
	dir, err := filepath.EvalSymlinks(t.TempDir())
	require.NoError(t, err)
	file := filepath.Join(dir, "view.json")
	const row = `{"kind":"payment","at":"2024-01-01T12:00:00.000001Z","sources":["legacy","lite"],"model":"","input":"","output":"","cache_read":"","cache_write":"","amount":"0","currency":"CNY","status":"COMPLETED"}`
	require.NoError(t, os.WriteFile(file, []byte(`{"schema":"gutsai-history-view-v1","items":[`+row+`]}`), 0o600))
	t.Setenv(history.FileEnv, file)
	newRouter := func() *gin.Engine {
		router := gin.New()
		admin := router.Group("/api/v1/admin", func(c *gin.Context) {
			c.Set(string(middleware.ContextKeyUserRole), service.RoleAdmin)
			c.Next()
		})
		registerGutsAIHistoryRoutes(admin)
		return router
	}
	get := func(router *gin.Engine, query string, code int) string {
		t.Helper()
		w := httptest.NewRecorder()
		router.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/api/v1/admin/gutsai-core/history?"+query, nil))
		require.Equal(t, code, w.Code)
		require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
		require.NotContains(t, w.Body.String(), dir)
		require.NotContains(t, w.Body.String(), "hidden")
		return w.Body.String()
	}
	frozen := newRouter()
	require.NoError(t, os.WriteFile(file, []byte(`{"hidden":"private"}`), 0o600))
	rejected := newRouter()
	t.Setenv(history.FileEnv, "")
	require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"invalid","scope":"archive_only","page":1,"page_size":20,"total":0,"items":[]}}`, get(rejected, "", 200))
	for _, source := range []string{"all", "legacy", "lite"} {
		require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"ready","scope":"archive_only","page":1,"page_size":10,"total":1,"items":[`+row+`]}}`,
			get(frozen, "timezone=UTC&page=1&page_size=10&kind=payment&source="+source, 200))
	}
	require.JSONEq(t, `{"code":0,"message":"success","data":{"state":"ready","scope":"archive_only","page":1,"page_size":50,"total":0,"items":[]}}`,
		get(frozen, "kind=usage&page_size=50", 200))
	for _, query := range []string{"path=hidden", "file=hidden", "page=0", "source=all&source=lite", "kind=usage&kind=payment", "timezone=UTC&timezone=UTC", "page_size=100"} {
		get(frozen, query, http.StatusBadRequest)
	}
}
