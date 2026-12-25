package rollout

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

const (
	stateFile = "rollouts.json"
	maxState  = 8 << 20
	// Bound one complete job, including current/candidate versions, a
	// retirement intent, all counters, and an interruption or terminal reason.
	// One mutable job per store: pause and recovery replace the same record.
	jobBudget = 2048
)

// ErrJournalFull leaves the existing ID ledger untouched.
var ErrJournalFull = fmt.Errorf("%w: insufficient journal capacity", ErrState)

type history struct {
	Format int   `json:"format"`
	Jobs   []Job `json:"jobs"`
}

// Store is local to one deployment. Its private directory is supplied by
// the operator, never via an HTTP request. Create is only for first use.
type Store struct{ dir string }

func directory(path string) (*os.Root, error) {
	prior, err := os.Lstat(path)
	if err != nil || !prior.IsDir() || !private(prior, true) {
		return nil, ErrState
	}
	root, err := os.OpenRoot(path)
	if err != nil {
		return nil, ErrState
	}
	info, err := root.Stat(".")
	if err != nil || !os.SameFile(prior, info) || !private(info, true) {
		_ = root.Close()
		return nil, ErrState
	}
	return root, nil
}

// Create refuses to initialize an existing directory. Losing a journal must
// never silently reset the request-ID ledger.
func Create(dir string) (*Store, error) {
	full, err := filepath.Abs(dir)
	if err != nil || os.Mkdir(full, 0o700) != nil {
		return nil, ErrState
	}
	parent, err := os.Open(filepath.Dir(full))
	if err != nil {
		return nil, ErrState
	}
	defer parent.Close()
	if parent.Sync() != nil {
		return nil, ErrState
	}
	s := &Store{dir: full}
	if err = s.exclusive(func(root *os.Root, fd *os.File) error {
		return persist(root, fd, history{Format: 1, Jobs: []Job{}})
	}); err != nil {
		return nil, err
	}
	return s, nil
}

// Open recovers interrupted operations by blocking all mutations except
// explicit reconciliation. It never instantiates or invokes an adapter.
func Open(dir string) (*Store, error) {
	full, err := filepath.Abs(dir)
	if err != nil {
		return nil, ErrState
	}
	s := &Store{dir: full}
	err = s.exclusive(func(root *os.Root, fd *os.File) error {
		h, err := load(root)
		if err != nil || len(h.Jobs) == 0 {
			return err
		}
		last := &h.Jobs[len(h.Jobs)-1]
		if last.Terminal() || last.Phase == Paused {
			return nil
		}
		op := operation{job: *last, save: func(j Job) error {
			*last = j
			return persist(root, fd, h)
		}}
		return op.record(Paused, last.Pending, Interrupted)
	})
	if err != nil {
		return nil, err
	}
	return s, nil
}

func (s *Store) exclusive(fn func(*os.Root, *os.File) error) error {
	root, err := directory(s.dir)
	if err != nil {
		return err
	}
	defer root.Close()
	// Lock the stable directory inode, not the replaced snapshot.
	fd, err := root.Open(".")
	if err != nil {
		return ErrState
	}
	defer fd.Close()
	if err = tryLock(fd); err != nil {
		return err
	}
	return fn(root, fd)
}

func load(root *os.Root) (history, error) {
	var h history
	info, err := root.Lstat(stateFile)
	if err != nil || !info.Mode().IsRegular() || !private(info, false) || info.Size() > maxState {
		return h, ErrState
	}
	f, err := root.Open(stateFile)
	if err != nil {
		return h, ErrState
	}
	defer f.Close()
	current, err := f.Stat()
	if err != nil || !os.SameFile(info, current) {
		return h, ErrState
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxState+1))
	if err != nil || len(raw) > maxState || json.Unmarshal(raw, &h) != nil || h.Format != 1 || h.Jobs == nil {
		return h, ErrState
	}
	// Only accept the canonical representation produced by this version.
	encoded, err := json.Marshal(h)
	if err != nil || !bytes.Equal(raw, encoded) {
		return h, ErrState
	}
	ids := make(map[string]bool, len(h.Jobs))
	for i, j := range h.Jobs {
		if !j.valid() || ids[j.Request.ID] || (i < len(h.Jobs)-1 && !j.Terminal()) {
			return h, ErrState
		}
		ids[j.Request.ID] = true
	}
	return h, nil
}

