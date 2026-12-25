// Package profile defines the HTTP feature policy. It does not change the
// runtime role, the gateway's run mode, database settings or billing.
//
// Background work is independent of HTTP admission. Core still needs startup
// guards for PaymentOrderExpiryService (including provider reconciliation and
// Catfk), bepusdt.Resume (collection tasks), QQBotService (queues, monitors and
// maintenance), and AutoCreditEmailWorker (outbox). Do not disable shared usage
// settlement or subscription maintenance as a substitute for those guards.
package profile

import (
	"context"
	"errors"
	"os"
)

const Env = "GUTSAI_PROFILE"

type Profile string

const (
	Original Profile = ""
	Core     Profile = "core"
)

// Parse is safe for offline preflight checks. Require an exact opt-in and do
// not echo a misconfigured environment value into logs.
func Parse(value string) (Profile, error) {
	switch Profile(value) {
	case Original, Core:
		return Profile(value), nil
	default:
		return Original, errors.New(Env + ": expected core or an empty value")
	}
}

// FromEnv reads only the profile; it does not initialize the server or workers.
func FromEnv() (Profile, error) {
	return Parse(os.Getenv(Env))
}

// MustFromEnv is for startup providers that cannot return an error.
func MustFromEnv() Profile {
	p, err := FromEnv()
	if err != nil {
		panic(err)
	}
	return p
}

type selfRegistrationDisabledKey struct{}

// WithSelfRegistrationDisabled keeps mixed OAuth callbacks available to
// existing accounts, but disallows the signup branch of login-or-create.
func WithSelfRegistrationDisabled(ctx context.Context) context.Context {
	return context.WithValue(ctx, selfRegistrationDisabledKey{}, true)
}

// SelfRegistrationDisabled is a request-scoped veto, never a grant.
func SelfRegistrationDisabled(ctx context.Context) bool {
	disabled, _ := ctx.Value(selfRegistrationDisabledKey{}).(bool)
	return disabled
}
