package routes

import (
	"net/url"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rehearsal"
	"github.com/Wei-Shaw/sub2api/internal/pkg/response"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/gin-gonic/gin"
)

// Called by the Core-only registration on the authenticated, audited group.
// Neither an HTTP request nor a subsequent file change can replace this view.
func registerGutsAIRehearsalRoutes(admin *gin.RouterGroup) {
	snapshot := rehearsal.LoadSnapshot()
	admin.GET("/gutsai-core/rehearsal", middleware.AdminOnly(), func(c *gin.Context) {
		c.Header("Cache-Control", "no-store")
		raw := c.Request.URL.RawQuery
		if len(raw) > 512 {
			response.BadRequest(c, "Unsupported rehearsal parameters")
			return
		}
		params, err := url.ParseQuery(raw)
		zones := params["timezone"]
		delete(params, "timezone")
		if err != nil || len(params) != 0 || len(zones) > 1 {
			response.BadRequest(c, "Unsupported rehearsal parameters")
			return
		}
		response.Success(c, snapshot)
	})
}
