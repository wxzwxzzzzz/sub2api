package service

import (
	"context"
	"database/sql"
	"log/slog"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
)

// Only for dedicated workers. Keep constructing the services: cleanup still
// owns their resources (notably the email outbox's separate connection pool).
func startOriginalOnlyWorker(cfg *config.Config, worker interface{ Start() }) {
	if profile.MustFromEnv() == profile.Original {
		startBackgroundService(cfg, worker)
	}
}

// The same sweep handles expiry, late payments (even expired/cancelled orders)
// and paid but unredeemed Catfk orders. Never infer safety from PENDING alone.
func shouldStartOrderWorker(cfg *config.Config, db *sql.DB) bool {
	if !cfg.RunsBackgroundJobs() {
		return false
	}
	if profile.MustFromEnv() != profile.Core {
		return true
	}

	// Skip only on an empty store with neither checkout enabled. A previous
	// process could still be draining requests during a profile change.
	if db != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		var legacy bool
		err := db.QueryRowContext(ctx, `SELECT EXISTS (SELECT 1 FROM payment_orders)
			OR EXISTS (SELECT 1 FROM catfk_orders)
			OR EXISTS (SELECT 1 FROM settings WHERE key IN ($1, $2) AND value = 'true')`,
			SettingPaymentEnabled, SettingKeyCatfkEnabled).Scan(&legacy)
		if err == nil {
			if legacy {
				slog.Warn("Core: existing orders or enabled checkout; retaining payment and Catfk reconciliation")
			}
			return legacy
		}
	}
	slog.Warn("Core: unable to verify order state; retaining payment and Catfk reconciliation")
	return true
}
