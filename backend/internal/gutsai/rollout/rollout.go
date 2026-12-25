// Package rollout models a single Core gateway rollout. Its only executable
// adapter is an in-memory rehearsal. It has no deployment or network privileges.
package rollout

import (
	"context"
	"errors"
	"regexp"
	"strings"
	"time"
)

var (
	ErrInvalid     = errors.New("rollout: invalid request or unapproved digest")
	ErrBusy        = errors.New("rollout: another operation owns the deployment")
	ErrConflict    = errors.New("rollout: request ID already bound to a different plan")
	ErrNotFound    = errors.New("rollout: no such operation")
	ErrPhase       = errors.New("rollout: operation cannot advance in this phase")
	ErrUnconfirmed = errors.New("rollout: outcome needs reconciliation")
	ErrState       = errors.New("rollout: invalid or unavailable private state")
)

var (
	digestPattern  = regexp.MustCompile(`^sha256:[a-f0-9]{64}$`)
	idPattern      = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`)
	versionPattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._+-]{0,95}$`)
)

type Image struct {
	Version string `json:"version"`
	Digest  string `json:"digest"`
}

// Request is immutable. ApprovedDigest comes from an independently reviewed
// manifest, never a latest lookup or a URL submitted by a browser.
type Request struct {
	ID             string `json:"id"`
	Current        Image  `json:"current"`
	Candidate      Image  `json:"candidate"`
	ApprovedDigest string `json:"approved_digest"`
}

// Valid checks the request shape and exact digest binding. It does not verify an external signature.
func (q Request) Valid() bool {
	return idPattern.MatchString(q.ID) && !strings.EqualFold(q.Current.Version, "latest") &&
		!strings.EqualFold(q.Candidate.Version, "latest") && versionPattern.MatchString(q.Current.Version) &&
		versionPattern.MatchString(q.Candidate.Version) && digestPattern.MatchString(q.Current.Digest) &&
		digestPattern.MatchString(q.Candidate.Digest) && q.Current.Digest != q.Candidate.Digest &&
		q.ApprovedDigest == q.Candidate.Digest
}

// Positive evidence is required. An unavailable counter is never a zero.
type Activity struct {
	Known    bool `json:"known"`
	HTTP     int  `json:"http"`
	SSE      int  `json:"sse"`
	WS       int  `json:"ws"`
	Queued   int  `json:"queued"`
	Settling int  `json:"settling"`
	Async    int  `json:"async"`
}

func (a Activity) reliable() bool {
	return a.Known && a.HTTP >= 0 && a.SSE >= 0 && a.WS >= 0 &&
		a.Queued >= 0 && a.Settling >= 0 && a.Async >= 0
}

func (a Activity) idle() bool { return a == (Activity{Known: true}) }

// A missing slot is the zero value. Readiness includes dependencies and
// scheduler coverage, separate from admission of new work at the router.
type Slot struct {
	Image     Image
	Ready     bool
	Admitting bool
	Activity  Activity
}

type Gates struct {
	StableIngress       bool
	ResourcesOK         bool
	BackupVerified      bool
	NoPendingMigrations bool
	SchemaCompatible    bool
	SingleWriter        bool
	RollbackSafe        bool
}

// Blue and Green denote the original and candidate of this particular
// request. WriterEpoch fences stale observations, even if roles flip back.
type Observation struct {
	// Only the adapter can attest the slot pair and completed retirement.
	instance    string
	retired     retirement
	Blue, Green Slot
	Gates       Gates
	WriterEpoch uint64
}

type retirement struct {
	Plan   Request
	Action Action
	Epoch  uint64
}

type Phase string

const (
	Checking   Phase = "checking"
	Preparing  Phase = "preparing"
	Switching  Phase = "switching"
	Verifying  Phase = "verifying"
	Draining   Phase = "draining"
	Reverting  Phase = "rolling_back"
	Retiring   Phase = "retiring"
	Blocked    Phase = "blocked"
	Failed     Phase = "failed"
	Succeeded  Phase = "succeeded"
	RolledBack Phase = "rolled_back"
	Paused     Phase = "paused"
)

type Action string

const (
	Prepare     Action = "prepare"
	Promote     Action = "promote"
	Revert      Action = "revert"
	RetireBlue  Action = "retire_blue"
	RetireGreen Action = "retire_green"
)

type Reason string

