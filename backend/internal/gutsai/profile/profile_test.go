package profile

import (
	"context"
	"strings"
	"testing"
)

func TestSelfRegistrationVetoIsRequestLocal(t *testing.T) {
	parent := context.Background()
	auth := WithSelfRegistrationDisabled(parent)
	if SelfRegistrationDisabled(parent) || !SelfRegistrationDisabled(context.WithoutCancel(auth)) {
		t.Fatal("registration veto must follow only the marked request")
	}
}

func TestProfileFromEnv(t *testing.T) {
	t.Setenv(Env, "")
	if p, err := FromEnv(); err != nil || p != Original {
		t.Fatalf("default = %q, %v", p, err)
	}
	t.Setenv(Env, "core")
	p := MustFromEnv()
	t.Setenv(Env, "")
	if p != Core || MustFromEnv() != Original {
		t.Fatal("profile must be a snapshot, not mutable process state")
	}
}

func TestInvalidProfileRejectsStartup(t *testing.T) {
	for _, value := range []string{"CORE", "core ", " core", " ", "true", "simple", "not-a-profile"} {
		t.Run(value, func(t *testing.T) {
			t.Setenv(Env, value)
			if _, err := FromEnv(); err == nil || !strings.Contains(err.Error(), Env) || strings.Contains(err.Error(), "not-a-profile") {
				t.Fatalf("expected configuration error without the supplied value: %v", err)
			}
			defer func() {
				if recover() == nil {
					t.Fatal("startup accepted invalid profile")
				}
			}()
			MustFromEnv()
		})
	}
}

func TestDisabledModules(t *testing.T) {
	for _, path := range []string{
		"auth/register", "auth/send-verify-code", "auth/validate-invitation-code", "auth/validate-promo-code",
		"auth/oauth/pending/create-account", "auth/oauth/pending/send-verify-code",
		"auth/oauth/wechat/payment/start", "auth/oauth/wechat/payment/callback",
		"payment/orders", "payment/public/orders/resolve", "payment/public/orders/verify",
		"payment/webhook/easypay", "payment/webhook/5fbao", "payment/webhook/qufu", "payment/webhook/bepusdt",
		"payment/webhook/airwallex", "payment/webhook/alipay", "payment/webhook/wxpay", "payment/webhook/stripe",
		"payment/crypto/:out_trade_no", "payment/coupons", "admin/payment/orders/:id/retry",
		"admin/payment/bepusdt/rates/sync", "admin/payment/coupons/issue", "admin/payment/plans",
		"catfk/products", "catfk/checkout", "catfk/order", "catfk/redeem", "redeem", "redeem/history",
		"admin/redeem-codes/create-and-redeem", "admin/promo-codes", "admin/user-recharges",
		"user/auto-credit", "admin/users/:id/auto-credit", "admin/users/42/auto-credit/8/settle",
		"user/aff", "user/aff/transfer", "user/aff/agent/groups/:group_id/rate", "admin/affiliates/agents",
		"admin/affiliates/users/:user_id/withdraw", "my-sites", "my-sites/:id/domains/:domain_id/verify",
		"admin/collaboration/settings", "admin/subsites/:id/settle",
		"qqbot/webhook", "qqbot/email-binding/confirm", "qqbot/transfer/confirm", "user/qqbot/binding-code",
		"admin/qqbot/setup", "auth/lottery/visit", "lottery/pools/:id/draw", "admin/lottery/pools",
	} {
		for _, method := range []string{"GET", "POST", "PUT", "PATCH", "DELETE"} {
			checkRoute(t, method, "/api/v1/"+path, true)
		}
	}
	for _, provider := range []string{"github", "google", "linuxdo", "oidc", "wechat", "dingtalk", "pending"} {
		for _, action := range []string{"complete-registration", "create-account"} {
			checkRoute(t, "POST", "/api/v1/auth/oauth/"+provider+"/"+action, true)
		}
	}
}

