"""CPU-safe PostgreSQL migration catalog policy tests."""

from __future__ import annotations

import unittest
from importlib import resources

from agent_music.postgres_migrations import (
    POSTGRES_MIGRATIONS,
    PostgresMigration,
    PostgresMigrationError,
    validate_postgres_migration_catalog,
)

EXPECTED_SHA256 = {
    1: "9ebe14df2d5bad6dff3cc7cff07f3d93299f68019726d631b6d09e61c1158149",
    2: "f234f2ff8ad1af4881ebf4a937076e61ca969536339cfe6277fd57527cf65876",
    3: "ff2a956f2d2b635f9df7854a766a6cc65f3993e77e5961b4a309cc79c22cf70e",
    4: "121232d5ae4a6ae554e8081deefb7cc9649002b194c1dfa6aa5e1e08fa37b59d",
    5: "5ef9b936dd9f91764f60002b3566a24f8f571224e50067df02b9c6d97d2df607",
    6: "1ca8a72c9d1298e9c52b7a26d879a15777174e8d2c67d0fb65e26b57d1112c45",
    7: "e635a48bd148ebcba533d43a866dffa6b93c5d7ed9d5e51c18c65f3203768bb0",
    8: "0958ca81e09ae250badbf5e23cc392e22dba2e81cba8bcf71becb13ba010ff91",
    9: "20ed5f7d2e0ab352a21bcebc1935c2a15b91a5af4406e3c8266ef935a8d43502",
    10: "454a972429b860ddbce69d19a4a714521d18e3b7045b14604548c7266eff8ede",
    11: "d4f02226394bd63db5288fa944dd5b16dd46d39f832b6e46c1ca704ea8035d4f",
    12: "c9ce7c06c5614c48d30979100d8c8128aa902c7045de107ef3e25f5133237ee9",
    13: "e697ad310245f88571b009a4a2c6d92e924b8521c7ae80a491e3f37b586939a4",
}


class PostgresMigrationCatalogTests(unittest.TestCase):
    def test_catalog_is_ordered_packaged_and_checksum_stable(self) -> None:
        validate_postgres_migration_catalog()
        self.assertEqual(
            [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13],
            [item.version for item in POSTGRES_MIGRATIONS],
        )
        for migration in POSTGRES_MIGRATIONS:
            with self.subTest(version=migration.version):
                resource = resources.files("agent_music").joinpath(migration.resource)
                self.assertTrue(resource.is_file())
                self.assertEqual(EXPECTED_SHA256[migration.version], migration.read()[1])

    def test_catalog_rejects_gaps_duplicates_and_ambiguous_names(self) -> None:
        valid = POSTGRES_MIGRATIONS[0]
        cases = (
            (
                valid,
                PostgresMigration(3, "gap", "migrations/postgresql/0003_add_gap.sql"),
            ),
            (valid, valid),
            (
                PostgresMigration(
                    1,
                    "ambiguous",
                    "migrations/postgresql/0001_job_queue.sql",
                ),
            ),
        )
        for catalog in cases:
            with self.subTest(catalog=catalog), self.assertRaises(PostgresMigrationError):
                validate_postgres_migration_catalog(catalog)


if __name__ == "__main__":
    unittest.main()
