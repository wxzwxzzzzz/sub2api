//go:build linux || darwin

package rollout

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

type hooked struct {
	*Rehearsal
	hook func(context.Context, Request, Action, Observation) (bool, error)
}

func (d hooked) apply(c context.Context, q Request, a Action, s Observation) (bool, error) {
	return d.hook(c, q, a, s)
}

func TestDurableIntentAndProcessLock(t *testing.T) {
	s, q, r := fixture(t)
	other, err := Open(s.dir)
	if err != nil {
		t.Fatal(err)
	}
	entered, release := make(chan struct{}), make(chan struct{})
	driver := hooked{r, func(ctx context.Context, req Request, a Action, state Observation) (bool, error) {
		j, err := ReadStatus(s.dir, q.ID)
		if err != nil || j.Pending != a {
			return false, ErrState
		}
		if a == Prepare {
			close(entered)
			select {
			case <-release:
			case <-ctx.Done():
				return false, ctx.Err()
			}
		}
		return r.apply(ctx, req, a, state)
	}}
	done := make(chan error, 1)
	go func() {
		_, err := s.execute(t.Context(), start, q, driver)
		done <- err
	}()
	select {
	case <-entered:
	case e := <-done:
		t.Fatalf("exited before prepare: %v", e)
	}
	defer func() {
		select {
		case <-release:
		default:
			close(release)
		}
	}()
	dup, err := other.Run(t.Context(), q, r)
	if err != nil || dup.Pending != Prepare || dup.Phase != Preparing {
		t.Fatal(dup, err)
	}
	if _, err := Open(s.dir); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	diff := q
	diff.ID = "second"
	if _, err := other.Run(t.Context(), diff, r); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	diff = q
	diff.Candidate.Version = "v3"
	if _, err := other.Run(t.Context(), diff, r); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	close(release)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	wantActions(t, r, Prepare, Promote, RetireBlue)
}

// Simulate loss between the visible effect and the acknowledgement. The
// panic unwinds the advisory lock like a dead controller, not its journal.
func TestInterruptedDoesNotReplayOnOpen(t *testing.T) {
	s, q, r := fixture(t)
	const crash = "simulated process exit"
	d := hooked{r, func(ctx context.Context, q Request, a Action, b Observation) (bool, error) {
		ok, err := r.apply(ctx, q, a, b)
		if a == Promote && ok {
			panic(crash)
		}
		return ok, err
	}}
	func() {
		defer func() {
			if recover() != crash {
				t.Fatal("missing simulated crash")
			}
		}()
		_, _ = s.execute(t.Context(), start, q, d)
	}()
	before, err := ReadStatus(s.dir, "")
	if err != nil || before.Phase != Switching || before.Pending != Promote {
		t.Fatal(before, err)
	}
	next, err := Open(s.dir)
	if err != nil {
		t.Fatal(err)
	}
	paused, err := next.Run(t.Context(), q, r)
	if err != nil || paused.Phase != Paused || paused.Pending != Promote || paused.Reason != Interrupted {
		t.Fatal(paused, err)
	}
	if _, err := next.CheckDrain(t.Context(), q.ID, r); !errors.Is(err, ErrPhase) {
		t.Fatal(err)
	}
	if _, err := next.Reconcile(t.Context(), q.ID, r); !errors.Is(err, ErrUnconfirmed) {
		t.Fatal(err)
	}
	other := q
	other.ID = "changed"
	if _, err := next.Run(t.Context(), other, r); !errors.Is(err, ErrUnconfirmed) {
		t.Fatal(err)
	}
	b := r.Snapshot()
	b.Blue = Slot{}
	r.SetObservation(b)
	final, err := next.Reconcile(t.Context(), q.ID, r)
	if !errors.Is(err, ErrUnconfirmed) || final != paused {
		t.Fatal("a lost promotion is not a confirmed retirement", final, err)
	}
	wantActions(t, r, Prepare, Promote)
}

func TestUnknownAndRejectedActions(t *testing.T) {
	for _, tc := range []struct {
		at    Action
		lost  bool
		phase Phase
		want  []Action
	}{
		{Prepare, false, Failed, nil},
		{Promote, false, Failed, []Action{Prepare}},
		{Prepare, true, Paused, nil},
		{Promote, true, Paused, []Action{Prepare}},
		{RetireBlue, true, Paused, []Action{Prepare, Promote}},
		{RetireBlue, false, Paused, []Action{Prepare, Promote}},
		{Revert, true, Paused, []Action{Prepare, Promote}},
		{RetireGreen, true, Paused, []Action{Prepare, Promote, Revert}},
	} {
		t.Run(string(tc.at), func(t *testing.T) {
			s, q, r := fixture(t)
			driver := hooked{r, func(ctx context.Context, q Request, a Action, b Observation) (bool, error) {
				if a == tc.at {
					if tc.lost {
						return false, errors.New("synthetic adapter output must not be stored")
					}
					return false, nil
				}
				ok, err := r.apply(ctx, q, a, b)
				if a == Promote && (tc.at == Revert || tc.at == RetireGreen) {
					after := r.Snapshot()
					after.Green.Ready = false
					r.SetObservation(after)
				}
				return ok, err
			}}
			j, err := s.execute(t.Context(), start, q, driver)
			if j.Phase != tc.phase || errors.Is(err, ErrUnconfirmed) != (tc.phase == Paused) {
				t.Fatal(j, err)
			}
			if tc.lost && j.Pending != tc.at {
				t.Fatalf("lost action not retained: %+v", j)
			}
			if tc.lost && j.Reason != Unobserved {
				t.Fatal(j)
			}
			if !slices.Equal(r.Actions(), tc.want) {
				t.Fatal(r.Actions())
			}
			next, err := Open(s.dir)
			if err != nil {
				t.Fatal(err)
			}
			got, err := next.Run(t.Context(), q, r)
			if err != nil || got != j || !slices.Equal(r.Actions(), tc.want) {
				t.Fatal(got, err)
			}
		})
	}
}

