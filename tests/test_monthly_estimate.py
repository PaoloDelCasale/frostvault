"""The Monthly Estimate counts everything in the cloud and adds up (#915)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.services import bucket_metrics, essential_interface, protection_notifications
from app.services.cost_estimates import list_prices
from app.services.monthly_estimate import monthly_estimate, vault_classes
from tests.fixtures import FrostVaultTestCase, override_settings, seed_vault

NOW = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
GIB = 1024 ** 3
AT_ONCE = {"transitions": [{"days": 0, "storage_class": "DEEP_ARCHIVE"}]}
SLOW = {"transitions": [{"days": 30, "storage_class": "STANDARD_IA"}]}


class MonthlyEstimateTests(FrostVaultTestCase):
    def setUp(self) -> None:
        super().setUp()
        # The rates of the configured region, whatever it is.
        self.rates = list_prices().storage_rates

    def vault(self, connection, name: str, *, plan=AT_ONCE, lifecycle: str = "active") -> int:
        return seed_vault(connection, name=name, source_root=f"/sources/managed/{name}",
                          storage_plan=json.dumps(plan), lifecycle=lifecycle,
                          root_released_at=NOW if lifecycle == "tombstone" else None)["id"]

    def store(self, connection, vault_id: int, path: str, size: int, *,
              storage_class: str = "DEEP_ARCHIVE", created: datetime = NOW - timedelta(days=60),
              availability: str = "available", current: bool = True) -> None:
        file = connection.execute(
            "INSERT INTO files(vault_id, path, path_since) VALUES (%s, %s, now()) "
            "ON CONFLICT DO NOTHING RETURNING id", (vault_id, path)).fetchone()["id"]
        version = connection.execute(
            "INSERT INTO archive_versions(file_id, object_key, provider_version_id, size, "
            "storage_class, created_at, plaintext_sha256, integrity, verified_at, availability) "
            "VALUES (%s, %s, 'v1', %s, %s, %s, %s, 'verified', %s, %s) RETURNING id",
            (file, f"{vault_id}/{path}", size, storage_class, created, bytes(32), created, availability)).fetchone()["id"]
        if current:
            connection.execute("UPDATE files SET replacing_version_id=%s, cloud_since=now() WHERE id=%s", (version, file))

    def backup(self, connection, size: int, *, bucket: str | None = "system",
               status: str = "succeeded") -> None:
        connection.execute(
            "INSERT INTO metadata_backup_runs(created_at, finished_at, reason, backend, status, "
            "s3_key, s3_bucket, size_bytes) VALUES (now(), now(), 'scheduled', 'postgresql', %s, "
            "'system/backups/x', %s, %s)", (status, bucket, size))

    def test_archive_classes_add_the_bytes_aws_bills_per_object(self) -> None:
        with self.database.connect() as connection:
            vault_id = self.vault(connection, "Photos")
            for index in range(4):
                self.store(connection, vault_id, f"{index}.jpg", GIB)
            estimate = monthly_estimate(connection, now=NOW)
        expected = ((4 + 4 * 32 / 1024 ** 2) * self.rates["DEEP_ARCHIVE"]
                    + 4 * 8 / 1024 ** 2 * self.rates["STANDARD"])
        self.assertAlmostEqual(estimate.vaults[vault_id], expected, places=5)

    def test_infrequent_access_bills_small_objects_as_128_kb(self) -> None:
        with self.database.connect() as connection:
            vault_id = self.vault(connection, "Notes", plan=SLOW)
            for index in range(3):
                self.store(connection, vault_id, f"{index}.txt", 1, storage_class="STANDARD_IA")
            part = vault_classes(connection, vault_id, now=NOW)[vault_id]["STANDARD_IA"]
        self.assertEqual((part.versions, part.bytes, part.billed_bytes), (3, 3, 3 * 128 * 1024))

    def test_a_file_about_to_move_counts_in_its_next_class(self) -> None:
        with self.database.connect() as connection:
            soon = self.vault(connection, "Dumps")
            later = self.vault(connection, "Docs", plan=SLOW)
            for vault_id in (soon, later):
                self.store(connection, vault_id, "new.bin", GIB, storage_class="STANDARD", created=NOW)
                # The lifecycle leaves objects under 128 KiB where they are.
                self.store(connection, vault_id, "small.txt", 1000, storage_class="STANDARD", created=NOW)
            # A superseded version is never moved.
            self.store(connection, soon, "old.bin", GIB, storage_class="STANDARD", current=False)
            classes = vault_classes(connection, now=NOW)
        self.assertEqual({name: part.versions for name, part in classes[soon].items()},
                         {"DEEP_ARCHIVE": 1, "STANDARD": 2})
        self.assertEqual({name: part.versions for name, part in classes[later].items()},
                         {"STANDARD": 2})

    def test_a_missing_version_costs_nothing_and_an_unknown_one_counts(self) -> None:
        with self.database.connect() as connection:
            vault_id = self.vault(connection, "Photos")
            self.store(connection, vault_id, "gone", GIB, availability="missing")
            self.store(connection, vault_id, "unknown", GIB, availability="unknown")
            part = vault_classes(connection, now=NOW)[vault_id]["DEEP_ARCHIVE"]
        self.assertEqual(part.versions, 1)

    def test_backups_count_only_those_retention_keeps_in_the_system_bucket(self) -> None:
        with self.database.connect() as connection, override_settings(
                metadata_backup_bucket="system", metadata_backup_retention=2):
            for size in (8 * GIB, 2 * GIB, GIB):
                self.backup(connection, size)
            self.backup(connection, 50 * GIB, status="failed")
            self.backup(connection, 50 * GIB, bucket=None)
            self.backup(connection, 50 * GIB, bucket="earlier")
            backups = monthly_estimate(connection, now=NOW).backups
        self.assertEqual((backups.copies, backups.bytes), (2, 3 * GIB))
        self.assertAlmostEqual(backups.cost, 3 * self.rates["STANDARD"], places=5)

    def test_the_overview_the_vault_page_and_the_summary_agree(self) -> None:
        with self.database.connect() as connection, override_settings(metadata_backup_bucket="system"):
            photos = self.vault(connection, "Photos")
            old = self.vault(connection, "Old", lifecycle="tombstone")
            self.store(connection, photos, "a.bin", 700 * GIB)
            self.store(connection, old, "b.bin", 500 * GIB)
            self.backup(connection, 3 * GIB)
            overview = essential_interface.overview(connection)
            page = bucket_metrics.vault_usage(connection, photos)["estimate"]
            with patch("app.services.source_layout.vault_local_access"):
                summary = protection_notifications.weekly_summary(connection, now=NOW)
        rows = {row["name"]: row["monthly_estimate"] for row in overview["vaults"]}
        self.assertEqual(page["monthly_cost"], rows["Photos"])
        self.assertEqual(overview["archived_vaults"],
                         {"count": 1, "bytes": 500 * GIB, "monthly_estimate": rows["Old"]})
        self.assertEqual(overview["metadata_backups"]["copies"], 1)
        parts = (rows["Photos"], rows["Old"], overview["metadata_backups"]["monthly_estimate"])
        self.assertAlmostEqual(overview["monthly_estimate"], sum(parts), places=5)
        self.assertAlmostEqual(summary["monthly_cost_estimate"],
                               sum(round(part, 2) for part in parts), places=6)
        self.assertEqual(summary["monthly_estimate_usd"], overview["monthly_estimate"])

    def test_months_are_compared_only_when_measured_the_same_way(self) -> None:
        month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        with self.database.connect() as connection:
            insert = ("INSERT INTO notifications(vault_id, event, title, body, message_params, created_at, dedupe_key) "
                      "VALUES (NULL, 'weekly_summary', '', '', %s, %s, %s)")
            connection.execute(insert, (json.dumps({"monthly_cost_estimate": 9}),
                                        month_start - timedelta(days=9), "old"))
            self.assertIsNone(essential_interface.overview(connection)["previous_month_delta"])
            connection.execute(insert, (json.dumps({"monthly_cost_estimate": 9, "monthly_estimate_usd": 2.5}),
                                        month_start - timedelta(days=2), "new"))
            self.assertEqual(essential_interface.overview(connection)["previous_month_delta"], -2.5)