const (
	Unobserved     Reason = "unconfirmed"
	Interrupted    Reason = "interrupted"
	Drift          Reason = "identity_or_route_changed"
	NoCapacity     Reason = "resource_gate"
	UnsafeSchema   Reason = "migration_gate"
	UnsafeWriter   Reason = "writer_gate"
	UnsafeRollback Reason = "rollback_gate"
	NotReady       Reason = "not_ready"
	Waiting        Reason = "active_work"
	Rejected       Reason = "action_rejected"
	Reconciled     Reason = "reconciled"
)

// Job is also the on-disk record. Active is the last confirmed image, not
// a claim about the current destination when phase is paused.
type Job struct {
	Instance    string    `json:"instance,omitempty"`
	Request     Request   `json:"request"`
	Phase       Phase     `json:"phase"`
	Reason      Reason    `json:"reason,omitempty"`
	Pending     Action    `json:"pending,omitempty"`
	Active      Image     `json:"last_confirmed"`
	WriterEpoch uint64    `json:"writer_epoch"`
	Remaining   Activity  `json:"remaining"`
	UpdatedAt   time.Time `json:"updated_at"`
}

func (j Job) Terminal() bool {
	switch j.Phase {
	case Blocked, Failed, Succeeded, RolledBack:
		return true
	default:
		return false
	}
}

func (g Gates) reason() Reason {
	switch {
	case !g.StableIngress:
		return Drift
	case !g.SingleWriter:
		return UnsafeWriter
	case !g.ResourcesOK:
		return NoCapacity
	case !g.NoPendingMigrations || !g.SchemaCompatible:
		return UnsafeSchema
	case !g.BackupVerified || !g.RollbackSafe:
		return UnsafeRollback
	default:
		return ""
	}
}

// The observer and actuator are deliberately unexported. The actuator must
// atomically compare the supplied observation and recheck admission and work
// at the action boundary. An error always means unknown, never "try again".
type adapter interface {
	observe(context.Context) (Observation, error)
	apply(context.Context, Request, Action, Observation) (applied bool, err error)
}

type operation struct {
	ctx    context.Context
	driver adapter
	job    Job
	save   func(Job) error
}

func (o *operation) record(phase Phase, action Action, reason Reason) error {
	next := o.job
	next.Phase, next.Pending, next.Reason = phase, action, reason
	next.UpdatedAt = time.Now().UTC()
	if err := o.save(next); err != nil {
		return err
	}
	o.job = next
	return nil
}

func (o *operation) pause(reason Reason) error {
	if err := o.record(Paused, o.job.Pending, reason); err != nil {
		return err
	}
	return ErrUnconfirmed
}

func (o *operation) action(phase Phase, a Action, s Observation) (bool, error) {
	if err := o.ctx.Err(); err != nil {
		return false, o.pause(Unobserved)
	}
	if err := o.record(phase, a, ""); err != nil {
		return false, err
	}
	ok, err := o.driver.apply(o.ctx, o.job.Request, a, s)
	if err != nil {
		return false, o.pause(Unobserved)
	}
	// Retain a retirement intent until the post-action observation also
	// confirms its receipt. A lost observation is not a failed retirement.
	if !ok || phase != Retiring {
		o.job.Pending = ""
	}
	return ok, nil
}

func (o *operation) inspect() (Observation, error) {
	s, err := o.driver.observe(o.ctx)
	if err != nil || s.WriterEpoch == 0 || s.instance == "" {
		return s, o.pause(Unobserved)
	}
	if o.job.WriterEpoch != 0 && s.WriterEpoch != o.job.WriterEpoch {
		return s, o.pause(UnsafeWriter)
	}
	if o.job.Instance != "" && o.job.Instance != s.instance {
		return s, o.pause(Drift)
	}
	o.job.WriterEpoch = s.WriterEpoch
	o.job.Instance = s.instance
	return s, nil
}

func (o *operation) begin() error {
	q := o.job.Request
	s, err := o.inspect()
	if err != nil {
		return err
	}
	if s.Blue.Image != q.Current || !s.Blue.Admitting || s.Green != (Slot{}) {
		return o.record(Blocked, "", Drift)
	}
	o.job.Active = q.Current
	if !s.Blue.Ready {
		return o.record(Blocked, "", NotReady)
	}
	if r := s.Gates.reason(); r != "" {
		return o.record(Blocked, "", r)
	}
	if !s.Blue.Activity.reliable() {
		return o.record(Blocked, "", Unobserved)
	}
	ok, err := o.action(Preparing, Prepare, s)
	if err != nil {
		return err
	}
	if !ok {
		return o.record(Failed, "", Rejected)
	}
	s, err = o.inspect()
	if err != nil {
		return err
	}
	if s.Blue.Image != q.Current || !s.Blue.Admitting || s.Green.Image != q.Candidate || s.Green.Admitting {
		return o.pause(Drift)
	}
	if !s.Blue.Activity.reliable() || !s.Green.Activity.idle() {
		return o.pause(Unobserved)
	}
	if r := s.Gates.reason(); r != "" {
		return o.pause(r)
	}
	if !s.Blue.Ready {
		return o.pause(NotReady)
	}
	if !s.Green.Ready {
		return o.record(Failed, "", NotReady)
	}
	ok, err = o.action(Switching, Promote, s)
	if err != nil {
		return err
	}
	if !ok {
		return o.record(Failed, "", Rejected)
	}
	if err = o.record(Verifying, "", ""); err != nil {
		return err
	}
	return o.drain(false)
}

