"""The cloud listing read while the watcher registers (#930, ADR-0063).

Seams under test:
- ``PreparedListings`` holds one listing per Vault, for one scan;
- ``scan_cloud`` applies a prepared listing with the proof dated when the
  reading began: whatever was observed later wins;
- a listing that is old, of another bucket, or failed is read again.
"""
from __future__ import annotations

import threading
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import storage
from app.services import cloud_listing
from app.services.archive_versions import ArchiveVersions
from app.services.cloud_preflight_gate import CloudPreflightBlocked, CloudPreflightBusy
from app.services.local_copies import LocalCopies
from app.services.shutdown import WorkerStopping
from tests import catalog_probe
from tests.fixtures import FrostVaultTestCase, seed_job, seed_vault

VAULT = {"id": 2, "uuid": "00000000-0000-4000-8000-000000000002", "s3_bucket": "bucket",
         "s3_prefix": "", "s3_key_layout": "bucket_root"}
LISTED_AT = datetime(2026, 7, 21, 10, 0, tzinfo=timezone.utc)
SCAN_ID = "2026-07-21T10:05:00+00:00"


def at(seconds: int) -> datetime:
    return LISTED_AT + timedelta(seconds=seconds)


class PreparedListingCase(FrostVaultTestCase):
    owner = None

    def setUp(self) -> None:
        super().setUp()
        with self.database.connect() as connection:
            seed_vault(connection, id=2)
        prepared = patch.object(storage, "_prepared_listings", cloud_listing.PreparedListings())
        prepared.start()
        self.addCleanup(prepared.stop)
        self.reads = 0

    def version(self, path: str, *, created=at(-86400), checked=None, storage_class="STANDARD") -> str:
        with self.database.connect() as connection:
            LocalCopies(connection).observe_local_copy(
                vault_id=2, path=path, file_type="regular", size=1, mtime_ns=1, observed_at=at(-90000))
            file = catalog_probe.get_file_by_path(connection, 2, path)
            identity = ArchiveVersions(connection).begin_replacement(
                file["id"], object_key=path, provider_version_id=f"v-{path}", size=1,
                storage_class=storage_class, created_at=created)
            if checked is not None:
                connection.execute(
                    "UPDATE archive_versions SET availability_checked_at=%s WHERE id=%s", (checked, identity))
        return identity

    def row(self, identity: str) -> dict:
        with self.database.connect() as connection:
            return connection.execute(
                "SELECT availability, availability_checked_at AS checked, storage_class"
                " FROM archive_versions WHERE id=%s", (identity,)).fetchone()

    def listing(self, *paths: str, started=None, storage_class="STANDARD", **changes) -> cloud_listing.CloudListing:
        import time
        listing = cloud_listing.CloudListing(
            "bucket", "", LISTED_AT, time.monotonic() if started is None else started,
            versions=[(path, f"v-{path}", storage_class) for path in paths])
        for name, value in changes.items():
            setattr(listing, name, value)
        return listing

    def prepare(self, outcome) -> None:
        future: Future = Future()
        if isinstance(outcome, BaseException):
            future.set_exception(outcome)
        else:
            future.set_result(outcome)
        storage._prepared_listings.prepare(2, lambda: future)

    def scan(self, *cloud_now: str) -> int:
        def paginate(**_kwargs):
            self.reads += 1
            yield {"Versions": [{"Key": path, "VersionId": f"v-{path}", "StorageClass": "STANDARD"}
                                for path in cloud_now]}

        client = SimpleNamespace(get_paginator=lambda _name: SimpleNamespace(paginate=paginate))
        with (patch("app.storage.db", side_effect=self.database.connect),
              patch("app.storage.validate_cloud_vault"),
              patch("app.storage.s3_client", return_value=client),
              patch.dict(storage.runtime_status, {2: {"scan_id": SCAN_ID}}, clear=True)):
            return storage.scan_cloud(dict(VAULT), SCAN_ID)