func (j Job) valid() bool {
	if !j.Request.Valid() || j.UpdatedAt.IsZero() || (j.Instance != "" && !idPattern.MatchString(j.Instance)) {
		return false
	}
	if j.Active != (Image{}) && j.Active != j.Request.Current && j.Active != j.Request.Candidate {
		return false
	}
	switch j.Reason {
	case "", Unobserved, Interrupted, Drift, NoCapacity, UnsafeSchema, UnsafeWriter, UnsafeRollback, NotReady, Waiting, Rejected, Reconciled:
	default:
		return false
	}
	if j.Phase != Paused && j.Phase != Checking && j.WriterEpoch == 0 {
		return false
	}
	switch j.Phase {
	case Preparing:
		return j.Pending == Prepare && j.Active == j.Request.Current
	case Switching:
		return j.Pending == Promote && j.Active == j.Request.Current
	case Reverting:
		return j.Pending == Revert && j.Active == j.Request.Candidate
	case Retiring:
		return j.Remaining.idle() && ((j.Pending == RetireBlue && j.Active == j.Request.Candidate) || (j.Pending == RetireGreen && j.Active == j.Request.Current))
	case Paused:
		return j.Pending == "" || j.Pending == Prepare || j.Pending == Promote || j.Pending == Revert ||
			j.Pending == RetireBlue || j.Pending == RetireGreen
	case Draining:
		return j.Pending == "" && j.Reason == Waiting && j.Active != (Image{}) && j.Remaining.reliable() && !j.Remaining.idle()
	case Succeeded:
		return j.Pending == "" && j.Active == j.Request.Candidate && j.Remaining.idle()
	case Failed, RolledBack:
		return j.Pending == "" && j.Active == j.Request.Current
	case Checking, Verifying, Blocked:
		return j.Pending == ""
	}
	return false
}

func persist(root *os.Root, dir *os.File, h history) error {
	raw, err := json.Marshal(h)
	if err != nil || len(raw) > maxState {
		return ErrState
	}
	if len(h.Jobs) > 0 {
		latest := h.Jobs[len(h.Jobs)-1]
		current, err := json.Marshal(latest)
		if err != nil || len(current) > jobBudget {
			return ErrState
		}
		// Check before even writing Checking, and again on every intent.
		// Never evict old request IDs to make an action fit.
		if !latest.Terminal() && latest.Phase != Paused && len(raw)-len(current)+jobBudget > maxState {
			return ErrJournalFull
		}
	}
	const tmp = ".rollouts.next"
	// Only a previous interrupted write can leave this file. Never follow
	// links, and refuse an unexpected object instead of deleting it.
	if info, err := root.Lstat(tmp); err == nil {
		if !info.Mode().IsRegular() || !private(info, false) || root.Remove(tmp) != nil {
			return ErrState
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return ErrState
	}
	f, err := root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return ErrState
	}
	n, writeErr := f.Write(raw)
	syncErr := f.Sync()
	closeErr := f.Close()
	if writeErr != nil || n != len(raw) || syncErr != nil || closeErr != nil {
		return ErrState
	}
	if root.Rename(tmp, stateFile) != nil || dir.Sync() != nil {
		return ErrState
	}
	return nil
}

// Status is a read-only snapshot. An empty ID selects the latest job.
// A read does not recover, advance, restart, or lock the running operation.
func (s *Store) Status(id string) (Job, error) {
	return ReadStatus(s.dir, id)
}

