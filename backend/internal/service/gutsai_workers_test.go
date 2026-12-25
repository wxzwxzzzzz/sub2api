package service

import (
	"context"
	"database/sql"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	_ "modernc.org/sqlite"
)

type gutsaiWorkerOutbox struct{ polls, closes int }

func (o *gutsaiWorkerOutbox) DeliverNext(context.Context, func(context.Context, AutoCreditEmail) error) (bool, error) {
	o.polls++
	return false, nil
}

func (o *gutsaiWorkerOutbox) Close() error {
	o.closes++
	return nil
}

type gutsaiWorkerSubscriptions struct {
	UserSubscriptionRepository
	sweeps int
}

func (s *gutsaiWorkerSubscriptions) BatchUpdateExpiredStatus(context.Context) (int64, error) {
	s.sweeps++
	return 0, nil
}

func TestGutsAIWorkersProfileAndCleanup(t *testing.T) {
	for _, tc := range []struct {
		name, profile, role string
		dedicated, shared   bool
	}{
		{"original", "", "", true, true},
		{"core", "core", config.RuntimeRoleFull, false, true},
		{"original gateway", "", config.RuntimeRoleGateway, false, false},
		{"core gateway", "core", config.RuntimeRoleGateway, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv(profile.Env, tc.profile)
			cfg := &config.Config{Runtime: config.RuntimeConfig{Role: tc.role}}
			synctest.Test(t, func(t *testing.T) {
				// The bot's initial config scan opens a connection only if started.
				db, err := sql.Open("sqlite", ":memory:")
				if err != nil {
					t.Fatal(err)
				}
				defer db.Close()
				bot := ProvideQQBotService(db, nil, cfg, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil, nil)
				outbox := &gutsaiWorkerOutbox{}
				mail := ProvideAutoCreditEmailWorker(outbox, &NotificationEmailService{}, cfg)
				subs := &gutsaiWorkerSubscriptions{}
				expiry := ProvideSubscriptionExpiryService(subs, nil, nil, nil, nil, cfg)
				synctest.Wait()
				botStarted := db.Stats().OpenConnections > 0
				for range 2 {
					mail.Stop()
					expiry.Stop()
					bot.Stop()
				}
				if botStarted != tc.dedicated || (outbox.polls > 0) != tc.dedicated || outbox.closes != 1 {
					t.Fatalf("bot started=%t, outbox polls=%d closes=%d", botStarted, outbox.polls, outbox.closes)
				}
				if (subs.sweeps > 0) != tc.shared {
					t.Fatalf("subscription sweeps=%d", subs.sweeps)
				}
			})
		})
	}
}

// Deny leadership so even a running sweep cannot invoke a payment provider.
type gutsaiOrderLock struct{ attempts int }

func (l *gutsaiOrderLock) TryAcquireLeaderLock(context.Context, string, string, time.Duration) (bool, error) {
	l.attempts++
	return false, nil
}

func (*gutsaiOrderLock) ReleaseLeaderLock(context.Context, string, string) error {
	panic("unowned lock")
}

func TestGutsAIWorkersOrderRecovery(t *testing.T) {
	for _, tc := range []struct {
		name, profile, role, seed string
		start                     bool
	}{
		{"original", "", "", "", true},
		{"empty core", "core", "", "", false},
		{"pending", "core", "", "INSERT INTO payment_orders VALUES ('PENDING')", true},
		{"late recovery", "core", "", "INSERT INTO payment_orders VALUES ('EXPIRED')", true},
		{"cancelled recovery", "core", "", "INSERT INTO payment_orders VALUES ('CANCELLED')", true},
		{"unredeemed", "core", "", "INSERT INTO catfk_orders VALUES ('paid')", true},
		{"payment enabled", "core", "", "INSERT INTO settings VALUES ('payment_enabled','true')", true},
		{"shop enabled", "core", "", "INSERT INTO settings VALUES ('catfk_enabled','true')", true},
		{"unknown", "core", "", "DROP TABLE catfk_orders", true},
		{"gateway", "core", config.RuntimeRoleGateway, "INSERT INTO payment_orders VALUES ('PENDING')", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv(profile.Env, tc.profile)
			db, err := sql.Open("sqlite", ":memory:")
			if err != nil {
				t.Fatal(err)
			}
			defer db.Close()
			db.SetMaxOpenConns(1)
			if _, err = db.Exec(`CREATE TABLE payment_orders(status TEXT);
				CREATE TABLE catfk_orders(status TEXT);
				CREATE TABLE settings(key TEXT, value TEXT);` + tc.seed + "; PRAGMA query_only=ON"); err != nil {
				t.Fatal(err)
			}
			cfg := &config.Config{Runtime: config.RuntimeConfig{Role: tc.role}}
			lock := &gutsaiOrderLock{}
			shop := &CatfkService{}
			svc := ProvidePaymentOrderExpiryService(&PaymentService{}, shop, lock, db, cfg)
			svc.Stop() // Joins the first sweep even when stopped immediately.
			svc.Stop()
			if svc.catfk != shop || (lock.attempts > 0) != tc.start {
				t.Fatalf("Catfk attached=%t, sweep attempts=%d", svc.catfk == shop, lock.attempts)
			}
		})
	}
}