class PreparedProofTests(PreparedListingCase):
    def test_it_replaces_the_listing_of_one_scan_only(self) -> None:
        kept, gone = self.version("kept.txt"), self.version("gone.txt")
        self.prepare(self.listing("kept.txt"))
        self.assertEqual(self.scan("kept.txt"), 1)
        self.assertEqual(self.reads, 0)
        # Dated when the listing began, less the second the catalog rounds off.
        self.assertEqual(dict(self.row(kept)), {
            "availability": "available", "checked": at(-1), "storage_class": "STANDARD"})
        self.assertEqual(dict(self.row(gone)), {
            "availability": "missing", "checked": at(-1), "storage_class": "STANDARD"})
        self.scan("kept.txt")
        self.assertEqual(self.reads, 1)

    def test_a_version_written_after_the_listing_began_is_never_missing(self) -> None:
        # Its Job has ended by now: only the dates protect it. The first one was
        # written in the same second, which the catalog rounds down.
        same_second, later = self.version("a.txt", created=at(0)), self.version("b.txt", created=at(30))
        self.prepare(self.listing())
        self.scan("a.txt", "b.txt")
        self.assertEqual(self.reads, 0)
        self.assertEqual({self.row(item)["availability"] for item in (same_second, later)}, {"available"})

    def test_a_later_observation_wins_over_the_listing(self) -> None:
        audited = self.version("audited.txt", checked=at(60))
        lost = self.version("lost.txt", checked=at(60))
        moved = self.version("moved.txt")
        with self.database.connect() as connection:
            connection.execute("UPDATE archive_versions SET availability='missing' WHERE id=%s", (lost,))
            connection.execute("UPDATE archive_versions SET storage_class='GLACIER', storage_class_since=%s"
                               " WHERE id=%s", (at(60), moved))
        self.prepare(self.listing("lost.txt", "moved.txt"))
        self.assertEqual(self.scan(), 2)
        self.assertEqual(self.row(audited)["availability"], "available")
        self.assertEqual((self.row(lost)["availability"], self.row(lost)["checked"]), ("missing", at(60)))
        # Its class was observed later, its presence was not: each on its own.
        self.assertEqual(dict(self.row(moved)), {
            "availability": "available", "checked": at(-1), "storage_class": "GLACIER"})

    def test_an_upload_in_progress_still_excludes_its_file(self) -> None:
        identity = self.version("a.txt")
        with self.database.connect() as connection:
            seed_job(connection, vault_id=2, path="a.txt", action="upload", status="uploading")
        self.prepare(self.listing())
        self.scan()
        self.assertEqual(self.row(identity)["availability"], "available")

    def test_an_unrecognised_key_proves_nothing_missing(self) -> None:
        identity = self.version("a.txt")
        self.prepare(self.listing(unrecognized_keys=True))
        self.scan()
        self.assertEqual((self.reads, self.row(identity)["availability"]), (0, "available"))

    def test_a_listing_that_cannot_be_used_is_read_again(self) -> None:
        import time
        kept = self.version("kept.txt")
        for name, outcome in {
            "old": self.listing(started=time.monotonic() - cloud_listing.PREPARED_MAX_AGE_SECONDS - 1),
            "another bucket": self.listing(bucket="other"),
            "another prefix": self.listing(prefix="vaults/x/"),
            "failed": RuntimeError("S3 is unreachable"),
        }.items():
            with self.subTest(name):
                self.reads = 0
                self.prepare(outcome)
                self.assertEqual((self.scan("kept.txt"), self.reads), (1, 1))
                # The usual proof, dated by the scan itself.
                self.assertEqual(self.row(kept)["checked"].isoformat(), SCAN_ID)

    def test_a_shutdown_stops_the_scan_that_waits_for_it(self) -> None:
        identity = self.version("a.txt")
        self.prepare(WorkerStopping("Process shutdown requested"))
        with self.assertRaises(WorkerStopping):
            self.scan()
        self.assertEqual((self.reads, self.row(identity)["availability"]), (0, "available"))


