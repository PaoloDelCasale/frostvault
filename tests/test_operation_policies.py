"""Per-Vault operation policies (issue #12).

Seams under test:
- ``app.services.operation_policies`` — get/set policy defaults, glob match +
  preview, stability window, auto-upload eligibility.
- New Vaults auto-upload by default; fixed automatic noise exclusions cannot be overridden.
"""

from __future__ import annotations

import hashlib
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.services.local_copies import LocalCopies

from app.services.operation_policies import (
    OperationPolicy,
    auto_upload_path_is_included,
    file_is_stable,
    get_policy,
    path_is_included,
    preview_glob_rules,
    set_policy,
)
from tests.catalog_support import fingerprint, protect
from tests import catalog_probe
from tests.fixtures import FrostVaultTestCase, seed_vault


def _protect(connection, path: str, digest: str, provider_version_id: str, verified_at: str) -> str:
    """Fingerprint the Local Copy at ``path`` and make it a verified Current."""
    fingerprint(connection, 2, path, digest)
    return protect(
        connection, 2, path, digest, provider_version_id=provider_version_id,
        created_at=verified_at, verified_at=verified_at,
    )


class OperationPolicyDefaultTests(FrostVaultTestCase):
    owner = None

    def setUp(self) -> None:
        super().setUp()
        with self.database.connect() as connection:
            seed_vault(connection, id=1, source_root="/source")

    def test_missing_row_means_automatic_upload_and_no_custom_globs(self) -> None:
        with self.database.connect() as connection:
            policy = get_policy(connection, 1)
        self.assertEqual(
            policy,
            OperationPolicy(
                auto_upload=True,
                stability_seconds=300,
                include_globs=(),
                exclude_globs=(),
            ),
        )
        self.assertTrue(path_is_included("photos/raw/IMG_001.CR2", policy))
        self.assertTrue(path_is_included("notes/todo.txt", policy))


