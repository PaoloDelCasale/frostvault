"""Cloud deletion of excluded files that are still on the server (ADR-0061).

Real admission, group claim and worker on a disposable PostgreSQL 16 database
(fixtures of ``tests.test_cloud_deletion_selection``). The request covers only
files the Vault's rules exclude whose Local Copy is present; each member is
checked again alone at execution, so a file no longer on the server, or
included again, keeps its cloud copy.
"""
from __future__ import annotations

import unittest
import uuid
from datetime import datetime, timedelta, timezone

import psycopg

from app import storage
from app.services import cloud_deletion
from app.services.local_copies import LocalCopies
from app.services.operation_policies import OperationPolicy, queue_auto_uploads, set_policy
from tests.test_cloud_deletion_selection import SelectionFixture

RULE = "cache/**"


class ExcludedFilesCase(SelectionFixture):

    def setUp(self) -> None:
        super().setUp()
        self.ids = {name: self.put(f"cache/{name}", name.encode()) for name in ("a.bin", "b.bin")}

    def exclude(self, *globs: str) -> None:
        with self.db() as connection:
            set_policy(connection, 2, OperationPolicy(exclude_globs=globs))

    def ask(self, **selection) -> cloud_deletion.ScheduledDeletion:
        selection.setdefault("directories", ["cache"])
        return self.schedule(paths=selection.pop("paths", []), excluded_files=True, **selection)

    def current(self, file_id: str) -> str | None:
        return self.rows("SELECT current_version_id FROM files WHERE id=%s", file_id)[0][
            "current_version_id"]

    def job_of(self, group_id: str, file_id: str) -> dict:
        return self.rows("SELECT * FROM jobs WHERE group_id=%s AND file_id=%s", group_id, file_id)[0]


class SelectionTests(ExcludedFilesCase):

    def test_only_excluded_files_still_on_the_server_are_covered(self) -> None:
        self.cloud_only_at("cache/lost.bin", b"only copy")
        self.put("cache/new.bin", b"never uploaded", upload=False)
        self.exclude(RULE)
        preview = self.preview(directories=["cache"], excluded_files=True)
        self.assertEqual((preview.object_count, preview.skipped), (2, {"not_on_server": 1}))
        self.assertEqual((preview.no_local_copy_count, preview.duplicate_count), (0, 0))
        scheduled = self.ask()
        self.assertEqual(self.scheduled_paths(scheduled.group_id), ["cache/a.bin", "cache/b.bin"])
        # The ordinary deletion still covers Cloud-only files alone.
        ordinary = self.preview(directories=["cache"])
        self.assertEqual((ordinary.object_count, ordinary.skipped), (1, {"present_locally": 3}))

    def test_a_file_the_vault_still_uploads_is_never_covered(self) -> None:
        self.exclude("cache/a.bin")
        preview = self.preview(directories=["cache"], excluded_files=True)
        self.assertEqual((preview.object_count, preview.skipped), (1, {"not_excluded": 1}))
        with self.assertRaisesRegex(cloud_deletion.CloudDeletionError, "No excluded file"):
            self.ask(directories=[], paths=["cache/b.bin"])

    def test_a_rule_with_query_characters_covers_only_its_own_files(self) -> None:
        self.put("100% {tmp}/c.bin", b"c")
        self.exclude("100% {tmp}/**")
        preview = self.preview(directories=["100% {tmp}", "cache"], excluded_files=True)
        self.assertEqual((preview.object_count, preview.skipped), (1, {"not_excluded": 2}))

    def test_the_disk_decides_in_a_folder_that_is_not_observed(self) -> None:
        self.exclude(RULE)
        (self.source / "cache/a.bin").unlink()  # the catalog still says present
        (self.source / "cache/b.bin").unlink()
        (self.source / "cache/b.bin").symlink_to(self.file)
        preview = self.preview(directories=["cache"], excluded_files=True)
        self.assertEqual((preview.object_count, preview.skipped), (0, {"not_on_server": 2}))

    def test_a_whole_view_or_vault_is_refused(self) -> None:
        self.exclude(RULE)
        for selection in ({"listing": cloud_deletion.ListingFilter()}, {"whole_vault": True}):
            with self.subTest(selection), self.assertRaises(cloud_deletion.CloudDeletionError):
                self.preview(excluded_files=True, **selection)


