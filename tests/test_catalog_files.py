"""One row per Vault File: Local Copy, observation token and explicit states (#587).

Seams: ``LocalCopies`` observation and fingerprint publication, the
``ArchiveVersions`` replacement methods, and the ``files`` / ``archive_versions`` constraints of the
``0001_baseline`` schema (ADR-0035) on a disposable PostgreSQL database.
"""
from __future__ import annotations

import inspect
import unittest
import uuid
from unittest.mock import patch

import psycopg

from app.services.archive_versions import ArchiveVersions, ReplacementInProgress, StaleReplacement
from app.services.file_listing import FileListing
from app.services.local_copies import LocalCopies
from app.services.file_renames import FileRenames
from tests.catalog_support import fingerprint, protect, sha256_hex
from tests import catalog_probe
from tests.fixtures import FrostVaultTestCase, seed_vault

DIGEST_A = sha256_hex(b"content-a")
DIGEST_B = sha256_hex(b"content-b")
T0 = "2026-07-21T10:00:00+00:00"
T1 = "2026-07-21T11:00:00+00:00"
T2 = "2026-07-21T12:00:00+00:00"


class _Fixture(FrostVaultTestCase):
    owner = None

    def setUp(self) -> None:
        super().setUp()
        self.connection = self.database.connect()
        self.addCleanup(self.connection.close)
        seed_vault(self.connection, id=2, source_root="/source")
        self.local_copies = LocalCopies(self.connection)

    def observe(self, path: str = "a.txt", *, size: int = 9, mtime_ns: int = 100,
                at: str = T0, **extra) -> str:
        return self.local_copies.observe_local_copy(
            vault_id=2, path=path, file_type=extra.pop("file_type", "regular"),
            size=size, mtime_ns=mtime_ns, observed_at=at, **extra,
        )

    def file(self, path: str = "a.txt") -> dict:
        return catalog_probe.get_file_by_path(self.connection, 2, path)

    def rejects(self, statement: str, params=(), error=psycopg.errors.IntegrityError) -> None:
        self.connection.execute("SAVEPOINT rejected")
        with self.assertRaises(error):
            self.connection.execute(statement, params)
        self.connection.execute("ROLLBACK TO SAVEPOINT rejected")


