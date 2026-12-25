//go:build !embed

package web

import "github.com/Wei-Shaw/sub2api/internal/gutsai/profile"

// CheckGutsAIBuild has no embedded console to compare in API-only builds.
func CheckGutsAIBuild(profile.Profile) error { return nil }
