"""What a Vault watcher cannot observe, and how to watch everything else.

A directory the process may not enter, or whose name is not valid UTF-8, cannot
be registered with the native observer. Registering a whole tree recursively
stops at the first such directory (which one comes first depends on the order
the filesystem lists names), so its readable siblings would silently go
unwatched. The scan therefore records which directories are unobservable, and
the watcher registers the readable part of the tree around them explicitly:

* every ancestor of an unobservable directory is watched without recursion
  (its own entries and the appearance of new subfolders);
* every other folder next to those ancestors is watched recursively.

When the set changes (a permission was fixed, a name was repaired, a new folder
turned out unreadable) the watcher registers the tree again.

Excluded Folders (ADR-0044) are registered around the same way: they are not
watched at all, so their events never arrive and they cost no native watch. They
are in the plan before the first registration (#933).

A large tree is also divided this way over a few observers that register side
by side (:func:`split_directories`, #930): one observer registers one folder at
a time, and through a user share each one costs milliseconds.
"""
from __future__ import annotations

import asyncio
import heapq
import os
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .fs_preflight import inspect_entry, is_storable_name


@dataclass(frozen=True)
class UnobservedPaths:
    """Relative POSIX paths the last scan could not observe."""

    unreadable: frozenset[str] = frozenset()
    unsupported: frozenset[str] = frozenset()
    # The directories the watcher must not register: those of the two sets
    # above, plus the Excluded Folders.
    directories: frozenset[str] = frozenset()
    # Excluded Folders (ADR-0044), a subset of ``directories``. They are not a
    # gap: the Vault deliberately does not look inside.
    excluded: frozenset[str] = frozenset()

    def _filtered(self, keep) -> "UnobservedPaths":
        return UnobservedPaths(
            frozenset(p for p in self.unreadable if keep(p)),
            frozenset(p for p in self.unsupported if keep(p)),
            frozenset(p for p in self.directories if keep(p)),
            frozenset(p for p in self.excluded if keep(p)),
        )

    def under(self, prefix: str) -> "UnobservedPaths":
        return self._filtered(lambda path: path == prefix or path.startswith(prefix + "/"))

    def without(self, prefix: str) -> "UnobservedPaths":
        return self._filtered(lambda path: not (path == prefix or path.startswith(prefix + "/")))

    def merged(self, other: "UnobservedPaths") -> "UnobservedPaths":
        return UnobservedPaths(
            self.unreadable | other.unreadable,
            self.unsupported | other.unsupported,
            self.directories | other.directories,
            self.excluded | other.excluded,
        )

    def __bool__(self) -> bool:
        return bool(self.unreadable or self.unsupported)


_state: dict[int, UnobservedPaths] = {}
# Exclusions of the observer that has actually crossed its registration barrier,
# not the newer scan's desired plan. Absence means no watcher task owns coverage.
_registered: dict[int, tuple[object, frozenset[str]]] = {}
# A scan can repair its desired plan before the watcher consumes a new gap.
# Retain that coverage debt independently until a subsequent registration. Each
# discovery has a generation so a barrier cannot erase discoveries made while
# its observer was being constructed (even a rediscovery of the same path).
_debt: dict[int, dict[str, int]] = {}
_coverage_generation: dict[int, int] = {}
_generation = 0
_lock = threading.Lock()


def _record_found(vault_id: int, found: UnobservedPaths) -> None:
    """Replace desired state and retain newly discovered directory debt; locked."""
    global _generation
    old = _state.get(vault_id, UnobservedPaths())
    added = found.directories - old.directories
    if added:
        _generation += 1
        _debt.setdefault(vault_id, {}).update(dict.fromkeys(added, _generation))
    _state[vault_id] = found


def unobserved(vault_id: int) -> UnobservedPaths:
    with _lock:
        return _state.get(int(vault_id), UnobservedPaths())


def record_full_scan(vault_id: int, found: UnobservedPaths) -> None:
    """A walk of the whole Vault is the complete picture: it replaces the old one."""
    with _lock:
        _record_found(int(vault_id), found)


def record_subtree_scan(vault_id: int, subtree: str, found: UnobservedPaths) -> None:
    """A partial walk only speaks for its own subtree."""
    with _lock:
        old = _state.get(int(vault_id), UnobservedPaths())
        _record_found(int(vault_id), old.without(subtree).merged(found))