// ReadStatus is the only entry a local read-only consumer needs. It never
// runs Open's interruption handling, initializes a directory, or saves state.
func ReadStatus(dir, id string) (Job, error) {
	if dir == "" {
		return Job{}, ErrState
	}
	root, err := directory(dir)
	if err != nil {
		return Job{}, err
	}
	defer root.Close()
	h, err := load(root)
	if err != nil {
		return Job{}, err
	}
	for i := len(h.Jobs) - 1; i >= 0; i-- {
		if id == "" || h.Jobs[i].Request.ID == id {
			return h.Jobs[i], nil
		}
	}
	return Job{}, ErrNotFound
}

type intent int

const (
	start intent = iota
	recheck
	reconcile
)

// Run accepts a validated request exactly once. A repeated request only
// reads the stored job, even if it is still draining.
func (s *Store) Run(ctx context.Context, q Request, sim *Rehearsal) (Job, error) {
	if !q.Valid() || sim == nil {
		return Job{}, ErrInvalid
	}
	j, err := s.execute(ctx, start, q, sim)
	if errors.Is(err, ErrBusy) {
		// A simultaneous duplicate may arrive while the first call is in
		// its adapter. Never queue a second action behind the file lock.
		if prior, readErr := s.Status(q.ID); readErr == nil {
			if prior.Request != q {
				return Job{}, ErrConflict
			}
			return prior, nil
		}
	}
	return j, err
}

// CheckDrain takes a fresh sample of a previously confirmed switch. It
// never starts a second attempt or uses an elapsed timeout as a drain gate.
func (s *Store) CheckDrain(ctx context.Context, id string, sim *Rehearsal) (Job, error) {
	if !idPattern.MatchString(id) || sim == nil {
		return Job{}, ErrInvalid
	}
	return s.execute(ctx, recheck, Request{ID: id}, sim)
}

// Reconcile only observes. It can close a paused job when the deployment
// is confirmed to have a single healthy, approved remaining slot.
func (s *Store) Reconcile(ctx context.Context, id string, sim *Rehearsal) (Job, error) {
	if !idPattern.MatchString(id) || sim == nil {
		return Job{}, ErrInvalid
	}
	return s.execute(ctx, reconcile, Request{ID: id}, sim)
}

func (s *Store) execute(ctx context.Context, want intent, q Request, d adapter) (Job, error) {
	var result Job
	err := s.exclusive(func(root *os.Root, dir *os.File) error {
		h, err := load(root)
		if err != nil {
			return err
		}
		for _, j := range h.Jobs {
			if j.Request.ID != q.ID {
				continue
			}
			if want == start {
				if j.Request != q {
					return ErrConflict
				}
				result = j
				return nil
			}
			result = j
			break
		}
		if want == start {
			if len(h.Jobs) > 0 {
				last := h.Jobs[len(h.Jobs)-1]
				if last.Phase == Paused {
					return ErrUnconfirmed
				}
				if !last.Terminal() {
					return ErrBusy
				}
			}
			if ctx.Err() != nil {
				return ctx.Err()
			}
			h.Jobs = append(h.Jobs, Job{Request: q})
		} else if result.Request.ID == "" {
			return ErrNotFound
		}
		index := len(h.Jobs) - 1
		if h.Jobs[index].Request.ID != q.ID {
			return ErrPhase
		}
		op := operation{ctx: ctx, driver: d, job: h.Jobs[index]}
		op.save = func(j Job) error {
			if !j.valid() {
				return ErrState
			}
			h.Jobs[index] = j
			if err := persist(root, dir, h); err != nil {
				return err
			}
			result = j
			return nil
		}
		switch want {
		case start:
			if err := op.record(Checking, "", ""); err != nil {
				return err
			}
			return op.begin()
		case recheck:
			if op.job.Phase != Draining {
				return ErrPhase
			}
			return op.drain(op.job.Active == op.job.Request.Current)
		case reconcile:
			return op.reconcile()
		}
		return ErrPhase
	})
	return result, err
}
