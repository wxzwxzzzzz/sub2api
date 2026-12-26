import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema_mapping_audit as audit


LEGACY = """
CREATE TABLE public.users (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL,
    old_flag BOOLEAN DEFAULT false
);
CREATE TABLE public.groups (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(80) NOT NULL
);
CREATE TABLE public.proxies (
    id BIGSERIAL PRIMARY KEY,
    host TEXT NOT NULL
);
CREATE TABLE public.accounts (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    proxy_id BIGINT REFERENCES public.proxies(id) ON DELETE SET NULL,
    legacy_kind TEXT DEFAULT 'old'
);
CREATE TABLE public.api_keys (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    key TEXT NOT NULL
);
CREATE TABLE public.channels (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL
);
"""

LITE = """
CREATE TABLE public.users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    lite_only TEXT
);
CREATE TABLE public.groups (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL
);
CREATE TABLE public.proxies (
    id BIGSERIAL PRIMARY KEY,
    host TEXT NOT NULL
);
CREATE TABLE public.accounts (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    proxy_id BIGINT REFERENCES public.proxies(id) ON DELETE CASCADE
);
CREATE TABLE public.api_keys (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    key VARCHAR(64) NOT NULL
);
CREATE TABLE public.channels (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL
);
"""

MIGRATIONS = """
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL,
    balance NUMERIC(20,8) NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS groups (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL
);
CREATE TABLE IF NOT EXISTS proxies (
    id BIGSERIAL PRIMARY KEY,
    host VARCHAR(255) NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    proxy_id BIGINT REFERENCES proxies(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key VARCHAR(64) NOT NULL
);
CREATE TABLE IF NOT EXISTS channels (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL
);
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 50;
ALTER TABLE api_keys ADD CONSTRAINT fk_api_keys_groups FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE SET NULL;
"""


class SchemaMappingAuditTests(unittest.TestCase):
    def test_parse_columns_defaults_nullability_and_foreign_keys(self):
        tables = audit.parse_schema_sql(
            """
            CREATE TABLE public.accounts (
                id BIGSERIAL PRIMARY KEY,
                credentials JSONB NOT NULL DEFAULT '{}'::jsonb,
                deleted_at TIMESTAMPTZ,
                proxy_id BIGINT REFERENCES proxies(id) ON DELETE SET NULL,
                CONSTRAINT fk_accounts_groups FOREIGN KEY (id) REFERENCES groups(id) ON DELETE CASCADE
            );
            """
        )
        table = tables["public.accounts"]
        self.assertEqual(table.columns["credentials"].type, "jsonb")
        self.assertFalse(table.columns["credentials"].nullable)
        self.assertEqual(table.columns["credentials"].default, "'{}'")
        self.assertTrue(table.columns["deleted_at"].nullable)
        self.assertEqual(len(table.foreign_keys), 2)
        self.assertEqual({fk.target_table for fk in table.foreign_keys}, {"groups", "proxies"})

    def test_alter_add_column_and_constraint_are_applied(self):
        tables = audit.parse_schema_sql(
            """
            CREATE TABLE users (id BIGINT PRIMARY KEY);
            ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(255) NOT NULL DEFAULT '';
            ALTER TABLE ONLY users ADD CONSTRAINT fk_users_groups FOREIGN KEY (id) REFERENCES groups(id);
            """
        )
        self.assertIn("email", tables["public.users"].columns)
        self.assertEqual(tables["public.users"].columns["email"].default, "''")
        self.assertEqual(tables["public.users"].foreign_keys[0].target_table, "groups")

    def test_nested_do_block_foreign_key_is_audited(self):
        tables = audit.parse_schema_sql(
            """
            CREATE TABLE accounts (id BIGINT PRIMARY KEY, parent_account_id BIGINT);
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1) THEN
                    ALTER TABLE accounts ADD CONSTRAINT fk_accounts_parent
                        FOREIGN KEY (parent_account_id) REFERENCES accounts(id) ON DELETE RESTRICT;
                END IF;
            END $$;
            """
        )
        self.assertEqual(len(tables["public.accounts"].foreign_keys), 1)
        self.assertEqual(tables["public.accounts"].foreign_keys[0].target_table, "accounts")

    def test_report_lists_intersection_exclusive_and_definition_differences(self):
        report = audit.build_report(LEGACY, LITE, MIGRATIONS)
        accounts = report["tables"]["accounts"]["legacy"]
        self.assertEqual(accounts["intersection"], ["id", "name", "proxy_id"])
        self.assertEqual(accounts["source_only"], ["legacy_kind"])
        self.assertEqual(accounts["target_only"], ["priority"])
        self.assertTrue(any(item["code"] == "source_column_not_in_target" for item in accounts["manual_confirmation"]))
        self.assertTrue(any(item["code"] == "target_column_missing_in_source" for item in accounts["manual_confirmation"]))
        proxy = report["tables"]["proxies"]["legacy"]
        self.assertTrue(any(item["column"] == "host" for item in proxy["differences"]))

    def test_fk_dependencies_include_core_and_referenced_core(self):
        report = audit.build_report(LEGACY, LITE, MIGRATIONS)
        legacy = report["foreign_key_dependencies"]["legacy"]
        self.assertTrue(any(item["table"] == "public.accounts" and item["target_table"] == "proxies" for item in legacy))
        self.assertTrue(any(item["table"] == "public.api_keys" and item["target_table"] == "users" for item in legacy))

    def test_rendering_and_report_are_deterministic(self):
        first = audit.build_report(LEGACY, LITE, MIGRATIONS)
        second = audit.build_report(LEGACY, LITE, MIGRATIONS)
        self.assertEqual(first, second)
        self.assertEqual(audit.render_json(first), audit.render_json(second))
        self.assertIn("manual confirmation items:", audit.render_text(first))
        json.loads(audit.render_json(first))

    def test_audit_paths_hashes_inputs_and_migration_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "legacy.sql"
            lite = root / "lite.sql"
            migration_dir = root / "migrations"
            migration_dir.mkdir()
            migration_a = migration_dir / "001.sql"
            migration_b = migration_dir / "002.sql"
            legacy.write_text(LEGACY, encoding="utf-8")
            lite.write_text(LITE, encoding="utf-8")
            migration_a.write_text(MIGRATIONS[: MIGRATIONS.index("ALTER TABLE accounts")], encoding="utf-8")
            migration_b.write_text(MIGRATIONS[MIGRATIONS.index("ALTER TABLE accounts") :], encoding="utf-8")
            report = audit.audit_paths(legacy, lite, [migration_dir])
            self.assertEqual(report["format"], audit.FORMAT)
            self.assertEqual(sorted(report["inputs"]["migration_files"]), ["001.sql", "002.sql"])
            self.assertEqual(len(report["inputs"]["legacy_schema_sha256"]), 64)

    def test_rejects_empty_core_table_list(self):
        with self.assertRaises(audit.AuditError) as context:
            audit.build_report(LEGACY, LITE, MIGRATIONS, core_tables=[])
        self.assertEqual(context.exception.code, "empty_core_tables")


if __name__ == "__main__":
    unittest.main()
