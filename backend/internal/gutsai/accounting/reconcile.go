package accounting

// Attempt is opaque to prevent accidental joins on request strings. Its zero
// value is unmatchable. No identifier is copied into the reconciliation.
type Attempt struct {
	trace   [16]byte
	ordinal uint32
}

// InternalAttempt is for a trusted adapter ONLY. Both ends must independently
// attest to the same server-generated, globally unique trace and one-based
// forwarding attempt. Increment the ordinal on every retry. Never derive either
// part from client headers, user keys, timestamps or token counts. If provenance
// cannot be verified, leave Attempt unset; shape alone cannot establish trust.
func InternalAttempt(trace [16]byte, ordinal uint32) Attempt {
	if trace == [16]byte{} || ordinal == 0 {
		return Attempt{}
	}
	return Attempt{trace, ordinal}
}

type Record struct {
	Attempt Attempt `json:"-"`
	Usage   Usage
}

// Side partitions rows. Only proven one-to-one pairs enter Paired. Ambiguous
// counts every excluded row for keys repeated on either side, even identical
// duplicates. OnlyHere means no opposite observation, not zero opposite usage.
type Side struct {
	Unkeyed   int     `json:"unkeyed"`
	Ambiguous int     `json:"ambiguous"`
	OnlyHere  int     `json:"only_here"`
	Paired    Summary `json:"paired"`
}

type Status string

const (
	Equal        Status = "equal"
	Different    Status = "different"
	Incomplete   Status = "incomplete"
	MissingFinal Status = "missing_final"
)

// Comparison refers only to zero-based positions within this call. Deltas
// are Core minus Gateway. Nil means not comparable, including estimates.
// A proven discrepancy takes precedence over other unknown counters; Equal
// requires complete reported evidence on both sides.
type Comparison struct {
	GatewayIndex        int    `json:"gateway_index"`
	CoreIndex           int    `json:"core_index"`
	GatewayMissingFinal bool   `json:"gateway_missing_final"`
	CoreMissingFinal    bool   `json:"core_missing_final"`
	Status              Status `json:"status"`
	InputDelta          *int64 `json:"input_delta"`
	OutputDelta         *int64 `json:"output_delta"`
	ReadDelta           *int64 `json:"cache_read_delta"`
	WriteDelta          *int64 `json:"cache_write_delta"`
	TotalDelta          *int64 `json:"total_delta"`
	ComputeDelta        *int64 `json:"compute_delta"`
}

type Report struct {
	Gateway Side         `json:"gateway"`
	Core    Side         `json:"core"`
	Pairs   []Comparison `json:"pairs"`
}

func compare(gateway, core normalized) Comparison {
	status := Equal
	delta := func(a, b Count) *int64 {
		if a.source != reported || b.source != reported {
			if status == Equal {
				status = Incomplete
			}
			return nil
		}
		d := b.tokens - a.tokens // both are non-negative int64
		if d != 0 {
			status = Different
		}
		return &d
	}
	c := Comparison{
		InputDelta:   delta(gateway.input, core.input),
		OutputDelta:  delta(gateway.output, core.output),
		ReadDelta:    delta(gateway.read, core.read),
		WriteDelta:   delta(gateway.write, core.write),
		TotalDelta:   delta(gateway.total, core.total),
		ComputeDelta: delta(gateway.compute, core.compute),
	}
	c.Status = status
	return c
}

const duplicate = -1

func index(rows []Record) map[Attempt]int {
	positions := make(map[Attempt]int, len(rows))
	for i, r := range rows {
		if r.Attempt == (Attempt{}) {
			continue
		}
		if _, exists := positions[r.Attempt]; exists {
			positions[r.Attempt] = duplicate
		} else {
			positions[r.Attempt] = i
		}
	}
	return positions
}

func classify(rows []Record, here, there map[Attempt]int) Side {
	var side Side
	for _, r := range rows {
		other, found := there[r.Attempt]
		switch {
		case r.Attempt == (Attempt{}):
			side.Unkeyed++
		case here[r.Attempt] == duplicate || other == duplicate:
			side.Ambiguous++
		case !found:
			side.OnlyHere++
		}
	}
	return side
}

// Reconcile compares a closed observation window in gateway order. Neither a
// late/missing partner nor a lost final frame is evidence of zero usage.
// Excluded rows are counted only; their token values are never used.
func Reconcile(gateway, core []Record) (Report, error) {
	g, c := index(gateway), index(core)
	out := Report{
		Gateway: classify(gateway, g, c),
		Core:    classify(core, c, g),
		Pairs:   []Comparison{},
	}
	for i, row := range gateway {
		j, found := c[row.Attempt]
		if !found || j == duplicate || g[row.Attempt] == duplicate {
			continue
		}
		a, err := out.Gateway.Paired.observe(row.Usage)
		if err != nil {
			return Report{}, err
		}
		b, err := out.Core.Paired.observe(core[j].Usage)
		if err != nil {
			return Report{}, err
		}
		pair := compare(a, b)
		pair.GatewayIndex, pair.CoreIndex = i, j
		pair.GatewayMissingFinal, pair.CoreMissingFinal = row.Usage.MissingFinal, core[j].Usage.MissingFinal
		if pair.GatewayMissingFinal || pair.CoreMissingFinal {
			pair.Status = MissingFinal
		}
		out.Pairs = append(out.Pairs, pair)
	}
	return out, nil
}
