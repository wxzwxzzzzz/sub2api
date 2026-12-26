-- Preserve API keys from the legacy enhanced Sub2API and Lite databases.
-- Both source schemas use varchar(128), while the current target schema used
-- varchar(64).  Expanding the column is backward-compatible and prevents
-- imported keys from being truncated or rejected during the dual migration.
-- PostgreSQL tracks UPDATE OF / WHEN column references in trigger metadata;
-- drop and recreate the known API-key binding triggers around the type change.
DROP TRIGGER IF EXISTS oauth_binding_guard ON api_keys;
DROP TRIGGER IF EXISTS oauth_channel_guard ON api_keys;
DROP TRIGGER IF EXISTS oauth_late_quota ON api_keys;
DROP TRIGGER IF EXISTS oauth_channel_late_quota ON api_keys;

ALTER TABLE api_keys
    ALTER COLUMN key TYPE VARCHAR(128);

CREATE TRIGGER oauth_binding_guard
BEFORE UPDATE OF key, group_id, user_id, status, deleted_at ON api_keys
FOR EACH ROW WHEN (OLD.key LIKE 'app:%')
EXECUTE FUNCTION oauth_protect_binding();

CREATE TRIGGER oauth_channel_guard
AFTER UPDATE OF key, group_id, user_id, status, deleted_at ON api_keys
FOR EACH ROW WHEN (OLD.key LIKE 'sk-app.%')
EXECUTE FUNCTION oauth_protect_binding();

CREATE TRIGGER oauth_late_quota
AFTER UPDATE OF quota_used ON api_keys
FOR EACH ROW WHEN (OLD.deleted_at IS NOT NULL AND OLD.key LIKE 'app:%' AND NEW.quota_used > OLD.quota_used)
EXECUTE FUNCTION oauth_carry_late_quota();

CREATE TRIGGER oauth_channel_late_quota
AFTER UPDATE OF quota_used ON api_keys
FOR EACH ROW WHEN (OLD.deleted_at IS NOT NULL AND OLD.key LIKE 'sk-app.%' AND NEW.quota_used > OLD.quota_used)
EXECUTE FUNCTION oauth_carry_late_quota();
