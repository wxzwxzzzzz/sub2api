package accounting

import (
	"encoding/json"
	"reflect"
	"slices"
	"testing"
)

func observation(trace byte, ordinal uint32, u Usage) Record {
	return Record{Attempt: InternalAttempt([16]byte{trace}, ordinal), Usage: u}
}

func TestReconcileRetriesInGatewayOrder(t *testing.T) {
	a, b := snapshot(IncludesCache, 100), snapshot(ExcludesCache, 60)
	shift := b
	shift.CacheRead, shift.CacheWrite = Reported(25), Reported(15)
	gateway := []Record{observation(1, 1, a), observation(1, 2, a)}
	core := []Record{observation(1, 2, shift), observation(1, 1, b)}
	originalG, originalC := slices.Clone(gateway), slices.Clone(core)
	got, err := Reconcile(gateway, core)
	if err != nil {
		t.Fatal(err)
	}
	want := []Comparison{
		{
			GatewayIndex: 0, CoreIndex: 1, Status: Equal,
			InputDelta: tokens(0), OutputDelta: tokens(0), ReadDelta: tokens(0),
			WriteDelta: tokens(0), TotalDelta: tokens(0), ComputeDelta: tokens(0),
		},
		{
			GatewayIndex: 1, CoreIndex: 0, Status: Different,
			InputDelta: tokens(0), OutputDelta: tokens(0), ReadDelta: tokens(-5),
			WriteDelta: tokens(5), TotalDelta: tokens(0), ComputeDelta: tokens(5),
		},
	}
	if !reflect.DeepEqual(got.Pairs, want) {
		t.Fatalf("unexpected pairs: %+v", got.Pairs)
	}
	if !slices.Equal(gateway, originalG) || !slices.Equal(core, originalC) {
		t.Fatal("reconciliation mutated caller data")
	}
}

func TestNoGuessingOrDuplicateJoins(t *testing.T) {
	u := snapshot(IncludesCache, 100)
	var untrusted Record
	// An external payload cannot opt into joining, even with plausible fields.
	if err := json.Unmarshal([]byte(`{"attempt":{"trace":[1],"ordinal":1}}`), &untrusted); err != nil {
		t.Fatal(err)
	}
	untrusted.Usage = u
	gateway := []Record{
		untrusted, observation(0, 1, u), observation(1, 0, u),
		observation(2, 1, u), observation(2, 1, u), observation(3, 1, u),
		observation(4, 1, u), observation(5, 1, u), observation(6, 1, u),
	}
	core := []Record{
		untrusted, observation(0, 1, u), observation(1, 0, u),
		observation(2, 1, u), observation(3, 1, u), observation(3, 1, u),
		observation(4, 2, u), observation(7, 1, u), observation(6, 1, u),
	}
	got, err := Reconcile(gateway, core)
	if err != nil {
		t.Fatal(err)
	}
	paired, err := Aggregate([]Usage{u})
	if err != nil {
		t.Fatal(err)
	}
	want := Side{Unkeyed: 3, Ambiguous: 3, OnlyHere: 2, Paired: paired}
	if !reflect.DeepEqual(got.Gateway, want) || !reflect.DeepEqual(got.Core, want) ||
		len(got.Pairs) != 1 || got.Pairs[0].GatewayIndex != 8 || got.Pairs[0].CoreIndex != 8 {
		t.Fatalf("unproven or repeated join: %+v", got)
	}
}

func TestIncompleteEvidenceCannotConfirmAgreement(t *testing.T) {
	a := snapshot(IncludesCache, 100)
	a.CacheWrite = Reported(0)
	missing, guessed, lost, different := a, a, a, a
	missing.CacheWrite = Count{}
	guessed.CacheWrite = Estimated(0)
	lost.MissingFinal = true
	lost.Output = Estimated(15)
	different.Output = Reported(12)
	gateway := []Record{observation(1, 1, a), observation(1, 2, a), observation(1, 3, lost), observation(1, 4, missing)}
	core := []Record{observation(1, 1, missing), observation(1, 2, guessed), observation(1, 3, a), observation(1, 4, different)}
	got, err := Reconcile(gateway, core)
	if err != nil || len(got.Pairs) != 4 {
		t.Fatalf("unexpected result: %+v, %v", got, err)
	}
	for _, p := range got.Pairs[:2] {
		if p.Status != Incomplete || p.WriteDelta != nil || p.TotalDelta == nil || *p.TotalDelta != 0 {
			t.Fatalf("missing/estimated write treated as confirmed: %+v", p)
		}
	}
	if got.Pairs[2] != (Comparison{GatewayIndex: 2, CoreIndex: 2, Status: MissingFinal, GatewayMissingFinal: true}) ||
		got.Gateway.Paired.Output.Estimated != 1 || got.Gateway.Paired.Total.MissingFinal != 1 ||
		got.Core.Paired.Total.Reported != 4 {
		t.Fatalf("lost frame incorrectly reconciled: %+v", got)
	}
	if p := got.Pairs[3]; p.Status != Different || p.WriteDelta != nil || p.OutputDelta == nil || *p.OutputDelta != -3 {
		t.Fatalf("known difference masked by missing counter: %+v", p)
	}
}

func TestReconcileRejectsInvalidPairWithoutPartialResults(t *testing.T) {
	valid := observation(1, 1, snapshot(IncludesCache, 100))
	invalid := observation(1, 1, Usage{Output: Reported(-1)})
	for _, rows := range [][2]Record{{valid, invalid}, {invalid, valid}} {
		got, err := Reconcile(rows[:1], rows[1:])
		if err == nil || !reflect.DeepEqual(got, Report{}) {
			t.Fatalf("expected empty result and error, got %+v, %v", got, err)
		}
	}
}
