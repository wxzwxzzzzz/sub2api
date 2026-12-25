package server

import (
	"net/http"
	"strings"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/pkg/response"
	"github.com/Wei-Shaw/sub2api/internal/server/middleware"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/gin-gonic/gin"
)

// Apply only to the panel group. FullPath is the route Gin selected, including
// parameter names; query strings and user-supplied IDs cannot change the rule.
func gutsAIProfileGate(p profile.Profile, settings *service.SettingService) gin.HandlerFunc {
	return func(c *gin.Context) {
		route := c.FullPath()
		if p.Blocks(c.Request.Method, route) {
			gutsAIModuleUnavailable(c)
			return
		}
		if p == profile.Core && strings.HasPrefix(route, "/api/v1/auth/oauth/") {
			ctx := profile.WithSelfRegistrationDisabled(c.Request.Context())
			c.Request = c.Request.WithContext(ctx)
			// These callbacks can create users without a separate completion
			// request. Fail closed if registration is still enabled.
			switch route {
			case "/api/v1/auth/oauth/linuxdo/callback", "/api/v1/auth/oauth/oidc/callback":
				if settings == nil || settings.IsRegistrationEnabled(ctx) {
					gutsAIModuleUnavailable(c)
					return
				}
			}
		}
		c.Next()
	}
}

// MCP dispatches tools through a private Gin engine that doesn't inherit v1
// middleware. Its audit boundary sees the authenticated, resolved REST route.
// Keep audit for denials too: Abort prevents its Next from reaching a handler.
func gutsAIMCPAudit(p profile.Profile, audit middleware.AuditLogMiddleware) middleware.AuditLogMiddleware {
	if p != profile.Core {
		return audit
	}
	return func(c *gin.Context) {
		if p.Blocks(c.Request.Method, c.FullPath()) {
			gutsAIModuleUnavailable(c)
		}
		audit(c)
	}
}

func gutsAIModuleUnavailable(c *gin.Context) {
	c.Header("Cache-Control", "no-store")
	c.Abort()
	response.ErrorWithDetails(c, http.StatusNotFound, "Module unavailable", "MODULE_DISABLED", nil)
}
