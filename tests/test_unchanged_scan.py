"""A full scan costs what changed, not the size of the Vault (#930).

Seams under test:
1. A second scan with nothing changed adds no row to
   ``directory_aggregate_dirty`` and writes no folder rollup.
2. The statements of a scan grow with its batches, not with files or versions.
3. A changed, new, deleted or renamed file, and a version missing in the cloud,
   leave the same rollups a rebuild from scratch computes.
4. The rollups of the rebuild that ends a scan are read without the Vault row,
   and are not written over a newer request.
5. Each Vault of a maintenance sweep has its own transaction.
"""
from __future__ import annotations

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

from app import storage
from app.services import directory_aggregates as aggregates
from app.services.archive_versions import ArchiveVersions
from app.services.local_copies import LocalCopies
from app.services.vaults import VAULT_ROW_SQL
from tests import catalog_probe
from tests.fixtures import FrostVaultTestCase, seed_vault
from tests.test_vault_adoption import _AdoptionFixture

STAMP = "2026-07-21T10:00:00+00:00"
ROLLUP_SQL = f"""
    SELECT path, {", ".join(aggregates._ROLLUP_COLUMNS)}
    FROM directory_aggregates WHERE vault_id=%s ORDER BY path
"""


class _ScanCase(_AdoptionFixture):
    """Real scans of a real tree, with a cloud listing given by the test."""

    def setUp(self) -> None:
        super().setUp()
        self.cloud: dict[str, str] = {}
        self.statements: list[str] = []

    def adopt(self, folders: int, files: int) -> dict:
        for folder in range(folders):
            (self.albums / f"f{folder:03d}").mkdir()
            for index in range(files):
                (self.albums / f"f{folder:03d}" / f"img{index:03d}.jpg").write_bytes(
                    f"{folder}-{index}".encode())
        created = self._adopt()
        self.vault_id = int(created["id"])
        self.addCleanup(storage.runtime_status.pop, self.vault_id, None)
        with self.database.connect() as connection:
            return dict(connection.execute(
                f"{VAULT_ROW_SQL} WHERE v.id=%s", (self.vault_id,)).fetchone())

    def protect_all(self) -> None:
        """Every file gets a verified Current version that the cloud lists."""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT path, encode(local_sha256, 'hex') AS digest, local_size FROM files"
                " WHERE vault_id=%s", (self.vault_id,)).fetchall()
            for row in rows:
                if row["path"] in self.cloud:
                    continue
                self.protect_one(connection, row["path"], row["digest"], row["local_size"])

    def protect_one(self, connection, path, digest, size) -> None:
        version = f"v-{path}"
        file = catalog_probe.get_file_by_path(connection, self.vault_id, path)
        versions = ArchiveVersions(connection)
        identity = versions.begin_replacement(
            file["id"], object_key=path, provider_version_id=version, size=size,
            storage_class="STANDARD", created_at=STAMP)
        versions.promote_replacement(
            file["id"], archive_version_id=identity, plaintext_sha256=digest,
            verified_at=STAMP, local_generation=file["generation"])
        self.cloud[path] = version

    def scan(self, vault: dict, *extra) -> dict:
        items = [{"Key": key, "VersionId": version, "StorageClass": "STANDARD", "Size": 1}
                 for key, version in sorted(self.cloud.items())]
        client = SimpleNamespace(get_paginator=lambda _name: SimpleNamespace(
            paginate=lambda **_kwargs: iter([{"Versions": items}])))
        with ExitStack() as stack:
            for item in (
                patch("app.storage.s3_client", return_value=client),
                patch("app.storage.validate_cloud_vault"),
                patch("app.storage.sync_lifecycle_rules_for_bucket", return_value=0),
                patch("app.storage.queue_auto_uploads", return_value=0),
                patch("app.storage.queue_auto_local_cleanups", return_value=0),
                *extra,
            ):
                stack.enter_context(item)
            return storage.scan_vault(dict(vault))

    def counting(self):
        """Record every statement the application sends."""
        real = psycopg.Cursor.execute
        statements = self.statements

        def execute(cursor, query, *args, **kwargs):
            statements.append(str(query))
            return real(cursor, query, *args, **kwargs)

        return patch.object(psycopg.Cursor, "execute", execute)

    def spying(self, written: list[dict]):
        """Record the rollups each flush writes."""
        real = aggregates._write_rollups

        def write(connection, vault_id, rollups):
            written.append(dict(rollups))
            return real(connection, vault_id, rollups)

        return patch.object(aggregates, "_write_rollups", side_effect=write)

    def flush(self) -> dict:
        return aggregates.process_directory_aggregate_maintenance(vault_id=self.vault_id)

    def rows(self, query: str) -> list[dict]:
        with self.database.connect() as connection:
            return connection.execute(query, (self.vault_id,)).fetchall()

    def assert_rollups_match_the_catalog(self) -> None:
        kept = self.rows(ROLLUP_SQL)
        with self.database.connect() as connection:
            connection.execute("DELETE FROM directory_aggregates WHERE vault_id=%s", (self.vault_id,))
            aggregates.rebuild_vault_directory_aggregates(connection, self.vault_id)
            fresh = connection.execute(ROLLUP_SQL, (self.vault_id,)).fetchall()
            connection.rollback()
        self.assertEqual(kept, fresh)


