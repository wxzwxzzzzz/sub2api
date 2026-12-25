package rollout

import (
	"context"
	"crypto/rand"
	"sync"
)

// Rehearsal models a fixed internal ingress. It cannot start processes,
// change network routes or interact with an actual database.
type Rehearsal struct {
	mu             sync.Mutex
	state          Observation
	candidateReady bool
	actions        []Action
}

// NewRehearsal takes a synthetic observation and the simulated result of
// candidate startup. No gate defaults to passing.
func NewRehearsal(initial Observation, candidateReady bool) *Rehearsal {
	// A fresh pair never inherits completion evidence from another run.
	initial.instance = rand.Text()
	initial.retired = retirement{}
	return &Rehearsal{state: initial, candidateReady: candidateReady}
}

func (r *Rehearsal) Snapshot() Observation {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.state
}

// SetObservation supplies the next simulated observation, e.g. old SSE
// handlers have now finished. It never initiates a state transition.
func (r *Rehearsal) SetObservation(s Observation) {
	r.mu.Lock()
	defer r.mu.Unlock()
	s.instance = r.state.instance
	s.retired = r.state.retired
	r.state = s
}

func (r *Rehearsal) Actions() []Action {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]Action(nil), r.actions...)
}

func (r *Rehearsal) observe(ctx context.Context) (Observation, error) {
	return r.Snapshot(), ctx.Err()
}

func (r *Rehearsal) apply(ctx context.Context, q Request, a Action, expected Observation) (bool, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	s := &r.state
	if ctx.Err() != nil || *s != expected || s.WriterEpoch == 0 || s.Gates.reason() != "" || s.Blue.Image != q.Current {
		return false, ErrUnconfirmed
	}
	if a != Prepare && s.Green.Image != q.Candidate {
		return false, ErrUnconfirmed
	}
	switch a {
	case Prepare:
		if !s.Blue.Ready || !s.Blue.Admitting || s.Green != (Slot{}) {
			return false, nil
		}
		s.retired = retirement{}
		s.Green = Slot{Image: q.Candidate, Ready: r.candidateReady, Activity: Activity{Known: true}}
	case Promote:
		if !s.Blue.Admitting || s.Green.Admitting || !s.Green.Ready || !s.Green.Activity.idle() {
			return false, nil
		}
		s.Blue.Admitting, s.Green.Admitting = false, true
	case Revert:
		if s.Blue.Admitting || !s.Green.Admitting || !s.Blue.Ready {
			return false, nil
		}
		s.Blue.Admitting, s.Green.Admitting = true, false
	case RetireBlue:
		if s.Blue.Admitting || !s.Blue.Activity.idle() || !s.Green.Admitting || !s.Green.Ready {
			return false, nil
		}
		s.Blue = Slot{}
	case RetireGreen:
		if s.Green.Admitting || !s.Green.Activity.idle() || !s.Blue.Admitting || !s.Blue.Ready {
			return false, nil
		}
		s.Green = Slot{}
	default:
		return false, nil
	}
	if a == RetireBlue || a == RetireGreen {
		s.retired = retirement{Plan: q, Action: a, Epoch: s.WriterEpoch}
	}
	r.actions = append(r.actions, a)
	return true, nil
}