class GlobRuleTests(unittest.TestCase):
    def test_fixed_noise_exclusions_cannot_be_overridden_by_include_globs(self) -> None:
        policy = OperationPolicy(include_globs=("**/*", "*"))
        for path in (".DS_Store", "nested/Thumbs.db", "x/._photo.jpg", "db.lock", "a/db-wal", "db-journal"):
            with self.subTest(path=path):
                self.assertFalse(auto_upload_path_is_included(path, policy))
                self.assertIn(path, preview_glob_rules(paths=[path], include_globs=["*"])["excluded"])
        for path in ("photos/DS_Store.jpg", "thumbs.db", "photo.jpg", "catalog.lrcat"):
            self.assertTrue(auto_upload_path_is_included(path, policy))

    def test_exclude_wins_over_include(self) -> None:
        policy = OperationPolicy(
            include_globs=("**/*.txt", "docs/**"),
            exclude_globs=("docs/secret/**",),
        )
        self.assertTrue(path_is_included("readme.txt", policy))
        self.assertTrue(path_is_included("docs/public/a.txt", policy))
        self.assertFalse(path_is_included("docs/secret/key.pem", policy))
        self.assertFalse(path_is_included("photo.jpg", policy))

    def test_preview_lists_included_and_excluded_sample_paths(self) -> None:
        preview = preview_glob_rules(
            paths=(
                "readme.txt",
                "docs/public/a.txt",
                "docs/secret/key.pem",
                "photo.jpg",
            ),
            include_globs=("**/*.txt", "docs/**"),
            exclude_globs=("docs/secret/**",),
        )
        self.assertEqual(preview["included"], ["readme.txt", "docs/public/a.txt"])
        self.assertEqual(preview["excluded"], ["docs/secret/key.pem", "photo.jpg"])

    def test_precompiled_matcher_equals_the_per_path_rules(self) -> None:
        """#767: one compile per cycle, exactly auto_upload_path_is_included."""
        paths = (
            "a.jpg", "photos/a.jpg", "photos/sub/a.jpg", "photos", "photosx/a.jpg",
            "a/b/c", "x/a/b/c/y", "foo", "x/foo/y", "foo/a/bar/x", "x/foo/a/bar/x",
            ".DS_Store", "x/.DS_Store/y", "x/._foo", "db.lock", "x/db-wal", "y/db-journal",
            "Thumbs.db", "a\nb.jpg", "a[1].jpg", "win\\dir\\a.jpg", "win\\._x",
            "/abs/a.jpg", "/abs/photos/a.jpg", "//two/a.jpg", "///three/a.jpg",
            "./rel/a.jpg", "rel/./a.jpg", "rel//a.jpg", "trail/", "trail/.", ".",
            "..", "../up/a.jpg", "a/../b.jpg", "*", "a*b", "photos/**", "**/x",
            "Photos/A.JPG", "deep/" * 12 + "leaf.raw", "ünï/çødé.jpg", "",
        )
        policies = [
            OperationPolicy(),
            OperationPolicy(include_globs=("*.jpg",)),
            OperationPolicy(include_globs=("photos/**", "**/*.jpg"), exclude_globs=("**/sub/**",)),
            OperationPolicy(include_globs=("**/a/b/**", "a*b*c", "foo*bar", "foo"),
                            exclude_globs=("x/**", "?")),
            OperationPolicy(exclude_globs=("[!x]*", "a[[]1].jpg", "**/._*", "*.raw")),
            OperationPolicy(include_globs=("abs/**", "**/a.jpg", "rel/**", "*/**"),
                            exclude_globs=("**", "deep/**/leaf.raw")),
            OperationPolicy(include_globs=("ph*/**", "**", "**/**/a.jpg"), exclude_globs=("photos",)),
            OperationPolicy(exclude_globs=("*/*", "**/*.JPG", "win/**", "a?b.jpg")),
        ]
        from app.services.operation_policies import AutoUploadPathMatcher
        for policy in policies:
            matcher = AutoUploadPathMatcher(policy)
            for path in paths:
                self.assertEqual(matcher(path), auto_upload_path_is_included(path, policy),
                                 (path, policy.include_globs, policy.exclude_globs))

    def test_admission_reads_the_globs_as_the_policy_stores_them(self) -> None:
        """#811: ``normalize_globs`` is the one way in, also for a policy never saved."""
        from app.services.operation_policies import AutoUploadPathMatcher, validate_policy
        written = OperationPolicy(include_globs=("  photos\\**  ", ""), exclude_globs=("photos\\raw/**", "  "))
        stored = OperationPolicy(include_globs=("photos/**",), exclude_globs=("photos/raw/**",))
        for path in ("photos/a.jpg", "photos/raw/a.CR2", "docs/a.txt", "photos"):
            self.assertEqual(path_is_included(path, written), path_is_included(path, stored), path)
            self.assertEqual(AutoUploadPathMatcher(written)(path), AutoUploadPathMatcher(stored)(path), path)
        absolute = OperationPolicy(include_globs=("/abs/**",))
        self.assertRaises(ValueError, validate_policy, absolute)
        self.assertRaises(ValueError, path_is_included, "abs/a.jpg", absolute)
        self.assertRaises(ValueError, AutoUploadPathMatcher, absolute)


class StabilityWindowTests(unittest.TestCase):
    def test_observation_restarts_window_even_for_preserved_old_mtime(self) -> None:
        old = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp() * 1e9)
        for seconds, expected in ((299, False), (300, True)):
            self.assertEqual(file_is_stable(
                mtime_ns=old, now=datetime(2026, 7, 1, 12, 5, seconds - 299, tzinfo=timezone.utc),
                stability_seconds=300, content_observed_at="2026-07-01T12:00:01+00:00",
            ), expected)

    def test_file_is_stable_only_after_window(self) -> None:
        mtime_ns = int(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1e9)
        before = datetime(2026, 7, 1, 12, 4, 59, tzinfo=timezone.utc)
        at_window = datetime(2026, 7, 1, 12, 5, 0, tzinfo=timezone.utc)
        self.assertFalse(
            file_is_stable(mtime_ns=mtime_ns, now=before, stability_seconds=300)
        )
        self.assertTrue(
            file_is_stable(mtime_ns=mtime_ns, now=at_window, stability_seconds=300)
        )


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1e9)


