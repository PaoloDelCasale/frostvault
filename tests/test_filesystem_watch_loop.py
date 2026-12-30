"""What the filesystem watcher asks of the worker, and when (#795).

The watcher loop keeps one watcher per active Vault; one watcher run costs a
fixed number of thread hops, catalog connections and calls per cycle. Both are
fixed here through the names the worker gives the watcher, with no database
and with a scripted observer in place of the child process.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from watchfiles import Change

from app import storage
from app.services import filesystem_watcher, watch_plan
from tests.fixtures import override_settings

ALLOWED = SimpleNamespace(local_operations_allowed=True)
BLOCKED = SimpleNamespace(local_operations_allowed=False)


class WatcherCase(unittest.IsolatedAsyncioTestCase):
    """The worker's side of the watcher replaced by recorders."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        # Ordered record of what the watcher did, by the worker's name for it.
        self.calls: list[tuple] = []
        self.hops = 0
        self.connections = 0
        self.sleeps: list[float] = []
        # Paths of the observers that are open now, and of every one ever opened.
        self.open: list[tuple[str, ...]] = []
        self.opened: list[tuple[str, ...]] = []
        self.options: list[dict] = []
        self.script = None
        self.access = {}

        def recorded(name, result=None):
            def record(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                return result(*args, **kwargs) if callable(result) else result
            return self.stack.enter_context(patch(f"app.storage.{name}", side_effect=record))

        database = self.stack.enter_context(patch("app.storage.db"))
        database.side_effect = self.connect
        self.connection = database.return_value.__enter__.return_value
        self.connection.execute.return_value.fetchone.return_value = None
        self.stack.enter_context(patch(
            "app.storage.source_layout.vault_local_access",
            side_effect=lambda root: self.access.get(root, ALLOWED),
        ))
        self.stack.enter_context(patch("app.storage.source_layout.verify_mounts_once"))
        self.stack.enter_context(override_settings(
            filesystem_watch_debounce_ms=30, filesystem_watch_poll_ms=40,
            filesystem_watch_force_polling=False))
        self.stack.enter_context(patch("app.storage.awatch", side_effect=self.observe))
        real_to_thread = asyncio.to_thread

        async def counted(function, *args, **kwargs):
            self.hops += 1
            return await real_to_thread(function, *args, **kwargs)

        self.stack.enter_context(patch("app.storage.asyncio.to_thread", side_effect=counted))
        real_sleep = asyncio.sleep

        async def fast_sleep(delay, *args):
            self.sleeps.append(delay)
            await real_sleep(min(delay, 0.01))

        self.real_sleep = real_sleep
        self.stack.enter_context(patch("app.storage.asyncio.sleep", side_effect=fast_sleep))
        recorded("_resolve_worker_error")
        recorded("_report_worker_error")
        recorded("_record_scan_component_health")
        recorded("_apply_watcher_changes", 1)
        recorded("_unknown_watcher_directories", lambda *_args: set())
        recorded("scan_vault", {"local": 1, "cloud": 1})
        recorded("_prepare_cloud_listing")
        self.stack.enter_context(patch("app.storage.worker_error_store.log_worker_error"))
        self.addCleanup(storage._shutdown_watcher_scan_executor)

    def connect(self, *args, **kwargs):
        self.connections += 1
        return storage.db.return_value

    def observe(self, *paths, **options):
        """A quiet observer; ``self.script`` gives the first one its batches."""
        registered = tuple(str(path) for path in paths)
        self.opened.append(registered)
        self.options.append(options)
        script, self.script = self.script, None

        async def generate():
            self.open.append(registered)
            try:
                if script is not None:
                    async for batch in script():
                        yield batch
                while True:
                    yield set()
                    await self.real_sleep(0.005)
            finally:
                self.open.remove(registered)

        return generate()

    async def settle(self, condition, timeout=5):
        deadline = asyncio.get_running_loop().time() + timeout
        while not condition():
            self.assertLess(asyncio.get_running_loop().time(), deadline, "condition not reached")
            await self.real_sleep(0.005)

    def names(self):
        return [name for name, _args, _kwargs in self.calls]

    def vault(self, vault_id, name, **fields):
        root = self.directory / name
        root.mkdir(exist_ok=True)
        self.addCleanup(watch_plan.forget, vault_id)
        self.addCleanup(storage.runtime_status.pop, vault_id, None)
        return {"id": vault_id, "source_root": str(root), "root_identity": "inode-a",
                "reconnect_volume_fingerprint": "mount-a", **fields}


class WatchLoopTests(WatcherCase):
    """``filesystem_watch_loop``: one watcher per active Vault, kept aligned."""

    def setUp(self):
        super().setUp()
        self.vaults: list[dict] = []
        self.stack.enter_context(patch("app.storage._enabled_vaults", side_effect=lambda: list(self.vaults)))

    async def run_loop(self):
        task = asyncio.create_task(storage.filesystem_watch_loop())

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop)
        return task

    async def test_one_watcher_per_active_vault_and_shutdown_closes_them(self):
        first, second = self.vault(9501, "a"), self.vault(9502, "b")
        self.vaults = [first, second]
        task = await self.run_loop()
        await self.settle(lambda: len(self.open) == 2)
        self.assertEqual(sorted(self.open), [(first["source_root"],), (second["source_root"],)])
        self.assertEqual(self.options[0], dict(
            watch_filter=storage._filesystem_watch_filter, debounce=30, force_polling=False,
            poll_delay_ms=40, ignore_permission_denied=False, yield_on_timeout=True,
            rust_timeout=1000, recursive=True,
        ))
        watch_filter = self.options[0]["watch_filter"]
        self.assertTrue(watch_filter(Change.added, "/v/photo.jpg"))
        self.assertFalse(watch_filter(Change.added, f"/v/.photo.jpg.restore-{'a' * 32}.tmp.f8Fc29bA"))
        # The loop looks again every ten seconds, and starts nothing twice.
        await self.settle(lambda: self.sleeps.count(10) >= 3)
        self.assertEqual(len(self.opened), 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.open, [])

    async def test_a_vault_that_leaves_the_list_loses_its_watcher(self):
        first, second = self.vault(9503, "a"), self.vault(9504, "b")
        self.vaults = [first, second]
        await self.run_loop()
        await self.settle(lambda: len(self.open) == 2)
        self.vaults = [second]
        await self.settle(lambda: self.open == [(second["source_root"],)])
        self.assertEqual(len(self.opened), 2)

    async def test_a_changed_root_identity_or_mount_starts_a_new_watcher(self):
        vault = self.vault(9505, "a")
        self.vaults = [vault]
        await self.run_loop()
        await self.settle(lambda: len(self.open) == 1)
        self.vaults = [{**vault, "root_identity": "inode-b"}]
        await self.settle(lambda: len(self.opened) == 2 and len(self.open) == 1)
        self.vaults = [{**vault, "root_identity": "inode-b", "reconnect_volume_fingerprint": "mount-b"}]
        await self.settle(lambda: len(self.opened) == 3 and len(self.open) == 1)

    async def test_a_relocating_vault_is_not_watched(self):
        vault = self.vault(9506, "a")
        self.vaults = [vault]
        suspended = self.stack.enter_context(patch(
            "app.storage.vault_relocation.local_work_suspended", return_value=False))
        await self.run_loop()
        await self.settle(lambda: len(self.open) == 1)
        suspended.return_value = True
        await self.settle(lambda: self.open == [])
        ticks = self.sleeps.count(10)
        await self.settle(lambda: self.sleeps.count(10) >= ticks + 2)
        self.assertEqual(len(self.opened), 1)
        self.assertNotIn("_record_scan_component_health", self.names())

    async def test_an_unavailable_source_volume_is_reported_and_not_watched(self):
        vault = self.vault(9507, "a")
        self.vaults = [vault]
        await self.run_loop()
        await self.settle(lambda: len(self.open) == 1)
        self.access[vault["source_root"]] = BLOCKED
        await self.settle(lambda: self.open == [])
        self.assertIn(
            ("_record_scan_component_health", (9507, "source"),
             {"ok": False, "error": "Protection blocked: Source Volume unavailable"}),
            self.calls,
        )
        del self.access[vault["source_root"]]
        await self.settle(lambda: len(self.open) == 1)
        self.assertEqual(len(self.opened), 2)


