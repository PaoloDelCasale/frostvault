"""Pure #426 safety contracts; no database or network is started by these tests."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import fields
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from app import storage
from app.config import Settings
from app.services.operation_policies import (
    LOCAL_RELEASE_PERIODS, SOURCE_SCAN_INCOMPLETE, SOURCE_WATCHER_DENIED, OperationPolicy,
    blocking_path_for, local_cleanup_is_due, local_release_blocking_paths,
    local_release_is_confirmed, queue_auto_local_cleanups, validate_policy,
)


class LocalHashSafetyTests(unittest.TestCase):
    def check_replaced_final_component(self, replacement):
        # A separate, bounded process proves that opening the final component
        # cannot hang before fstat can reject it. No external FIFO writer exists.
        script = r'''
import os, sys
from pathlib import Path
from unittest.mock import patch
from app.services.local_files import hash_stable_regular_file
root = Path(sys.argv[1])
path = root / "photo.jpg"
path.write_bytes(b"photo")
fifo = root / "outside.fifo"
os.mkfifo(fifo)
original_stat = Path.stat
swapped = False
def swap_after_stat(candidate, *args, **kwargs):
    global swapped
    info = original_stat(candidate, *args, **kwargs)
    if candidate == path and not swapped:
        swapped = True
        path.unlink()
        if sys.argv[2] == "fifo":
            os.mkfifo(path)
        else:
            path.symlink_to(fifo)
    return info
with patch.object(Path, "stat", swap_after_stat):
    try:
        hash_stable_regular_file(path)
    except (OSError, RuntimeError):
        sys.exit(0)
    sys.exit(2)
'''
        with tempfile.TemporaryDirectory() as directory:
            try:
                result = subprocess.run(
                    [sys.executable, "-c", script, directory, replacement],
                    capture_output=True, text=True, timeout=3,
                )
            except subprocess.TimeoutExpired:
                self.fail(f"Hash blocked opening substituted {replacement}")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_fifo_replacing_regular_file_before_open_never_blocks(self):
        self.check_replaced_final_component("fifo")

    def test_symlink_to_fifo_replacing_regular_file_is_not_followed(self):
        self.check_replaced_final_component("symlink")


class LocalReleasePolicyTests(unittest.TestCase):
    def test_only_fixed_opt_in_periods_and_no_global_environment_gate(self):
        self.assertIsNone(OperationPolicy().local_release_after_days)
        self.assertNotIn("allow_local_delete", {field.name for field in fields(Settings)})
        for period in (None, *LOCAL_RELEASE_PERIODS):
            validate_policy(OperationPolicy(local_release_after_days=period))
        for period in (-1, 0, 30, 91, 181, 366, 731, True, 90.0, "90"):
            with self.subTest(period=period), self.assertRaises(ValueError):
                validate_policy(OperationPolicy(local_release_after_days=period))

    def test_every_period_uses_latest_actual_observation_verification_modification_or_recovery(self):
        old = datetime(2015, 1, 1, tzinfo=timezone.utc)
        fresh = datetime(2026, 11, 3, tzinfo=timezone.utc)
        for days in LOCAL_RELEASE_PERIODS:
            for field in ("verified_at", "content_observed_at", "local_mtime_ns", "recovered_at"):
                args = dict(verified_at=old.isoformat(), content_observed_at=old.isoformat(),
                            local_mtime_ns=int(old.timestamp() * 1e9), recovered_at=old.isoformat())
                args[field] = int(fresh.timestamp() * 1e9) if field == "local_mtime_ns" else fresh.isoformat()
                if field == "local_mtime_ns":
                    # An mtime later than the content observation is ignored
                    # (#878): it counts only when no observation is known.
                    args["content_observed_at"] = None
                due = fresh + timedelta(days=days)
                with self.subTest(days=days, field=field):
                    self.assertFalse(local_cleanup_is_due(**args, retention_days=days, now=due - timedelta(microseconds=1)))
                    self.assertTrue(local_cleanup_is_due(**args, retention_days=days, now=due))

    def test_an_mtime_later_than_the_content_observation_never_delays_release(self):
        """#878: a future mtime (bad clock, metadata from EXIF) is not a later change."""
        observed = datetime(2026, 11, 30, tzinfo=timezone.utc)
        future = int(datetime(2031, 1, 1, tzinfo=timezone.utc).timestamp() * 1e9)
        for days in LOCAL_RELEASE_PERIODS:
            due = observed + timedelta(days=days)
            args = dict(verified_at=observed.isoformat(), content_observed_at=observed.isoformat(),
                        local_mtime_ns=future, retention_days=days)
            with self.subTest(days=days):
                self.assertFalse(local_cleanup_is_due(**args, now=due - timedelta(microseconds=1)))
                self.assertTrue(local_cleanup_is_due(**args, now=due))

    def test_absent_volume_never_queues_automatic_release(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {
            "source_root": "/absent", "lifecycle": "active",
        }
        with (patch("app.services.operation_policies.get_policy", return_value=OperationPolicy(local_release_after_days=90)),
              patch("app.services.source_layout.vault_local_access", return_value=SimpleNamespace(local_operations_allowed=False)),
              patch("app.services.job_admission.JobAdmission") as admission):
            self.assertEqual(queue_auto_local_cleanups(connection, vault_id=1), 0)
            admission.assert_not_called()
            self.assertEqual(connection.execute.call_count, 1)  # Only the Vault health gate.

    def test_cleanup_preflight_uses_shared_installation_gate(self):
        with patch("app.storage.cloud_preflight_gate.check", return_value={
            "status": "blocked", "remediation": "Check s3:GetBucketPublicAccessBlock",
        }) as gate:
            with self.assertRaises(storage.cloud_preflight_gate.CloudPreflightBlocked):
                storage.validate_cloud_vault({}, notify=False)
            gate.assert_called_once()

    def test_absent_untrusted_or_unconfirmed_sources_never_authorize_release(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {
            "source_root": "/test", "lifecycle": "active",
        }
        for allowed, health in ((False, {}), (True, {"cloud": {"last_error": "unavailable"}}),
                               (True, {"source": {"last_error": "replaced"}}),
                               (True, {"audit": {"last_error": "unavailable"}}), (True, {})):
            with (patch("app.services.source_layout.vault_local_access", return_value=SimpleNamespace(local_operations_allowed=allowed)),
                  patch("app.services.component_health.load_vault_health", return_value=health)):
                self.assertEqual(local_release_is_confirmed(connection, 1), allowed and not health)


class PathScopedLocalReleaseTests(unittest.TestCase):
    """#681 (ADR-0042): an unreadable path blocks release only around itself."""

    def gate(self, health, problem_paths=()):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {"source_root": "/test", "lifecycle": "active"}
        connection.execute.return_value.fetchall.return_value = [{"path": path} for path in problem_paths]
        with (patch("app.services.source_layout.vault_local_access", return_value=SimpleNamespace(local_operations_allowed=True)),
              patch("app.services.component_health.load_vault_health", return_value=health)):
            return local_release_blocking_paths(connection, 1), connection

    def test_named_paths_block_themselves_below_and_above_only(self):
        for error in (SOURCE_SCAN_INCOMPLETE, SOURCE_WATCHER_DENIED):
            with self.subTest(error=error):
                blocking, _ = self.gate({"source": {"last_error": error}}, ["photos/perf2", "o99/priv.bin"])
                self.assertEqual(blocking, ("o99/priv.bin", "photos/perf2"))
        for path, blocked_by in (("c080/multipart-400m.bin", None), ("photos/perf2", "photos/perf2"),
                                 ("photos/perf2/a.jpg", "photos/perf2"), ("photos", "photos/perf2"),
                                 ("", "o99/priv.bin"), ("photos/perf20.jpg", None), ("o99/other.bin", None)):
            with self.subTest(path=path):
                self.assertEqual(blocking_path_for(path, blocking), blocked_by)

    def test_global_causes_and_unnamed_gaps_block_the_whole_vault(self):
        for health in ({"source": {"last_error": "Source watcher registration pending"}},
                       {"source": {"last_error": "Protection blocked: Source Volume unavailable"}},
                       {"source": {"last_error": "Source scan blocked: root identity changed"}},
                       {"source": {"last_error": "Source watcher stopped on a file name that is not valid UTF-8"}},
                       {"source": {"last_error": SOURCE_SCAN_INCOMPLETE}, "cloud": {"last_error": "listing failed"}},
                       {"audit": {"last_error": "unavailable"}}):
            with self.subTest(health=health):
                self.assertIsNone(self.gate(health, ["photos/perf2"])[0])
        # Incomplete without any open path Problem: fail closed.
        self.assertIsNone(self.gate({"source": {"last_error": SOURCE_SCAN_INCOMPLETE}})[0])

    def test_confirmed_source_blocks_nothing(self):
        blocking, connection = self.gate({})
        self.assertEqual(blocking, ())
        self.assertEqual(connection.execute.call_count, 1)  # No Problem lookup.

    def test_inactive_vault_or_unavailable_volume_blocks_everything(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {"source_root": "/test", "lifecycle": "stopping"}
        self.assertIsNone(local_release_blocking_paths(connection, 1))

    def test_api_refusal_names_the_blocking_path(self):
        from app.services import job_admission
        with patch.object(job_admission, "local_release_blocking_paths", return_value=("photos/perf2",)):
            job_admission.require_local_release(MagicMock(), 1, "c080/file.bin")
            with self.assertRaises(job_admission.AdmissionRefused) as raised:
                job_admission.require_local_release(MagicMock(), 1, "photos")
        self.assertEqual(raised.exception.message_key, "api.local_release_blocked_path")
        self.assertEqual(raised.exception.message_params, {"path": "photos/perf2"})
        self.assertIn("photos/perf2", str(raised.exception))
        with patch.object(job_admission, "local_release_blocking_paths", return_value=None):
            with self.assertRaises(job_admission.AdmissionRefused) as raised:
                job_admission.require_local_release(MagicMock(), 1, "c080/file.bin")
        self.assertEqual(raised.exception.message_key, "api.local_release_unconfirmed")

    def test_worker_recheck_is_scoped_to_the_job_path(self):
        connection = MagicMock()
        with patch("app.services.operation_policies.local_release_blocking_paths", return_value=("photos/perf2",)):
            self.assertTrue(local_release_is_confirmed(connection, 1, "c080/file.bin"))
            self.assertFalse(local_release_is_confirmed(connection, 1, "photos/perf2/a.jpg"))
            self.assertFalse(local_release_is_confirmed(connection, 1))


class LocalReleaseWorkerCase(unittest.TestCase):
    """One releasable file with a mocked catalog, database and provider."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "old-photo.jpg"
        self.path.write_bytes(b"photo")
        os.utime(self.path, (1, 1))
        self.mtime = self.path.stat().st_mtime_ns
        self.digest = hashlib.sha256(b"photo").hexdigest()
        self.target = dict(local_presence="present", local_file_type="regular", integrity="verified", availability="available",
                           matched_archive_version_id="av", archive_version_id="av", current_version_id="av", replacing_version_id=None,
                           local_sha256=self.digest, version_sha256=self.digest, cloud_only_version_id=None,
                           object_key="photos/old-photo.jpg", provider_version_id="exact", cloud_size=5,
                           local_size=5, local_mtime_ns=self.mtime, vault_file_id="file", job_origin="manual",
                           verified_at="2020-01-01T00:00:00+00:00", content_observed_at="2020-01-01T00:00:00+00:00",
                           local_recovered_at=None)
        self.job = dict(id=1, vault_id=1, source_root=self.tmp.name, path=self.path.name, s3_bucket="test", total_bytes=5)
        self.head = MagicMock(return_value={"ContentLength": 5, "VersionId": "exact"})
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("ensure_job_active", "set_job", "set_job_progress", "ensure_job_claim_owned_in_transaction", "record_automatic_cleanup_outcome", "validate_cloud_vault"):
            self.stack.enter_context(patch(f"app.storage.{name}"))
        connection = self.stack.enter_context(patch("app.storage.db")).return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = {
            "id": 1, "source_root": self.tmp.name,
            "root_identity": storage.vault_relocation.root_identity(self.tmp.name),
            "root_identity_version": storage.vault_relocation.ROOT_IDENTITY_VERSION,
            "relocation_state": "ready", "decommission_state": "active",
            "generation": 3,  # the repair publishes its fingerprint at the observed generation
        }
        self.versions = self.stack.enter_context(patch("app.storage.ArchiveVersions")).return_value
        self.versions.get_job_target.side_effect = lambda _: dict(self.target)
        self.local_copies = self.stack.enter_context(patch("app.storage.LocalCopies")).return_value
        self.confirmed = self.stack.enter_context(patch("app.storage.local_release_is_confirmed", return_value=True))
        self.stack.enter_context(patch("app.storage.get_policy", return_value=OperationPolicy(local_release_after_days=90)))
        self.stack.enter_context(patch("app.storage.s3_client", return_value=SimpleNamespace(head_object=self.head)))


class LocalReleaseWorkerTests(LocalReleaseWorkerCase):
    def test_explicit_manual_release_works_with_automation_off_including_cold_classes(self):
        for storage_class in ("STANDARD", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"):
            with self.subTest(storage_class=storage_class), patch("app.storage.get_policy", return_value=OperationPolicy()):
                self.path.write_bytes(b"photo")
                os.utime(self.path, ns=(self.mtime, self.mtime))
                self.target["storage_class"] = storage_class
                storage.process_free_space(self.job)
                self.assertFalse(self.path.exists())
                self.head.assert_called_with(Bucket="test", Key="photos/old-photo.jpg", VersionId="exact")

    def test_unconfirmed_or_absent_volume_does_not_head_snapshot_or_touch_file(self):
        self.confirmed.return_value = False
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            storage.process_free_space(self.job)
        self.assertEqual(self.path.read_bytes(), b"photo")
        self.head.assert_not_called()

    def test_unwritable_folder_is_refused_before_the_claim_rename(self):
        from app.services import write_access
        with patch.object(write_access, "_writable", return_value=False):
            with self.assertRaises(write_access.DestinationNotWritable) as raised:
                storage.process_free_space(self.job)
        self.assertEqual(raised.exception.message_params["path"], self.tmp.name)
        self.assertEqual(self.path.read_bytes(), b"photo")
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["old-photo.jpg"])
        self.assertEqual(self.confirmed.call_args.args[2], "old-photo.jpg")

    def test_mismatch_unavailable_conflict_and_stale_snapshot_preserve_local_content(self):
        for key, value in (("integrity", "mismatch"), ("integrity", "unverified"), ("availability", "unknown"),
                           ("availability", "missing"), ("local_sha256", "different"),
                           ("cloud_only_version_id", "conflict"), ("current_version_id", "new"),
                           ("replacing_version_id", "pending")):
            original = self.target[key]
            self.target[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(RuntimeError):
                storage.process_free_space(self.job)
            self.target[key] = original
            self.assertEqual(self.path.read_bytes(), b"photo")

    def test_failed_or_wrong_exact_version_head_never_deletes(self):
        for response in ({}, {"ContentLength": 5}, {"VersionId": "other", "ContentLength": 5},
                         {"VersionId": "exact", "ContentLength": 6},
                         {"VersionId": "exact", "ContentLength": 5, "DeleteMarker": True}):
            self.head.return_value = response
            with self.subTest(response=response), self.assertRaises(RuntimeError):
                storage.process_free_space(self.job)
            self.assertTrue(self.path.exists())
        self.head.side_effect = RuntimeError("cloud unavailable")
        with self.assertRaises(RuntimeError):
            storage.process_free_space(self.job)
        self.assertTrue(self.path.exists())

    def test_changed_bytes_with_same_size_and_mtime_are_restored_not_unlinked(self):
        self.path.write_bytes(b"other")
        os.utime(self.path, ns=(self.mtime, self.mtime))
        with self.assertRaisesRegex(RuntimeError, "changed since fingerprinting"):
            storage.process_free_space(self.job)
        self.assertEqual(self.path.read_bytes(), b"other")

    def test_new_recovery_or_import_blocks_already_queued_automatic_job(self):
        self.target["job_origin"] = "automatic"
        now = datetime.now(timezone.utc).isoformat()
        for key in ("local_recovered_at", "content_observed_at", "verified_at"):
            original = self.target[key]
            self.target[key] = now
            with self.subTest(key=key), self.assertRaises(storage.OperationCancelled):
                storage.process_free_space(self.job)
            self.target[key] = original
            self.assertEqual(self.path.stat().st_mtime_ns, self.mtime)
            self.assertTrue(self.path.exists())

    def test_disabling_or_extending_rule_rechecks_queued_jobs(self):
        self.target["job_origin"] = "automatic"
        self.target["verified_at"] = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
        for period in (None, 180, 365, 730):
            with patch("app.storage.get_policy", return_value=OperationPolicy(local_release_after_days=period)):
                with self.subTest(period=period), self.assertRaises(storage.OperationCancelled):
                    storage.process_free_space(self.job)
                self.assertTrue(self.path.exists())

    def test_cloud_identity_change_after_head_restores_claim(self):
        self.versions.get_job_target.side_effect = [dict(self.target), dict(self.target, provider_version_id="new-placement")]
        with self.assertRaisesRegex(RuntimeError, "protection changed"):
            storage.process_free_space(self.job)
        self.assertEqual(self.path.read_bytes(), b"photo")
        self.assertEqual(self.path.stat().st_mtime_ns, self.mtime)

    def test_disabling_rule_after_claim_restores_claim(self):
        self.target["job_origin"] = "automatic"
        with patch("app.storage.get_policy", side_effect=[OperationPolicy(local_release_after_days=90), OperationPolicy()]):
            with self.assertRaises(storage.OperationCancelled):
                storage.process_free_space(self.job)
        self.assertEqual(self.path.read_bytes(), b"photo")

    def test_lost_confirmation_after_claim_restores_original_mtime_and_bytes(self):
        self.confirmed.side_effect = [True, False]
        with self.assertRaises(RuntimeError):
            storage.process_free_space(self.job)
        self.assertEqual(self.path.read_bytes(), b"photo")
        self.assertEqual(self.path.stat().st_mtime_ns, self.mtime)
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])