class FutureModificationTimeTests(unittest.TestCase):
    """#878: an mtime later than the content observation never extends a window."""

    OBSERVED = datetime(2026, 11, 30, 12, 7, tzinfo=timezone.utc)
    FUTURE = datetime(2026, 12, 7, 11, 6, 16, tzinfo=timezone.utc)

    def test_local_change_at_ignores_an_mtime_later_than_the_observation(self) -> None:
        from app.services.operation_policies import local_change_at
        self.assertEqual(local_change_at(_ns(self.FUTURE), self.OBSERVED), self.OBSERVED)
        self.assertEqual(local_change_at(_ns(self.FUTURE), self.OBSERVED.isoformat()), self.OBSERVED)
        # An older mtime is covered by the observation, which every change renews.
        self.assertEqual(local_change_at(_ns(datetime(2020, 1, 1, tzinfo=timezone.utc)), self.OBSERVED),
                         self.OBSERVED)
        # Without an observation the mtime alone counts, as before; never ``now``.
        self.assertEqual(local_change_at(_ns(self.FUTURE), None), self.FUTURE)
        self.assertEqual(local_change_at(None, self.OBSERVED), self.OBSERVED)
        self.assertIsNone(local_change_at(None, None))

    def test_future_mtime_with_an_old_observation_is_stable_after_the_window(self) -> None:
        for seconds, expected in ((299, False), (300, True)):
            with self.subTest(seconds=seconds):
                self.assertEqual(file_is_stable(
                    mtime_ns=_ns(self.FUTURE), now=self.OBSERVED + timedelta(seconds=seconds),
                    stability_seconds=300, content_observed_at=self.OBSERVED.isoformat(),
                ), expected)
        # The reported file: observed three days before, mtime four days ahead.
        self.assertTrue(file_is_stable(
            mtime_ns=_ns(self.FUTURE), now=datetime(2026, 12, 3, 12, tzinfo=timezone.utc),
            stability_seconds=300, content_observed_at=self.OBSERVED,
        ))

    def test_future_mtime_with_a_recent_content_change_is_not_stable(self) -> None:
        now = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
        changed = now - timedelta(seconds=10)
        self.assertFalse(file_is_stable(
            mtime_ns=_ns(self.FUTURE), now=now, stability_seconds=300,
            content_observed_at=changed.isoformat(),
        ))

    def test_ordinary_past_mtime_is_unchanged(self) -> None:
        mtime = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        observed = mtime + timedelta(seconds=1)
        for seconds, expected in ((300, False), (301, True)):
            with self.subTest(seconds=seconds):
                self.assertEqual(file_is_stable(
                    mtime_ns=_ns(mtime), now=mtime + timedelta(seconds=seconds),
                    stability_seconds=300, content_observed_at=observed,
                ), expected)

    def test_without_an_observation_a_future_mtime_still_delays(self) -> None:
        """Callers always pass the observation; without one, nothing is clamped to ``now``."""
        self.assertFalse(file_is_stable(
            mtime_ns=_ns(self.FUTURE), now=datetime(2026, 12, 3, 12, tzinfo=timezone.utc),
            stability_seconds=300,
        ))

    def test_local_cleanup_is_not_delayed_by_a_future_mtime(self) -> None:
        from app.services.operation_policies import local_cleanup_is_due
        verified_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        far_future = _ns(datetime(2030, 1, 1, tzinfo=timezone.utc))
        due = verified_at + timedelta(days=90)
        args = dict(verified_at=verified_at.isoformat(), retention_days=90,
                    local_mtime_ns=far_future, content_observed_at=self.OBSERVED.isoformat())
        self.assertFalse(local_cleanup_is_due(**args, now=due - timedelta(microseconds=1)))
        self.assertTrue(local_cleanup_is_due(**args, now=due))
        # A content change after the verification still restarts the window.
        changed = verified_at + timedelta(days=10)
        args["content_observed_at"] = changed.isoformat()
        self.assertFalse(local_cleanup_is_due(**args, now=due))
        self.assertTrue(local_cleanup_is_due(**args, now=changed + timedelta(days=90)))


