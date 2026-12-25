//go:build linux || darwin

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rollout"
)

func invoke(t *testing.T, dir string, args ...string) report {
	t.Helper()
	var dst bytes.Buffer
	if err := execute(t.Context(), append(args, "-state-dir", dir), &dst); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(dst.String(), dir) || strings.Contains(dst.String(), "sha256:") {
		t.Fatal("private execution data in UI projection")
	}
	var got report
	if err := json.Unmarshal(dst.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if got.Enabled || got.Mode != "rehearsal" || got.UpdatedAt.IsZero() || got.State == "" {
		t.Fatalf("invalid status: %s", dst.String())
	}
	return got
}

func TestCLIAndReadOnlyHistory(t *testing.T) {
	dir := t.TempDir()
	for _, tc := range []struct {
		name  string
		end   rollout.Phase
		count int
	}{
		{"success", rollout.Succeeded, 2},
		{"rollback", rollout.RolledBack, 3},
		{"not-ready", rollout.Failed, 1},
	} {
		r := invoke(t, dir, "run", "-scenario", tc.name)
		if !r.Terminal || r.Scenario != tc.name || r.State != tc.end || len(r.Steps) != tc.count {
			t.Fatal(r)
		}
		if tc.count > 1 && (r.Steps[0].State != rollout.Draining || r.Steps[0].Remaining.SSE != 1 || r.Steps[0].LastConfirmed != r.Candidate) {
			t.Fatal(r.Steps)
		}
		if tc.count == 3 && (r.Steps[1].Remaining.Settling != 1 || r.LastConfirmed != r.Current) {
			t.Fatal(r)
		}
		if tc.count == 1 && (r.Reason != rollout.NotReady || r.LastConfirmed != r.Current) {
			t.Fatal(r)
		}
		r.Steps = nil
		for _, v := range []report{invoke(t, dir, "status"), invoke(t, dir, "run", "-scenario", tc.name)} {
			if !reflect.DeepEqual(v, r) {
				t.Fatal("replay or inconsistent history", v, r)
			}
		}
	}
	if got := invoke(t, dir, "status", "-id", "demo-success"); got.State != rollout.Succeeded {
		t.Fatal(got)
	}
	if err := execute(t.Context(), []string{"run", "-state-dir", dir, "-id", "demo-success", "-scenario", "rollback"}, &bytes.Buffer{}); !errors.Is(err, rollout.ErrConflict) {
		t.Fatal(err)
	}
}

func TestCLIStatusDoesNotRecoverOrMutate(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "gutsai-rehearsal-v1")
	if err := execute(t.Context(), []string{"status", "-state-dir", dir}, &bytes.Buffer{}); !errors.Is(err, rollout.ErrState) {
		t.Fatal(err)
	}
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatal("status initialized store")
	}
	store, err := rollout.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	q, err := plan("success", "live-demo")
	if err != nil {
		t.Fatal(err)
	}
	sim := simulation(q, true)
	if _, err := store.Run(t.Context(), q, sim); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(path, "rollouts.json")
	before, err := os.Stat(file)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range []report{invoke(t, dir, "status"), invoke(t, dir, "run", "-id", q.ID)} {
		if r.State != rollout.Draining || r.Terminal || r.Remaining.SSE != 1 || r.Steps != nil {
			t.Fatal(r)
		}
	}
	if err := execute(t.Context(), []string{"run", "-state-dir", dir, "-id", "another"}, &bytes.Buffer{}); !errors.Is(err, rollout.ErrUnconfirmed) {
		t.Fatal(err)
	}
	after, err := os.Stat(file)
	if err != nil || !os.SameFile(before, after) || before.ModTime() != after.ModTime() {
		t.Fatal("status modified journal")
	}
}

func TestNoDeploymentFlags(t *testing.T) {
	dir := t.TempDir()
	for _, args := range [][]string{
		{}, {"run"}, {"deploy", "-state-dir", dir}, {"status", "-state-dir", dir, "-scenario", "success"},
		{"run", "-state-dir", dir, "-scenario", "production"}, {"run", "-state-dir", dir, "-id", "../unsafe"},
		{"run", "-state-dir", dir, "-image", "other"}, {"run", "-state-dir", dir, "-force"},
	} {
		if err := execute(t.Context(), args, &bytes.Buffer{}); !errors.Is(err, errUsage) {
			t.Fatal(args, err)
		}
	}
	files, err := os.ReadDir(dir)
	if err != nil || len(files) > 0 {
		t.Fatal(files, err)
	}
}

func TestCLIStateParentAndForeignStore(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "new")
	if got := invoke(t, dir, "run"); got.State != rollout.Succeeded {
		t.Fatal(got)
	}
	second := t.TempDir()
	s, err := rollout.Create(filepath.Join(second, storeName))
	if err != nil {
		t.Fatal(err)
	}
	q, err := plan("success", "unrelated")
	if err != nil {
		t.Fatal(err)
	}
	q.Current.Version = "unrecognized"
	if _, err = s.Run(t.Context(), q, simulation(q, true)); err != nil {
		t.Fatal(err)
	}
	var dst bytes.Buffer
	for _, op := range []string{"status", "run"} {
		err := execute(t.Context(), []string{op, "-state-dir", second}, &dst)
		if !errors.Is(err, rollout.ErrState) || dst.Len() != 0 {
			t.Fatalf("unexpected state disclosure: %v", err)
		}
	}
}