def note_unreadable_directories(vault_id: int, directories: Iterable[str]) -> None:
    """A failed observer named folders it could not enter: avoid them now.

    The next scan still decides; this only spares the restart from failing on
    the same folder before that scan has run.
    """
    added = frozenset(directories)
    if not added:
        return
    with _lock:
        old = _state.get(int(vault_id), UnobservedPaths())
        _record_found(int(vault_id), old.merged(UnobservedPaths(added, frozenset(), added)))


def note_unreadable_files(vault_id: int, paths: Iterable[str]) -> None:
    """Files the full scan's verification could not read (#696).

    The walk no longer opens a file the verification hashes, so such a file is
    found unreadable after :func:`record_full_scan`. It joins the gaps the
    watcher re-checks, as if the walk had found it.
    """
    added = frozenset(paths)
    if not added:
        return
    with _lock:
        old = _state.get(int(vault_id), UnobservedPaths())
        _record_found(int(vault_id), old.merged(UnobservedPaths(unreadable=added)))


def note_excluded_directories(vault_id: int, directories: Iterable[str]) -> None:
    """A batch met a new Excluded Folder: stop watching it before any scan."""
    added = frozenset(directories)
    if not added:
        return
    with _lock:
        old = _state.get(int(vault_id), UnobservedPaths())
        _record_found(
            int(vault_id), old.merged(UnobservedPaths(directories=added, excluded=added)),
        )


def release_excluded(vault_id: int, still_excluded) -> frozenset[str]:
    """A policy change looks inside some Excluded Folders again (ADR-0044).

    They leave the plan at once, so the watcher registers them again. Returns
    those a live watcher had registered around: for them the coverage expands
    and the watcher pairs the new registration with a full scan (ADR-0027).
    """
    with _lock:
        vault_id = int(vault_id)
        old = _state.get(vault_id, UnobservedPaths())
        released = frozenset(path for path in old.excluded if not still_excluded(path))
        if not released:
            return frozenset()
        gaps = old.unreadable | old.unsupported
        _state[vault_id] = UnobservedPaths(
            old.unreadable, old.unsupported,
            old.directories - (released - gaps), old.excluded - released,
        )
        registered = _registered.get(vault_id)
        return released & registered[1] if registered is not None else frozenset()


def registration_plan(vault_id: int) -> tuple[UnobservedPaths, dict[str, int]]:
    """Snapshot desired exclusions and debt BEFORE constructing an observer."""
    with _lock:
        return _state.get(int(vault_id), UnobservedPaths()), dict(_debt.get(int(vault_id), {}))


def coverage_debt(vault_id: int) -> frozenset[str]:
    with _lock:
        return frozenset(_debt.get(int(vault_id), {}))


def record_registration(
    vault_id: int, found: UnobservedPaths, *, owner: object = None,
    debt: dict[str, int] | None = None,
) -> frozenset[str]:
    """Publish a barrier, settling only debt captured before its construction.

    Return settled directories: those no longer excluded need a paired scan.
    Re-publishing an observer's barrier must pass its original debt snapshot.
    """
    global _generation
    with _lock:
        vault_id = int(vault_id)
        pending = _debt.get(vault_id, {})
        snapshot = dict(pending) if debt is None else debt
        settled = frozenset(path for path, generation in snapshot.items()
                            if pending.get(path) == generation)
        for path in settled:
            pending.pop(path)
        previous = _registered.get(vault_id)
        if previous is None or (previous[1] | settled) - found.directories:
            # Even a scan that started before this debt was discovered must
            # not substitute for the walk paired with this coverage expansion.
            _generation += 1
            _coverage_generation[vault_id] = _generation
        _registered[vault_id] = (owner, found.directories)
        return settled


def forget_registration(vault_id: int, *, owner: object = None) -> None:
    with _lock:
        registered = _registered.get(int(vault_id))
        # A cancelled task may finish closing after its replacement registered.
        if registered is not None and registered[0] is owner:
            _registered.pop(int(vault_id), None)
            _debt.pop(int(vault_id), None)
            _coverage_generation.pop(int(vault_id), None)


def registered_directories(vault_id: int) -> frozenset[str]:
    with _lock:
        return _registered.get(int(vault_id), (None, frozenset()))[1]


@dataclass(frozen=True)
class ScanCoverageFence:
    excluded: frozenset[str] = frozenset()
    generation: int = 0


