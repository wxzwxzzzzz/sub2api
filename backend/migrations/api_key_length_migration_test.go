package migrations

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestAPIKeyLengthMigrationPreservesLegacyKeyWidth(t *testing.T) {
	content, err := FS.ReadFile("453_expand_api_key_length_for_dual_import.sql")
	require.NoError(t, err)

	sql := strings.Join(strings.Fields(string(content)), " ")
	require.Contains(t, sql, "ALTER TABLE api_keys")
	require.Contains(t, sql, "ALTER COLUMN key TYPE VARCHAR(128)")
	require.Contains(t, sql, "DROP TRIGGER IF EXISTS oauth_binding_guard ON api_keys")
	require.Contains(t, sql, "CREATE TRIGGER oauth_channel_guard")
}
