// Package accounting summarizes token evidence in memory. It does not fetch,
// persist, price or settle usage. Its inputs are internal projections, not
// request DTOs. Preserve field presence before any zero-filling or estimation.
package accounting

import (
	"errors"
	"math"
)

// InputBasis describes the source's input counter, not the normalized result.
type InputBasis uint8

const (
	IncludesCache InputBasis = iota + 1 // input includes both reads and writes
	ExcludesCache                       // input excludes both reads and writes
)

type source uint8

const (
	absent source = iota
	reported
	estimated
)

// Count's zero value means unreported. Reported(0) is positive evidence of zero.
type Count struct {
	tokens int64
	source source
}

func Reported(tokens int64) Count  { return Count{tokens, reported} }
func Estimated(tokens int64) Count { return Count{tokens, estimated} }

// Usage is one cumulative snapshot, not a stream delta. Supply each cache
// counter once: TTL and modality breakdowns are not additional tokens.
// MissingFinal means the usage-completing frame was lost, not simply that
// the client disconnected. Partial counters then cannot certify final usage;
// only explicitly marked estimates contribute, in their own bucket.
type Usage struct {
	Basis         InputBasis
	MissingFinal  bool
	Input, Output Count
	CacheRead     Count
	CacheWrite    Count
}

// Tally partitions observations by evidence. Nil token sums mean no samples
// in that bucket; reported zeros remain visible even in mixed batches.
type Tally struct {
	Reported        int    `json:"reported"`
	ReportedZero    int    `json:"reported_zero"`
	ReportedTokens  *int64 `json:"reported_tokens"`
	Estimated       int    `json:"estimated"`
	EstimatedTokens *int64 `json:"estimated_tokens"`
	Unreported      int    `json:"unreported"`
	MissingFinal    int    `json:"missing_final"`
}

// Summary uses inclusive Input. Total = Input + Output. Compute counts
// non-read input (including cache writes) + output; it is not a cost or a
// measure of physical work. Derive per observation, never from partial sums.
// MissingFinal counts interrupted observations even if estimates were supplied.
type Summary struct {
	Observations int   `json:"observations"`
	MissingFinal int   `json:"missing_final"`
	Input        Tally `json:"input"`
	Output       Tally `json:"output"`
	CacheRead    Tally `json:"cache_read"`
	CacheWrite   Tally `json:"cache_write"`
	Total        Tally `json:"total"`
	Compute      Tally `json:"compute"`
}

var (
	errInvalid  = errors.New("accounting: inconsistent token counters or input basis")
	errOverflow = errors.New("accounting: token count overflow")
)

// Arithmetic requires both operands. Any estimated operand makes the result
// estimated. Missing is never an implicit zero.
func add(a, b Count) (Count, error) {
	if a.source == absent || b.source == absent {
		return Count{}, nil
	}
	if b.tokens > math.MaxInt64-a.tokens {
		return Count{}, errOverflow
	}
	return Count{a.tokens + b.tokens, max(a.source, b.source)}, nil
}

type normalized struct {
	input, output, read, write, total, compute Count
}

func (u Usage) normalize() (normalized, error) {
	for _, c := range []*Count{&u.Input, &u.Output, &u.CacheRead, &u.CacheWrite} {
		if c.tokens < 0 {
			return normalized{}, errInvalid
		}
		if u.MissingFinal && c.source == reported {
			*c = Count{}
		}
	}

	n := normalized{input: u.Input, output: u.Output, read: u.CacheRead, write: u.CacheWrite}
	var nonRead Count
	var err error
	if n.input.source != absent {
		switch u.Basis {
		case IncludesCache:
			if n.read.tokens > n.input.tokens || n.write.tokens > n.input.tokens-n.read.tokens {
				return normalized{}, errInvalid
			}
			if n.read.source != absent {
				nonRead = Count{n.input.tokens - n.read.tokens, max(n.input.source, n.read.source)}
			}
		case ExcludesCache:
			// Writes require new input; reads are already computed.
			nonRead, err = add(n.input, n.write)
			if err != nil {
				return normalized{}, err
			}
			n.input, err = add(nonRead, n.read)
			if err != nil {
				return normalized{}, err
			}
		default:
			return normalized{}, errInvalid
		}
	}
	n.total, err = add(n.input, n.output)
	if err != nil {
		return normalized{}, err
	}
	n.compute, err = add(nonRead, n.output)
	return n, err
}

func (t *Tally) observe(c Count, missingFinal bool) error {
	var sum *int64
	switch c.source {
	case reported:
		if t.ReportedTokens == nil {
			t.ReportedTokens = new(int64)
		}
		t.Reported++
		if c.tokens == 0 {
			t.ReportedZero++
		}
		sum = t.ReportedTokens
	case estimated:
		if t.EstimatedTokens == nil {
			t.EstimatedTokens = new(int64)
		}
		t.Estimated++
		sum = t.EstimatedTokens
	default:
		if missingFinal {
			t.MissingFinal++
		} else {
			t.Unreported++
		}
		return nil
	}
	if c.tokens > math.MaxInt64-*sum {
		return errOverflow
	}
	*sum += c.tokens
	return nil
}

func (s *Summary) observe(u Usage) (normalized, error) {
	n, err := u.normalize()
	if err != nil {
		return normalized{}, err
	}
	s.Observations++
	if u.MissingFinal {
		s.MissingFinal++
	}
	for _, field := range []struct {
		tally *Tally
		value Count
	}{
		{&s.Input, n.input}, {&s.Output, n.output},
		{&s.CacheRead, n.read}, {&s.CacheWrite, n.write},
		{&s.Total, n.total}, {&s.Compute, n.compute},
	} {
		if err := field.tally.observe(field.value, u.MissingFinal); err != nil {
			return normalized{}, err
		}
	}
	return n, nil
}

// Aggregate summarizes a single side's already distinct snapshots. Never mix
// sides, repeated stream frames, or retries sharing an attempt in this input.
// Use Reconcile for keyed observations. Invalid batches return no partial sum.
func Aggregate(rows []Usage) (Summary, error) {
	var s Summary
	for _, u := range rows {
		if _, err := s.observe(u); err != nil {
			return Summary{}, err
		}
	}
	return s, nil
}