class LocalCopyTests(_Fixture):
    def test_native_types_keep_nanosecond_mtimes_exact(self) -> None:
        types = {
            row["column_name"]: row["data_type"]
            for row in self.connection.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name IN ('files', 'file_path_history') "
                "AND NOT (table_name='file_path_history' AND column_name='id')"
            ).fetchall()
        }
        self.assertEqual(types["id"], "uuid")
        self.assertEqual(types["local_mtime_ns"], "bigint")
        self.assertEqual(types["local_sha256"], "bytea")
        for column in ("path_since", "local_observed_at", "local_seen_at",
                       "pending_since", "cloud_since", "valid_from", "valid_to"):
            self.assertEqual(types[column], "timestamp with time zone", column)
        for column in ("matched_version_id", "held_version_id", "current_version_id",
                       "file_id"):
            self.assertEqual(types[column], "uuid", column)
        for mtime in (1_750_000_000_123_456_789, -86_400_000_000_001, 0):
            path = f"m{mtime}.bin"
            self.observe(path, mtime_ns=mtime)
            self.assertEqual(self.file(path)["local_copy"]["mtime_ns"], mtime)

    def test_absence_is_distinct_from_missing(self) -> None:
        # A File can exist without any Local Copy ever observed.
        self.connection.execute(
            "INSERT INTO files(vault_id, path, path_since) VALUES (2, 'cloud.txt', now())"
        )
        self.assertIsNone(self.file("cloud.txt")["local_copy"])
        self.rejects(
            "INSERT INTO files(vault_id, path, path_since, local_size) VALUES (2, 'x', now(), 1)"
        )
        self.rejects(
            "INSERT INTO files(vault_id, path, path_since, local_presence, local_file_type, "
            "local_observed_at) VALUES (2, 'y', now(), 'present', 'symlink', now())"
        )
        file_id = self.observe()
        self.assertTrue(fingerprint(self.connection, 2, "a.txt", DIGEST_A))
        self.local_copies.mark_local_copy_missing(file_id, observed_at=T1)
        missing = self.file()["local_copy"]
        self.assertEqual(missing["presence"], "missing")
        # Missing keeps the last known content fingerprint.
        self.assertEqual(missing["plaintext_sha256"], DIGEST_A)
        # Absence has nothing to mark missing.
        self.local_copies.mark_local_copy_missing(self.file("cloud.txt")["id"], observed_at=T1)
        self.assertIsNone(self.file("cloud.txt")["local_copy"])

    def test_unsupported_entries_are_observed_without_fingerprint(self) -> None:
        self.observe("link", file_type="symlink", size=0)
        self.assertEqual(self.file("link")["local_copy"]["presence"], "unsupported")
        self.assertEqual(self.local_copies.local_copies_to_fingerprint(2), [])

    def test_a_confirming_observation_keeps_the_generation_a_change_does_not(self) -> None:
        file_id = self.observe()
        before_hash = self.local_copies.local_copies_to_fingerprint(2)[0]
        # A scan re-observes the same stat while the hash runs (#619): the
        # content observation is unchanged, so the hash still publishes.
        self.observe(at=T1)
        self.assertEqual(self.file()["generation"], before_hash["generation"])
        self.assertEqual(self.file()["local_copy"]["observed_at"].isoformat(), T1)
        self.assertTrue(self.local_copies.publish_local_fingerprint(
            file_id, generation=before_hash["generation"], plaintext_sha256=DIGEST_A,
            size=9, mtime_ns=100,
        ))
        # A content event or a different stat is a new observation: a hash
        # taken on the earlier one can no longer publish.
        for change in ({"invalidate_content": True}, {"mtime_ns": 101}, {"size": 10},
                       {"file_type": "symlink"}):
            with self.subTest(change=change):
                token = self.file()["generation"]
                self.observe(at=T2, **change)
                after = self.file()
                self.assertGreater(after["generation"], token)
                self.assertFalse(self.local_copies.publish_local_fingerprint(
                    file_id, generation=token, plaintext_sha256=DIGEST_A,
                    size=after["local_copy"]["size"],
                    mtime_ns=after["local_copy"]["mtime_ns"],
                ))
        # Reappearing after missing is a new observation too.
        token = self.file()["generation"]
        self.local_copies.mark_local_copy_missing(file_id, observed_at=T2)
        missing = self.file()["generation"]
        self.assertGreater(missing, token)
        self.observe(at="2026-07-21T13:00:00+00:00")
        self.assertGreater(self.file()["generation"], missing)

    def test_a_batch_scan_bumps_only_changed_or_invalidated_paths(self) -> None:
        self.observe("same.txt")
        self.observe("event.txt")
        self.observe("grown.txt")
        before = {path: self.file(path)["generation"]
                  for path in ("same.txt", "event.txt", "grown.txt")}
        self.local_copies.observe_local_copies_batch(
            vault_id=2,
            entries=[("same.txt", "regular", 9, 100, T1),
                     ("event.txt", "regular", 9, 100, T1),
                     ("grown.txt", "regular", 10, 100, T1)],
            seen_at=T1, invalidate_paths=["event.txt"],
        )
        self.assertEqual(self.file("same.txt")["generation"], before["same.txt"])
        self.assertGreater(self.file("event.txt")["generation"], before["event.txt"])
        self.assertGreater(self.file("grown.txt")["generation"], before["grown.txt"])

    def test_publication_requires_the_stat_the_hash_saw(self) -> None:
        file_id = self.observe()
        token = self.local_copies.local_copies_to_fingerprint(2)[0]
        # The file changed under the hash: its stable stat differs from the
        # observation, so the digest belongs to no recorded observation.
        self.assertFalse(self.local_copies.publish_local_fingerprint(
            file_id, generation=token["generation"], plaintext_sha256=DIGEST_A,
            size=10, mtime_ns=101,
        ))
        self.assertTrue(self.local_copies.publish_local_fingerprint(
            file_id, generation=token["generation"], plaintext_sha256=DIGEST_A,
            size=9, mtime_ns=100,
        ))
        with self.assertRaises(ValueError):
            self.local_copies.publish_local_fingerprint(
                file_id, generation=token["generation"], plaintext_sha256="abc",
                size=9, mtime_ns=100,
            )

    def test_unchanged_stat_keeps_fingerprint_and_match_changed_content_does_not(self) -> None:
        self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        protect(self.connection, 2, "a.txt", DIGEST_A)
        self.assertIsNotNone(self.file()["matched_version_id"])
        self.observe(at=T1)
        unchanged = self.file()
        self.assertEqual(unchanged["local_copy"]["plaintext_sha256"], DIGEST_A)
        self.assertEqual(unchanged["matched_version_id"], unchanged["current_version"]["id"])
        # A watcher content event forgets the fingerprint even with the same stat.
        self.observe(at=T2, invalidate_content=True)
        invalidated = self.file()
        self.assertIsNone(invalidated["local_copy"]["plaintext_sha256"])
        self.assertIsNone(invalidated["matched_version_id"])
        self.assertEqual(invalidated["local_copy"]["content_observed_at"],
                         invalidated["local_copy"]["observed_at"])
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        self.observe(size=10, at="2026-07-21T13:00:00+00:00")
        changed = self.file()
        self.assertIsNone(changed["local_copy"]["plaintext_sha256"])
        self.assertIsNone(changed["matched_version_id"])
        self.assertIsNotNone(changed["current_version"])

    def test_unseen_local_copies_become_missing_only_for_this_scan(self) -> None:
        scan = "2026-07-21T10:00:00+00:00"
        self.local_copies.observe_local_copies_batch(
            vault_id=2, entries=[("seen.txt", "regular", 1, 1, scan)], seen_at=scan,
        )
        self.observe("old/unseen.txt", at="2026-07-21T09:00:00+00:00")
        # A watcher observed this one after the scan started.
        self.observe("new/newer.txt", at="2026-07-21T10:30:00+00:00")
        generation = self.file("old/unseen.txt")["generation"]
        self.connection.execute("DELETE FROM directory_aggregate_dirty WHERE vault_id=2")
        self.local_copies.mark_unseen_local_copies_missing(
            vault_id=2, seen_at=scan, observed_at=T1, scan_started_at=scan,
        )
        self.assertEqual(self.file("seen.txt")["local_copy"]["presence"], "present")
        self.assertEqual(self.file("new/newer.txt")["local_copy"]["presence"], "present")
        self.assertEqual(self.file("old/unseen.txt")["local_copy"]["presence"], "missing")
        self.assertGreater(self.file("old/unseen.txt")["generation"], generation)
        # Only the folders of the file that went missing are computed again.
        dirty = self.connection.execute(
            "SELECT path FROM directory_aggregate_dirty WHERE vault_id=2"
        ).fetchall()
        self.assertEqual({row["path"] for row in dirty}, {"old"})

    def test_a_directory_removal_marks_every_descendant_missing(self) -> None:
        for path in ("dir/a.txt", "dir/sub/b.txt", "dir_x/c.txt", "dir"):
            self.observe(path)
        self.local_copies.mark_local_path_missing(vault_id=2, path="dir", observed_at=T1)
        presences = {
            path: self.file(path)["local_copy"]["presence"]
            for path in ("dir/a.txt", "dir/sub/b.txt", "dir_x/c.txt", "dir")
        }
        self.assertEqual(presences, {
            "dir/a.txt": "missing", "dir/sub/b.txt": "missing",
            "dir_x/c.txt": "present", "dir": "missing",
        })

    def test_rows_in_an_excluded_folder_never_become_missing(self) -> None:
        """#688: what the walk did not enter keeps its last known state."""
        from app.services.excluded_folders import excluded_folders
        from app.services.operation_policies import OperationPolicy, set_policy

        set_policy(self.connection, 2, OperationPolicy(exclude_globs=("backups/**", "**/cache/**")))
        folders = excluded_folders(OperationPolicy(exclude_globs=("backups/**", "**/cache/**")))
        scan = "2026-07-21T10:00:00+00:00"
        for path in ("backups/a.zip", "backups/old/b.zip", "photos/cache/t.jpg",
                     "backups", "photos/gone.jpg", "backups_x/c.txt"):
            self.observe(path, at="2026-07-21T09:00:00+00:00")
        self.local_copies.mark_unseen_local_copies_missing(
            vault_id=2, seen_at=scan, observed_at=T1, scan_started_at=scan,
            excluded_folders=folders,
        )
        presences = {
            path: self.file(path)["local_copy"]["presence"]
            for path in ("backups/a.zip", "backups/old/b.zip", "photos/cache/t.jpg",
                         "backups", "photos/gone.jpg", "backups_x/c.txt")
        }
        self.assertEqual(presences, {
            "backups/a.zip": "present", "backups/old/b.zip": "present",
            "photos/cache/t.jpg": "present",
            # A file named like the folder, and everything outside, was walked.
            "backups": "missing", "photos/gone.jpg": "missing", "backups_x/c.txt": "missing",
        })
        # A removed parent folder does not take the excluded rows with it.
        self.observe("photos/cache/u.jpg")
        self.observe("photos/v.jpg")
        self.local_copies.mark_local_path_missing(
            vault_id=2, path="photos", observed_at=T2, excluded_folders=folders,
        )
        self.assertEqual(self.file("photos/cache/u.jpg")["local_copy"]["presence"], "present")
        self.assertEqual(self.file("photos/v.jpg")["local_copy"]["presence"], "missing")
        # Shown Excluded and not observed, derived from the current policy.
        item = FileListing(self.connection).get_file_item(2, "backups/a.zip")
        self.assertEqual(item["state"], "excluded")
        self.assertTrue(item["in_excluded_folder"])
        self.observe("backups_x/d.txt")
        self.assertFalse(FileListing(self.connection).get_file_item(2, "backups_x/d.txt")["in_excluded_folder"])

    def test_reappearance_revokes_the_whole_pending_deletion(self) -> None:
        first = self.observe("a.txt")
        second = self.observe("b.txt")
        group = uuid.uuid4()
        self.connection.execute("INSERT INTO job_groups(id, vault_id) VALUES (%s, 2)", (group,))
        for file_id in (first, second):
            self.connection.execute(
                "INSERT INTO jobs(vault_id, file_id, action, status, origin, group_id, run_after) "
                "VALUES (2, %s, 'cloud-purge', 'pending_delay', 'manual', %s, now() + interval '7 days')",
                (file_id, group),
            )
        # One active operation per File: other work runs on another File.
        third = self.observe("c.txt")
        self.connection.execute(
            "INSERT INTO jobs(vault_id, file_id, action, status, origin) "
            "VALUES (2, %s, 'upload', 'queued', 'automatic')", (third,),
        )
        self.local_copies.mark_local_copy_missing(first, observed_at=T1)
        self.observe("a.txt", at=T2)
        statuses = [row["status"] for row in self.connection.execute(
            "SELECT status FROM jobs ORDER BY id"
        ).fetchall()]
        self.assertEqual(statuses, ["cancelled", "cancelled", "queued"])


