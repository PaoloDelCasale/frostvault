"""The Display Currency (#916, ADR-0059): amounts converted only when they are read."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import httpx

from app.i18n import format_money
from app.services import display_currency, job_admission, notifications, protection_notifications
from app.services.display_currency import DisplayCurrency, RatesUnreadable
from tests.fixtures import FrostVaultTestCase, override_settings, seed_vault

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<gesmes:subject>Reference rates</gesmes:subject>
<Cube><Cube time='2026-12-28'><Cube currency='USD' rate='1.25'/><Cube currency='GBP' rate='0.80'/></Cube></Cube>
</gesmes:Envelope>"""
EUROS = DisplayCurrency(currency="EUR", vat_percent=22, per_euro={"EUR": 1.0, "USD": 1.25},
                        rates_date=date(2026, 12, 28), read_at=NOW, checked_at=NOW)


class ConversionTests(TestCase):
    def test_dollars_without_vat_are_the_list_price(self) -> None:
        setting = DisplayCurrency()
        self.assertEqual((setting.shown(1.23), setting.shown_currency(), setting.state(NOW)),
                         (1.23, "USD", "not_needed"))

    def test_an_amount_is_converted_and_includes_vat(self) -> None:
        self.assertAlmostEqual(EUROS.shown(10), 10 / 1.25 * 1.22)
        self.assertEqual(EUROS.shown_currency(), "EUR")
        self.assertAlmostEqual(EUROS.shown(10, "EUR"), 12.2)

    def test_without_a_rate_an_amount_keeps_its_own_label(self) -> None:
        setting = DisplayCurrency(currency="EUR", vat_percent=22)
        self.assertAlmostEqual(setting.shown(10), 12.2)
        self.assertEqual((setting.shown_currency(), setting.state(NOW)), ("USD", "missing"))

    def test_rates_not_read_for_days_are_stale_but_used(self) -> None:
        later = NOW + timedelta(days=5)
        self.assertEqual((EUROS.state(later), EUROS.shown_currency()), ("stale", "EUR"))

    def test_amounts_read_as_in_the_spa(self) -> None:
        self.assertEqual([format_money(1234.5, "en", code) for code in ("USD", "GBP", "CHF")],
                         ["$1,234.50", "£1,234.50", "CHF 1,234.50"])
        self.assertEqual([format_money(1234.5, "it", code) for code in ("USD", "GBP", "CHF")],
                         ["1.234,50 USD", "1.234,50 £", "1.234,50 CHF"])


class RatesTests(TestCase):
    def test_the_daily_list_is_read(self) -> None:
        rates = display_currency.parse_rates(FEED)
        self.assertEqual((rates.day, dict(rates.per_euro)), (date(2026, 12, 28), {"USD": 1.25, "GBP": 0.8}))

    def test_anything_else_is_refused(self) -> None:
        for content in (b"", b"<html/>", b"not xml", FEED.replace(b"1.25", b"0"), FEED.replace(b"1.25", b"nan"),
                        FEED.replace(b"USD", b"XXX"), FEED.replace(b"2026-12-28", b"yesterday"),
                        FEED.replace(b"<gesmes:Env", b"<!DOCTYPE a><gesmes:Env", 1), FEED + b" " * 70_000):
            with self.subTest(content[:40]), self.assertRaises(RatesUnreadable):
                display_currency.parse_rates(content)

    def fetch(self, handler) -> display_currency.Rates:
        real = httpx.Client
        with patch.object(display_currency.httpx, "Client",
                          side_effect=lambda **options: real(transport=httpx.MockTransport(handler), **options)):
            return display_currency.fetch_rates()

    def test_a_request_goes_only_to_the_ecb(self) -> None:
        seen = []
        rates = self.fetch(lambda request: seen.append(request) or httpx.Response(200, content=FEED))
        self.assertEqual(rates.per_euro["USD"], 1.25)
        self.assertEqual([str(request.url) for request in seen], [display_currency.RATES_URL])
        self.assertNotIn("frostvault", str(seen[0].headers).lower())

    def test_every_failed_request_is_one_error(self) -> None:
        def unreachable(request):
            raise httpx.ConnectTimeout("slow")

        for handler in (unreachable, lambda _: httpx.Response(503),
                        lambda _: httpx.Response(302, headers={"location": "http://elsewhere.test/"}),
                        lambda _: httpx.Response(200, content=b"x" * 100_000)):
            with self.assertRaises(RatesUnreadable):
                self.fetch(handler)