def scan_coverage_fence(vault_id: int) -> ScanCoverageFence:
    """Coverage missing and the registration generation when a walk starts."""
    with _lock:
        if int(vault_id) not in _registered:
            return ScanCoverageFence()
        return ScanCoverageFence(
            _registered[int(vault_id)][1] | frozenset(_debt.get(int(vault_id), {})),
            _coverage_generation[int(vault_id)],
        )


def source_confirmation_ready(
    vault_id: int, registered_before_scan: ScanCoverageFence | None = None,
) -> bool:
    """A complete walk cannot confirm a repaired but still unwatched subtree.

    Callers without a watcher retain ordinary scan semantics. A live watcher
    must first enroll every directory its observer used to exclude; its paired
    catch-up scan then covers files created before that registration. A scan
    already walking at the handoff cannot stand in for that catch-up scan.
    """
    with _lock:
        excluded = _registered.get(int(vault_id), (None, frozenset()))[1]
        if registered_before_scan is not None:
            if registered_before_scan.generation != _coverage_generation.get(int(vault_id), 0):
                return False
            excluded |= registered_before_scan.excluded
        if int(vault_id) in _registered:
            excluded |= frozenset(_debt.get(int(vault_id), {}))
        return not (excluded - _state.get(int(vault_id), UnobservedPaths()).directories)


def forget(vault_id: int) -> None:
    with _lock:
        _state.pop(int(vault_id), None)
        _registered.pop(int(vault_id), None)
        _debt.pop(int(vault_id), None)
        _coverage_generation.pop(int(vault_id), None)


def watch_directories(root: Path, found: UnobservedPaths) -> tuple[list[Path], list[Path]]:
    """Return (non-recursive directories, recursive subtree roots) to register."""
    if not found.directories:
        return [], [root]
    ancestors: set[tuple[str, ...]] = {()}
    skipped: set[tuple[str, ...]] = set()
    for relative in found.directories:
        parts = PurePosixPath(relative).parts
        skipped.add(parts)
        for end in range(1, len(parts)):
            ancestors.add(parts[:end])
    flat: list[Path] = []
    recursive: list[Path] = []
    for ancestor in sorted(ancestors):
        directory = root.joinpath(*ancestor)
        try:
            with os.scandir(directory) as entries:
                children = [
                    entry.name for entry in entries
                    if entry.is_dir(follow_symlinks=False)
                ]
        except OSError:
            # Gone or no longer readable: the next scan reports it.
            continue
        flat.append(directory)
        for name in sorted(children):
            child = ancestor + (name,)
            if child in ancestors or child in skipped or not is_storable_name(name):
                continue
            recursive.append(directory / name)
    return flat, recursive


# Folders worth one more recursive observer, and how many a Vault may use. With
# the observer of the folders in between, a Vault has at most four.
SPLIT_FOLDERS = 1_500
SPLIT_MAX_RECURSIVE = 3
# Folders opened to look for a more even division: each one costs a listing.
_SPLIT_MAX_EXPANSIONS = 64