class ExecutionTests(ExcludedFilesCase):

    def run_group(self, scheduled: cloud_deletion.ScheduledDeletion) -> None:
        """Runs the group as the scheduler does: a revoked lead hands it on."""
        for _ in range(3):
            waiting = self.rows(
                "SELECT id FROM jobs WHERE group_id=%s AND status IN ('pending_delay', 'queued') "
                "ORDER BY id", scheduled.group_id)
            if not waiting:
                return
            self.run_purge(int(waiting[0]["id"]))

    def test_the_cloud_copies_go_and_the_files_stay(self) -> None:
        self.exclude(RULE)
        self.run_group(self.ask())
        for name, file_id in self.ids.items():
            self.assertIsNone(self.current(file_id))
            self.assertEqual((self.source / "cache" / name).read_bytes(), name.encode())
        self.assertEqual(len(self.provider.deleted), 2)
        self.assertEqual(self.rows("SELECT id FROM cleanup_batches"), [])
        states = self.rows("SELECT local_presence FROM files WHERE path LIKE 'cache/%%'")
        self.assertEqual({r["local_presence"] for r in states}, {"present"})

    def test_a_file_gone_from_the_server_keeps_its_copy_alone(self) -> None:
        for gone in ("a.bin", "b.bin"):  # the lead of the group, then another member
            with self.subTest(gone):
                self.setUp()
                self.exclude(RULE)
                scheduled = self.ask()
                (self.source / "cache" / gone).unlink()
                self.run_group(scheduled)
                kept = self.job_of(scheduled.group_id, self.ids[gone])
                self.assertEqual(kept["status"], "cancelled")
                self.assertIn("no longer on the server", kept["message"])
                self.assertIsNotNone(self.current(self.ids[gone]))
                [other] = [i for name, i in self.ids.items() if name != gone]
                self.assertIsNone(self.current(other))
                self.assertEqual(len(self.provider.deleted), 1)

    def test_a_file_included_again_unnoticed_is_kept_at_execution(self) -> None:
        self.exclude(RULE)
        scheduled = self.ask()
        self.exclude("cache/a.bin")
        self.run_group(scheduled)
        self.assertIsNone(self.current(self.ids["a.bin"]))
        self.assertIsNotNone(self.current(self.ids["b.bin"]))
        self.assertIn(cloud_deletion.INCLUDED_AGAIN,
                      self.job_of(scheduled.group_id, self.ids["b.bin"])["message"])

    def ask_ago(self, **age) -> cloud_deletion.ScheduledDeletion:
        return self.ask(requested_at=(datetime.now(timezone.utc) - timedelta(**age)).isoformat())

    def test_it_runs_after_24_hours(self) -> None:
        self.exclude(RULE)
        self.run_group(self.ask_ago(hours=24, minutes=1))
        self.assertEqual(len(self.provider.deleted), 2)

    def test_nothing_runs_before_the_24_hours(self) -> None:
        self.exclude(RULE)
        scheduled = self.ask_ago(hours=23, minutes=50)
        self.assertIsNone(self.claim_group(scheduled.job_ids[0]))
        with self.db() as connection:
            cancelled = cloud_deletion.cancel_cloud_deletion(
                connection, vault_id=2, group_id=scheduled.group_id, actor="owner",
                cancelled_at=storage.now_iso())
        self.assertEqual(cancelled.cancelled_count, 2)

    def test_observing_or_changing_the_file_does_not_withdraw_the_request(self) -> None:
        self.exclude("cache/*.bin")  # not an Excluded Folder: still observed
        scheduled = self.ask()
        target = self.source / "cache/a.bin"
        target.write_bytes(b"new local content")
        stat = target.stat()
        with self.db() as connection:
            LocalCopies(connection).observe_local_copy(
                vault_id=2, path="cache/a.bin", file_type="regular", size=stat.st_size,
                mtime_ns=stat.st_mtime_ns, observed_at=storage.now_iso())
        self.assertEqual(self.statuses(scheduled.group_id), ["pending_delay"] * 2)
        self.run_group(scheduled)
        self.assertIsNone(self.current(self.ids["a.bin"]))
        self.assertEqual(target.read_bytes(), b"new local content")

    def test_a_file_included_after_the_deletion_is_uploaded_again(self) -> None:
        self.exclude(RULE)
        self.run_group(self.ask())
        with self.db() as connection:
            set_policy(connection, 2, OperationPolicy(auto_upload=True, stability_seconds=0,
                                                      exclude_globs=("report.txt",)))
            queued = queue_auto_uploads(
                connection, vault_id=2, source_root=str(self.source),
                now=datetime.now(timezone.utc) + timedelta(minutes=10))
        self.assertEqual(queued, 2)

    def test_the_schema_grants_it_only_for_such_a_request(self) -> None:
        """A request not marked ``excluded_files`` never covers a present file."""
        self.exclude(RULE)
        for marked in (True, False):
            with self.subTest(marked), self.db() as connection:
                group = str(uuid.uuid4())
                file_id = self.ids["a.bin"]
                connection.execute(
                    "INSERT INTO job_groups(id, vault_id, path, created_at) VALUES (%s, 2, 'cache', now())",
                    (group,))
                connection.execute(
                    "INSERT INTO cloud_purge_requests(group_id, excluded_files) VALUES (%s, %s)",
                    (group, marked))
                job = connection.execute(
                    """INSERT INTO jobs(vault_id, file_id, archive_version_id, group_id, action, status, origin)
                       VALUES (2, %s, %s, %s, 'cloud-purge', 'cleaning', 'manual') RETURNING *""",
                    (file_id, self.current(file_id), group)).fetchone()
                vault = cloud_deletion.lock_vault(connection, 2)
                freeze = lambda: cloud_deletion.freeze_grants(  # noqa: E731
                    connection, vault=vault, group_id=group, jobs=[job], provider="s3")
                if marked:
                    self.assertEqual(len(freeze()), 1)
                else:
                    with self.assertRaises(psycopg.errors.RestrictViolation):
                        freeze()
                connection.rollback()


