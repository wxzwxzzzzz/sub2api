//go:build linux || darwin

package rollout

import (
	"context"
	"errors"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func fixture(t *testing.T) (*Store, Request, *Rehearsal) {
	t.Helper()
	s, err := Create(filepath.Join(t.TempDir(), "state"))
	if err != nil {
		t.Fatal(err)
	}
	q := Request{
		ID:        "upgrade-1",
		Current:   Image{Version: "v1.0.0", Digest: "sha256:" + strings.Repeat("a", 64)},
		Candidate: Image{Version: "v1.0.1", Digest: "sha256:" + strings.Repeat("b", 64)},
	}
	q.ApprovedDigest = q.Candidate.Digest
	obs := Observation{
		Blue:        Slot{Image: q.Current, Ready: true, Admitting: true, Activity: Activity{Known: true}},
		Gates:       Gates{StableIngress: true, ResourcesOK: true, BackupVerified: true, NoPendingMigrations: true, SchemaCompatible: true, SingleWriter: true, RollbackSafe: true},
		WriterEpoch: 7,
	}
	return s, q, NewRehearsal(obs, true)
}

func wantActions(t *testing.T, sim *Rehearsal, want ...Action) {
	t.Helper()
	if !slices.Equal(sim.Actions(), want) {
		t.Fatalf("got %v, want %v", sim.Actions(), want)
	}
}

func TestRehearsalLifecycleAndDuplicate(t *testing.T) {
	s, q, r := fixture(t)
	if _, err := s.Status(""); !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
	a, err := s.Run(t.Context(), q, r)
	if err != nil || a.Phase != Succeeded || a.Active != q.Candidate || !a.Terminal() || a.Pending != "" {
		t.Fatal(a, err)
	}
	again, err := Open(s.dir)
	if err != nil {
		t.Fatal(err)
	}
	got, err := again.Run(t.Context(), q, r)
	if err != nil || got != a {
		t.Fatal(got, err)
	}
	other := q
	other.Candidate.Version = "v2"
	if _, err := again.Run(t.Context(), other, r); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	wantActions(t, r, Prepare, Promote, RetireBlue)
	if _, err := again.CheckDrain(t.Context(), q.ID, r); !errors.Is(err, ErrPhase) {
		t.Fatal(err)
	}
	if _, err := again.CheckDrain(t.Context(), "absent", r); !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
	other.ID = "upgrade-2"
	later, err := again.Run(t.Context(), other, r)
	if err != nil || later.Phase != Blocked || later.Reason != Drift {
		t.Fatal(later, err)
	}
	if first, err := again.Status(q.ID); err != nil || first != a {
		t.Fatal(first, err)
	}
	if last, err := ReadStatus(s.dir, ""); err != nil || last != later {
		t.Fatal(last, err)
	}
}

func TestInvalidPlanNeverPersists(t *testing.T) {
	s, q, r := fixture(t)
	for _, change := range []func(*Request){
		func(x *Request) { x.ID = "../job" },
		func(x *Request) { x.Current.Version = "" },
		func(x *Request) { x.ApprovedDigest = x.Current.Digest },
		func(x *Request) { x.Candidate.Digest = "latest"; x.ApprovedDigest = "latest" },
		func(x *Request) { x.Current.Digest = x.Candidate.Digest },
		func(x *Request) { x.Candidate.Version = "v1\n" },
		func(x *Request) { x.Candidate.Digest = x.Candidate.Digest[:69]; x.ApprovedDigest = x.Candidate.Digest },
	} {
		bad := q
		change(&bad)
		if _, err := s.Run(t.Context(), bad, r); !errors.Is(err, ErrInvalid) {
			t.Fatal(err)
		}
	}
	if _, err := s.Run(t.Context(), q, nil); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := s.Run(ctx, q, r); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	if _, err := s.Status(""); !errors.Is(err, ErrNotFound) {
		t.Fatal(err)
	}
	wantActions(t, r)
}

func TestPreflightAndCandidateGates(t *testing.T) {
	for _, tc := range []struct {
		name   string
		change func(*Observation)
		reason Reason
	}{
		{"ingress", func(s *Observation) { s.Gates.StableIngress = false }, Drift},
		{"version", func(s *Observation) { s.Blue.Image.Version = "v2" }, Drift},
		{"resource", func(s *Observation) { s.Gates.ResourcesOK = false }, NoCapacity},
		{"migration", func(s *Observation) { s.Gates.NoPendingMigrations = false }, UnsafeSchema},
		{"schema", func(s *Observation) { s.Gates.SchemaCompatible = false }, UnsafeSchema},
		{"writer", func(s *Observation) { s.Gates.SingleWriter = false }, UnsafeWriter},
		{"backup", func(s *Observation) { s.Gates.BackupVerified = false }, UnsafeRollback},
		{"rollback", func(s *Observation) { s.Gates.RollbackSafe = false }, UnsafeRollback},
		{"current unhealthy", func(s *Observation) { s.Blue.Ready = false }, NotReady},
		{"unknown counters", func(s *Observation) { s.Blue.Activity = Activity{} }, Unobserved},
		{"negative", func(s *Observation) { s.Blue.Activity.WS = -1 }, Unobserved},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, q, r := fixture(t)
			b := r.Snapshot()
			tc.change(&b)
			r.SetObservation(b)
			job, err := s.Run(t.Context(), q, r)
			if err != nil || job.Phase != Blocked || job.Reason != tc.reason {
				t.Fatal(job, err)
			}
			wantActions(t, r)
		})
	}
	s, q, r := fixture(t)
	r = NewRehearsal(r.Snapshot(), false)
	job, err := s.Run(t.Context(), q, r)
	if err != nil || job.Phase != Failed || job.Reason != NotReady || !r.Snapshot().Blue.Admitting || r.Snapshot().Green.Admitting {
		t.Fatal(job, err)
	}
	wantActions(t, r, Prepare)
}

