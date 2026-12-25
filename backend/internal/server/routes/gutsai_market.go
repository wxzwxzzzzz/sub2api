package routes

import (
	"net/url"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/market"
	"github.com/Wei-Shaw/sub2api/internal/pkg/response"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/gin-gonic/gin"
)

// Called only after the Core profile check, on the authenticated, audited group.
func registerGutsAIMarketRoutes(admin *gin.RouterGroup) {
	snapshot := market.LoadSnapshot()
	admin.GET("/gutsai-core/market", middleware.AdminOnly(), func(c *gin.Context) {
		c.Header("Cache-Control", "no-store")
		// The shared client appends timezone to GETs. It cannot override
		// business dates or select a file, a series or another source.
		params, err := url.ParseQuery(c.Request.URL.RawQuery)
		zones := params["timezone"]
		delete(params, "timezone")
		if err != nil || len(params) != 0 || len(zones) > 1 {
			response.BadRequest(c, "Unsupported market parameters")
			return
		}
		response.Success(c, snapshot)
	})
}
