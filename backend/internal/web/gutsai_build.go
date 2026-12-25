package web

import (
	"errors"
	"io/fs"
	"strings"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
)

var errGutsAIBuild = errors.New("embedded console does not match GUTSAI_PROFILE: check the image build and runtime profile")

func checkGutsAIBuild(assets fs.FS, p profile.Profile) error {
	index, err := fs.Stat(assets, "dist/index.html")
	if err != nil || !index.Mode().IsRegular() || index.Size() == 0 {
		return errGutsAIBuild
	}

	// Only Core builds write the marker. An unmarked upstream build remains
	// compatible, but only if it contains no Core routes.
	marker, err := fs.ReadFile(assets, "dist/gutsai-profile")
	want := 0
	switch p {
	case profile.Original:
		if !errors.Is(err, fs.ErrNotExist) {
			return errGutsAIBuild
		}
	case profile.Core:
		if err != nil || string(marker) != "core\n" {
			return errGutsAIBuild
		}
		want = 1
	default:
		return errGutsAIBuild
	}

	// Vite emits the Core routes only when VITE_GUTSAI_CORE=true.
	// Catch a stale marker, a partial dist, or a manual unmarked Core build.
	entries, err := fs.ReadDir(assets, "dist/assets")
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return errGutsAIBuild
	}
	var overview, market, history int
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasSuffix(name, ".js") {
			continue
		}
		switch {
		case strings.HasPrefix(name, "GutsAiCoreView-"):
			overview++
		case strings.HasPrefix(name, "GutsAiMarketView-"):
			market++
		case strings.HasPrefix(name, "GutsAiHistoryView-"):
			history++
		default:
			continue
		}
		info, err := entry.Info()
		if err != nil || !info.Mode().IsRegular() || info.Size() == 0 {
			return errGutsAIBuild
		}
	}
	if overview != want || market != want || history != want {
		return errGutsAIBuild
	}
	return nil
}