class HttpTests(ExcludedFilesCase):

    owner = {}

    def setUp(self) -> None:
        super().setUp()
        self.client = self.http_client()
        self.headers = self.sign_in(
            reauthenticated_until=datetime.now(timezone.utc).isoformat()).csrf_headers

    def post(self, path: str, body: dict, status: int = 200) -> dict:
        response = self.client.post(f"/api/vaults/2/{path}", json=body, headers=self.headers)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_exclude_delete_and_include_again_withdraws_the_deletion(self) -> None:
        item = {"path": "cache", "is_directory": True}
        self.post("exclusions/exclude", item)
        body = {"directories": ["cache"], "excluded_files": True}
        preview = self.post("cloud-deletion/preview", body)
        self.assertEqual((preview["object_count"], preview["excluded_files"], preview["mode"]),
                         (2, True, "selection"))
        confirm = {**body, "confirmation": "Docs"}
        self.post("cloud-purge", confirm, 409)  # without its fingerprint
        done = self.post("cloud-purge", {**confirm, "fingerprint": preview["fingerprint"]}, 202)
        self.assertEqual(self.statuses(done["group_id"]), ["pending_delay"] * 2)
        # Another rule changes: the files are still excluded, the request stands.
        self.post("operation-policy/globs",
                  {"field": "exclude_globs", "action": "add", "glob": "*.tmp"})
        self.assertEqual(self.statuses(done["group_id"]), ["pending_delay"] * 2)
        self.post("exclusions/include", item)
        self.assertEqual(self.statuses(done["group_id"]), ["cancelled"] * 2)
        self.assertTrue(all(self.current(file_id) for file_id in self.ids.values()))

    def test_it_needs_named_items_and_no_duplicate_filter(self) -> None:
        for extra in ({"listing": {"state": "excluded"}}, {"directories": ["cache"], "duplicates_only": True}):
            with self.subTest(extra):
                self.post("cloud-deletion/preview", {"excluded_files": True, **extra}, 422)


if __name__ == "__main__":
    unittest.main()