class PreparationTests(PreparedListingCase):
    def test_it_is_read_beside_the_registration_and_awaited_at_shutdown(self) -> None:
        started, release = threading.Event(), threading.Event()
        kept = self.version("kept.txt")

        def paginate(**_kwargs):
            self.reads += 1
            started.set()
            release.wait(5)
            yield {"Versions": [{"Key": "kept.txt", "VersionId": "v-kept.txt"}]}

        client = SimpleNamespace(get_paginator=lambda _name: SimpleNamespace(paginate=paginate))
        with (patch("app.storage.validate_cloud_vault"), patch("app.storage.s3_client", return_value=client)):
            storage._prepare_cloud_listing(VAULT)
            self.assertTrue(started.wait(5))
            with storage._watcher_scan_pool_lock:
                running = list(storage._watcher_scan_futures)
            self.assertEqual(len(running), 1)
            # A watcher that registers again does not list the bucket twice.
            storage._prepare_cloud_listing(VAULT)
            release.set()
            running[0].result(5)
        self.assertEqual(self.scan(), 1)
        self.assertEqual(self.reads, 1)
        self.assertEqual(self.row(kept)["availability"], "available")
        self.assertGreater(self.row(kept)["checked"], datetime.now(timezone.utc) - timedelta(minutes=1))

    def read_ahead(self, *answers) -> cloud_listing.CloudListing:
        """What the preparation thread does, S3 answering its probe with ``answers``."""
        client = SimpleNamespace(get_paginator=lambda _name: SimpleNamespace(
            paginate=lambda **_kwargs: iter([{"Versions": [{"Key": "kept.txt", "VersionId": "v"}]}])))
        with (patch("app.storage.validate_cloud_vault", side_effect=list(answers)) as self.probe,
              patch("app.storage.s3_client", return_value=client),
              patch.object(storage, "_PREPARED_PROBE_POLL_SECONDS", 0.001)):
            return storage._read_prepared_listing(VAULT)

    def test_it_waits_for_the_s3_check_another_vault_started(self) -> None:
        # Every Vault prepares its listing at a start, and one of them probes (#933).
        busy = CloudPreflightBusy("S3 readiness check in progress; Jobs remain queued")
        self.assertEqual(len(self.read_ahead(busy, busy, None).versions), 1)
        self.assertEqual(self.probe.call_count, 3)

    def test_it_waits_only_so_long(self) -> None:
        busy = CloudPreflightBusy("S3 readiness check in progress; Jobs remain queued")
        with patch.object(storage, "_PREPARED_PROBE_WAIT_SECONDS", 0), self.assertRaises(CloudPreflightBusy):
            self.read_ahead(busy, busy)
        self.assertEqual(self.probe.call_count, 1)

    def test_a_refusal_of_s3_is_left_to_the_scan_at_once(self) -> None:
        with self.assertRaises(CloudPreflightBlocked):
            self.read_ahead(CloudPreflightBlocked("S3 access was refused"), None)
        self.assertEqual(self.probe.call_count, 1)

    def test_a_shutdown_ends_the_wait(self) -> None:
        busy = CloudPreflightBusy("S3 readiness check in progress; Jobs remain queued")
        stop = Mock(side_effect=[None, WorkerStopping("Process shutdown requested")])
        with patch.object(storage.shutdown_state, "checkpoint", stop), self.assertRaises(WorkerStopping):
            self.read_ahead(busy, busy)

    def test_the_wait_for_a_listing_still_running_is_part_of_the_scan(self) -> None:
        kept = self.version("kept.txt")
        future: Future = Future()
        storage._prepared_listings.prepare(2, lambda: future)
        timer = threading.Timer(0.1, future.set_result, (self.listing("kept.txt"),))
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual((self.scan(), self.reads), (1, 0))
        self.assertEqual(self.row(kept)["availability"], "available")


if __name__ == "__main__":
    unittest.main()
