package server

import (
	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/Wei-Shaw/sub2api/internal/web"
)

// Check before installing either the regular or fallback frontend middleware.
func mustMatchGutsAIBuild(role string) {
	p := profile.MustFromEnv()
	if role == config.RuntimeRoleGateway {
		// Request-only replicas never serve the embedded console.
		return
	}
	if err := web.CheckGutsAIBuild(p); err != nil {
		panic(err)
	}
}
