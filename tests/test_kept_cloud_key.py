"""Kept Cloud Keys: a rename of a cold Current keeps its cloud key (#877, ADR-0057).

Real admission, claim and ``storage.process_job`` on a disposable PostgreSQL 16
database; the S3 transport is the synthetic ``VersionedProvider``.

Covered: a rename of a Current in GLACIER/DEEP_ARCHIVE that is not restored
completes with its key kept (HEAD of the exact Current only: no restore, no
copy attempt, no Problem); a restored cold Current is copied as before; a
storage-class change (manual or Vault move) of a Current under a Kept Cloud Key
copies straight to the current path's key in the target class and removes the
superseded version exactly; the same class completes without a copy. A new,
different file that later appears at the old path uploads to the old key next
to the kept Current, which is never removed, superseded or blocking there.
"""
from __future__ import annotations

import json
import unittest

from app import storage
from app.services import notifications, vault_moves
from app.services.local_copies import LocalCopies
from app.services.s3_copy import COPY_TOKEN_KEY
from tests.test_rename_sync import CopyWorkerFixture
from tests.test_upload_worker import A, B, sha

RESTORED = 'ongoing-request="false", expiry-date="Fri, 20 Nov 2026 00:00:00 GMT"'
PLAN = {"transitions": [{"days": 30, "storage_class": "STANDARD_IA"},
                        {"days": 120, "storage_class": "GLACIER"},
                        {"days": 300, "storage_class": "DEEP_ARCHIVE"}]}