class SettingTests(FrostVaultTestCase):
    def load(self) -> DisplayCurrency:
        with self.database.connect() as connection:
            return display_currency.load(connection)

    def save(self, currency: str = "EUR", vat_percent: float = 22) -> None:
        with self.database.connect() as connection:
            display_currency.save(connection, currency=currency, vat_percent=vat_percent)

    def run_at(self, now: datetime, *, fails: bool = False) -> bool:
        outcome = RatesUnreadable("HTTP 503") if fails else display_currency.parse_rates(FEED)
        with patch.object(display_currency, "fetch_rates", side_effect=[outcome]):
            return display_currency.run_due(self.database.connect, now=now)

    def test_the_ecb_is_never_asked_while_amounts_are_in_dollars(self) -> None:
        self.assertEqual(self.load(), DisplayCurrency())
        self.save("USD", 22)
        self.assertFalse(self.run_at(NOW))
        self.assertIsNone(self.load().checked_at)

    def test_rates_are_read_once_a_day_and_a_failure_keeps_them(self) -> None:
        self.save()
        self.assertTrue(self.run_at(NOW, fails=True))
        self.assertEqual(self.load().state(NOW), "missing")
        self.assertFalse(self.run_at(NOW + timedelta(minutes=59)))
        read = NOW + timedelta(hours=1)
        self.assertTrue(self.run_at(read))
        self.assertEqual((self.load().state(read), self.load().rates_date), ("ok", date(2026, 12, 28)))
        self.assertFalse(self.run_at(read + timedelta(hours=23)))
        self.assertTrue(self.run_at(read + timedelta(days=1), fails=True))
        kept = self.load()
        self.assertEqual((kept.per_euro["USD"], kept.read_at), (1.25, read))
        self.assertFalse(self.run_at(read + timedelta(days=1, minutes=30)))
        self.assertTrue(self.run_at(read + timedelta(days=1, hours=1)))

    def test_the_setting_is_read_and_changed_over_http(self) -> None:
        client = self.http_client()
        self.assertEqual(client.get("/api/display-currency").status_code, 401)
        headers = self.sign_in(client).csrf_headers
        first = client.get("/api/display-currency").json()
        self.assertEqual((first["currency"], first["vat_percent"], first["state"], first["rates"]),
                         ("USD", 0, "not_needed", {}))
        self.assertIn("EUR", first["currencies"])
        body = {"currency": "EUR", "vat_percent": 22.5}
        self.assertEqual(client.put("/api/display-currency", json=body).status_code, 403)
        with patch.object(display_currency, "fetch_rates", return_value=display_currency.parse_rates(FEED)):
            answer = client.put("/api/display-currency", json=body, headers=headers)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), client.get("/api/display-currency").json())
        self.assertEqual((answer.json()["state"], answer.json()["vat_percent"], answer.json()["rates"]),
                         ("ok", 22.5, {"EUR": 1.0, "USD": 1.25, "GBP": 0.8}))
        for wrong in ({"currency": "XXX", "vat_percent": 0}, {"currency": "EUR", "vat_percent": -1},
                      {"currency": "EUR", "vat_percent": 101}, {"currency": "EUR", "vat_percent": 1.234},
                      {"currency": "EUR"}):
            self.assertEqual(client.put("/api/display-currency", json=wrong, headers=headers).status_code, 422)

    def test_the_setting_is_saved_when_the_ecb_does_not_answer(self) -> None:
        client = self.http_client()
        headers = self.sign_in(client).csrf_headers
        with patch.object(display_currency, "fetch_rates", side_effect=RatesUnreadable("HTTP 503")):
            answer = client.put("/api/display-currency", json={"currency": "GBP", "vat_percent": 0}, headers=headers)
        self.assertEqual((answer.status_code, answer.json()["currency"], answer.json()["state"]),
                         (200, "GBP", "missing"))

    def test_messages_carry_the_amount_the_owner_reads(self) -> None:
        self.save()
        self.run_at(NOW)
        with self.database.connect() as connection:
            vault_id = seed_vault(connection, name="Photos")["id"]
            group = str(uuid.uuid4())
            connection.execute("INSERT INTO job_groups(id, vault_id) VALUES (%s, %s)", (group, vault_id))
            connection.execute("INSERT INTO restore_requests(group_id, estimated_cost_eur, estimated_hours) "
                               "VALUES (%s, 12.5, 48)", (group,))
            file = connection.execute("INSERT INTO files(vault_id, path, path_since) VALUES (%s, 'a', now()) "
                                      "RETURNING id", (vault_id,)).fetchone()["id"]
            job = connection.execute(
                "INSERT INTO jobs(vault_id, file_id, action, status, origin, group_id) "
                "VALUES (%s, %s, 'recover', 'pending_approval', 'manual', %s) RETURNING id",
                (vault_id, file, group)).fetchone()["id"]
            notifications.enqueue_recovery_approval_best_effort(connection, job_ids=[job])
            note = connection.execute("SELECT * FROM notifications WHERE event = 'recovery_approval'").fetchone()
            with patch("app.services.source_layout.vault_local_access"):
                summary = protection_notifications.weekly_summary(connection, now=NOW)
        # 12.5 dollars are 10 euros, 12.20 with VAT.
        self.assertIn("12,20 €", notifications._row_notification(note, locale="it")["body"])
        self.assertEqual((summary["currency"], summary["monthly_cost_estimate"]), ("EUR", 0))
        json.dumps(summary)

    def test_restore_approval_compares_the_amount_the_owner_reads(self) -> None:
        rows = [{"bytes": 1024 ** 4, "storage_class": "DEEP_ARCHIVE"}]
        dollars = job_admission.recovery_request_impact(rows, tier="Bulk")["estimated_cost_eur"]
        vat = DisplayCurrency(vat_percent=22)
        with override_settings(restore_high_impact_gib=10_000, restore_high_impact_eur=dollars * 1.1):
            held = [job_admission.recovery_request_impact(rows, tier="Bulk", display=display)["high_impact"]
                    for display in (DisplayCurrency(), EUROS, vat)]
        # The list price and its euros stay under the limit; the dollars with VAT do not.
        self.assertEqual(held, [False, False, True])
