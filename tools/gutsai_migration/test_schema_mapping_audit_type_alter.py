import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_mapping_audit import parse_schema_sql


class SchemaMappingAuditTypeAlterTests(unittest.TestCase):
    def test_alter_column_type_updates_existing_column(self):
        tables = parse_schema_sql(
            """
            CREATE TABLE public.api_keys (id bigint NOT NULL, key varchar(64) NOT NULL);
            ALTER TABLE public.api_keys ALTER COLUMN key TYPE VARCHAR(128);
            """
        )
        self.assertEqual(tables["public.api_keys"].columns["key"].type, "varchar(128)")

    def test_set_data_type_form_is_supported(self):
        tables = parse_schema_sql(
            """
            CREATE TABLE public.api_keys (id bigint NOT NULL, key varchar(64) NOT NULL);
            ALTER TABLE public.api_keys ALTER COLUMN key SET DATA TYPE varchar(128);
            """
        )
        self.assertEqual(tables["public.api_keys"].columns["key"].type, "varchar(128)")


if __name__ == "__main__":
    unittest.main()
