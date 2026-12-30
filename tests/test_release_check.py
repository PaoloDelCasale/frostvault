"""The version in use and the Release Check (#924, ADR-0060, ADR-0062)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import httpx

from app.services import notifications, release_check
from app.services.release_check import ReleaseCheck, ReleaseUnreadable
from tests.fixtures import FrostVaultTestCase, override_settings

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
NOTES = "https://github.com/PaoloDelCasale/frostvault/releases/tag/v"


def release(tag: object) -> bytes:
    return json.dumps({"tag_name": tag, "html_url": "https://elsewhere.test/", "body": "notes"}).encode()


class ReleaseTests(TestCase):
    def test_versions_are_compared_as_numbers(self) -> None:
        for current, latest, newer in (("0.9.0", "0.10.0", True), ("0.27.0", "0.27.0", False),
                                       ("0.27.1", "0.27.0", False), ("0.27.0", "1.0.0", True)):
            with self.subTest(current=current, latest=latest), override_settings(app_version=current):
                check = ReleaseCheck(latest_version=latest, read_at=NOW, checked_at=NOW)
                self.assertEqual((check.update_available(), check.state(NOW)),
                                 (newer, "available" if newer else "current"))

    def test_a_build_that_is_not_a_release_never_asks(self) -> None:
        for version in ("", "main", "0.27", "0.27.0-rc1"):
            with self.subTest(version), override_settings(app_version=version):
                check = ReleaseCheck(latest_version="9.0.0", read_at=NOW, checked_at=NOW)
                self.assertFalse(check.due(NOW + timedelta(days=30)))
                self.assertEqual(release_check.view(check, NOW), {
                    "version": None, "state": "unversioned", "check_enabled": True,
                    "available_version": None, "release_notes_url": None})

    def test_an_old_answer_no_longer_says_the_newest_is_in_use(self) -> None:
        with override_settings(app_version="0.27.0"):
            later = NOW + timedelta(days=5)
            self.assertEqual(ReleaseCheck().state(NOW), "unknown")
            self.assertEqual(ReleaseCheck(latest_version="0.27.0", read_at=NOW).state(later), "unknown")
            # A newer release stays one.
            self.assertEqual(ReleaseCheck(latest_version="0.28.0", read_at=NOW).state(later), "available")

    def test_only_a_version_number_is_taken_from_the_answer(self) -> None:
        self.assertEqual(release_check.parse_release(release("v0.28.0")), "0.28.0")
        for content in (b"", b"<html/>", b"[]", b"{}", release(None), release(28), release("v0.28.0-rc1"),
                        release("latest"), release("v0.28.0\n"), release("v٠.٢.٠")):
            with self.subTest(content[:40]), self.assertRaises(ReleaseUnreadable):
                release_check.parse_release(content)

    def fetch(self, handler) -> str:
        real = httpx.Client
        with patch.object(release_check.httpx, "Client",
                          side_effect=lambda **options: real(transport=httpx.MockTransport(handler), **options)):
            return release_check.fetch_latest()

    def test_a_request_goes_only_to_github_and_names_nothing(self) -> None:
        seen = []
        with override_settings(app_version="0.27.0"):
            latest = self.fetch(lambda request: seen.append(request) or httpx.Response(200, content=release("v0.28.0")))
        self.assertEqual(latest, "0.28.0")
        self.assertEqual([str(request.url) for request in seen], [release_check.LATEST_RELEASE_URL])
        self.assertNotIn("frostvault", str(seen[0].headers).lower())
        self.assertNotIn("0.27.0", str(seen[0].headers))

    def test_every_failed_request_is_one_error(self) -> None:
        def unreachable(request):
            raise httpx.ConnectTimeout("slow")

        for handler in (unreachable, lambda _: httpx.Response(403),
                        lambda _: httpx.Response(302, headers={"location": "http://elsewhere.test/"}),
                        lambda _: httpx.Response(200, content=b"x" * 2_000_000)):
            with self.assertRaises(ReleaseUnreadable):
                self.fetch(handler)


class SettingTests(FrostVaultTestCase):
    settings_overrides = {"app_version": "0.27.0"}

    def load(self) -> ReleaseCheck:
        with self.database.connect() as connection:
            return release_check.load(connection)

    def run_at(self, now: datetime, latest: str | None) -> bool:
        outcome = latest or ReleaseUnreadable("HTTP 503")
        with patch.object(release_check, "fetch_latest", side_effect=[outcome]):
            return release_check.run_due(self.database.connect, now=now)

    def test_github_is_asked_once_an_hour_and_a_failure_keeps_the_answer(self) -> None:
        self.assertEqual(self.load(), ReleaseCheck())
        self.assertTrue(self.run_at(NOW, None))
        self.assertEqual(self.load().state(NOW), "unknown")
        self.assertFalse(self.run_at(NOW + timedelta(minutes=59), "0.28.0"))
        read = NOW + timedelta(hours=1)
        self.assertTrue(self.run_at(read, "0.28.0"))
        self.assertEqual(self.load().state(read), "available")
        self.assertFalse(self.run_at(read + timedelta(minutes=59), "0.28.0"))
        self.assertTrue(self.run_at(read + timedelta(hours=1), None))
        self.assertEqual((self.load().latest_version, self.load().read_at), ("0.28.0", read))
        self.assertTrue(self.run_at(read + timedelta(hours=2), "0.29.0"))

    def notices(self, *, unread: bool = False) -> list[str]:
        with self.database.connect() as connection:
            items = notifications.list_in_app_notifications(
                connection, locale="en", status="unread" if unread else "all")
            self.assertEqual(connection.execute(
                "SELECT count(*) AS n FROM notification_deliveries").fetchone()["n"], 0)
        return [item["title"] for item in items if item["event"] == "release_available"]

    def test_each_newer_release_is_one_notification_and_only_the_newest_is_unread(self) -> None:
        self.run_at(NOW, "0.27.0")
        self.assertEqual(self.notices(), [])
        for hours in (1, 2):
            self.run_at(NOW + timedelta(hours=hours), "0.28.0")
        self.assertEqual(self.notices(unread=True), ["New version available: 0.28.0"])
        self.run_at(NOW + timedelta(hours=3), "0.29.0")
        self.assertEqual(self.notices(unread=True), ["New version available: 0.29.0"])
        self.assertEqual(len(self.notices()), 2)
        # A failed request changes nothing.
        self.run_at(NOW + timedelta(hours=4), None)
        self.assertEqual(self.notices(unread=True), ["New version available: 0.29.0"])

    def test_the_notification_is_read_once_updated_or_switched_off(self) -> None:
        self.run_at(NOW, "0.28.0")
        with override_settings(app_version="0.28.0"):
            # Before it is time to ask GitHub again.
            self.assertFalse(self.run_at(NOW + timedelta(minutes=1), None))
        self.assertEqual((self.notices(unread=True), len(self.notices())), ([], 1))
        self.run_at(NOW + timedelta(hours=1), "0.29.0")
        client = self.http_client()
        headers = self.sign_in(client).csrf_headers
        client.put("/api/version", json={"check_enabled": False}, headers=headers)
        self.assertEqual((self.notices(unread=True), len(self.notices())), ([], 2))

    def test_the_owner_reads_the_version_and_switches_the_check(self) -> None:
        client = self.http_client()
        self.assertEqual(client.get("/api/version").status_code, 401)
        headers = self.sign_in(client).csrf_headers
        self.run_at(datetime.now(timezone.utc), "0.28.0")
        self.assertEqual(client.get("/api/version").json(), {
            "version": "0.27.0", "state": "available", "check_enabled": True,
            "available_version": "0.28.0", "release_notes_url": f"{NOTES}0.28.0"})
        self.assertEqual(client.put("/api/version", json={"check_enabled": False}).status_code, 403)
        off = client.put("/api/version", json={"check_enabled": False}, headers=headers)
        self.assertEqual((off.status_code, off.json()), (200, {
            "version": "0.27.0", "state": "off", "check_enabled": False,
            "available_version": None, "release_notes_url": f"{NOTES}0.27.0"}))
        self.assertFalse(self.run_at(NOW + timedelta(days=30), "0.29.0"))
        self.assertEqual(client.put("/api/version", json={"check_enabled": "maybe"}, headers=headers).status_code, 422)

    def test_switching_the_check_on_asks_at_once(self) -> None:
        client = self.http_client()
        headers = self.sign_in(client).csrf_headers
        with patch.object(release_check, "fetch_latest", return_value="0.27.0") as fetch:
            client.put("/api/version", json={"check_enabled": False}, headers=headers)
            fetch.assert_not_called()
            answer = client.put("/api/version", json={"check_enabled": True}, headers=headers)
        self.assertEqual((fetch.call_count, answer.json()["state"]), (1, "current"))
