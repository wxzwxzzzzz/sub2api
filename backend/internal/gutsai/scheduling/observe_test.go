package scheduling

import (
	"encoding/json"
	"math"
	"slices"
	"sync"
	"testing"
)

func TestV4TemplatesUseOnlyTheWinningAttempt(t *testing.T) {
	order := []Candidate{
		{true, 0, 1}, // Already failed to acquire.
		{true, .48, .75},
		{true, .49, .99}, // Faster, but busier.
		{false, 0, 1},
		{true, .47, .90},
		{true, .41, .77},
	}
	before := slices.Clone(order)
	want := Comparison{
		Actual:  Fallback,
		Stable:  Advice{4, LowerLatency},
		Dynamic: Advice{5, LowerPressure},
	}
	if got := Compare(order, 1); got != want {
		t.Fatalf("got %+v, want %+v", got, want)
	}
	if !slices.Equal(order, before) {
		t.Fatal("comparison changed upstream ordering")
	}
}

func TestV4IncompleteObservationsAndTies(t *testing.T) {
	picked := Candidate{true, .25, .8}
	for _, bad := range []Candidate{
		{}, {false, .10, .97}, {true, math.NaN(), .91}, {true, -.1, .91}, {true, 1, .91},
		{true, .1, 0}, {true, .1, math.Inf(1)}, {true, .1, math.NaN()},
	} {
		if got := Compare([]Candidate{bad, picked}, 0); got.Actual != Unassessed {
			t.Fatalf("assessed invalid winner: %+v", got)
		}
		got := Compare([]Candidate{picked, bad, picked}, 0)
		if got.Actual != FirstChoice || got.Stable != (Advice{0, Retain}) || got.Dynamic != (Advice{0, Retain}) {
			t.Fatalf("invalid or tied peer displaced selection: %+v", got)
		}
	}
	for _, idx := range []int{-1, 1} {
		if Compare([]Candidate{picked}, idx).Actual != Unassessed {
			t.Fatal("out-of-range selection")
		}
	}
	if Compare(nil, 0).Actual != Unassessed || Compare(slices.Repeat([]Candidate{picked}, MaxCandidates+1), 0).Actual != Unassessed {
		t.Fatal("invalid pool accepted")
	}
}

func TestV4SwitchCountsSelectionsOnce(t *testing.T) {
	changed := Compare([]Candidate{{true, .45, .60}, {true, .42, .91}}, 0)
	kept := Compare([]Candidate{{true, .3, .96}, {true, .34, .95}}, 0)
	before := Snapshot()
	for _, disabled := range []string{"", "0", "true", "01", " 1"} {
		t.Setenv(Env, disabled)
		if NewObserver() != nil {
			t.Fatalf("invalid opt-in %q", disabled)
		}
		got := Snapshot()
		if got.Enabled || got.Evaluated != before.Evaluated || got.Changed != before.Changed {
			t.Fatal("observation requires exact opt-in")
		}
	}
	t.Setenv(Env, "1")
	observe := NewObserver()
	if observe == nil {
		t.Fatal("explicit opt-in disabled")
	}
	observe(Compare(nil, 0))
	var wg sync.WaitGroup
	for range 16 {
		wg.Go(func() {
			observe(changed)
			observe(kept)
			if got := Snapshot(); got.Changed > got.Evaluated {
				t.Errorf("inconsistent counters: %+v", got)
			}
		})
	}
	wg.Wait()
	got := Snapshot()
	if !got.Enabled || got.Evaluated-before.Evaluated != 32 || got.Changed-before.Changed != 16 {
		t.Fatalf("counts per approved decision: %+v -> %+v", before, got)
	}
	data, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	var fields map[string]any
	if err = json.Unmarshal(data, &fields); err != nil {
		t.Fatal(err)
	}
	if len(fields) != 3 || fields["enabled"] != true || fields["evaluated"] != float64(got.Evaluated) || fields["changed"] != float64(got.Changed) {
		t.Fatalf("unexpected public fields: %s", data)
	}
}
