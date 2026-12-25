package routes

import (
	"github.com/Wei-Shaw/sub2api/internal/gutsai/history"
	"github.com/Wei-Shaw/sub2api/internal/pkg/response"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/gin-gonic/gin"
)

// The caller supplies the Core profile's authenticated, audited admin group.
func registerGutsAIHistoryRoutes(admin *gin.RouterGroup) {
	snapshot := history.LoadSnapshot()
	admin.GET("/gutsai-core/history", middleware.AdminOnly(), func(c *gin.Context) {
		c.Header("Cache-Control", "no-store")
		page, ok := snapshot.Query(c.Request.URL.RawQuery)
		if !ok {
			response.BadRequest(c, "Invalid history query")
			return
		}
		response.Success(c, page)
	})
}
