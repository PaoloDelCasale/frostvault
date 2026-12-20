"""Kept Cloud Keys are shown, never moved (ADR-0057 amendment, #880).

A file whose Current is still under the key of an earlier path names that path
in its details, can be listed with ``kept_key``, and is counted per Vault for
the Recovery Kit section. The key prefix is the Vault's own: ``vaults/<uuid>/``
in a shared bucket, nothing in a Vault Bucket.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services import directory_aggregates as aggregates
from app.services import kept_cloud_keys
from app.services.archive_versions import ArchiveVersions
from app.services.local_copies import LocalCopies
from tests import catalog_probe
from tests.catalog_support import fingerprint
from tests.fixtures import FrostVaultTestCase, seed_vault

T = "2026-11-03T10:00:00+00:00"
SHARED, BUCKET, TOMBSTONE = 9, 10, 11


class KeptCloudKeysTests(FrostVaultTestCase):
    owner = {"password": "correct horse battery"}

    def setUp(self) -> None:
        super().setUp()
        aggregates.set_maintenance_scheduling_enabled(False)
        self.addCleanup(aggregates.set_maintenance_scheduling_enabled, True)
        with self.database.connect() as connection:
            shared = seed_vault(connection, id=SHARED, name="Photos", source_root="/photos")
            seed_vault(connection, id=BUCKET, name="docs", source_root="/docs",
                       bucket="frostvault-docs-ab12cd34", target={"key_layout": "bucket_root"})
            old = seed_vault(connection, id=TOMBSTONE, name="Old", source_root="/old",
                             lifecycle="tombstone", root_released_at=datetime.now(timezone.utc))
            self.prefix = f"vaults/{shared['uuid']}/"
            old_prefix = f"vaults/{old['uuid']}/"
            # Shared bucket: one renamed in a subfolder, one under its own key.
            self.seed(connection, SHARED, "2026/b.jpg", f"{self.prefix}2026/a.jpg")
            self.seed(connection, SHARED, "same.jpg", f"{self.prefix}same.jpg")
            # The key of the same path in another Vault's prefix is not this file's.
            self.seed(connection, SHARED, "elsewhere.jpg", f"{old_prefix}elsewhere.jpg")
            # Vault Bucket: keys are the paths themselves.
            self.seed(connection, BUCKET, "new.txt", "old.txt")
            self.seed(connection, BUCKET, "kept.txt", "kept.txt")
            self.seed(connection, TOMBSTONE, "c.txt", f"{old_prefix}d.txt")
            # A file without a Current has no cloud key at all.
            LocalCopies(connection).observe_local_copy(
                vault_id=SHARED, path="local.txt", file_type="regular", size=1, mtime_ns=1,
                observed_at=T)
            for vault_id in (SHARED, BUCKET):
                aggregates.rebuild_vault_directory_aggregates(connection, vault_id)
        self.client = self.http_client()
        self.sign_in(send_csrf_header=True)

    @staticmethod
    def seed(connection: Any, vault_id: int, path: str, key: str) -> None:
        """A protected Vault File at ``path`` whose verified Current is at ``key``."""
        file_id = LocalCopies(connection).observe_local_copy(
            vault_id=vault_id, path=path, file_type="regular", size=12, mtime_ns=1, observed_at=T)
        fingerprint(connection, vault_id, path, "a" * 64)
        versions = ArchiveVersions(connection)
        version = versions.begin_replacement(
            file_id, object_key=key, provider_version_id=path, size=12,
            storage_class="DEEP_ARCHIVE", created_at=T)
        versions.promote_replacement(
            file_id, archive_version_id=version, plaintext_sha256="a" * 64, verified_at=T,
            local_generation=catalog_probe.get_file_by_path(connection, vault_id, path)["generation"])

    def answer(self, url: str) -> Any:
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_predicate_uses_each_vaults_own_prefix(self) -> None:
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""SELECT f.vault_id, f.path,
                       {kept_cloud_keys.kept_cloud_key_sql("vault_key_prefix(f.vault_id)")} AS kept,
                       {kept_cloud_keys.kept_cloud_key_path_sql("vault_key_prefix(f.vault_id)")} AS earlier
                    FROM files f LEFT JOIN archive_versions cur ON cur.id = f.current_version_id
                    ORDER BY f.vault_id, f.path""").fetchall()
        self.assertEqual([(row["vault_id"], row["path"], row["kept"], row["earlier"]) for row in rows], [
            (SHARED, "2026/b.jpg", True, "2026/a.jpg"),
            (SHARED, "elsewhere.jpg", True, f"vaults/{self.old_uuid()}/elsewhere.jpg"),
            (SHARED, "local.txt", None, None),
            (SHARED, "same.jpg", False, None),
            (BUCKET, "kept.txt", False, None),
            (BUCKET, "new.txt", True, "old.txt"),
            (TOMBSTONE, "c.txt", True, "d.txt"),
        ])

    def old_uuid(self) -> str:
        with self.database.connect() as connection:
            return str(connection.execute(
                "SELECT uuid FROM vaults WHERE id=%s", (TOMBSTONE,)).fetchone()["uuid"])

    def test_file_details_and_items_name_the_earlier_path(self) -> None:
        detail = self.answer(f"/api/vaults/{SHARED}/files/detail?path=2026/b.jpg")
        self.assertEqual(detail["kept_cloud_key_path"], "2026/a.jpg")
        self.assertIsNone(self.answer(
            f"/api/vaults/{SHARED}/files/detail?path=same.jpg")["kept_cloud_key_path"])
        self.assertIsNone(self.answer(
            f"/api/vaults/{SHARED}/files/detail?path=local.txt")["kept_cloud_key_path"])
        self.assertEqual(self.answer(
            f"/api/vaults/{BUCKET}/files/detail?path=new.txt")["kept_cloud_key_path"], "old.txt")
        listed = {item["path"]: item.get("kept_cloud_key_path")
                  for item in self.answer(f"/api/vaults/{BUCKET}/files")["items"]}
        self.assertEqual(listed, {"kept.txt": None, "new.txt": "old.txt"})

    def test_the_kept_key_filter_lists_the_whole_vault_flat(self) -> None:
        listed = self.answer(f"/api/vaults/{SHARED}/files?kept_key=1&directory=2026")
        self.assertEqual((listed["mode"], listed["total"]), ("search", 2))
        self.assertEqual([(item["path"], item["name"]) for item in listed["items"]],
                         [("2026/b.jpg", "2026/b.jpg"), ("elsewhere.jpg", "elsewhere.jpg")])
        # It combines with a search and with a state.
        found = self.answer(f"/api/vaults/{SHARED}/files?kept_key=true&q=2026")
        self.assertEqual([item["path"] for item in found["items"]], ["2026/b.jpg"])
        self.assertEqual(self.answer(
            f"/api/vaults/{SHARED}/files?kept_key=1&state=cloud_only")["total"], 0)
        self.assertEqual([item["path"] for item in self.answer(
            f"/api/vaults/{BUCKET}/files?kept_key=1")["items"]], ["new.txt"])
        # Without the filter the folder view is unchanged.
        plain = self.answer(f"/api/vaults/{SHARED}/files")
        self.assertEqual(plain["mode"], "browse")
        self.assertEqual(plain["total"], 4)

    def test_the_search_across_vaults_takes_the_filter(self) -> None:
        found = self.answer("/api/files/search?q=.&kept_key=1")
        self.assertEqual(sorted((item["vault_id"], item["path"]) for item in found["items"]),
                         [(SHARED, "2026/b.jpg"), (SHARED, "elsewhere.jpg"), (BUCKET, "new.txt")])

    def test_counts_per_vault_include_a_tombstone_and_skip_vaults_without(self) -> None:
        counts = self.answer("/api/recovery-kit/kept-cloud-keys")
        self.assertEqual(counts, {"vaults": [
            {"vault_id": BUCKET, "vault_name": "docs", "browsable": True, "files": 1},
            {"vault_id": TOMBSTONE, "vault_name": "Old", "browsable": False, "files": 1},
            {"vault_id": SHARED, "vault_name": "Photos", "browsable": True, "files": 2},
        ]})

    def test_no_kept_keys_answer_no_vaults(self) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE files SET current_version_id = NULL, matched_version_id = NULL WHERE path NOT IN ('same.jpg', 'kept.txt')")
        self.assertEqual(self.answer("/api/recovery-kit/kept-cloud-keys"), {"vaults": []})
