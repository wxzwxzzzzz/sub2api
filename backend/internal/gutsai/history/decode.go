package history

import (
	"bytes"
	"encoding/json"
	"io"
	"regexp"
	"slices"
	"time"
	"unicode/utf8"
)

const schema = "gutsai-history-view-v1"

var (
	utcStamp    = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|\+00:00)$`)
	tokens      = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)
	decimal     = regexp.MustCompile(`^[+-]?(0|[1-9][0-9]*)(\.[0-9]+)?$`)
	modelLabel  = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]*([./:][A-Za-z0-9_-]+)*$`)
	opaqueValue = regexp.MustCompile(`(?i)(^|[./:])(sk[-_]|bearer[-_]|resp_|sess[-_]|user[-_]|acct[-_]|key[-_])|[0-9a-f]{32,}|[a-z0-9]{40,}`)
)

func validStatus(status string) bool {
	switch status {
	case "", "PENDING", "PAID", "RECHARGING", "COMPLETED", "EXPIRED", "CANCELLED", "FAILED",
		"REFUND_REQUESTED", "REFUNDING", "REFUND_PENDING", "PARTIALLY_REFUNDED", "REFUNDED", "REFUND_FAILED":
		return true
	}
	return false
}

func validItem(item Item) bool {
	if item.Kind != "usage" && item.Kind != "payment" {
		return false
	}
	if item.Model != "" && (len(item.Model) > 100 || !modelLabel.MatchString(item.Model) ||
		opaqueValue.MatchString(item.Model)) {
		return false
	}
	for _, value := range []string{item.Input, item.Output, item.CacheRead, item.CacheWrite} {
		if value != "" && (item.Kind != "usage" || !tokens.MatchString(value)) {
			return false
		}
	}
	if item.Amount != "" && (!decimal.MatchString(item.Amount) || item.Currency == "") {
		return false
	}
	if item.Currency != "" && item.Currency != "USD" && item.Currency != "CNY" {
		return false
	}
	return validStatus(item.Status)
}

func delimiter(dec *json.Decoder, want json.Delim) bool {
	token, err := dec.Token()
	return err == nil && token == want
}

func text(dec *json.Decoder) (string, bool) {
	token, err := dec.Token()
	value, ok := token.(string)
	return value, err == nil && ok
}

// Token-by-token parsing rejects duplicate keys, case-insensitive aliases,
// null strings and nested objects, including those in the final record.
func object(dec *json.Decoder, fields map[string]*string, arrayKey string, array func() bool) bool {
	if !delimiter(dec, '{') {
		return false
	}
	arraySeen := false
	for dec.More() {
		key, ok := text(dec)
		if !ok {
			return false
		}
		if key == arrayKey {
			if arraySeen || !delimiter(dec, '[') || !array() || !delimiter(dec, ']') {
				return false
			}
			arraySeen = true
			continue
		}
		field, ok := fields[key]
		if !ok {
			return false
		}
		value, ok := text(dec)
		if !ok {
			return false
		}
		*field = value
		delete(fields, key)
	}
	return arraySeen && len(fields) == 0 && delimiter(dec, '}')
}

func readItem(dec *json.Decoder) (Item, bool) {
	var row Item
	fields := map[string]*string{
		"kind": &row.Kind, "at": &row.At, "model": &row.Model, "input": &row.Input, "output": &row.Output,
		"cache_read": &row.CacheRead, "cache_write": &row.CacheWrite, "amount": &row.Amount,
		"currency": &row.Currency, "status": &row.Status,
	}
	ok := object(dec, fields, "sources", func() bool {
		for dec.More() {
			source, valid := text(dec)
			if !valid || (source != "legacy" && source != "lite") ||
				(len(row.Sources) > 0 && (row.Sources[0] != "legacy" || source != "lite")) ||
				len(row.Sources) >= 2 {
				return false
			}
			row.Sources = append(row.Sources, source)
		}
		return len(row.Sources) != 0
	})
	return row, ok && validItem(row)
}

func decode(data []byte) ([]Item, bool) {
	if len(data) > maxFileBytes || !utf8.Valid(data) {
		return nil, false
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	var version string
	var events []Item
	var legacy, lite bool
	ok := object(dec, map[string]*string{"schema": &version}, "items", func() bool {
		for dec.More() {
			if len(events) >= maxItems {
				return false
			}
			row, valid := readItem(dec)
			if !valid || !utcStamp.MatchString(row.At) {
				return false
			}
			when, err := time.Parse(time.RFC3339Nano, row.At)
			if err != nil {
				return false
			}
			row.instant = when
			legacy = legacy || slices.Contains(row.Sources, "legacy")
			lite = lite || slices.Contains(row.Sources, "lite")
			events = append(events, row)
		}
		return true
	})
	if !ok || version != schema || !legacy || !lite {
		return nil, false
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, false
	}
	// Distinct canonical events can have identical public fields. Preserve
	// the producer's input order on ties instead of guessing at identity.
	slices.SortStableFunc(events, func(a, b Item) int {
		return b.instant.Compare(a.instant)
	})
	return events, true
}
