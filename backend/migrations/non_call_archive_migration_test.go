package migrations

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestNonCallArchiveMigrationCreatesOnlyContinuityTables(t *testing.T) {
	content, err := FS.ReadFile("454_non_call_archive.sql")
	require.NoError(t, err)

	sql := strings.Join(strings.Fields(string(content)), " ")
	require.Contains(t, sql, "CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_batches")
	require.Contains(t, sql, "CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_rows")
	require.Contains(t, sql, "storage_mode IN ('archive', 'active_core_snapshot')")
	require.NotContains(t, strings.ToLower(sql), "usage_logs")
	require.NotContains(t, strings.ToLower(sql), "payment_orders")
}