class ExplicitStateTests(_Fixture):
    def test_current_changes_only_by_promoting_the_verified_replacement(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        first = ArchiveVersions(self.connection).begin_replacement(
            file_id, object_key="vaults/x/a.txt", provider_version_id="v1", size=9,
        )
        with self.assertRaises(ReplacementInProgress):
            ArchiveVersions(self.connection).begin_replacement(
                file_id, object_key="vaults/x/a.txt", provider_version_id="v2", size=9,
            )
        # Only one replacement row was written.
        self.assertEqual(self.connection.execute(
            "SELECT count(*) AS n FROM archive_versions"
        ).fetchone()["n"], 1)
        # Current cannot be pointed at an unverified version, nor set directly.
        self.rejects(
            "UPDATE files SET current_version_id=replacing_version_id, "
            "replacing_version_id=NULL WHERE id=%s", (file_id,),
            error=psycopg.errors.RestrictViolation,
        )
        self.rejects(
            "UPDATE files SET current_version_id=%s WHERE id=%s", (first, file_id),
            error=psycopg.errors.RestrictViolation,
        )
        with self.assertRaises(StaleReplacement):
            ArchiveVersions(self.connection).promote_replacement(
                file_id, archive_version_id=str(uuid.uuid4()),
                plaintext_sha256=DIGEST_A, verified_at=T1,
            )
        matched = ArchiveVersions(self.connection).promote_replacement(
            file_id, archive_version_id=first, plaintext_sha256=DIGEST_A, verified_at=T1,
            local_generation=self.file()["generation"],
        )
        self.assertTrue(matched)
        state = self.file()
        self.assertEqual(state["current_version"]["id"], first)
        self.assertEqual(state["current_version"]["integrity"], "verified")
        self.assertIsNone(state["replacing_version"])
        self.assertEqual(state["matched_version_id"], first)

        # A second content: the replacement waits; Current stays the keeper.
        self.observe(size=10, at=T2)
        self.assertIsNone(self.file()["matched_version_id"])
        fingerprint(self.connection, 2, "a.txt", DIGEST_B)
        second = ArchiveVersions(self.connection).begin_replacement(
            file_id, object_key="vaults/x/a.txt", provider_version_id="v2", size=10,
        )
        state = self.file()
        self.assertEqual((state["current_version"]["id"], state["replacing_version"]["id"]),
                         (first, second))
        ArchiveVersions(self.connection).promote_replacement(
            file_id, archive_version_id=second, plaintext_sha256=DIGEST_B,
            verified_at="2026-07-21T13:00:00+00:00", local_generation=state["generation"],
        )
        state = self.file()
        self.assertEqual(state["current_version"]["id"], second)
        # The superseded version is unreferenced, awaiting its exact cleanup.
        superseded = self.connection.execute(
            """
            SELECT id::text AS id FROM archive_versions av
            WHERE NOT EXISTS (
                SELECT 1 FROM files f
                WHERE av.id IN (f.current_version_id, f.replacing_version_id)
            )
            """
        ).fetchall()
        self.assertEqual(superseded, [{"id": first}])

    def test_a_confirming_scan_between_snapshot_and_publish_keeps_the_match(self) -> None:
        # #619: snapshot -> scan re-observes the unchanged file -> publish.
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        generation = self.file()["generation"]
        version = ArchiveVersions(self.connection).begin_replacement(
            file_id, object_key="vaults/x/a.txt", provider_version_id="v1", size=9,
        )
        self.local_copies.observe_local_copies_batch(
            vault_id=2, entries=[("a.txt", "regular", 9, 100, T1)], seen_at=T1,
        )
        matched = ArchiveVersions(self.connection).promote_replacement(
            file_id, archive_version_id=version, plaintext_sha256=DIGEST_A,
            verified_at=T1, local_generation=generation,
        )
        self.assertTrue(matched)
        state = self.file()
        self.assertEqual(state["current_version"]["id"], version)
        self.assertEqual(state["matched_version_id"], state["current_version"]["id"])

    def test_a_stale_observation_is_never_matched_at_promotion(self) -> None:
        # A real content change between snapshot and publish: a new stat, or
        # a content event with the same stat, leaves the copy unmatched.
        for path, change in (("stat.txt", {"mtime_ns": 101}),
                             ("event.txt", {"invalidate_content": True})):
            with self.subTest(change=change):
                file_id = self.observe(path)
                fingerprint(self.connection, 2, path, DIGEST_A)
                generation = self.file(path)["generation"]
                version = ArchiveVersions(self.connection).begin_replacement(
                    file_id, object_key=f"vaults/x/{path}", provider_version_id="v1", size=9,
                )
                self.observe(path, at=T1, **change)
                matched = ArchiveVersions(self.connection).promote_replacement(
                    file_id, archive_version_id=version, plaintext_sha256=DIGEST_A,
                    verified_at=T1, local_generation=generation,
                )
                self.assertFalse(matched)
                state = self.file(path)
                self.assertEqual(state["current_version"]["id"], version)
                self.assertIsNone(state["matched_version_id"])

    def test_a_failed_replacement_preserves_current(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        keeper = protect(self.connection, 2, "a.txt", DIGEST_A)
        replacement = ArchiveVersions(self.connection).begin_replacement(
            file_id, object_key="vaults/x/a.txt", provider_version_id="v2", size=9,
        )
        ArchiveVersions(self.connection).abandon_replacement(
            file_id, archive_version_id=replacement, mismatch_sha256=DIGEST_B, checked_at=T1,
        )
        state = self.file()
        self.assertEqual(state["current_version"]["id"], keeper)
        self.assertIsNone(state["replacing_version"])
        integrity = self.connection.execute(
            "SELECT integrity FROM archive_versions WHERE id=%s", (replacement,)
        ).fetchone()["integrity"]
        self.assertEqual(integrity, "mismatch")
        with self.assertRaises(StaleReplacement):
            ArchiveVersions(self.connection).abandon_replacement(file_id, archive_version_id=replacement)

    def test_only_current_can_be_matched_or_held(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        keeper = protect(self.connection, 2, "a.txt", DIGEST_A)
        replacement = ArchiveVersions(self.connection).begin_replacement(
            file_id, object_key="vaults/x/a.txt", provider_version_id="v2", size=9,
        )
        self.rejects("UPDATE files SET matched_version_id=%s WHERE id=%s",
                     (replacement, file_id))
        self.rejects("UPDATE files SET held_version_id=%s WHERE id=%s",
                     (replacement, file_id))
        # Held content is never matched at the same time.
        self.rejects("UPDATE files SET held_version_id=%s WHERE id=%s", (keeper, file_id))
        self.rejects("UPDATE files SET local_sha256=NULL WHERE id=%s", (file_id,))

    def test_content_reappearing_at_a_cloud_only_path_is_held_until_identical(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        keeper = protect(self.connection, 2, "a.txt", DIGEST_A)
        self.local_copies.mark_local_copy_missing(file_id, observed_at=T1)
        # Same stat, but reappeared bytes do not inherit the old fingerprint.
        self.observe(at=T2)
        held = self.file()
        self.assertEqual(held["held_version_id"], keeper)
        self.assertIsNone(held["matched_version_id"])
        self.assertIsNone(held["local_copy"]["plaintext_sha256"])
        # Different content stays held.
        self.assertTrue(fingerprint(self.connection, 2, "a.txt", DIGEST_B))
        self.assertEqual(self.file()["held_version_id"], keeper)
        # Identical content (after a new observation) becomes the Local Copy.
        self.observe(at="2026-07-21T13:00:00+00:00", invalidate_content=True)
        self.assertTrue(fingerprint(self.connection, 2, "a.txt", DIGEST_A))
        settled = self.file()
        self.assertIsNone(settled["held_version_id"])
        self.assertEqual(settled["matched_version_id"], keeper)

    def test_a_completed_recovery_holds_nothing_back(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        protect(self.connection, 2, "a.txt", DIGEST_A)
        self.local_copies.mark_local_copy_missing(file_id, observed_at=T1)
        self.observe(at=T2, recovered_at=T2)
        state = self.file()
        self.assertIsNone(state["held_version_id"])
        self.assertEqual(state["local_copy"]["recovered_at"].isoformat(), T2)
        # Nor does a later ordinary observation forget the retention instant.
        self.observe(at="2026-07-21T13:00:00+00:00")
        self.assertEqual(self.file()["local_copy"]["recovered_at"].isoformat(), T2)

    def test_replaced_local_copy_is_held_against_current(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        keeper = protect(self.connection, 2, "a.txt", DIGEST_A)
        generation = self.file()["generation"]
        self.local_copies.observe_replaced_local_copy(
            file_id, file_type="regular", size=12, mtime_ns=5, observed_at=T1,
        )
        state = self.file()
        self.assertEqual(state["held_version_id"], keeper)
        self.assertIsNone(state["local_copy"]["plaintext_sha256"])
        self.assertGreater(state["generation"], generation)

    def test_pending_timers_are_continuous_and_explicit(self) -> None:
        first = self.observe("a.txt")
        second = self.observe("b.txt")
        durable = self.local_copies.record_pending_files(2, {first: T0, second: T0})
        self.assertEqual({key: value.isoformat() for key, value in durable.items()},
                         {first: T0, second: T0})
        # A later observation of the same pending file never resets its timer.
        durable = self.local_copies.record_pending_files(2, {first: T2})
        self.assertEqual(durable[first].isoformat(), T0)
        self.assertIsNone(self.file("b.txt")["pending_since"])
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        protect(self.connection, 2, "a.txt", DIGEST_A)
        # Becoming protected ends the pending state in the same write.
        self.assertIsNone(self.file("a.txt")["pending_since"])

    def test_unchanged_pending_timers_are_never_rewritten(self) -> None:
        """A long queue costs no write per call (#622): only starts and ends."""
        first = self.observe("a.txt")
        second = self.observe("b.txt")
        self.local_copies.record_pending_files(2, {first: T0, second: T0})
        self.connection.commit()
        before = self.connection.execute(
            "SELECT id, xmin::text AS xmin FROM files WHERE vault_id=2 ORDER BY id").fetchall()
        statements = []
        execute = psycopg.Connection.execute

        def counting(connection, sql, *args, **kwargs):
            statements.append(" ".join(str(sql).split()))
            return execute(connection, sql, *args, **kwargs)
        with patch.object(psycopg.Connection, "execute", counting):
            durable = self.local_copies.record_pending_files(2, {first: T2, second: T2})
        self.connection.commit()
        self.assertEqual({key: value.isoformat() for key, value in durable.items()},
                         {first: T0, second: T0})
        self.assertEqual([sql.split()[0] for sql in statements], ["SELECT"])
        after = self.connection.execute(
            "SELECT id, xmin::text AS xmin FROM files WHERE vault_id=2 ORDER BY id").fetchall()
        self.assertEqual(before, after, "no row version was written")

    def test_reconciliation_block_is_explicit(self) -> None:
        file_id = self.observe()
        self.local_copies.block_reconciliation(file_id, reason="ambiguous_send", at=T1)
        self.assertEqual(self.file()["reconciliation_block"]["reason"], "ambiguous_send")
        self.rejects("UPDATE files SET reconciliation_blocked_at=NULL WHERE id=%s", (file_id,))
        self.local_copies.clear_reconciliation_block(file_id)
        self.assertIsNone(self.file()["reconciliation_block"])

    def test_identity_and_cloud_history_are_permanent(self) -> None:
        file_id = self.observe()
        fingerprint(self.connection, 2, "a.txt", DIGEST_A)
        version = protect(self.connection, 2, "a.txt", DIGEST_A)
        self.assertIsNotNone(self.file()["cloud_since"])
        self.rejects("UPDATE files SET cloud_since=NULL WHERE id=%s", (file_id,),
                     error=psycopg.errors.RestrictViolation)
        seed_vault(self.connection, id=3, source_root="/other")
        self.rejects("UPDATE files SET vault_id=3 WHERE id=%s", (file_id,))
        for column, value in (("object_key", "vaults/x/b.txt"),
                              ("provider_version_id", "other")):
            self.rejects(f"UPDATE archive_versions SET {column}=%s WHERE id=%s",
                         (value, version), error=psycopg.errors.RestrictViolation)
        self.rejects(
            "UPDATE archive_versions SET plaintext_sha256=NULL WHERE id=%s", (version,)
        )

    def test_no_current_version_is_derived_by_ordering(self) -> None:
        methods = (
            "begin_replacement", "promote_replacement", "abandon_replacement",
            "mark_unseen_archive_versions_missing",
        )
        observations = ("_observe", "observe_replaced_local_copy", "publish_local_fingerprint")
        renames = ("list_rename_candidates", "confirm_file_rename", "rename_file")
        import app.services.local_copies as local_copies_module

        sources = [inspect.getsource(getattr(ArchiveVersions, name)) for name in methods]
        sources.extend(inspect.getsource(getattr(LocalCopies, name)) for name in observations)
        sources.extend(inspect.getsource(getattr(FileRenames, name)) for name in renames)
        sources.append(inspect.getsource(local_copies_module._only_cloud_copy_sql))
        sources.extend(inspect.getsource(probe) for probe in (
            catalog_probe.get_file, catalog_probe.get_file_by_path))
        sources.append(catalog_probe._FILE_JOINS_SQL)
        for source in sources:
            self.assertNotIn("version_number", source)
            self.assertNotIn("DESC LIMIT 1", source.replace("\n", " "))
            for table in ("vault_files", "local_copies", "file_paths", "protection_pending",
                          "snapshot_reconciliation_blocks"):
                self.assertNotIn(table, source)


class AggregateInvalidationTests(_Fixture):
    """Dirty marks ported from ``test_aggregate_deadlocks`` (the flush belongs to #593)."""

    def dirty(self) -> list[str]:
        return [row["path"] for row in self.connection.execute(
            "SELECT DISTINCT path FROM directory_aggregate_dirty ORDER BY path"
        ).fetchall()]

    def test_catalog_writes_mark_ancestors_in_their_own_transaction(self) -> None:
        self.connection.commit()
        self.observe("0/a/b.bin")
        self.assertEqual(self.dirty(), ["0", "0/a"])
        self.connection.rollback()
        self.assertEqual(self.dirty(), [])
        self.assertIsNone(self.file("0/a/b.bin"))

    def test_same_connection_rollback_does_not_suppress_durable_mark(self) -> None:
        from app.services import directory_aggregates as aggregates

        self.connection.commit()
        aggregates.mark_path_dirty(self.connection, 2, "0/a.bin")
        self.connection.rollback()
        aggregates.mark_path_dirty(self.connection, 2, "0/b.bin")
        self.connection.commit()
        self.assertEqual(self.dirty(), ["0"])

    def test_writer_does_not_wait_for_another_transaction_marking_the_same_path(self) -> None:
        from app.services import directory_aggregates as aggregates

        self.connection.commit()
        aggregates.mark_path_dirty(self.connection, 2, "0/a.bin")
        # The first transaction is still open and owns its mark row.
        with self.database.connect() as writer:
            writer.execute("SET LOCAL lock_timeout='250ms'")
            aggregates.mark_path_dirty(writer, 2, "0/b.bin")
        self.connection.commit()
        marks = self.connection.execute(
            "SELECT count(*) AS n FROM directory_aggregate_dirty WHERE path='0'"
        ).fetchone()["n"]
        self.assertEqual(marks, 2)


if __name__ == "__main__":
    unittest.main()
