// Command gutsai-rehearsal runs a synthetic two-slot rollout. It intentionally
// has no image, endpoint, secret, shell, or production-adapter flags.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/rollout"
)

const storeName = "gutsai-rehearsal-v1"

const usage = "gutsai-rehearsal run -state-dir DIR [-scenario success|rollback|not-ready] [-id ID]\n" +
	"gutsai-rehearsal status -state-dir DIR [-id ID]"

var errUsage = errors.New("invalid rehearsal arguments")

// These are labels for fixture data. They never refer to an image registry.
func synthetic(version string) rollout.Image {
	sum := sha256.Sum256([]byte("synthetic-core-manifest/" + version))
	return rollout.Image{Version: version, Digest: fmt.Sprintf("sha256:%x", sum)}
}

func plan(scenario, id string) (rollout.Request, error) {
	switch scenario {
	case "success", "rollback", "not-ready":
	default:
		return rollout.Request{}, errUsage
	}
	if id == "" {
		id = "demo-" + scenario
	}
	next := synthetic("demo-v2-" + scenario)
	q := rollout.Request{
		ID: id, Current: synthetic("demo-v1"), Candidate: next, ApprovedDigest: next.Digest,
	}
	if !q.Valid() {
		return rollout.Request{}, errUsage
	}
	return q, nil
}

func fixtureName(q rollout.Request) (string, error) {
	for _, name := range []string{"success", "rollback", "not-ready"} {
		expected, err := plan(name, q.ID)
		if err == nil && q == expected {
			return name, nil
		}
	}
	return "", rollout.ErrState
}

func simulation(q rollout.Request, ready bool) *rollout.Rehearsal {
	return rollout.NewRehearsal(rollout.Observation{
		Blue: rollout.Slot{
			Image: q.Current, Ready: true, Admitting: true,
			Activity: rollout.Activity{Known: true, SSE: 1},
		},
		Gates: rollout.Gates{
			StableIngress: true, ResourcesOK: true, BackupVerified: true,
			NoPendingMigrations: true, SchemaCompatible: true, SingleWriter: true, RollbackSafe: true,
		},
		WriterEpoch: 1,
	}, ready)
}

type sample struct {
	State         rollout.Phase    `json:"state"`
	Reason        rollout.Reason   `json:"reason"`
	LastConfirmed string           `json:"last_confirmed_version"`
	Remaining     rollout.Activity `json:"remaining"`
}

func project(j rollout.Job) sample {
	return sample{j.Phase, j.Reason, j.Active.Version, j.Remaining}
}

// Output is a read model. The Go store, private paths and driver inputs
// are never serialized into a browser-facing response.
type report struct {
	sample
	Mode      string         `json:"mode"`
	Enabled   bool           `json:"enabled"`
	Scenario  string         `json:"scenario"`
	RequestID string         `json:"request_id"`
	Current   string         `json:"current_version"`
	Candidate string         `json:"candidate_version"`
	Terminal  bool           `json:"terminal"`
	Pending   rollout.Action `json:"pending,omitempty"`
	UpdatedAt time.Time      `json:"updated_at"`
	Steps     []sample       `json:"steps,omitempty"`
}

func result(j rollout.Job, steps []sample) (report, error) {
	name, err := fixtureName(j.Request)
	if err != nil {
		return report{}, err
	}
	return report{
		sample: project(j), Mode: "rehearsal", Enabled: false, Scenario: name, RequestID: j.Request.ID,
		Current: j.Request.Current.Version, Candidate: j.Request.Candidate.Version,
		Terminal: j.Terminal(), Pending: j.Pending, UpdatedAt: j.UpdatedAt, Steps: steps,
	}, nil
}

