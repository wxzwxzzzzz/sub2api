//go:build embed

package web

import "github.com/Wei-Shaw/sub2api/internal/gutsai/profile"

// CheckGutsAIBuild uses the same immutable assets as the embedded frontend.
func CheckGutsAIBuild(p profile.Profile) error {
	return checkGutsAIBuild(frontendFS, p)
}