class KeptCloudKeyTests(CopyWorkerFixture):

    # -- helpers -------------------------------------------------------------

    def cold(self, storage_class: str = "DEEP_ARCHIVE") -> dict:
        """A protected file whose Current a lifecycle rule moved to ``storage_class``."""
        before = self.protected()
        self.provider.classes[self.key, before["provider_version_id"]] = storage_class
        with self.db() as connection:
            connection.execute("UPDATE archive_versions SET storage_class=%s WHERE id=%s",
                               (storage_class, before["id"]))
        return before

    def kept(self, storage_class: str = "DEEP_ARCHIVE") -> dict:
        """A cold Current renamed to ``renamed.txt``: its key is kept."""
        before = self.cold(storage_class)
        self.rename()
        job_id = self.admit("rename", "renamed.txt")
        self.run_job(job_id)
        self.assertEqual(self.job(job_id)["message_key"], "job.rename_key_kept")
        return before

    def restored(self, version: dict) -> None:
        self.provider.restores[self.old_key, version["provider_version_id"]] = RESTORED

    def current(self, file_id: str | None = None) -> dict:
        row = self.rows("SELECT current_version_id FROM files WHERE id=%s", file_id or self.file_id)[0]
        return self.version(row["current_version_id"])

    def new_file_at(self, path: str, payload: bytes) -> str:
        """A different file that appears at ``path`` (the renamed file's old path)."""
        local = self.source / path
        local.write_bytes(payload)
        stat = local.stat()
        with self.db() as connection:
            return LocalCopies(connection).observe_local_copy(
                vault_id=2, path=path, file_type="regular", size=stat.st_size,
                mtime_ns=stat.st_mtime_ns, observed_at=storage.now_iso())

    def upload(self, file_id: str) -> int:
        with self.db() as connection:
            job = connection.execute(
                "INSERT INTO jobs(vault_id, file_id, action, status, origin, total_bytes) "
                "VALUES (2, %s, 'upload', 'queued', 'manual', 1) RETURNING id", (file_id,)).fetchone()
            connection.execute("INSERT INTO job_uploads(job_id, verification_mode) "
                               "VALUES (%s, 's3_checksum')", (job["id"],))
        self.run_job(job["id"])
        return int(job["id"])

    def assert_kept(self, before: dict) -> None:
        """The renamed file is still protected by the same Current under its old key."""
        current = self.current()
        self.assertEqual(current["id"], before["id"])
        self.assertEqual((current["object_key"], current["integrity"]), (self.old_key, "verified"))
        self.assertIn((self.old_key, before["provider_version_id"]), self.provider.objects)

    # -- the rename ----------------------------------------------------------

    def test_a_cold_rename_completes_with_the_key_kept(self) -> None:
        before = self.cold("DEEP_ARCHIVE")
        with self.db() as connection:
            notifications.set_problem(connection, key=f"upload_reconciliation:{self.file_id}",
                                      event="upload_reconciliation", vault_id=2, active=True,
                                      email=False)
        self.rename()
        job_id = self.admit("rename", "renamed.txt")
        self.run_job(job_id)
        job = self.job(job_id)
        self.assertEqual((job["status"], job["message_key"], job["message_params"]),
                         ("completed", "job.rename_key_kept", {"storage_class": "DEEP_ARCHIVE"}))
        self.assert_kept(before)
        # One HEAD of the exact Current, nothing else.
        self.assertEqual((self.provider.copies, self.provider.puts, self.provider.restores,
                          self.provider.deleted, self.attempts()), (0, 1, {}, [], []))
        row = self.file_row()
        self.assertEqual((row["path"], row["reconciliation_block"]), ("renamed.txt", None))
        problem = self.rows("SELECT problem_status FROM notifications WHERE dedupe_key=%s",
                            f"upload_reconciliation:{self.file_id}")
        self.assertEqual(problem, [{"problem_status": "resolved"}])

    def test_a_restored_cold_current_is_copied_to_the_new_key(self) -> None:
        before = self.cold("GLACIER")
        self.provider.restores[self.key, before["provider_version_id"]] = RESTORED
        self.rename()
        job_id = self.admit("rename", "renamed.txt")
        self.run_job(job_id)
        current = self.assert_current(job_id, A)
        self.assertEqual(self.job(job_id)["message_key"], "job.rename_verified")
        self.assertEqual(current["storage_class"], "GLACIER")
        self.assertEqual(self.provider.deleted, [(self.old_key, before["provider_version_id"])])
        self.assertEqual(self.provider.copies, 1)

    # -- storage-class changes of a Kept Cloud Key ---------------------------

    def test_a_storage_class_change_lands_on_the_current_paths_key(self) -> None:
        before = self.kept("DEEP_ARCHIVE")
        job_id = self.admit("storage-class", "renamed.txt", target_storage_class="STANDARD")
        self.run_job(job_id)
        # A manual change may warm through one restore of the exact source.
        self.assertEqual(self.job(job_id)["status"], "restoring")
        self.assertEqual(list(self.provider.restores), [(self.old_key, before["provider_version_id"])])
        self.assertEqual((self.provider.copies, self.attempts()), (0, []))
        self.restored(before)
        with self.db() as connection:
            connection.execute("UPDATE jobs SET updated_at=now() - interval '1 day' WHERE id=%s", (job_id,))
        self.run_job(job_id)
        current = self.assert_current(job_id, A)
        self.assertEqual(self.job(job_id)["message_key"], "job.storage_class_completed")
        self.assertEqual(current["storage_class"], "STANDARD")
        self.assertEqual(self.provider.classes[self.key, current["provider_version_id"]], "STANDARD")
        (attempt,) = self.attempts()
        self.assertEqual((attempt["purpose"], attempt["source_key"], attempt["destination_key"]),
                         ("storage-class", self.old_key, self.key))
        self.assertEqual(self.provider.objects[self.key, current["provider_version_id"]][1][COPY_TOKEN_KEY],
                         str(attempt["token"]))
        # One copy does both; the superseded version is removed exactly.
        self.assertEqual(self.provider.copies, 1)
        self.assertEqual(self.provider.deleted, [(self.old_key, before["provider_version_id"])])
        self.assertEqual(self.rows("SELECT id FROM archive_versions WHERE file_id=%s", self.file_id),
                         [{"id": current["id"]}])
        self.assertEqual(current["verified_at"], before["verified_at"])

    def test_the_same_class_on_a_kept_key_completes_without_a_copy(self) -> None:
        before = self.kept("DEEP_ARCHIVE")
        with self.db() as connection:
            job_id = connection.execute(
                "INSERT INTO jobs(vault_id, file_id, archive_version_id, action, status, origin) "
                "VALUES (2, %s, %s, 'storage-class', 'queued', 'manual') RETURNING id",
                (self.file_id, before["id"])).fetchone()["id"]
            connection.execute("INSERT INTO job_storage_class_changes(job_id, target_storage_class) "
                               "VALUES (%s, 'DEEP_ARCHIVE')", (job_id,))
        self.run_job(job_id)
        job = self.job(job_id)
        self.assertEqual((job["status"], job["message_key"]),
                         ("completed", "job.storage_class_skipped_same"), job["message"])
        self.assertEqual((self.provider.copies, self.provider.restores, self.attempts()), (0, {}, []))
        self.assert_kept(before)

    def test_a_vault_move_of_a_kept_key_lands_on_the_current_paths_key(self) -> None:
        with self.db() as connection:
            connection.execute("UPDATE vaults SET storage_plan=%s::jsonb WHERE id=2", (json.dumps(PLAN),))
        before = self.kept("GLACIER")
        self.restored(before)
        with self.db() as connection:
            (job_id,) = vault_moves.schedule(connection, vault_id=2, target="DEEP_ARCHIVE", user_id=1,
                                             acknowledged=True, timestamp=storage.now_iso())["job_ids"]
        self.run_job(job_id)
        current = self.assert_current(job_id, A)
        self.assertEqual(current["storage_class"], "DEEP_ARCHIVE")
        self.assertEqual(self.provider.deleted, [(self.old_key, before["provider_version_id"])])
        self.assertEqual(self.provider.copies, 1)
        self.assertEqual(list(self.provider.restores), [(self.old_key, before["provider_version_id"])],
                         "a Vault move never requests a restore")

    def test_a_vault_move_never_restores_a_kept_key(self) -> None:
        with self.db() as connection:
            connection.execute("UPDATE vaults SET storage_plan=%s::jsonb WHERE id=2", (json.dumps(PLAN),))
        before = self.kept("GLACIER")
        with self.db() as connection:
            with self.assertRaisesRegex(vault_moves.MoveBlocked, "No eligible files"):
                vault_moves.schedule(connection, vault_id=2, target="DEEP_ARCHIVE", user_id=1,
                                     acknowledged=True, timestamp=storage.now_iso())
        self.assertEqual((self.provider.restores, self.provider.copies), ({}, 0))
        self.assert_kept(before)

    def test_a_storage_class_copy_targets_only_its_own_key_or_the_current_paths(self) -> None:
        # Migration 0020: the copy guard of the catalog, not only the worker.
        before = self.kept("DEEP_ARCHIVE")
        with self.db() as connection:
            job_id = connection.execute(
                "INSERT INTO jobs(vault_id, file_id, archive_version_id, action, status, origin) "
                "VALUES (2, %s, %s, 'storage-class', 'queued', 'manual') RETURNING id",
                (self.file_id, before["id"])).fetchone()["id"]
            file = connection.execute("SELECT path, path_since FROM files WHERE id=%s",
                                      (self.file_id,)).fetchone()
            vault = connection.execute("SELECT source_root FROM vaults WHERE id=2").fetchone()

        def attempt(destination: str) -> None:
            with self.db() as connection:
                connection.execute(
                    """INSERT INTO copy_attempts(
                           vault_id, file_id, job_id, purpose, source_key, source_provider_version_id,
                           destination_key, storage_class, size, plaintext_sha256, path, path_since,
                           source_root, provider, inventory_versions, inventory_markers)
                       VALUES (2, %s, %s, 'storage-class', %s, %s, %s, 'STANDARD', %s, %s, %s, %s,
                               %s, 'test', '{}', '{}')""",
                    (self.file_id, job_id, self.old_key, before["provider_version_id"], destination,
                     before["size"], bytes(before["plaintext_sha256"]), file["path"],
                     file["path_since"], vault["source_root"]))
                connection.rollback()

        attempt(self.old_key)  # in place
        attempt(self.key)  # to the current path's key
        with self.assertRaisesRegex(Exception, "verified Current of its own Vault File"):
            attempt(f"vaults/{self.uuid}/elsewhere.txt")

    # -- a new file at the old path ------------------------------------------

    def test_a_new_file_at_the_old_path_uploads_beside_the_kept_current(self) -> None:
        before = self.kept("DEEP_ARCHIVE")
        other = self.new_file_at("report.txt", B)
        first = self.upload(other)
        self.assertEqual(self.job(first)["status"], "completed", self.job(first)["message"])
        landed = self.current(other)
        self.assertEqual((landed["object_key"], landed["integrity"]), (self.old_key, "verified"))
        self.assertEqual(bytes(landed["plaintext_sha256"]), sha(B))
        self.assertEqual(self.provider.deleted, [])
        self.assert_kept(before)

        # The new file changes: only its own superseded version is removed.
        (self.source / "report.txt").write_bytes(B + b" v2")
        self.new_file_at("report.txt", B + b" v2")
        second = self.upload(other)
        self.assertEqual(self.job(second)["status"], "completed", self.job(second)["message"])
        self.assertEqual(self.provider.deleted, [(self.old_key, landed["provider_version_id"])])
        self.assert_kept(before)

        # The renamed file's class change moves it to its own key and removes
        # exactly its old version; the other file's Current stays.
        newest = self.current(other)
        self.restored(before)
        job_id = self.admit("storage-class", "renamed.txt", target_storage_class="STANDARD")
        self.run_job(job_id)
        current = self.assert_current(job_id, A)
        self.assertEqual(current["object_key"], self.key)
        self.assertEqual(self.provider.deleted, [(self.old_key, landed["provider_version_id"]),
                                                 (self.old_key, before["provider_version_id"])])
        self.assertEqual(self.current(other)["id"], newest["id"])
        self.assertIn((self.old_key, newest["provider_version_id"]), self.provider.objects)


if __name__ == "__main__":
    unittest.main()