class LocalRetentionWindowTests(unittest.TestCase):
    def test_cleanup_becomes_due_from_verification_time_at_retention_boundary(self) -> None:
        from app.services.operation_policies import local_cleanup_is_due

        verified_at = "2026-07-01T12:00:00+00:00"
        self.assertFalse(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=datetime(2026, 7, 31, 11, 59, 59, tzinfo=timezone.utc),
            )
        )
        self.assertTrue(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc),
            )
        )

    def test_local_modification_after_verification_restarts_the_window(self) -> None:
        """A recovered or edited Local Copy must not be removed on the next scan."""
        from app.services.operation_policies import local_cleanup_is_due

        verified_at = "2026-01-01T12:00:00+00:00"
        recovered_mtime_ns = int(
            datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc).timestamp() * 1e9
        )
        now = datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(
            local_cleanup_is_due(verified_at=verified_at, retention_days=30, now=now)
        )
        self.assertFalse(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=now,
                local_mtime_ns=recovered_mtime_ns,
            )
        )
        self.assertTrue(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=datetime(2026, 8, 29, 12, 0, tzinfo=timezone.utc),
                local_mtime_ns=recovered_mtime_ns,
            )
        )


    def test_recovery_restarts_the_window_even_with_an_old_mtime(self) -> None:
        """#409: a recovered file may keep its original mtime from years ago."""
        from app.services.operation_policies import local_cleanup_is_due

        verified_at = "2026-01-01T12:00:00+00:00"
        original_mtime_ns = int(
            datetime(2019, 5, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1e9
        )
        recovered_at = "2026-07-30T12:00:00+00:00"
        self.assertFalse(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=datetime(2026, 8, 29, 11, 59, 59, tzinfo=timezone.utc),
                local_mtime_ns=original_mtime_ns,
                recovered_at=recovered_at,
            )
        )
        self.assertTrue(
            local_cleanup_is_due(
                verified_at=verified_at,
                retention_days=30,
                now=datetime(2026, 8, 29, 12, 0, tzinfo=timezone.utc),
                local_mtime_ns=original_mtime_ns,
                recovered_at=recovered_at,
            )
        )


class OperationPolicyPersistenceTests(FrostVaultTestCase):
    owner = None

    def setUp(self) -> None:
        super().setUp()
        with self.database.connect() as connection:
            seed_vault(connection, id=1, source_root="/source")

    def test_set_policy_round_trips(self) -> None:
        desired = OperationPolicy(
            auto_upload=True,
            local_release_after_days=90,
            stability_seconds=600,
            include_globs=("**/*.pdf",),
            exclude_globs=("tmp/**",),
        )
        with self.database.connect() as connection:
            stored = set_policy(connection, 1, desired)
            loaded = get_policy(connection, 1)
        self.assertEqual(stored, desired)
        self.assertEqual(loaded, desired)

    def test_concurrent_decommission_transition_wins_before_policy_write(self) -> None:
        transition_started = threading.Event()
        policy_finished = threading.Event()
        errors: list[BaseException] = []

        def update_policy() -> None:
            transition_started.wait(2)
            try:
                with self.database.connect() as connection:
                    set_policy(connection, 1, OperationPolicy(auto_upload=True))
            except BaseException as exc:
                errors.append(exc)
            finally:
                policy_finished.set()

        thread = threading.Thread(target=update_policy)
        thread.start()
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE vaults SET lifecycle='stopping' WHERE id=1"
            )
            transition_started.set()
            self.assertFalse(policy_finished.wait(0.1))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], LookupError)
        self.assertEqual(str(errors[0]), "vault_quiesced")
        with self.database.connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS total FROM vault_operation_policies WHERE vault_id=1"
            ).fetchone()["total"]
        self.assertEqual(count, 0)