func TestEveryOutstandingWorkClassBlocksRetirement(t *testing.T) {
	for name, active := range map[string]Activity{
		"http": {Known: true, HTTP: 1}, "sse": {Known: true, SSE: 1}, "ws": {Known: true, WS: 1},
		"queue": {Known: true, Queued: 1}, "settlement": {Known: true, Settling: 1}, "async": {Known: true, Async: 1},
	} {
		t.Run(name, func(t *testing.T) {
			s, q, r := fixture(t)
			b := r.Snapshot()
			b.Blue.Activity = active
			r.SetObservation(b)
			job, err := s.Run(t.Context(), q, r)
			if err != nil || job.Phase != Draining || job.Remaining != active || job.Active != q.Candidate {
				t.Fatal(job, err)
			}
			other := q
			other.ID = "other"
			if _, err := s.Run(t.Context(), other, r); !errors.Is(err, ErrBusy) {
				t.Fatal(err)
			}
			if duplicate, err := s.Run(t.Context(), q, r); err != nil || duplicate != job {
				t.Fatal(duplicate, err)
			}
			still, err := s.CheckDrain(t.Context(), q.ID, r)
			if err != nil || still.Phase != Draining {
				t.Fatal(still, err)
			}
			wantActions(t, r, Prepare, Promote)
			b = r.Snapshot()
			b.Blue.Activity = Activity{Known: true}
			b.Green.Activity.WS = 1
			r.SetObservation(b)
			job, err = s.CheckDrain(t.Context(), q.ID, r)
			if err != nil || job.Phase != Succeeded || r.Snapshot().Green.Activity.WS != 1 {
				t.Fatal(job, err)
			}
			wantActions(t, r, Prepare, Promote, RetireBlue)
		})
	}
}

func TestRollbackDoesNotDropNewWork(t *testing.T) {
	s, q, r := fixture(t)
	b := r.Snapshot()
	b.Blue.Activity.SSE = 1
	r.SetObservation(b)
	if _, err := s.Run(t.Context(), q, r); err != nil {
		t.Fatal(err)
	}
	b = r.Snapshot()
	b.Green.Ready = false
	b.Green.Activity.Settling = 1
	r.SetObservation(b)
	job, err := s.CheckDrain(t.Context(), q.ID, r)
	if err != nil || job.Phase != Draining || job.Active != q.Current || job.Remaining.Settling != 1 {
		t.Fatal(job, err)
	}
	wantActions(t, r, Prepare, Promote, Revert)
	b = r.Snapshot()
	b.Green.Activity.Settling = 0
	r.SetObservation(b)
	job, err = s.CheckDrain(t.Context(), q.ID, r)
	if err != nil || job.Phase != RolledBack || !r.Snapshot().Blue.Admitting || r.Snapshot().Blue.Activity.SSE != 1 {
		t.Fatal(job, err)
	}
	wantActions(t, r, Prepare, Promote, Revert, RetireGreen)
}

func TestUnsafeRollbackOrUnknownWorkPauses(t *testing.T) {
	for name, change := range map[string]func(*Observation){
		"writer epoch":    func(s *Observation) { s.WriterEpoch++ },
		"not safe":        func(s *Observation) { s.Gates.RollbackSafe = false },
		"both unhealthy":  func(s *Observation) { s.Blue.Ready = false },
		"incomplete":      func(s *Observation) { s.Blue.Activity.Known = false },
		"dual ingress":    func(s *Observation) { s.Blue.Admitting = true },
		"candidate drift": func(s *Observation) { s.Green.Image.Version = "v99" },
	} {
		t.Run(name, func(t *testing.T) {
			s, q, r := fixture(t)
			b := r.Snapshot()
			b.Blue.Activity.WS = 1
			r.SetObservation(b)
			if _, err := s.Run(t.Context(), q, r); err != nil {
				t.Fatal(err)
			}
			b = r.Snapshot()
			b.Green.Ready = false
			change(&b)
			r.SetObservation(b)
			job, err := s.CheckDrain(t.Context(), q.ID, r)
			if !errors.Is(err, ErrUnconfirmed) || job.Phase != Paused {
				t.Fatal(job, err)
			}
			wantActions(t, r, Prepare, Promote)
		})
	}
}

func TestConfirmationRequiresExpectedColor(t *testing.T) {
	_, q, r := fixture(t)
	s := r.Snapshot()
	if !confirmed(s, q, true) {
		t.Fatal("current not recognized")
	}
	s.Blue.Image = q.Candidate
	if confirmed(s, q, false) || confirmed(s, q, true) {
		t.Fatal("wrong slot accepted")
	}
	q.Candidate.Version = "latest"
	if q.Valid() {
		t.Fatal("floating target accepted")
	}
}
