"""The bar of a Full Scan, from the registration to its end (#930, ADR-0064).

Seams under test:
- ``services.scan_progress``: the shares, a bar that never goes back, no
  percentage without a previous scan or a total;
- the real scan and watcher host: every step enters in order, the snapshot of
  the runtime status carries the bar, and only a scan that succeeded leaves
  its durations for the next one.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import storage
from app.services import scan_progress, watch_process
from app.services.filesystem_watcher import watch_filter
from app.services.runtime_status import snapshot_runtime_status_for_stats
from tests.test_unchanged_scan import _ScanCase

SECONDS = {"registration": 60.0, "traversal": 90.0, "cloud": 40.0, "closing": 10.0}


class BarCase(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        clock = patch("app.services.scan_progress.time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(scan_progress._scans.pop, 7, None)
        self.addCleanup(scan_progress._listed.pop, 7, None)

    def bar(self) -> dict:
        return scan_progress.snapshot(7)

    def shares(self) -> dict[str, tuple[float, float]]:
        return {step["step"]: (step["share"], step["filled"]) for step in self.bar()["steps"]}


class ScanBarTests(BarCase):
    def test_a_check_after_a_start_goes_from_the_registration_to_the_end(self) -> None:
        self.assertIsNone(self.bar())
        folders = {"registered": 0}
        scan_progress.begin_registration(
            7, SECONDS, folders=1000, count=lambda: folders["registered"])
        self.assertEqual(self.bar(), {
            "step": "registration", "done": 0, "total": 1000, "percent": 0.0,
            "remaining_seconds": 200, "steps": [
                {"step": "registration", "share": 30.0, "filled": 0.0},
                {"step": "traversal", "share": 45.0, "filled": 0.0},
                {"step": "cloud", "share": 20.0, "filled": 0.0},
                {"step": "closing", "share": 5.0, "filled": 0.0},
            ]})
        folders["registered"], self.now = 500, self.now + 20
        half = self.bar()
        # Twice as fast as last time: 20 s left of this step, 140 of the others.
        self.assertEqual((half["percent"], half["done"], half["remaining_seconds"]), (15.0, 500, 160))

        self.now += 20
        scan_progress.registered(7)
        # Between the registration and the scan: no gap, the bar stands.
        self.assertEqual((self.bar()["step"], self.bar()["percent"]), ("registration", 30.0))
        scan_progress.begin_scan(7, {})
        scan_progress.advance(7, "traversal", done=600, total=1200)
        self.assertEqual((self.bar()["step"], self.bar()["percent"]), ("traversal", 52.5))
        self.assertEqual(self.shares()["registration"], (30.0, 100.0))
        scan_progress.enter(7, "cloud")
        scan_progress.advance(7, "cloud", done=750, total=1000)
        self.assertEqual(self.bar()["percent"], 90.0)
        scan_progress.enter(7, "closing")
        self.assertEqual((self.bar()["percent"], self.bar()["total"]), (95.0, None))
        self.now += 3
        self.assertEqual(self.bar()["remaining_seconds"], 7)
        finished = scan_progress.finish(7)
        self.assertEqual(finished["after_registration"], True)
        self.assertEqual(finished["seconds"], {
            "registration": 40.0, "traversal": 0.0, "cloud": 0.0, "closing": 3.0})
        self.assertIsNone(self.bar())

    def test_many_new_files_never_take_the_bar_back(self) -> None:
        scan_progress.begin_scan(7, SECONDS)
        scan_progress.advance(7, "traversal", done=100, total=100)
        before = self.bar()["percent"]
        self.assertAlmostEqual(before, 64.3)
        # Two hours of reading nobody expected: the rest of the bar is divided again.
        scan_progress.enter(7, "verification", files=1000, size=720_000_000_000)
        scan_progress.advance(7, "verification", done=0, total=1000)
        self.assertEqual(self.bar()["percent"], before)
        self.assertEqual([step["step"] for step in self.bar()["steps"]],
                         ["traversal", "verification", "cloud", "closing"])
        self.assertGreater(self.shares()["verification"][0], 34)
        seen = [before]
        for done in range(100, 1001, 100):
            scan_progress.advance(7, "verification", done=done, total=1000)
            seen.append(self.bar()["percent"])
        self.assertEqual(seen, sorted(seen))
        self.assertLess(seen[-1], 100)
        # The Expected Finish of the Vault tells the time meanwhile.
        self.assertIsNone(self.bar()["remaining_seconds"])

    def test_a_step_that_counts_back_does_not_move_the_bar(self) -> None:
        scan_progress.begin_scan(7, SECONDS)
        scan_progress.advance(7, "traversal", done=80, total=100)
        before = self.bar()["percent"]
        scan_progress.advance(7, "traversal", done=50, total=100)
        self.assertEqual(self.bar()["percent"], before)

    def test_it_is_never_full_while_the_scan_runs(self) -> None:
        scan_progress.begin_scan(7, {**SECONDS, "closing": 0.0})
        scan_progress.enter(7, "cloud")
        scan_progress.advance(7, "cloud", done=5, total=5)
        self.assertEqual(self.bar()["percent"], 99.0)

    def test_without_a_previous_scan_or_a_total_there_is_no_percentage(self) -> None:
        scan_progress.begin_scan(7, {})
        scan_progress.advance(7, "traversal", done=31200, total=None)
        self.assertEqual(self.bar(), {
            "step": "traversal", "done": 31200, "total": None, "percent": None,
            "remaining_seconds": None, "steps": []})
        scan_progress.begin_scan(7, SECONDS)
        scan_progress.advance(7, "traversal", done=31200, total=None)
        self.assertIsNone(self.bar()["percent"])
        scan_progress.finish(7)
        scan_progress.begin_registration(7, SECONDS, folders=0, count=lambda: 12)
        self.assertEqual((self.bar()["done"], self.bar()["percent"]), (12, None))

    def test_an_unknown_registration_is_known_once_it_has_ended(self) -> None:
        # The first start after an ordinary scan.
        expected = {key: value for key, value in SECONDS.items() if key != "registration"}
        scan_progress.begin_registration(7, expected, folders=100, count=lambda: 50)
        self.assertEqual((self.bar()["done"], self.bar()["percent"]), (50, None))
        self.now += 60
        scan_progress.registered(7)
        scan_progress.begin_scan(7, {})
        scan_progress.advance(7, "traversal", done=0, total=10)
        self.assertEqual(self.bar()["percent"], 30.0)
        self.assertEqual(self.shares()["registration"], (30.0, 100.0))
        self.assertAlmostEqual(sum(share for share, _ in self.shares().values()), 100, places=0)

    def test_a_failed_registration_takes_its_bar_away(self) -> None:
        scan_progress.begin_registration(7, SECONDS, folders=100, count=lambda: 50)
        scan_progress.abandon_registration(7)
        self.assertIsNone(self.bar())
        scan_progress.begin_scan(7, SECONDS)
        scan_progress.abandon_registration(7)
        self.assertEqual(self.bar()["step"], "traversal")

    def test_another_scan_during_a_registration_has_its_own_bar(self) -> None:
        scan_progress.begin_registration(7, SECONDS, folders=100, count=lambda: 50)
        scan_progress.begin_scan(7, SECONDS)
        self.assertNotIn("registration", self.shares() or {})
        scan_progress.registered(7)
        self.assertEqual(self.bar()["step"], "traversal")
        # And a watcher that registers during a scan does not hide it.
        scan_progress.begin_registration(7, SECONDS, folders=100, count=lambda: 50)
        self.assertEqual(self.bar()["step"], "traversal")
        self.assertFalse(scan_progress.finish(7)["after_registration"])

    def test_a_reconnect_has_steps_but_no_percentage(self) -> None:
        scan_progress.begin_scan(7, SECONDS, first="cloud")
        scan_progress.advance(7, "cloud", done=5, total=10)
        self.assertEqual((self.bar()["step"], self.bar()["done"], self.bar()["percent"]), ("cloud", 5, None))
        scan_progress.enter(7, "traversal")
        self.assertIsNone(self.bar()["percent"])
        self.assertIsNone(scan_progress.finish(7))


class ScanProgressTests(_ScanCase):
    def watched(self, vault: dict, bars: list) -> dict:
        """Scan, taking the bar as the Vault page would at every step."""
        def note(*_args, **_kwargs):
            bar = snapshot_runtime_status_for_stats(self.vault_id)["scan_progress"]
            if bar is not None:
                bars.append(bar)

        real_enter, real_advance = scan_progress.enter, scan_progress.advance
        return self.scan(
            vault,
            patch.object(scan_progress, "enter", side_effect=lambda *a, **k: (real_enter(*a, **k), note())),
            patch.object(scan_progress, "advance", side_effect=lambda *a, **k: (real_advance(*a, **k), note())),
        )

    def durations(self) -> list[dict]:
        return self.rows("SELECT after_registration, registration_seconds, traversal_seconds"
                         " FROM vault_scan_durations WHERE vault_id=%s ORDER BY after_registration")

    def test_the_first_scan_has_no_percentage_and_the_next_one_goes_to_the_end(self) -> None:
        vault = self.adopt(3, 4)
        bars: list[dict] = []
        self.watched(vault, bars)
        self.assertEqual({bar["percent"] for bar in bars}, {None})
        self.assertEqual([row["after_registration"] for row in self.durations()], [False])
        self.assertIsNone(snapshot_runtime_status_for_stats(self.vault_id)["scan_progress"])

        self.protect_all()
        (self.albums / "f000/new.jpg").write_bytes(b"new")
        # What a watcher does before its paired scan.
        storage._begin_registration_progress(vault)
        self.assertEqual(snapshot_runtime_status_for_stats(self.vault_id)["scan_progress"]["total"], 4)
        scan_progress.registered(self.vault_id)
        bars.clear()
        self.watched(vault, bars)
        steps = list(dict.fromkeys(bar["step"] for bar in bars))
        self.assertEqual(steps, ["traversal", "verification", "cloud", "closing"])
        percents = [bar["percent"] for bar in bars]
        self.assertNotIn(None, percents[1:])
        self.assertEqual(percents[1:], sorted(percents[1:]))
        listed = [bar for bar in bars if bar["step"] == "cloud"]
        self.assertEqual((listed[-1]["done"], listed[-1]["total"]), (13, 13))
        self.assertGreater(listed[-1]["percent"], listed[0]["percent"] - 0.01)
        kept = self.durations()
        self.assertEqual([row["after_registration"] for row in kept], [False, True])
        self.assertIsNotNone(kept[1]["registration_seconds"])

    def test_a_scan_that_fails_takes_the_bar_away_and_leaves_no_durations(self) -> None:
        vault = self.adopt(1, 1)
        self.scan(vault, patch("app.storage.scan_cloud", side_effect=RuntimeError("S3 is unreachable")))
        self.assertIsNone(snapshot_runtime_status_for_stats(self.vault_id)["scan_progress"])
        self.assertEqual(self.durations(), [])

    def test_the_bar_does_not_need_the_catalog(self) -> None:
        with patch("app.storage.db", side_effect=RuntimeError("down")), \
                self.assertLogs("uvicorn.error", "WARNING"):
            storage._begin_registration_progress({"id": 7, "source_root": str(self.albums)})
        self.addCleanup(scan_progress.abandon_registration, 7)
        self.assertIsNone(scan_progress.snapshot(7)["percent"])


class RegisteredFoldersTests(unittest.IsolatedAsyncioTestCase):
    async def test_it_counts_the_watches_of_this_vaults_observers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for index in range(5):
                (root / "vault" / str(index)).mkdir(parents=True)
            options = dict(watch_filter=watch_filter, force_polling=False,
                           ignore_permission_denied=False, yield_on_timeout=True, rust_timeout=200)
            self.assertIsNone(watch_process.registered_folders(root / "vault"))
            observer = watch_process.awatch(root / "vault", **options)
            try:
                await anext(observer)
                self.assertEqual(watch_process.registered_folders(root / "vault"), 6)
                self.assertIsNone(watch_process.registered_folders(root / "other"))
            finally:
                await observer.aclose()
            self.assertIsNone(watch_process.registered_folders(root / "vault"))


if __name__ == "__main__":
    unittest.main()
