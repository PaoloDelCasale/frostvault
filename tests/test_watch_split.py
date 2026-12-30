"""Dividing a large Vault over several observers (#930, ADR-0053).

``watch_plan.split_directories`` decides which folders each observer registers;
together they must cover exactly the tree one recursive observer would.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from app.services import watch_plan, watch_process
from app.services.filesystem_watcher import watch_filter
from app.services.watch_plan import UnobservedPaths


def _folders(root: Path) -> list[str]:
    return [
        (Path(parent) / name).relative_to(root).as_posix()
        for parent, names, _files in os.walk(root) for name in names
    ]


def _covered(root: Path, flat: list[Path], groups: list[list[Path]]) -> list[str]:
    """Every folder with a watch of its own, once per watch."""
    watched = [path for path in flat]
    for path in (path for group in groups for path in group):
        watched.append(path)
        watched.extend(root / child for child in _folders(root)
                       if (root / child).is_relative_to(path) and root / child != path)
    return sorted(path.relative_to(root).as_posix() for path in watched)


class SplitPartsTests(unittest.TestCase):
    def test_only_a_large_vault_is_divided_and_never_past_the_spare_observers(self) -> None:
        def parts(folders, spare=100):
            return watch_plan.split_parts(folders, spare, reserve=8)

        self.assertEqual([parts(n) for n in (0, 2_999, 3_000, 4_500, 100_000)], [1, 1, 2, 3, 3])
        # Eight stay free, one more goes to the folders in between.
        self.assertEqual([parts(100_000, spare) for spare in (0, 10, 11, 12, 13)], [1, 1, 2, 3, 3])


class SplitDirectoriesTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def make(self, *paths: str) -> None:
        for path in paths:
            (self.root / path).mkdir(parents=True, exist_ok=True)

    def split(self, parts=3, gaps=UnobservedPaths(), known=None):
        return watch_plan.split_directories(
            self.root, gaps, _folders(self.root) if known is None else known, parts)

    def test_a_single_deep_library_is_divided_below_its_common_folder(self) -> None:
        self.make(*(f"library/user/{year}/{day:02d}" for year in range(2015, 2027) for day in range(20)))
        flat, groups = self.split()
        self.assertEqual(flat, [self.root, self.root / "library", self.root / "library/user"])
        self.assertEqual(len(groups), 3)
        self.assertEqual([len(group) for group in groups], [4, 4, 4])
        self.assertEqual(_covered(self.root, flat, groups), sorted([".", *_folders(self.root)]))

    def test_excluded_and_unreadable_folders_stay_out(self) -> None:
        self.make(*(f"a/{index}" for index in range(30)), *(f"b/{index}" for index in range(30)),
                  "a/skip/inside")
        gaps = UnobservedPaths(directories=frozenset({"a/skip"}), excluded=frozenset({"a/skip"}))
        flat, groups = self.split(gaps=gaps)
        covered = _covered(self.root, flat, groups)
        self.assertEqual(len(covered), len(set(covered)))
        self.assertEqual(set(covered), {".", *_folders(self.root)} - {"a/skip", "a/skip/inside"})

    def test_the_disk_decides_what_is_registered_not_the_catalog(self) -> None:
        self.make(*(f"a/{index}" for index in range(30)), "new/deep")
        known = [folder for folder in _folders(self.root) if not folder.startswith("new")]
        flat, groups = self.split(known=[*known, "gone", *(f"gone/{index}" for index in range(50))])
        self.assertEqual(_covered(self.root, flat, groups), sorted([".", *_folders(self.root)]))

    def test_a_tree_that_does_not_divide_keeps_one_observer(self) -> None:
        self.assertIsNone(self.split())
        self.make("a/b")
        self.assertIsNone(self.split(parts=1))

    def test_a_folder_with_a_name_only_the_scan_can_report_is_not_opened(self) -> None:
        self.make(*(f"a/{index}" for index in range(30)), *(f"b/{index}" for index in range(30)))
        try:
            os.mkdir(os.fsencode(self.root / "a") + b"/bad\xff")
        except OSError:
            self.skipTest("the filesystem refuses names that are not UTF-8")
        flat, groups = self.split(known=[f"{name}/{index}" for name in "ab" for index in range(30)])
        # Registered whole, it stops on that name as a single observer does.
        self.assertNotIn(self.root / "a", flat)
        self.assertIn(self.root / "a", [path for group in groups for path in group])

    def test_unregistered_directories_are_those_of_no_observer(self) -> None:
        self.make("a", "b", "skip")
        gaps = UnobservedPaths(directories=frozenset({"skip"}))
        recursive = [self.root / "a", self.root / "b"]
        self.assertEqual(
            watch_plan.unregistered_directories(self.root, gaps, [self.root], recursive), set())
        self.make("late")
        (self.root / "file.txt").write_bytes(b"x")
        self.assertEqual(
            watch_plan.unregistered_directories(self.root, gaps, [self.root], recursive),
            {self.root / "late"})


class SplitObserversTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_real_observers_together_see_every_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for year in range(6):
                for day in range(5):
                    (root / "library" / str(year) / str(day)).mkdir(parents=True)
            folders = _folders(root)
            flat, groups = watch_plan.split_directories(root, UnobservedPaths(), folders, 3)
            options = dict(watch_filter=watch_filter, debounce=50, force_polling=False,
                           ignore_permission_denied=False, yield_on_timeout=True, rust_timeout=200)
            merged = watch_plan.MergedWatch([
                watch_process.awatch(*flat, recursive=False, **options),
                *(watch_process.awatch(*group, recursive=True, **options) for group in groups),
            ])
            try:
                await asyncio.wait_for(anext(merged), 30)
                expected = {str(root / folder / "new.jpg") for folder in ["", *folders]}
                for path in expected:
                    Path(path).write_bytes(b"x")
                seen: set[str] = set()
                deadline = asyncio.get_running_loop().time() + 20
                while not expected <= seen:
                    self.assertLess(asyncio.get_running_loop().time(), deadline, expected - seen)
                    seen |= {path for _change, path in await asyncio.wait_for(anext(merged), 20)}
            finally:
                await merged.aclose()


class SpareObserversTests(unittest.TestCase):
    def test_the_probe_answers_and_leaves_nothing_open(self) -> None:
        before = len(os.listdir("/proc/self/fd"))
        self.assertGreaterEqual(watch_process.spare_observers(1), 0)
        self.assertEqual(watch_process.spare_observers(0), 0)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)


if __name__ == "__main__":
    unittest.main()