class StartupScanTests(WatcherCase):
    """The scheduler's startup scan and the watchers' paired scans (#862).

    A watcher of this process pairs a scan with its registration, so the
    startup scan leaves it that Vault; every other Vault is scanned as before.
    """

    def setUp(self):
        super().setUp()
        self.vaults: list[dict] = []
        self.stack.enter_context(patch("app.storage._enabled_vaults", side_effect=lambda: list(self.vaults)))
        # ``scan_all_vaults`` reads the active Vaults with the same query.
        self.connection.execute.return_value.fetchall.side_effect = lambda: list(self.vaults)
        self.scheduled: list[int] = []
        self.stack.enter_context(patch(
            "app.storage._scan_or_queue", side_effect=lambda vault: self.scheduled.append(vault["id"])))

    run_loop = WatchLoopTests.run_loop

    async def scan_all(self, **options):
        self.scheduled.clear()
        await asyncio.to_thread(storage.scan_all_vaults, **options)
        return self.scheduled[:]

    async def test_the_startup_scan_leaves_a_watched_vault_to_its_paired_scan(self):
        watched, unavailable, relocating = self.vault(9531, "a"), self.vault(9532, "b"), self.vault(9533, "c")
        self.vaults = [watched, unavailable, relocating]
        self.access[unavailable["source_root"]] = BLOCKED
        self.stack.enter_context(patch(
            "app.storage.vault_relocation.local_work_suspended",
            side_effect=lambda vault: vault["id"] == 9533))
        await self.run_loop()
        await self.settle(lambda: self.open == [(watched["source_root"],)])
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            self.assertEqual(await self.scan_all(startup=True), [9532, 9533])
        self.assertEqual(
            [line for line in logs.output if "startup scan" in line],
            ["INFO:uvicorn.error:Vault 9531: startup scan left to the watcher's paired scan"])
        # The watcher's paired scan is the one that walks it.
        await self.settle(lambda: [call[1][0]["id"] for call in self.calls if call[0] == "scan_vault"] == [9531])
        # The periodic scan still walks every active Vault, the watched one too.
        self.assertEqual(await self.scan_all(), [9531, 9532, 9533])

    async def test_without_a_running_watch_loop_the_startup_scan_walks_every_vault(self):
        first, second = self.vault(9534, "a"), self.vault(9535, "b")
        self.vaults = [first, second]
        # Watchers disabled: the loop never started, and no Source is looked at.
        access = self.stack.enter_context(patch(
            "app.storage.source_layout.vault_local_access", return_value=ALLOWED))
        self.assertEqual(await self.scan_all(startup=True), [9534, 9535])
        access.assert_not_called()
        # A loop that has stopped no longer pairs any scan.
        task = await self.run_loop()
        await self.settle(lambda: len(self.open) == 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(await self.scan_all(startup=True), [9534, 9535])

    async def test_a_watcher_run_that_fails_before_its_paired_scan_is_restarted_and_scans(self):
        vault = self.vault(9536, "a")
        self.vaults = [vault]
        failures = [RuntimeError("catalog unreachable")]
        checks = []

        def inactive(vault_id):
            checks.append(vault_id)
            if failures:
                raise failures.pop()
            return False

        self.stack.enter_context(patch.object(storage._WatcherHost, "vault_inactive", side_effect=inactive))
        await self.run_loop()
        await self.settle(lambda: not failures)
        self.assertEqual(await self.scan_all(startup=True), [])
        # The run died before registering: the loop starts a new one, which
        # registers and pairs its scan (#496, #497).
        await self.settle(lambda: "scan_vault" in self.names())
        self.assertEqual([call[1][0]["id"] for call in self.calls if call[0] == "scan_vault"], [9536])
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual(len(self.opened), 1)


class WatcherCycleCostTests(WatcherCase):
    """One watcher run: what a cycle costs, idle and with one event."""

    async def run_script(self, vault, batches, *, until=None):
        """The cost of each batch but the last: (thread hops, connections, calls).

        A cost is read when the observer is asked for the next batch, so the
        last batch only ends the script (after ``until``, when given).
        """
        marks: list[tuple[int, int, list[str]]] = []
        finished = asyncio.Event()

        async def script():
            for batch in batches:
                marks.append((self.hops, self.connections, self.names()))
                yield batch
            finished.set()

        self.script = script
        task = asyncio.create_task(storage._watch_vault_filesystem(vault))
        try:
            if until is None:
                await asyncio.wait_for(finished.wait(), 5)
            else:
                await self.settle(until)
                marks.append((self.hops, self.connections, self.names()))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        costs = []
        for previous, (hops, connections, names) in zip(marks, marks[1:]):
            costs.append((hops - previous[0], connections - previous[1], names[len(previous[2]):]))
        return costs

    async def test_start_idle_cycle_and_one_event(self):
        vault = self.vault(9511, "a")
        changed = str(Path(vault["source_root"]) / "photo.jpg")
        Path(changed).write_bytes(b"x")
        start, idle, event, after = await self.run_script(
            vault, [set(), set(), {(Change.modified, changed)}, set(), set()],
        )
        # The first healthy cycle closes the watcher's problem and pairs the
        # watcher with a scan; before it, one lifecycle read, the Source Volume
        # gate, and the folders of the catalog that decide how many observers to
        # register with (#930), and what the scan's bar needs, and the
        # Excluded Folders (#933): four connections and four more thread hops.
        self.assertEqual(start[:2], (1, 0))
        self.assertEqual(
            [name for name in start[2] if name != "scan_vault"], ["_resolve_worker_error"],
        )
        # What the scan can read without the folders starts with the registration.
        self.assertEqual(self.calls[:2], [
            ("_prepare_cloud_listing", (vault,), {}),
            ("_resolve_worker_error", ("source_watcher", 9511), {}),
        ])
        self.assertEqual(self.connection.execute.call_args_list[0].args,
                         ("SELECT lifecycle FROM vaults WHERE id=%s", (9511,)))
        # An idle cycle asks nothing of the worker.
        self.assertEqual(idle[:2], (0, 0))
        self.assertEqual([name for name in idle[2] if name != "scan_vault"], [])
        # One event: new folders, folders the catalog does not know, the batch.
        self.assertEqual(event[:2], (3, 0))
        self.assertEqual(
            [name for name in event[2] if name != "scan_vault"],
            ["_unknown_watcher_directories", "_apply_watcher_changes"],
        )
        self.assertEqual(after[:2], (0, 0))
        applied = [call for call in self.calls if call[0] == "_apply_watcher_changes"]
        self.assertEqual(applied, [
            ("_apply_watcher_changes", (vault, {(Change.modified, changed)}), {"wait": False}),
        ])
        unknown = [call for call in self.calls if call[0] == "_unknown_watcher_directories"]
        self.assertEqual(unknown[0][1][:3], (9511, Path(vault["source_root"]), {(Change.modified, changed)}))
        self.assertEqual([call[1] for call in self.calls if call[0] == "scan_vault"], [(vault,)])
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.opened, [(vault["source_root"],)])
        self.assertEqual((self.hops, self.connections), (8, 4))

    async def test_a_new_folder_registers_a_successor_before_the_batch(self):
        vault = self.vault(9512, "a")
        folder = Path(vault["source_root"]) / "album"
        folder.mkdir()
        _start, event, handoff = await self.run_script(
            vault, [set(), {(Change.added, str(folder))}, set()],
            until=lambda: "_apply_watcher_changes" in self.names(),
        )
        # New folders, unknown folders and the folders of the catalog, then the
        # successor registers and the old observer is drained (the script's
        # third batch) ...
        self.assertEqual(event[:2], (3, 1))
        self.assertEqual([name for name in event[2] if name != "scan_vault"],
                         ["_unknown_watcher_directories"])
        # ... both checks again on what arrived meanwhile, then the batch.
        self.assertEqual(handoff[:2], (3, 0))
        self.assertEqual(
            [name for name in handoff[2] if name != "scan_vault"],
            ["_unknown_watcher_directories", "_apply_watcher_changes"],
        )
        self.assertEqual(self.opened, [(vault["source_root"],)] * 2)
        self.assertEqual(self.open, [])

    async def test_an_observer_failure_is_reported_and_the_watcher_registers_again(self):
        vault = self.vault(9513, "a")
        failures = iter([RuntimeError("observer died")])

        async def script():
            yield set()
            raise next(failures)

        self.script = script
        task = asyncio.create_task(storage._watch_vault_filesystem(vault))
        try:
            await self.settle(lambda: len(self.opened) == 2 and "_report_worker_error" in self.names())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        reported = [call for call in self.calls if call[0] == "_report_worker_error"]
        self.assertEqual([(call[1][0], str(call[1][1]), call[1][2]) for call in reported],
                         [("source_watcher", "observer died", 9513)])
        self.assertEqual(storage.runtime_status[9513]["last_error"], "Source watcher: observer died")
        # The growing pause of the first failure, and nothing else slept.
        self.assertEqual(self.sleeps, [float(storage.WATCHER_RESTART_BASE_SECONDS)])
        self.assertEqual(self.open, [])

    async def test_a_blocked_source_volume_waits_and_reports(self):
        vault = self.vault(9514, "a")
        self.access[vault["source_root"]] = BLOCKED
        task = asyncio.create_task(storage._watch_vault_filesystem(vault))
        try:
            await self.settle(lambda: self.sleeps.count(5) >= 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.opened, [])
        self.assertEqual(self.calls[0], (
            "_record_scan_component_health", (9514, "source"),
            {"ok": False, "error": "Protection blocked: Source Volume unavailable"},
        ))

    async def test_a_vault_that_is_not_active_waits_without_touching_the_volume(self):
        vault = self.vault(9515, "a")
        self.connection.execute.return_value.fetchone.return_value = {"lifecycle": "stopped"}
        task = asyncio.create_task(storage._watch_vault_filesystem(vault))
        try:
            await self.settle(lambda: self.sleeps.count(1) >= 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((self.hops, self.opened, self.calls), (0, [], []))


class FakeHost:
    """A worker that records what the watcher asks of it."""

    stable_seconds = 60.0
    gap_rescan_min_seconds = 300.0
    recheck_seconds = 60.0
    batch_max_failures = 3
    vanished_max_retries = 5
    vanished_restart_seconds = 0.5

    def __init__(self, batches, folders=()):
        self.batches = batches
        self.folders = list(folders)
        self.abandoned = 0
        self.asked: list[tuple] = []
        self.applied = asyncio.Event()
        self.loop = asyncio.get_running_loop()

    def restart_delay(self, streak):
        return 5.0

    def observe(self, *paths, **options):
        self.asked.append(("observe", paths, options["recursive"]))

        async def generate():
            for batch in self.batches:
                yield batch
            await asyncio.Event().wait()

        return generate()

    def plan_exclusions(self, vault_id, root):
        self.asked.append(("plan_exclusions", vault_id, root))

    def known_folders(self, vault_id):
        return self.folders

    def spare_observers(self, wanted):
        return wanted

    def prepare_reconcile(self, vault):
        self.asked.append(("prepare_reconcile", vault["id"]))

    def abandon_reconcile(self, vault_id):
        self.abandoned += 1

    def vault_inactive(self, vault_id):
        return False

    def unknown_directories(self, vault_id, root, changes, handed_off):
        return set()

    def apply_changes(self, vault, changes, *, wait):
        self.asked.append(("apply_changes", vault["id"], set(changes), wait))
        # Called on a worker thread.
        self.loop.call_soon_threadsafe(self.applied.set)
        return len(changes)

    async def reconcile(self, vault):
        self.asked.append(("reconcile", vault["id"]))
        return filesystem_watcher.ScanOutcome()

    def resolve_error(self, vault_id):
        self.asked.append(("resolve_error", vault_id))


class WatcherAloneTests(unittest.IsolatedAsyncioTestCase):
    """The watcher through its Interface, with no storage behind it."""

    def test_the_storage_adapter_gives_every_member_of_the_interface(self):
        members = set(filesystem_watcher.WatcherHost.__annotations__) | {
            name for name, value in vars(filesystem_watcher.WatcherHost).items()
            if callable(value) and not name.startswith("_")
        }
        self.assertGreaterEqual(len(members), 23)
        self.assertEqual({name for name in members if not hasattr(storage.watcher_host, name)}, set())

    async def test_a_batch_reaches_the_host_after_the_first_healthy_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            changed = str(root / "photo.jpg")
            Path(changed).write_bytes(b"x")
            host = FakeHost([set(), {(Change.modified, changed)}])
            self.addCleanup(watch_plan.forget, 9521)
            with (patch.object(filesystem_watcher.source_layout, "vault_local_access", return_value=ALLOWED),
                  override_settings(filesystem_watch_force_polling=False)):
                task = asyncio.create_task(
                    filesystem_watcher.watch_vault(host, {"id": 9521, "source_root": str(root)}))
                try:
                    await asyncio.wait_for(host.applied.wait(), 5)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(host.asked, [
            ("prepare_reconcile", 9521),
            ("plan_exclusions", 9521, root),
            ("observe", (root,), True),
            ("resolve_error", 9521),
            ("reconcile", 9521),
            ("apply_changes", 9521, {(Change.modified, changed)}, False),
        ])

    async def run_large_vault(self, vault_id, root, host, until):
        self.addCleanup(watch_plan.forget, vault_id)
        with (patch.object(filesystem_watcher.source_layout, "vault_local_access", return_value=ALLOWED),
              override_settings(filesystem_watch_force_polling=False)):
            task = asyncio.create_task(
                filesystem_watcher.watch_vault(host, {"id": vault_id, "source_root": str(root)}))
            try:
                deadline = asyncio.get_running_loop().time() + 5
                while not until():
                    self.assertLess(asyncio.get_running_loop().time(), deadline, host.asked)
                    await asyncio.sleep(0.005)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def large_tree(self, directory):
        """Four folders on disk; the catalog says each holds a thousand."""
        root = Path(directory).resolve()
        for name in "abcd":
            (root / name).mkdir()
        return root, [f"{name}/{index}" for name in "abcd" for index in range(1000)]

    async def test_a_large_vault_registers_with_several_observers_and_then_scans(self):
        with tempfile.TemporaryDirectory() as directory:
            root, folders = self.large_tree(directory)
            host = FakeHost([set()], folders)
            await self.run_large_vault(9522, root, host, lambda: ("reconcile", 9522) in host.asked)
        observed = [entry[1:] for entry in host.asked if entry[0] == "observe"]
        self.assertEqual(observed[0], ((root,), False))
        self.assertEqual(len(observed), 3)
        self.assertEqual(sorted(path for paths, recursive in observed[1:] for path in paths),
                         [root / name for name in "abcd"])
        self.assertTrue(all(recursive for _paths, recursive in observed[1:]))
        self.assertEqual(host.asked[0], ("prepare_reconcile", 9522))
        self.assertEqual(host.asked[-1], ("reconcile", 9522))

    async def test_a_folder_created_during_the_registration_is_handed_off(self):
        with tempfile.TemporaryDirectory() as directory:
            root, folders = self.large_tree(directory)
            host = FakeHost([set()] * 4, folders)
            real = watch_plan.unregistered_directories
            late = root / "late"

            def created_meanwhile(*args):
                late.mkdir(exist_ok=True)
                return real(*args)

            with patch.object(watch_plan, "unregistered_directories", side_effect=created_meanwhile):
                await self.run_large_vault(9523, root, host, host.applied.is_set)
            [applied] = [entry for entry in host.asked if entry[0] == "apply_changes"]
            self.assertEqual(applied[2], {(Change.added, str(late))})
            # Registered by the successor before the batch was applied.
            before = host.asked[:host.asked.index(applied)]
            self.assertTrue(any(entry[0] == "observe" and entry[2] and late in entry[1]
                                for entry in before))

    async def test_a_refused_division_falls_back_to_one_observer(self):
        with tempfile.TemporaryDirectory() as directory:
            root, folders = self.large_tree(directory)
            host = FakeHost([set()], folders)
            real = host.observe

            def observe(*paths, **options):
                if paths == (root,) and options["recursive"]:
                    return real(*paths, **options)

                async def refused():
                    raise OSError(24, "Too many open files")
                    yield

                return refused()

            host.observe = observe
            with self.assertLogs("uvicorn.error", "WARNING") as logs:
                await self.run_large_vault(9524, root, host, lambda: ("reconcile", 9524) in host.asked)
        # No Problem and no source failure (FakeHost has neither method).
        self.assertEqual([entry for entry in host.asked if entry[0] == "observe"],
                         [("observe", (root,), True)])
        self.assertIn("could not register with several observers", logs.output[0])


if __name__ == "__main__":
    unittest.main()