func run(ctx context.Context, parent, scenario, id string) (report, error) {
	q, err := plan(scenario, id)
	if err != nil {
		return report{}, err
	}
	// Validate the plan before creating any directory.
	if err := os.Mkdir(parent, 0700); err != nil && !errors.Is(err, os.ErrExist) {
		return report{}, rollout.ErrState
	}
	parentInfo, statErr := os.Lstat(parent)
	if statErr != nil || !parentInfo.IsDir() {
		return report{}, rollout.ErrState
	}
	dir := filepath.Join(parent, storeName)
	var store *rollout.Store
	if _, err = os.Lstat(dir); errors.Is(err, os.ErrNotExist) {
		store, err = rollout.Create(dir)
	} else if err == nil {
		// Do not let a second invocation turn another process's pending
		// drain into a restart. Existing jobs are only observed here.
		last, readErr := rollout.ReadStatus(dir, "")
		if readErr != nil && !errors.Is(readErr, rollout.ErrNotFound) {
			return report{}, readErr
		}
		if readErr == nil {
			if _, err = fixtureName(last.Request); err != nil {
				return report{}, err
			}
			if prior, e := rollout.ReadStatus(dir, q.ID); e == nil {
				if prior.Request != q {
					return report{}, rollout.ErrConflict
				}
				return result(prior, nil)
			} else if !errors.Is(e, rollout.ErrNotFound) {
				return report{}, e
			}
			if !last.Terminal() {
				return report{}, rollout.ErrUnconfirmed
			}
		}
		store, err = rollout.Open(dir)
	} else {
		return report{}, rollout.ErrState
	}
	if err != nil {
		return report{}, err
	}
	r := simulation(q, scenario != "not-ready")
	j, err := store.Run(ctx, q, r)
	if err != nil {
		return report{}, err
	}
	if len(r.Actions()) == 0 {
		return result(j, nil)
	}
	steps := []sample{project(j)}
	if scenario == "not-ready" {
		if j.Phase != rollout.Failed || j.Reason != rollout.NotReady || !r.Snapshot().Blue.Admitting {
			return report{}, rollout.ErrUnconfirmed
		}
		return result(j, steps)
	}
	if j.Phase != rollout.Draining || j.Remaining.SSE != 1 || j.Active != q.Candidate {
		return report{}, rollout.ErrUnconfirmed
	}
	observation := r.Snapshot()
	observation.Blue.Activity.SSE = 0
	want := rollout.Succeeded
	if scenario == "rollback" {
		// The new endpoint fails a subsequent readiness check. Its accepted
		// settlement still owns a lease while new work goes back to Blue.
		observation.Green.Ready = false
		observation.Green.Activity.Settling = 1
		r.SetObservation(observation)
		j, err = store.CheckDrain(ctx, q.ID, r)
		if err != nil {
			return report{}, err
		}
		if j.Phase != rollout.Draining || j.Remaining.Settling != 1 || j.Active != q.Current {
			return report{}, rollout.ErrUnconfirmed
		}
		steps = append(steps, project(j))
		observation = r.Snapshot()
		observation.Green.Activity.Settling = 0
		want = rollout.RolledBack
	}
	r.SetObservation(observation)
	j, err = store.CheckDrain(ctx, q.ID, r)
	if err != nil {
		return report{}, err
	}
	if j.Phase != want {
		return report{}, rollout.ErrUnconfirmed
	}
	return result(j, append(steps, project(j)))
}

func execute(ctx context.Context, args []string, w io.Writer) error {
	if len(args) == 0 || (args[0] != "run" && args[0] != "status") {
		return errUsage
	}
	fs := flag.NewFlagSet(args[0], flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	dir := fs.String("state-dir", "", "local rehearsal scratch directory")
	id := fs.String("id", "", "synthetic request ID")
	scenario := "success"
	if args[0] == "run" {
		fs.StringVar(&scenario, "scenario", scenario, "synthetic scenario")
	}
	if fs.Parse(args[1:]) != nil || fs.NArg() != 0 || *dir == "" {
		return errUsage
	}
	// Only a dedicated child is ever initialized. Never open a caller's
	// unscoped rollout store, even if the path happens to be its parent.
	state := filepath.Join(*dir, storeName)
	var data report
	var err error
	if args[0] == "status" {
		var j rollout.Job
		j, err = rollout.ReadStatus(state, *id)
		if err == nil {
			data, err = result(j, nil)
		}
	} else {
		data, err = run(ctx, *dir, scenario, *id)
	}
	if err != nil {
		return err
	}
	return json.NewEncoder(w).Encode(data)
}

func main() {
	if err := execute(context.Background(), os.Args[1:], os.Stdout); err != nil {
		if errors.Is(err, errUsage) {
			fmt.Fprintln(os.Stderr, usage)
			os.Exit(2)
		}
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