class UnchangedScanTests(_ScanCase):
    def settle(self, vault: dict) -> None:
        self.scan(vault)
        self.protect_all()
        self.scan(vault)
        self.flush()

    def test_a_second_scan_marks_no_folder_and_rewrites_no_rollup(self) -> None:
        vault = self.adopt(3, 4)
        self.settle(vault)
        before = self.rows("SELECT * FROM files WHERE vault_id=%s ORDER BY path")
        written: list[dict] = []
        result = self.scan(
            vault, self.spying(written), self.counting(),
            patch("app.storage.now_iso", return_value="2026-08-01T10:00:00+00:00"))
        self.assertEqual((result["local"], result["cloud"]), (13, 13))
        self.assertEqual(
            [query for query in self.statements if "INSERT INTO directory_aggregate_dirty" in query], [])
        # The net: the revision that ends the scan rebuilds once, and finds
        # nothing to correct.
        self.assertEqual(written, [{}])
        self.assertEqual(self.flush()["full_rebuilds"], 0)
        # Every row still carries the proof of this scan.
        after = self.rows("SELECT * FROM files WHERE vault_id=%s ORDER BY path")
        self.assertEqual({row["local_seen_at"].isoformat() for row in after}, {"2026-08-01T10:00:00+00:00"})
        self.assertEqual([row["generation"] for row in after], [row["generation"] for row in before])
        checked = self.rows("""SELECT DISTINCT availability_checked_at AS at, availability
                               FROM archive_versions av JOIN files f ON f.id=av.file_id
                               WHERE f.vault_id=%s""")
        self.assertEqual([(row["at"].isoformat(), row["availability"]) for row in checked],
                         [("2026-08-01T10:00:00+00:00", "available")])

    def test_statements_grow_with_the_batches(self) -> None:
        vault = self.adopt(2, 5)
        self.settle(vault)
        with self.counting():
            self.scan(vault)
        few = len(self.statements)
        for index in range(60):
            (self.albums / "f000" / f"more{index:03d}.jpg").write_bytes(b"%d" % index)
        self.scan(vault)
        self.protect_all()
        self.scan(vault)
        self.flush()
        self.statements.clear()
        with self.counting():
            result = self.scan(vault)
        self.assertEqual((result["local"], result["cloud"]), (71, 71))
        # Six times the files and versions, still one batch of each.
        self.assertLessEqual(len(self.statements), few + 3)

    def test_every_change_leaves_the_rollups_of_a_rebuild(self) -> None:
        vault = self.adopt(4, 3)
        self.settle(vault)
        (self.albums / "f000/img000.jpg").write_bytes(b"changed and longer")
        (self.albums / "f001/new.jpg").write_bytes(b"new")
        (self.albums / "f002/img000.jpg").unlink()
        (self.albums / "f003/img000.jpg").rename(self.albums / "f000/moved.jpg")
        del self.cloud["f001/img001.jpg"]
        # Without the rebuild that ends the scan: the marks alone are enough.
        written: list[dict] = []
        self.scan(vault, self.spying(written),
                  patch("app.services.archive_versions.request_vault_rebuild"))
        self.assertEqual(set().union(*written), {"f000", "f001", "f002", "f003"})
        self.assert_rollups_match_the_catalog()
        presence = {row["path"]: row["local_presence"] for row in self.rows(
            "SELECT path, local_presence FROM files WHERE vault_id=%s")}
        self.assertEqual(presence["f002/img000.jpg"], "missing")
        missing = self.rows("""SELECT f.path FROM archive_versions av JOIN files f ON f.id=av.file_id
                               WHERE f.vault_id=%s AND av.availability='missing'""")
        self.assertEqual([row["path"] for row in missing], ["f001/img001.jpg"])