def split_parts(folders: int, spare_observers: int, *, reserve: int) -> int:
    """How many recursive observers to divide ``folders`` over; 1 is no division.

    ``spare_observers`` is how many native observers the system still allows,
    ``reserve`` how many of them must stay free for everything else.
    """
    return max(1, min(SPLIT_MAX_RECURSIVE, folders // SPLIT_FOLDERS, spare_observers - reserve - 1))


def split_directories(
    root: Path, found: UnobservedPaths, known_folders: Iterable[str], parts: int,
) -> tuple[list[Path], list[list[Path]]] | None:
    """Divide the tree of :func:`watch_directories` into groups of similar size.

    Returns (non-recursive directories, recursive roots of each group), or None
    when the tree does not divide. ``known_folders`` (Vault-relative) only says
    how heavy each subtree is; what gets registered is read from the disk now.
    The heaviest subtree is opened, itself watched without recursion and its
    children on their own, until none is worth more than half a group.
    """
    if parts < 2:
        return None
    below: Counter[str] = Counter()
    total = 0
    for folder in known_folders:
        total += 1
        while folder:
            below[folder] += 1
            folder = folder.rpartition("/")[0]
    flat, recursive = watch_directories(root, found)

    def weight(path: Path) -> int:
        return total + 1 if path == root else max(1, below[path.relative_to(root).as_posix()])

    heap = [(-weight(path), str(path)) for path in recursive]
    heapq.heapify(heap)
    limit = total / (2 * parts)
    whole: list[tuple[int, str]] = []
    for _ in range(_SPLIT_MAX_EXPANSIONS):
        if not heap or -heap[0][0] <= limit:
            break
        size, value = heapq.heappop(heap)
        children = _child_directories(Path(value))
        if children is None:
            # It cannot be listed, or holds a name only the scan can report:
            # one recursive watch, which fails or not exactly as before.
            whole.append((size, value))
            continue
        flat.append(Path(value))
        for child in children:
            heapq.heappush(heap, (-weight(child), str(child)))
    units = sorted(whole + heap)
    if len(units) < 2:
        return None
    groups: list[list[Path]] = [[] for _ in range(min(parts, len(units)))]
    loads = [(0, index) for index in range(len(groups))]
    for size, value in units:
        load, index = heapq.heappop(loads)
        groups[index].append(Path(value))
        heapq.heappush(loads, (load - size, index))
    return flat, groups


def _child_directories(directory: Path) -> list[Path] | None:
    """The folders right inside ``directory``; None when they cannot all be named."""
    try:
        with os.scandir(directory) as entries:
            names = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return None
    if not all(is_storable_name(name) for name in names):
        return None
    return [directory / name for name in sorted(names)]


def unregistered_directories(
    root: Path, found: UnobservedPaths, flat: Iterable[Path], recursive: Iterable[Path],
) -> set[Path]:
    """Folders created between the listing of ``flat`` and its registration.

    A folder watched without recursion reports a new child only once its watch
    exists. One created earlier is in no group and raised no event: listed
    again after the barrier, it goes through the usual handoff.
    """
    flat = list(flat)
    covered = {*flat, *recursive, *(root / relative for relative in found.directories)}
    missed: set[Path] = set()
    for directory in flat:
        try:
            with os.scandir(directory) as entries:
                missed.update(
                    path for entry in entries
                    if entry.is_dir(follow_symlinks=False) and is_storable_name(entry.name)
                    and (path := directory / entry.name) not in covered
                )
        except OSError:
            # Gone or unreadable since: its own watch reports it.
            continue
    return missed


def still_unobserved(root: Path, found: UnobservedPaths) -> bool:
    """Whether every recorded path is still a problem.

    This is the cheap re-check that decides if a full scan is worth running: it
    looks only at the reported paths. False when any of them was repaired,
    renamed away or removed.
    """
    for relative in found.unsupported:
        if not os.path.lexists(root / relative):
            return False
    for relative in found.unreadable:
        target = root / relative
        try:
            if relative in found.directories:
                with os.scandir(target):
                    pass
            else:
                inspect_entry(target)
        except PermissionError:
            continue
        except OSError:
            # Missing, replaced or otherwise changed: let a scan decide.
            return False
        else:
            return False
    return True


class MergedWatch:
    """One async iterator over several observers, with the same barrier.

    The first item is produced once every observer has yielded its first tick
    (the registration barrier of ``awatch(..., yield_on_timeout=True)``); after
    that, items come from whichever observer reports next. ``after_barrier``
    then runs once on a worker thread and adds its changes to that first item.
    """

    def __init__(
        self, observers: Iterable[AsyncIterator[Any]],
        after_barrier: Callable[[], set[Any]] | None = None,
    ):
        self._observers = list(observers)
        self._after_barrier = after_barrier
        self._queue: asyncio.Queue[tuple[int, Any, BaseException | None]] = asyncio.Queue()
        self._tasks: list[asyncio.Task[None]] = []

    async def _pump(self, index: int, observer: AsyncIterator[Any]) -> None:
        try:
            async for changes in observer:
                await self._queue.put((index, changes, None))
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # forwarded to the consumer
            await self._queue.put((index, None, exc))

    def __aiter__(self) -> "MergedWatch":
        return self

    async def _take(self) -> tuple[int, Any]:
        index, changes, error = await self._queue.get()
        if error is not None:
            raise error
        return index, changes

    async def __anext__(self) -> set[Any]:
        if not self._tasks:
            self._tasks = [
                asyncio.ensure_future(self._pump(index, observer))
                for index, observer in enumerate(self._observers)
            ]
            ready: set[int] = set()
            merged: set[Any] = set()
            while len(ready) < len(self._observers):
                index, changes = await self._take()
                ready.add(index)
                merged |= set(changes)
            if self._after_barrier is not None:
                merged |= await asyncio.to_thread(self._after_barrier)
            return merged
        _, changes = await self._take()
        return set(changes)

    async def aclose(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for observer in self._observers:
            close = getattr(observer, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    pass