func TestConcurrentWorkAtRetirementBoundary(t *testing.T) {
	s, q, r := fixture(t)
	driver := hooked{r, func(ctx context.Context, q Request, a Action, b Observation) (bool, error) {
		if a == RetireBlue {
			x := b
			x.Blue.Activity.SSE = 1
			r.SetObservation(x)
		}
		return r.apply(ctx, q, a, b)
	}}
	job, err := s.execute(t.Context(), start, q, driver)
	if !errors.Is(err, ErrUnconfirmed) || job.Phase != Paused || r.Snapshot().Blue.Activity.SSE != 1 {
		t.Fatal(job, err)
	}
	wantActions(t, r, Prepare, Promote)
}

func TestFilesFailClosed(t *testing.T) {
	for _, what := range []string{"perms", "truncated", "unknown", "missing", "symlink", "hardlink", "writable_directory", "linked_directory", "next_symlink"} {
		t.Run(what, func(t *testing.T) {
			s, q, r := fixture(t)
			if _, err := Create(s.dir); !errors.Is(err, ErrState) {
				t.Fatal(err)
			}
			file := filepath.Join(s.dir, stateFile)
			info, err := os.Stat(file)
			if err != nil || info.Mode().Perm() != 0o600 {
				t.Fatal(err)
			}
			a := filepath.Join(t.TempDir(), "alias")
			dir := s.dir
			switch what {
			case "perms":
				err = os.Chmod(file, 0o644)
			case "truncated":
				err = os.WriteFile(file, []byte("{"), 0o600)
			case "unknown":
				err = os.WriteFile(file, []byte("{\"format\":1,\"jobs\":[],\"extra\":true}"), 0o600)
			case "missing":
				err = os.Remove(file)
			case "symlink":
				if err = os.Rename(file, a); err == nil {
					err = os.Symlink(a, file)
				}
			case "hardlink":
				err = os.Link(file, a)
			case "writable_directory":
				err = os.Chmod(dir, 0o750)
			case "linked_directory":
				err = os.Symlink(dir, a)
				dir = a
			case "next_symlink":
				if err = os.Symlink(file, filepath.Join(dir, ".rollouts.next")); err != nil {
					t.Fatal(err)
				}
				if _, err = s.Run(t.Context(), q, r); !errors.Is(err, ErrState) {
					t.Fatal(err)
				}
				wantActions(t, r)
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if _, err = Open(dir); !errors.Is(err, ErrState) {
				t.Fatal(err)
			}
			if _, err = ReadStatus(dir, q.ID); !errors.Is(err, ErrState) {
				t.Fatal(err)
			}
			wantActions(t, r)
		})
	}
}

func TestWriteFailureBeforeNextActionRequiresReconciliation(t *testing.T) {
	s, q, r := fixture(t)
	// A storage fault immediately after acknowledged preparation leaves its
	// old write-ahead record intact. Promotion cannot run without a new one.
	tmp := filepath.Join(s.dir, ".rollouts.next")
	driver := hooked{r, func(ctx context.Context, q Request, a Action, b Observation) (bool, error) {
		ok, err := r.apply(ctx, q, a, b)
		if a == Prepare {
			if err := os.Mkdir(tmp, 0o700); err != nil {
				t.Fatal(err)
			}
		}
		return ok, err
	}}
	if _, err := s.execute(t.Context(), start, q, driver); !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
	wantActions(t, r, Prepare)
	if err := os.Remove(tmp); err != nil {
		t.Fatal(err)
	}
	s, err := Open(s.dir)
	if err != nil {
		t.Fatal(err)
	}
	if job, err := s.Run(t.Context(), q, r); err != nil || job.Phase != Paused || job.Pending != Prepare {
		t.Fatal(job, err)
	}
	b := r.Snapshot()
	b.Green = Slot{}
	b.WriterEpoch++
	r.SetObservation(b)
	if _, err := s.Reconcile(t.Context(), q.ID, r); !errors.Is(err, ErrUnconfirmed) {
		t.Fatal(err)
	}
	b.WriterEpoch--
	r.SetObservation(b)
	if job, err := s.Reconcile(t.Context(), q.ID, r); err != nil || job.Phase != Failed || job.Active != q.Current {
		t.Fatal(job, err)
	}
	wantActions(t, r, Prepare)
}

func TestReopenedDrainNeverRetiresAutomatically(t *testing.T) {
	store, q, r := fixture(t)
	b := r.Snapshot()
	b.Blue.Activity.Queued = 1
	r.SetObservation(b)
	if j, err := store.Run(t.Context(), q, r); err != nil || j.Phase != Draining {
		t.Fatal(j, err)
	}
	next, err := Open(store.dir)
	if err != nil {
		t.Fatal(err)
	}
	b = r.Snapshot()
	b.Blue.Activity.Queued = 0
	r.SetObservation(b)
	if j, err := next.CheckDrain(t.Context(), q.ID, r); !errors.Is(err, ErrPhase) || j.Phase != Paused {
		t.Fatal(j, err)
	}
	wantActions(t, r, Prepare, Promote)
}
