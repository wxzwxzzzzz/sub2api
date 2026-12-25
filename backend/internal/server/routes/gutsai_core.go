package routes

import (
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/scheduling"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/status"
	"github.com/Wei-Shaw/sub2api/internal/handler"
	"github.com/Wei-Shaw/sub2api/internal/pkg/response"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/gin-gonic/gin"
)

func registerGutsAICoreRoutes(admin *gin.RouterGroup, settings *handler.SettingHandler) {
	p, err := profile.FromEnv()
	if err != nil || p != profile.Core {
		return
	}
	version := settings.BuildVersion()
	registerGutsAIHistoryRoutes(admin)
	registerGutsAIMarketRoutes(admin)
	registerGutsAIRehearsalRoutes(admin)
	admin.GET("/gutsai-core/status", middleware.AdminOnly(), func(c *gin.Context) {
		c.Header("Cache-Control", "no-store")
		response.Success(c, status.New(version, scheduling.Snapshot()))
	})
}
