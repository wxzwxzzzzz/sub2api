//go:build unit

package routes

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rehearsal"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

const rehearsalPath = "/api/v1/admin/gutsai-core/rehearsal"
const rehearsalReport = `{"state":"succeeded","reason":"","last_confirmed_version":"demo-v2-success","remaining":{"known":true,"http":0,"sse":0,"ws":0,"queued":0,"settling":0,"async":0},"mode":"rehearsal","enabled":false,"scenario":"success","request_id":"demo-success","current_version":"demo-v1","candidate_version":"demo-v2-success","terminal":true,"updated_at":"2026-02-03T04:05:06Z"}`

func TestGutsAIRehearsalAdminReadOnly(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	require.NoError(t, err)
	path := filepath.Join(dir, "demo.json")
	require.NoError(t, os.WriteFile(path, []byte(rehearsalReport), 0600))
	role := service.RoleAdmin
	tree := func() *gin.Engine {
		r := gin.New()
		admin := r.Group("/api/v1/admin", func(c *gin.Context) {
			if role != "" {
				c.Set(string(middleware.ContextKeyUserRole), role)
			}
			c.Next()
		})
		registerGutsAIRehearsalRoutes(admin)
		return r
	}
	get := func(r *gin.Engine, method, suffix string) *httptest.ResponseRecorder {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest(method, rehearsalPath+suffix, nil))
		return w
	}
	t.Setenv(rehearsal.FileEnv, "")
	absent := tree()
	t.Setenv(rehearsal.FileEnv, path)
	r := tree()
	require.Len(t, r.Routes(), 1)
	require.Equal(t, http.MethodGet, r.Routes()[0].Method)
	// Changes after startup do not replace the cached read model.
	require.NoError(t, os.WriteFile(path, []byte(`{"extra":"hidden"}`), 0600))
	broken := tree()
	t.Setenv(rehearsal.FileEnv, "")
	for _, tc := range []struct {
		r        *gin.Engine
		expected string
	}{
		{absent, `{"state":"not_configured","report":null}`},
		{broken, `{"state":"invalid","report":null}`},
		{r, `{"state":"ready","report":` + rehearsalReport + `}`},
	} {
		for _, suffix := range []string{"", "?timezone=UTC", "?timezone=Asia%2FShanghai"} {
			w := get(tc.r, http.MethodGet, suffix)
			require.Equal(t, http.StatusOK, w.Code)
			require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
			require.JSONEq(t, `{"code":0,"message":"success","data":`+tc.expected+`}`, w.Body.String())
			require.NotContains(t, w.Body.String(), path)
		}
	}
	for _, query := range []string{"?file=hidden", "?timezone=UTC&path=hidden", "?timezone=x&timezone=y", "?timezone=%GG", "?id=hidden", "?run=1"} {
		w := get(r, http.MethodGet, query)
		require.Equal(t, http.StatusBadRequest, w.Code)
		require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
		require.NotContains(t, w.Body.String(), "hidden")
	}
	for _, method := range []string{"POST", "PUT", "DELETE", "PATCH"} {
		require.Equal(t, http.StatusNotFound, get(r, method, "").Code)
	}
	role = service.RoleUser
	require.Equal(t, http.StatusForbidden, get(r, http.MethodGet, "").Code)
	role = ""
	require.Equal(t, http.StatusUnauthorized, get(r, http.MethodGet, "").Code)
}