// drain performs a single observation per call. A busy slot stays alive;
// neither elapsed time nor an unknown count is permission to retire it.
func (o *operation) drain(back bool) error {
	s, err := o.inspect()
	if err != nil {
		return err
	}
	q := o.job.Request
	if s.Blue.Image != q.Current || s.Green.Image != q.Candidate ||
		s.Blue.Admitting != back || s.Green.Admitting == back {
		return o.pause(Drift)
	}
	active, old, action, end := s.Green, s.Blue, RetireBlue, Succeeded
	if back {
		active, old, action, end = s.Blue, s.Green, RetireGreen, RolledBack
	}
	o.job.Active = active.Image
	o.job.Remaining = old.Activity
	if r := s.Gates.reason(); r != "" {
		return o.pause(r)
	}
	if !old.Activity.reliable() || !active.Activity.reliable() {
		return o.pause(Unobserved)
	}
	if !active.Ready {
		if back || !s.Blue.Ready {
			return o.pause(NotReady)
		}
		ok, err := o.action(Reverting, Revert, s)
		if err != nil {
			return err
		}
		if !ok {
			return o.pause(Rejected)
		}
		return o.drain(true)
	}
	if !old.Activity.idle() {
		return o.record(Draining, "", Waiting)
	}
	ok, err := o.action(Retiring, action, s)
	if err != nil {
		return err
	}
	if !ok {
		return o.pause(Rejected)
	}
	final, err := o.inspect()
	if err != nil {
		return err
	}
	if !o.job.retirementConfirmed(final, back) {
		return o.pause(Unobserved)
	}
	return o.record(end, "", "")
}

// A digest in the wrong slot does not prove recovery of the intended route.
func confirmed(s Observation, q Request, back bool) bool {
	active, standby, expected := s.Green, s.Blue, q.Candidate
	if back {
		active, standby, expected = s.Blue, s.Green, q.Current
	}
	return s.Gates.reason() == "" && s.WriterEpoch != 0 && active.Image == expected &&
		active.Admitting && active.Ready && active.Activity.reliable() && standby == (Slot{})
}

// The missing slot could have crashed while processing a stream. A healthy
// survivor is not evidence of the other slot's drain. Bind the write-ahead
// intent and the adapter's independent retirement receipt to the same plan.
func (j Job) retirementConfirmed(s Observation, back bool) bool {
	action, active := RetireBlue, j.Request.Candidate
	if back {
		action, active = RetireGreen, j.Request.Current
	}
	return j.WriterEpoch != 0 && j.WriterEpoch == s.WriterEpoch && j.Instance != "" && j.Instance == s.instance &&
		j.Active == active && j.Pending == action && j.Remaining.idle() &&
		s.retired == (retirement{Plan: j.Request, Action: action, Epoch: j.WriterEpoch}) &&
		confirmed(s, j.Request, back)
}

func (o *operation) reconcile() error {
	j := o.job
	if j.Phase != Paused {
		return ErrPhase
	}
	if j.WriterEpoch == 0 || j.Instance == "" {
		return ErrUnconfirmed
	}
	s, err := o.driver.observe(o.ctx)
	if err != nil || s.WriterEpoch != j.WriterEpoch || s.instance != j.Instance {
		return ErrUnconfirmed
	}
	switch {
	case j.retirementConfirmed(s, false):
		return o.record(Succeeded, "", Reconciled)
	case j.retirementConfirmed(s, true):
		return o.record(RolledBack, "", Reconciled)
	case j.Pending == Prepare && j.Active == j.Request.Current && confirmed(s, j.Request, true):
		// No promotion was issued and the original is still the only slot.
		return o.record(Failed, "", Reconciled)
	default:
		return ErrUnconfirmed
	}
}
