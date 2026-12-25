package web

import (
	"errors"
	"io/fs"
	"testing"
	"testing/fstest"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
)

func TestGutsAIBuildPairing(t *testing.T) {
	const (
		index    = "dist/index.html"
		marker   = "dist/gutsai-profile"
		overview = "dist/assets/GutsAiCoreView-a1.js"
		market   = "dist/assets/GutsAiMarketView-b2.js"
		history  = "dist/assets/GutsAiHistoryView-c3.js"
	)
	for _, tc := range []struct {
		name   string
		core   bool
		mutate func(fstest.MapFS)
		want   profile.Profile
	}{
		{"original", false, nil, profile.Original},
		{"core", true, nil, profile.Core},
		{"missing index", true, func(f fstest.MapFS) { delete(f, index) }, "neither"},
		{"empty index", false, func(f fstest.MapFS) { f[index].Data = nil }, "neither"},
		{"unmarked core", true, func(f fstest.MapFS) { delete(f, marker) }, "neither"},
		{"empty marker", false, func(f fstest.MapFS) { f[marker] = &fstest.MapFile{} }, "neither"},
		{"directory marker", false, func(f fstest.MapFS) { f[marker] = &fstest.MapFile{Mode: fs.ModeDir} }, "neither"},
		{"invalid marker", true, func(f fstest.MapFS) { f[marker].Data = []byte("core \n") }, "neither"},
		{"stale marker", false, func(f fstest.MapFS) { f[marker] = &fstest.MapFile{Data: []byte("core\n")} }, "neither"},
		{"missing market", true, func(f fstest.MapFS) { delete(f, market) }, "neither"},
		{"missing overview", true, func(f fstest.MapFS) { delete(f, overview) }, "neither"},
		{"missing history", true, func(f fstest.MapFS) { delete(f, history) }, "neither"},
		{"empty history", true, func(f fstest.MapFS) { f[history].Data = nil }, "neither"},
		{"duplicate history", true, func(f fstest.MapFS) { f["dist/assets/GutsAiHistoryView-old.js"] = f[history] }, "neither"},
		{"leftover history", false, func(f fstest.MapFS) { f[history] = &fstest.MapFile{Data: []byte("stale")} }, "neither"},
		{"empty route", true, func(f fstest.MapFS) { f[market].Data = nil }, "neither"},
		{"mixed builds", true, func(f fstest.MapFS) { f["dist/assets/GutsAiCoreView-old.js"] = f[overview] }, "neither"},
		{"leftover route", false, func(f fstest.MapFS) { f[market] = &fstest.MapFile{Data: []byte("stale")} }, "neither"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			files := fstest.MapFS{
				index:                                    {Data: []byte("<html></html>")},
				"dist/assets/index-main.js":              {Data: []byte("app")},
				"dist/assets/GutsAiCoreView-theme.css":   {Data: []byte("style")},
				"dist/assets/GutsAiMarketView-b2.js.map": {Data: []byte("map")},
			}
			if tc.core {
				files[marker] = &fstest.MapFile{Data: []byte("core\n")}
				files[overview] = &fstest.MapFile{Data: []byte("overview")}
				files[market] = &fstest.MapFile{Data: []byte("market")}
				files[history] = &fstest.MapFile{Data: []byte("history")}
			}
			if tc.mutate != nil {
				tc.mutate(files)
			}
			for _, p := range []profile.Profile{profile.Original, profile.Core, "CORE"} {
				err := checkGutsAIBuild(files, p)
				if (err == nil) != (p == tc.want) || err != nil && !errors.Is(err, errGutsAIBuild) {
					t.Errorf("profile %q: unexpected result %v", p, err)
				}
			}
		})
	}
}