class RebuildLockTests(FrostVaultTestCase):
    owner = None

    def setUp(self) -> None:
        super().setUp()
        with self.database.connect() as connection:
            for vault_id in (2, 3):
                seed_vault(connection, id=vault_id, source_root=f"/source{vault_id}")
                LocalCopies(connection).observe_local_copy(
                    vault_id=vault_id, path="folder/a.txt", file_type="regular", size=1, mtime_ns=1,
                    observed_at=STAMP)
                aggregates.request_vault_rebuild(connection, vault_id)

    def status(self, vault_id: int) -> str:
        with self.database.connect() as connection:
            return connection.execute(
                "SELECT status FROM directory_aggregate_status WHERE vault_id=%s", (vault_id,),
            ).fetchone()["status"]

    def interrupted(self, action):
        """Run ``action`` once, right after the rollups of a rebuild were read."""
        real = aggregates._compute_vault_rollups
        done = []

        def compute(connection, vault_id):
            rollups = real(connection, vault_id)
            if not done:
                done.append(vault_id)
                action(vault_id)
            return rollups

        return patch.object(aggregates, "_compute_vault_rollups", side_effect=compute)

    def test_the_vault_row_is_free_while_the_rollups_are_read(self) -> None:
        def write(vault_id):
            with self.database.connect() as connection:
                connection.execute("SET lock_timeout='500ms'")
                LocalCopies(connection).observe_local_copy(
                    vault_id=vault_id, path="folder/b.txt", file_type="regular", size=5, mtime_ns=1,
                    observed_at=STAMP)

        with self.interrupted(write):
            aggregates.process_directory_aggregate_maintenance(vault_id=2)
        # The file written meanwhile left its own mark: the next flush reads it.
        aggregates.process_directory_aggregate_maintenance(vault_id=2)
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT item_count, total_size FROM directory_aggregates WHERE vault_id=2").fetchone()
        self.assertEqual((row["item_count"], row["total_size"]), (2, 6))

    def test_a_rebuild_requested_meanwhile_is_left_to_the_next_flush(self) -> None:
        def request(vault_id):
            with self.database.connect() as connection:
                aggregates.request_vault_rebuild(connection, vault_id)

        with self.interrupted(request):
            result = aggregates.process_directory_aggregate_maintenance(vault_id=2)
        self.assertEqual((result["full_rebuilds"], self.status(2)), (0, "rebuild_required"))
        result = aggregates.process_directory_aggregate_maintenance(vault_id=2)
        self.assertEqual((result["full_rebuilds"], self.status(2)), (1, "ready"))

    def test_a_sweep_commits_each_vault_before_it_reads_the_next(self) -> None:
        real = aggregates._compute_vault_rollups

        def compute(connection, vault_id):
            if vault_id == 3:
                self.assertEqual(self.status(2), "ready")
                with self.database.connect() as other:
                    other.execute("SELECT id FROM vaults WHERE id=2 FOR UPDATE NOWAIT")
            return real(connection, vault_id)

        with patch.object(aggregates, "_compute_vault_rollups", side_effect=compute):
            result = aggregates.process_directory_aggregate_maintenance()
        self.assertEqual((result["vaults"], result["full_rebuilds"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
