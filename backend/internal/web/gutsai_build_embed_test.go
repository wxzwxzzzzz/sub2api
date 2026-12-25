//go:build embed

package web

import (
	"os"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
)

// Opt in after a frontend build to validate the assets that Go actually embeds.
// Source-only unit tests can run with the repository's empty dist placeholder.
func TestGutsAIEmbeddedBuildPairing(t *testing.T) {
	value := os.Getenv("GUTSAI_TEST_EMBED_PROFILE")
	if value == "" {
		t.Skip("set GUTSAI_TEST_EMBED_PROFILE after building the frontend")
	}
	want := profile.Profile(value)
	if value == "original" {
		want = profile.Original
	}
	if want != profile.Original && want != profile.Core {
		t.Fatal("GUTSAI_TEST_EMBED_PROFILE must be original or core")
	}
	for _, candidate := range []profile.Profile{profile.Original, profile.Core} {
		err := CheckGutsAIBuild(candidate)
		if (err == nil) != (candidate == want) {
			t.Fatalf("embedded console profile %q, runtime profile %q, error %v", want, candidate, err)
		}
	}
}
