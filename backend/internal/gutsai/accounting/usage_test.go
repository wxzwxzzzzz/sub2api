package accounting

import (
	"math"
	"reflect"
	"testing"
)

func tokens(n int64) *int64 { return &n }

func snapshot(basis InputBasis, input int64) Usage {
	return Usage{
		Basis: basis, Input: Reported(input), Output: Reported(15),
		CacheRead: Reported(30), CacheWrite: Reported(10),
	}
}

func TestCacheEvidence(t *testing.T) {
	rows := []Usage{
		{CacheRead: Reported(0), CacheWrite: Reported(3)},
		{CacheRead: Reported(7), CacheWrite: Reported(0)},
		{},
		{MissingFinal: true, CacheRead: Reported(80), CacheWrite: Reported(0)},
		{MissingFinal: true, CacheRead: Estimated(0)},
		{CacheWrite: Estimated(12)},
	}
	s, err := Aggregate(rows)
	if err != nil {
		t.Fatal(err)
	}
	wantRead := Tally{
		Reported: 2, ReportedZero: 1, ReportedTokens: tokens(7),
		Estimated: 1, EstimatedTokens: tokens(0), Unreported: 2, MissingFinal: 1,
	}
	wantWrite := Tally{
		Reported: 2, ReportedZero: 1, ReportedTokens: tokens(3),
		Estimated: 1, EstimatedTokens: tokens(12), Unreported: 1, MissingFinal: 2,
	}
	if s.Observations != 6 || s.MissingFinal != 2 || !reflect.DeepEqual(s.CacheRead, wantRead) ||
		!reflect.DeepEqual(s.CacheWrite, wantWrite) {
		t.Fatalf("unexpected evidence: %+v", s)
	}
	if s.Total != (Tally{Unreported: 4, MissingFinal: 2}) {
		t.Fatalf("absent total became numeric: %+v", s.Total)
	}
}

func TestNormalizeCacheExactlyOnce(t *testing.T) {
	s, err := Aggregate([]Usage{snapshot(IncludesCache, 100), snapshot(ExcludesCache, 60)})
	if err != nil {
		t.Fatal(err)
	}
	for want, got := range map[int64]Tally{
		200: s.Input, 30: s.Output, 60: s.CacheRead, 20: s.CacheWrite,
		230: s.Total, 170: s.Compute,
	} {
		if !reflect.DeepEqual(got, Tally{Reported: 2, ReportedTokens: tokens(want)}) {
			t.Errorf("expected two reports summing to %d, got %+v", want, got)
		}
	}
}

func TestDerivedCountsUseOnlyRequiredEvidence(t *testing.T) {
	report := func(n int64) Tally { return Tally{Reported: 1, ReportedTokens: tokens(n)} }
	estimate := func(n int64) Tally { return Tally{Estimated: 1, EstimatedTokens: tokens(n)} }
	unknown := Tally{Unreported: 1}
	for _, tc := range []struct {
		name           string
		basis          InputBasis
		read, write    Count
		total, compute Tally
	}{
		{"inclusive without read", IncludesCache, Count{}, Reported(10), report(115), unknown},
		{"inclusive without write", IncludesCache, Reported(30), Count{}, report(115), report(85)},
		{"inclusive zero read", IncludesCache, Reported(0), Count{}, report(115), report(115)},
		{"estimated subset", IncludesCache, Estimated(30), Estimated(10), report(115), estimate(85)},
		{"exclusive without read", ExcludesCache, Count{}, Reported(10), unknown, report(125)},
		{"exclusive without write", ExcludesCache, Reported(30), Count{}, unknown, unknown},
		{"exclusive zero write", ExcludesCache, Reported(30), Reported(0), report(145), report(115)},
		{"estimated read", ExcludesCache, Estimated(30), Reported(10), estimate(155), report(125)},
		{"estimated write", ExcludesCache, Reported(30), Estimated(10), estimate(155), estimate(125)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			u := snapshot(tc.basis, 100)
			u.CacheRead, u.CacheWrite = tc.read, tc.write
			s, err := Aggregate([]Usage{u})
			if err != nil {
				t.Fatal(err)
			}
			if !reflect.DeepEqual(s.Total, tc.total) || !reflect.DeepEqual(s.Compute, tc.compute) {
				t.Fatalf("total=%+v compute=%+v", s.Total, s.Compute)
			}
		})
	}

	// Separate rows must never fill each other's missing fields.
	s, err := Aggregate([]Usage{{Basis: IncludesCache, Input: Reported(10)}, {Output: Reported(2)}})
	if err != nil || s.Total != (Tally{Unreported: 2}) {
		t.Fatalf("combined unrelated evidence: %+v, %v", s.Total, err)
	}
}

func TestRejectInvalidBatch(t *testing.T) {
	for name, rows := range map[string][]Usage{
		"no input basis":         {{Input: Reported(0)}},
		"negative":               {{CacheRead: Reported(-1)}},
		"negative estimate":      {{CacheWrite: Estimated(-1)}},
		"read exceeds input":     {snapshot(IncludesCache, 29)},
		"overlapping cache":      {snapshot(IncludesCache, 39)},
		"write overflow":         {snapshot(ExcludesCache, math.MaxInt64)},
		"read overflow":          {snapshot(ExcludesCache, math.MaxInt64-15)},
		"total overflow":         {snapshot(IncludesCache, math.MaxInt64)},
		"compute overflow":       {{Basis: ExcludesCache, Input: Reported(math.MaxInt64), CacheWrite: Reported(0), Output: Reported(1)}},
		"reported sum overflow":  {{CacheRead: Reported(math.MaxInt64)}, {CacheRead: Reported(1)}},
		"estimated sum overflow": {{CacheWrite: Estimated(math.MaxInt64)}, {CacheWrite: Estimated(1)}},
	} {
		t.Run(name, func(t *testing.T) {
			if s, err := Aggregate(rows); err == nil || s != (Summary{}) {
				t.Fatalf("expected rejection without partial results, got %+v, %v", s, err)
			}
		})
	}
}
