package profile

import (
	"net/http"
	"strings"
)

// Blocks checks a matched route template, not a raw URL. A false result
// delegates to the original route, including all of its authorization checks.
func (p Profile) Blocks(method, route string) bool {
	if p != Core {
		return false
	}
	path, ok := strings.CutPrefix(route, "/api/v1/")
	if !ok {
		return false
	}
	root, rest, _ := strings.Cut(path, "/")
	switch root {
	case "auth":
		return blocksAuth(rest)
	case "payment", "catfk", "redeem", "my-sites", "qqbot", "lottery":
		// Includes public order recovery, GET and POST payment webhooks,
		// the alternate storefront, bot callbacks and reward claims.
		return true
	case "user":
		switch firstSegment(rest) {
		case "aff", "qqbot", "auto-credit":
			return true
		}
	case "teams":
		return !readMethod(method)
	case "admin":
		module, tail, _ := strings.Cut(rest, "/")
		switch module {
		case "payment", "redeem-codes", "promo-codes", "user-recharges",
			"affiliates", "subsites", "collaboration", "qqbot", "lottery":
			return true
		case "system":
			// These legacy reads can contact a release source. Local version
			// and cluster state remain available under the original guards.
			if method == http.MethodGet {
				switch tail {
				case "check-updates", "rollback-versions", "load-balancer/releases":
					return true
				}
			}
			switch firstSegment(tail) {
			case "update", "rollback", "restart", "load-balancer":
				return !readMethod(method)
			}
		case "users":
			_, action, _ := strings.Cut(tail, "/") // :id/<action>
			switch firstSegment(action) {
			case "auto-credit":
				return true
			case "team-deposit-review", "balance":
				// Manual balance adjustments can award recharge draws
				// and affiliate rebates. Keep balance-history available.
				return !readMethod(method)
			}
		}
	}
	return false
}

func blocksAuth(path string) bool {
	module, rest, _ := strings.Cut(path, "/")
	switch module {
	case "register", "send-verify-code", "validate-promo-code", "validate-invitation-code", "lottery":
		return true
	case "oauth":
		// Provider-specific completion routes and the shared pending flow.
		_, action, _ := strings.Cut(rest, "/")
		switch firstSegment(action) {
		case "complete-registration", "create-account", "send-verify-code", "payment":
			return true
		}
	}
	return false
}

func firstSegment(path string) string {
	segment, _, _ := strings.Cut(path, "/")
	return segment
}

func readMethod(method string) bool {
	return method == http.MethodGet || method == http.MethodHead || method == http.MethodOptions
}