func TestTeamWritesOnly(t *testing.T) {
	for _, path := range []string{
		"teams", "teams/:id", "teams/:id/wallet/deposit", "teams/invitations/accept", "teams/:id/api-keys",
		"teams/:id/members/:user_id", "teams/:id/requests/:request_id/claim", "admin/users/:id/team-deposit-review",
	} {
		for _, method := range []string{"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"} {
			write := method != "GET" && method != "HEAD" && method != "OPTIONS"
			checkRoute(t, method, "/api/v1/"+path, write)
		}
	}
}

func TestManualRecharge(t *testing.T) {
	checkRoute(t, "POST", "/api/v1/admin/users/:id/balance", true)
	checkRoute(t, "POST", "/api/v1/admin/users/42/balance", true)
	checkRoute(t, "GET", "/api/v1/admin/users/:id/balance-history", false)
	// Upstream operating costs are not customer top-ups.
	checkRoute(t, "POST", "/api/v1/admin/account-ops/groups/:id/recharges", false)
}

func TestLegacyUpdateControls(t *testing.T) {
	const system = "/api/v1/admin/system/"
	for _, action := range []string{
		"update", "rollback", "restart", "load-balancer/refresh", "load-balancer/tasks",
		"load-balancer/tasks/:id/cancel", "load-balancer/tasks/:id/drain-decision", "load-balancer/tasks/:id/reconcile",
	} {
		for _, method := range []string{"POST", "PUT", "PATCH", "DELETE"} {
			checkRoute(t, method, system+action, true)
		}
	}
	for _, path := range []string{"check-updates", "rollback-versions", "load-balancer/releases"} {
		checkRoute(t, "GET", system+path, true)
	}
	for _, path := range []string{"version", "load-balancer", "mihomo"} {
		checkRoute(t, "GET", system+path, false)
	}
	checkRoute(t, "GET", "/api/v1/admin/gutsai-core/releases", false)
	for _, path := range []string{
		system + "mihomo", "/api/v1/admin/ops/ai/actions/:id/rollback",
		"/api/v1/admin/gutsai-core/update", "/api/v1/admin/gutsai-core/rollback", "/api/v1/admin/gutsai-core/restart",
	} {
		checkRoute(t, "POST", path, false)
	}
}

func TestRetainedRoutes(t *testing.T) {
	for _, path := range []string{
		"auth/login", "auth/login/2fa", "auth/passkey/login/begin", "auth/passkey/login/finish",
		"auth/refresh", "auth/logout", "auth/me", "auth/revoke-all-sessions", "auth/forgot-password", "auth/reset-password",
		"auth/oauth/oidc/callback", "auth/oauth/wechat/callback", "auth/oauth/qq/start", "auth/oauth/linuxdo/callback",
		"auth/oauth/github/callback", "auth/oauth/pending/exchange", "auth/oauth/pending/bind-login", "auth/oauth/bind-token",
		"user/passkeys/register/finish", "user/totp/step-up", "user/totp/send-code", "user/account-bindings/email/send-code",
		"settings/public", "admin/users", "admin/users/:id", "admin/settings", "admin/accounts",
		"admin/gutsai-core/status", "admin/oauth-apps", "admin/openai/accounts/:id/referrals/invite",
		"mcp/oauth/register", "mcp", "keys", "usage/settled-debits", "subscriptions/active",
		"payments", "redeemer", "teamspace", "user/affinity", "admin/payment-reports", "admin/qqbot-tools",
	} {
		checkRoute(t, "GET", "/api/v1/"+path, false)
		checkRoute(t, "POST", "/api/v1/"+path, false)
	}
	for _, path := range []string{
		"", "/health", "/setup/status", "/internal/serverless/probe", "/v1/models", "/v1/sub2api/billing",
		"/v1/messages", "/v1/responses", "/v1/chat/completions", "/v1beta/models/*modelAction",
		"/backend-api/codex/responses", "/antigravity/v1/messages", "/v1/models/payment", "/api/v10/payment",
	} {
		checkRoute(t, "POST", path, false)
	}
}

func checkRoute(t *testing.T, method, path string, blocked bool) {
	t.Helper()
	if Original.Blocks(method, path) {
		t.Errorf("original profile changed %s %s", method, path)
	}
	if got := Core.Blocks(method, path); got != blocked {
		t.Errorf("core Blocks(%s %s) = %v, want %v", method, path, got, blocked)
	}
}