class AutoUploadEligibilityTests(FrostVaultTestCase):
    def setUp(self) -> None:
        # Upload remediation (#592) is outside this seam.
        remediation = patch(
            "app.services.upload_remediation.intercept_upload",
            return_value=(False, None),
        )
        remediation.start()
        self.addCleanup(remediation.stop)
        super().setUp()
        self.root = self.tmp_path
        self.source = self.root / "source"
        self.source.mkdir()
        with self.database.connect() as connection:
            seed_vault(connection, source_root=str(self.source), id=2)

    def test_auto_upload_queues_only_stable_included_files(self) -> None:
        from app.services.operation_policies import queue_auto_uploads
        from app.storage import now_iso

        stable = self.source / "ready.txt"
        fresh = self.source / "fresh.txt"
        ignored = self.source / "skip.bin"
        stable.write_text("stable")
        fresh.write_text("fresh")
        ignored.write_text("nope")
        # Age the stable file's mtime beyond the default 300s window.
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        import os

        os.utime(stable, (old, old))
        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)

        with self.database.connect() as connection:
            local_copies = LocalCopies(connection)
            for name, path in (
                ("ready.txt", stable),
                ("fresh.txt", fresh),
                ("skip.bin", ignored),
            ):
                local_copies.observe_local_copy(
                    vault_id=2,
                    path=name,
                    file_type="regular",
                    size=path.stat().st_size,
                    mtime_ns=path.stat().st_mtime_ns,
                    # The fresh file changed two minutes ago; its real mtime is
                    # later than ``now`` and is ignored (#878).
                    observed_at=("2026-07-01T11:58:00+00:00" if name == "fresh.txt"
                                 else "2026-07-01T11:00:00+00:00"),
                )
            set_policy(
                connection,
                2,
                OperationPolicy(
                    auto_upload=True,
                    stability_seconds=300,
                    include_globs=("**/*.txt",),
                    exclude_globs=(),
                ),
            )
            queued = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            paths = [
                row["path"]
                for row in connection.execute(
                    "SELECT f.path FROM jobs j JOIN files f ON f.id=j.file_id WHERE j.action='upload' ORDER BY f.path"
                ).fetchall()
            ]
        self.assertEqual(queued, 1)
        self.assertEqual(paths, ["ready.txt"])

    def test_explicit_pause_queues_nothing(self) -> None:
        from app.services.operation_policies import queue_auto_uploads

        target = self.source / "ready.txt"
        target.write_text("stable")
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        import os

        os.utime(target, (old, old))
        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        with self.database.connect() as connection:
            LocalCopies(connection).observe_local_copy(
                vault_id=2,
                path="ready.txt",
                file_type="regular",
                size=target.stat().st_size,
                mtime_ns=target.stat().st_mtime_ns,
                observed_at="2026-07-01T11:00:00+00:00",
            )
            set_policy(connection, 2, OperationPolicy(auto_upload=False))
            queued = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            total = connection.execute("SELECT COUNT(*) AS total FROM jobs").fetchone()[
                "total"
            ]
        self.assertEqual(queued, 0)
        self.assertEqual(total, 0)

    def test_auto_upload_queues_changed_content_already_on_s3(self) -> None:
        from app.services.operation_policies import queue_auto_uploads
        from app.storage import now_iso
        import os

        target = self.source / "ready.txt"
        original = b"version-a"
        changed = b"version-b-is-longer"
        target.write_bytes(original)
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        os.utime(target, (old, old))
        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        digest = hashlib.sha256(original).hexdigest()
        with self.database.connect() as connection:
            local_copies = LocalCopies(connection)
            local_copies.observe_local_copy(
                vault_id=2,
                path="ready.txt",
                file_type="regular",
                size=len(original),
                mtime_ns=target.stat().st_mtime_ns,
                observed_at="2026-07-01T11:00:00+00:00",
            )
            version_id = _protect(connection, "ready.txt", digest, "s3-a", "2026-07-01T11:00:00+00:00")
            set_policy(
                connection,
                2,
                OperationPolicy(auto_upload=True, stability_seconds=300),
            )
            skipped = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            self.assertEqual(skipped, 0)

            target.write_bytes(changed)
            os.utime(target, (old, old))
            local_copies.observe_local_copy(
                vault_id=2,
                path="ready.txt",
                file_type="regular",
                size=len(changed),
                mtime_ns=target.stat().st_mtime_ns,
                observed_at="2026-07-01T11:30:00+00:00",
            )
            queued = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            jobs = connection.execute(
                "SELECT f.path, j.action, j.archive_version_id FROM jobs j JOIN files f ON f.id=j.file_id"
            ).fetchall()
        self.assertEqual(queued, 1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["path"], "ready.txt")
        self.assertEqual(jobs[0]["action"], "upload")
        self.assertIsNone(jobs[0]["archive_version_id"])

    def _stopped_upload(self, connection, name: str, content: bytes) -> Path:
        """A stable Local Copy whose upload the Owner stopped (#630)."""
        target = self.source / name
        target.write_bytes(content)
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        os.utime(target, (old, old))
        file_id = LocalCopies(connection).observe_local_copy(
            vault_id=2, path=name, file_type="regular",
            size=target.stat().st_size, mtime_ns=target.stat().st_mtime_ns,
            observed_at="2026-07-01T11:00:00+00:00",
        )
        connection.execute(
            "INSERT INTO jobs(vault_id, file_id, action, status, origin, message_key, "
            "requested_at, updated_at, finished_at) VALUES (2, %s, 'upload', 'cancelled', "
            "'manual', 'job.upload_stopped', %s, %s, %s)",
            (file_id, *["2026-07-01T11:05:00+00:00"] * 3),
        )
        return target

    def _rescan(self, connection, target: Path, *, invalidate: bool = False) -> None:
        stat_result = target.stat()
        LocalCopies(connection).observe_local_copies_batch(
            vault_id=2,
            entries=[(target.name, "regular", stat_result.st_size,
                      stat_result.st_mtime_ns, "2026-07-01T11:30:00+00:00")],
            seen_at="2026-07-01T11:30:00+00:00",
            invalidate_paths=[target.name] if invalidate else [],
        )

    def _state(self, connection, name: str) -> str:
        rows = catalog_probe.list_file_rows(connection, 2)
        return next(row["state"] for row in rows if row["path"] == name)

    def test_stopped_upload_survives_reconnect_with_the_same_content(self) -> None:
        # #645: Reconnect marks every Local Copy missing; the full scan finds
        # the same fingerprint, so the Owner's stop still holds the File.
        from app.services.operation_policies import queue_auto_uploads
        from app.services.vault_relocation import prepare_reconnect_local_scan

        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        with self.database.connect() as connection:
            set_policy(connection, 2, OperationPolicy(auto_upload=True, stability_seconds=300))
            scanned = self._stopped_upload(connection, "scanned.bin", b"same")
            watched = self._stopped_upload(connection, "watched.bin", b"same too")
            prepare_reconnect_local_scan(connection, 2)
            self._rescan(connection, scanned)
            # A watcher content event for a file put back unchanged.
            self._rescan(connection, watched, invalidate=True)
            self.assertEqual(self._state(connection, "scanned.bin"), "stopped")
            self.assertEqual(self._state(connection, "watched.bin"), "stopped")
            row = catalog_probe.get_file_by_path(connection, 2, "scanned.bin")
            self.assertEqual(
                row["local_copy"]["content_observed_at"],
                datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc),
            )
            # The digest is still recomputed: identical stat proves nothing.
            self.assertIsNone(row["local_copy"]["plaintext_sha256"])
            queued = queue_auto_uploads(
                connection, vault_id=2, source_root=str(self.source), now=now,
            )
        self.assertEqual(queued, 0)

    def test_stopped_upload_hold_expires_when_reconnect_finds_changed_content(self) -> None:
        from app.services.operation_policies import queue_auto_uploads
        from app.services.vault_relocation import prepare_reconnect_local_scan

        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        with self.database.connect() as connection:
            set_policy(connection, 2, OperationPolicy(auto_upload=True, stability_seconds=300))
            target = self._stopped_upload(connection, "changed.bin", b"before")
            prepare_reconnect_local_scan(connection, 2)
            target.write_bytes(b"after, longer")
            os.utime(target, (old, old))
            self._rescan(connection, target)
            self.assertEqual(self._state(connection, "changed.bin"), "pending")
            queued = queue_auto_uploads(
                connection, vault_id=2, source_root=str(self.source), now=now,
            )
        self.assertEqual(queued, 1)

    def test_content_event_on_a_present_copy_still_releases_the_stop(self) -> None:
        # A same-size write with a restored mtime is a content event (#619).
        with self.database.connect() as connection:
            target = self._stopped_upload(connection, "rewritten.bin", b"bytes")
            self._rescan(connection, target, invalidate=True)
            self.assertEqual(self._state(connection, "rewritten.bin"), "pending")

    def test_missing_cloud_copy_is_automatically_reuploaded(self) -> None:
        from app.services.operation_policies import queue_auto_uploads
        import os

        target = self.source / "ready.txt"
        payload = b"protected-bytes"
        target.write_bytes(payload)
        old = datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc).timestamp()
        os.utime(target, (old, old))
        now = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        digest = hashlib.sha256(payload).hexdigest()
        with self.database.connect() as connection:
            local_copies = LocalCopies(connection)
            local_copies.observe_local_copy(
                vault_id=2,
                path="ready.txt",
                file_type="regular",
                size=len(payload),
                mtime_ns=target.stat().st_mtime_ns,
                observed_at="2026-07-01T11:00:00+00:00",
            )
            version_id = _protect(connection, "ready.txt", digest, "s3-a", "2026-07-01T11:00:00+00:00")
            set_policy(
                connection,
                2,
                OperationPolicy(auto_upload=True, stability_seconds=300),
            )
            self.assertEqual(
                queue_auto_uploads(
                    connection,
                    vault_id=2,
                    source_root=str(self.source),
                    now=now,
                ),
                0,
            )
            connection.execute(
                "UPDATE archive_versions SET availability='missing' WHERE id=%s",
                (version_id,),
            )
            queued = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            again = queue_auto_uploads(
                connection,
                vault_id=2,
                source_root=str(self.source),
                now=now,
            )
            jobs = connection.execute(
                "SELECT f.path, j.action, j.archive_version_id, j.status FROM jobs j JOIN files f ON f.id=j.file_id"
            ).fetchall()
            kept = connection.execute(
                "SELECT availability FROM archive_versions WHERE id=%s",
                (version_id,),
            ).fetchone()
        self.assertEqual(queued, 1)
        self.assertEqual(again, 0)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["path"], "ready.txt")
        self.assertEqual(jobs[0]["action"], "upload")
        self.assertIsNone(jobs[0]["archive_version_id"])
        self.assertEqual(kept["availability"], "missing")

    def test_auto_cleanup_queues_only_matching_versions_past_retention(self) -> None:
        from app.services.operation_policies import queue_auto_local_cleanups

        now = datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc)
        due_version_id = None
        with self.database.connect() as connection:
            local_copies = LocalCopies(connection)
            for name, verified_at in (
                ("due.txt", "2026-07-01T12:00:00+00:00"),
                ("not-due.txt", "2026-07-02T12:00:00+00:00"),
                # Identical bytes reimported with old preserved mtime and an
                # already verified cloud snapshot still get a full new period.
                ("imported-old.jpg", "2015-01-01T12:00:00+00:00"),
                # Verified long ago, but written back locally yesterday: a
                # recovered Local Copy starts a fresh retention window.
                ("recovered.txt", "2026-01-01T12:00:00+00:00"),
            ):
                target = self.source / name
                content = name.encode()
                target.write_bytes(content)
                local_mtime = datetime.fromisoformat(
                    "2026-07-30T12:00:00+00:00"
                    if name == "recovered.txt"
                    else verified_at
                ).timestamp()
                os.utime(target, (local_mtime, local_mtime))
                digest = hashlib.sha256(content).hexdigest()
                local_copies.observe_local_copy(
                    vault_id=2,
                    path=name,
                    file_type="regular",
                    size=len(content),
                    mtime_ns=target.stat().st_mtime_ns,
                    # The write-back is observed when it happens: an mtime
                    # later than its observation would be ignored (#878).
                    observed_at=(now.isoformat() if name == "imported-old.jpg"
                                 else "2026-07-30T12:00:00+00:00" if name == "recovered.txt"
                                 else verified_at),
                )
                version_id = _protect(connection, name, digest, f"s3-{name}", verified_at)
                if name == "due.txt":
                    due_version_id = version_id
            set_policy(
                connection,
                2,
                OperationPolicy(
                    local_release_after_days=90,
                    include_globs=("**/*.jpg",),
                    exclude_globs=("**/*.txt",),
                ),
            )

            queued = queue_auto_local_cleanups(
                connection,
                vault_id=2,
                now=now,
            )
            jobs = connection.execute(
                "SELECT j.id, f.path, j.action, j.archive_version_id::text AS archive_version_id, j.origin "
                "FROM jobs j JOIN files f ON f.id=j.file_id ORDER BY f.path"
            ).fetchall()
            audit_events = connection.execute(
                "SELECT event, job_id, outcome FROM audit_events ORDER BY id"
            ).fetchall()
            notifications = connection.execute(
                "SELECT event, job_id FROM notifications ORDER BY id"
            ).fetchall()

        self.assertEqual(queued, 1)
        self.assertEqual(
            jobs,
            [
                {
                    "id": jobs[0]["id"],
                    "path": "due.txt",
                    "action": "free-space",
                    "archive_version_id": due_version_id,
                    "origin": "automatic",
                }
            ],
        )
        self.assertEqual(
            audit_events,
            [
                {
                    "event": "local_cleanup.auto_queued",
                    "job_id": jobs[0]["id"],
                    "outcome": "queued",
                }
            ],
        )
        self.assertEqual(notifications, [])  # Cleanup activity belongs only in the summary.

    def test_auto_cleanup_skips_only_paths_around_an_unreadable_one(self) -> None:
        # #681 (ADR-0042): one unreadable folder no longer blocks the Vault.
        from app.services.component_health import record_component_health
        from app.services.operation_policies import (
            SOURCE_SCAN_INCOMPLETE, local_release_blocking_paths, queue_auto_local_cleanups,
        )
        from app.services.problems import report_problem

        now = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
        verified_at = "2026-01-01T12:00:00+00:00"
        names = ("a.txt", "priv/b.txt", "priv/secret/c.txt")
        with self.database.connect() as connection:
            local_copies = LocalCopies(connection)
            for name in names:
                target = self.source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(name.encode())
                stamp = datetime.fromisoformat(verified_at).timestamp()
                os.utime(target, (stamp, stamp))
                local_copies.observe_local_copy(
                    vault_id=2, path=name, file_type="regular", size=len(name.encode()),
                    mtime_ns=target.stat().st_mtime_ns, observed_at=verified_at,
                )
                _protect(connection, name, hashlib.sha256(name.encode()).hexdigest(), f"s3-{name}", verified_at)
            set_policy(connection, 2, OperationPolicy(local_release_after_days=90))
            record_component_health(connection, vault_id=2, component="source", ok=False,
                                    error=SOURCE_SCAN_INCOMPLETE)
            report_problem(connection, event="file_unreadable", vault_id=2, path="priv/secret")
            self.assertEqual(local_release_blocking_paths(connection, 2), ("priv/secret",))
            queued = queue_auto_local_cleanups(connection, vault_id=2, now=now)
            paths = [row["path"] for row in connection.execute(
                "SELECT f.path FROM jobs j JOIN files f ON f.id=j.file_id ORDER BY f.path").fetchall()]
            # The Problem closes while the scan still reports the source
            # incomplete: nothing names the gap, so the whole Vault waits.
            connection.execute("UPDATE notifications SET problem_status='resolved', resolved_at=now() "
                               "WHERE event='file_unreadable'")
            self.assertIsNone(local_release_blocking_paths(connection, 2))
            # A global cause blocks every path even with a named Problem.
            connection.execute("UPDATE notifications SET problem_status='open', resolved_at=NULL "
                               "WHERE event='file_unreadable'")
            record_component_health(connection, vault_id=2, component="source", ok=False,
                                    error="Source watcher registration pending")
            self.assertIsNone(local_release_blocking_paths(connection, 2))
        self.assertEqual(queued, 2)
        self.assertEqual(paths, ["a.txt", "priv/b.txt"])


if __name__ == "__main__":
    unittest.main()
