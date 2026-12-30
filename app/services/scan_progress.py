"""How far the Full Scan of each Vault is, as one bar (#930, ADR-0064).

The bar is divided into the steps of the scan. A step takes the share it had in
the previous scan of that Vault; reading fingerprints, whose work depends on
what changed, takes one estimated from the bytes to read. Each step starts
where the one before it ended, and what is left of the bar is divided again
among the steps to come: the bar never goes back, whatever a step turns out to
cost. Without a previous scan, or in a step with no total, there is no
percentage.

Process-local, like the rest of the runtime status. Nothing here reads the
catalog but :func:`previous_durations`, once when a scan starts.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

REGISTRATION, TRAVERSAL, VERIFICATION, CLOUD, CLOSING = STEPS = (
    "registration", "traversal", "verification", "cloud", "closing",
)
# Reading fingerprints: an ordinary disk's sequential speed, and the cost of
# opening each file. Only the pace of the bar depends on it.
_READ_BYTES_PER_SECOND = 100_000_000
_READ_SECONDS_PER_FILE = 0.01
# The bar is full only once the scan has ended.
_MAX_PERCENT = 99.0
# Below this part of a step its own pace says nothing yet.
_PACE_FRACTION = 0.1


@dataclass
class _Scan:
    after_registration: bool
    # Seconds of each step of the previous scan; a step it does not name has none.
    expected: dict[str, float]
    step: str
    began: float
    # A Reconnect runs its steps in another order and leaves no durations.
    ordered: bool = True
    # Where each step entered so far starts on the bar, and the end of the last.
    starts: dict[str, float] = field(default_factory=dict)
    end: float = 0.0
    spent: dict[str, float] = field(default_factory=dict)
    done: float | None = None
    total: float | None = None
    fraction: float | None = None
    # Reads the registration's progress when somebody asks for it.
    count: Callable[[], int | None] | None = None
    registered: bool = False
    shown: float = 0.0


_lock = threading.Lock()
_scans: dict[int, _Scan] = {}
# Versions seen so far by the Vault's cloud listing, which may run ahead.
_listed: dict[int, int] = {}


def _left(scan: _Scan) -> list[str]:
    """The current step and those to come."""
    return list(STEPS[STEPS.index(scan.step):]) if scan.ordered else [scan.step]


def _enter(scan: _Scan, step: str, now: float) -> None:
    """Start ``step`` where the bar stands and divide the rest again; locked."""
    scan.step, scan.began = step, now
    scan.done = scan.total = None
    scan.fraction = 0.0
    if not scan.ordered:
        return
    # Fingerprints to read are known when their step starts, not before.
    weights = {name: scan.expected.get(name, 0.0 if name == VERIFICATION else None)
               for name in _left(scan)}
    if any(value is None for value in weights.values()):
        scan.starts.clear()
        return
    to_come = sum(value or 0.0 for value in weights.values())
    start = scan.end
    if not scan.starts and scan.spent:
        # The first step whose share is known: those before it took this long.
        gone = sum(scan.spent.values())
        start = 100.0 * gone / (gone + to_come) if gone + to_come else 0.0
        for name, seconds in scan.spent.items():
            scan.starts[name] = scan.end
            scan.end += start * seconds / gone if gone else 0.0
    scan.starts[step] = start
    share = (weights[step] or 0.0) / to_come if to_come else 1.0
    scan.end = start + (100.0 - start) * share


def begin_registration(
    vault_id: int, expected: Mapping[str, float], *, folders: int,
    count: Callable[[], int | None],
) -> None:
    """A watcher whose scan is due registers its folders: the scan has begun."""
    now = time.monotonic()
    with _lock:
        running = _scans.get(int(vault_id))
        if running is not None and running.step != REGISTRATION:
            return  # Another scan of the Vault is running and shows itself.
        scan = _Scan(True, dict(expected), REGISTRATION, now, count=count)
        _enter(scan, REGISTRATION, now)
        scan.total = float(folders) if folders > 0 else None
        scan.fraction = 0.0 if scan.total else None
        if running is not None:
            scan.shown = running.shown
        _scans[int(vault_id)] = scan


def registered(vault_id: int) -> None:
    """Every folder is watched; the scan that follows continues this bar."""
    with _lock:
        scan = _scans.get(int(vault_id))
        if scan is not None and scan.step == REGISTRATION and not scan.registered:
            scan.registered = True
            scan.count = None
            scan.fraction = 1.0
            scan.done = scan.total
            scan.spent[REGISTRATION] = time.monotonic() - scan.began


def abandon_registration(vault_id: int) -> None:
    """The registration failed, or its watcher stopped, before any scan."""
    with _lock:
        scan = _scans.get(int(vault_id))
        if scan is not None and scan.step == REGISTRATION:
            del _scans[int(vault_id)]


def begin_scan(vault_id: int, expected: Mapping[str, float], *, first: str = TRAVERSAL) -> None:
    """The scan starts its first step, after its registration if there was one."""
    now = time.monotonic()
    with _lock:
        scan = _scans.get(int(vault_id))
        if scan is None or not scan.registered or scan.step != REGISTRATION:
            scan = _Scan(False, dict(expected), first, now, ordered=first == TRAVERSAL)
            _scans[int(vault_id)] = scan
        _enter(scan, first, now)


def enter(vault_id: int, step: str, *, files: int = 0, size: int = 0) -> None:
    """The running scan goes on to ``step``; ``files`` and ``size`` to be read."""
    now = time.monotonic()
    with _lock:
        scan = _scans.get(int(vault_id))
        if scan is None or scan.step == step:
            return
        scan.spent[scan.step] = scan.spent.get(scan.step, 0.0) + now - scan.began
        if step == VERIFICATION:
            scan.expected[VERIFICATION] = (
                size / _READ_BYTES_PER_SECOND + files * _READ_SECONDS_PER_FILE)
        _enter(scan, step, now)


def advance(
    vault_id: int, step: str, *, done: float, total: float | None,
    fraction: float | None = None,
) -> None:
    """``done`` of ``total`` things of ``step``; ``fraction`` when they weigh differently."""
    with _lock:
        scan = _scans.get(int(vault_id))
        if scan is None or scan.step != step:
            return
        scan.done, scan.total = done, total
        if fraction is None and total:
            fraction = done / total
        scan.fraction = None if fraction is None else max(0.0, min(1.0, fraction))


def note_listed(vault_id: int, versions: int) -> None:
    """The cloud listing of the Vault, wherever it runs, has seen this many."""
    with _lock:
        _listed[int(vault_id)] = versions


def listed(vault_id: int) -> int:
    with _lock:
        return _listed.get(int(vault_id), 0)


def finish(vault_id: int) -> dict[str, Any] | None:
    """End the scan; the seconds of its steps, None when it has none to remember."""
    now = time.monotonic()
    with _lock:
        scan = _scans.pop(int(vault_id), None)
        _listed.pop(int(vault_id), None)
        if scan is None or not scan.ordered:
            return None
        scan.spent[scan.step] = scan.spent.get(scan.step, 0.0) + now - scan.began
        return {"after_registration": scan.after_registration, "seconds": dict(scan.spent)}


def snapshot(vault_id: int) -> dict[str, Any] | None:
    """The bar now, or None when no scan of the Vault is running."""
    with _lock:
        scan = _scans.get(int(vault_id))
        count = scan.count if scan is not None else None
    if scan is None:
        return None
    # It reads /proc: never under the lock the scan needs to go on.
    counted = count() if count is not None else None
    now = time.monotonic()
    with _lock:
        if _scans.get(int(vault_id)) is not scan:
            return None
        if counted is not None and scan.step == REGISTRATION and not scan.registered:
            scan.done = float(counted)
            if scan.total:
                scan.done = min(scan.done, scan.total)
                scan.fraction = scan.done / scan.total
        return _describe(scan, now)


def _describe(scan: _Scan, now: float) -> dict[str, Any]:
    start = scan.starts.get(scan.step)
    # Closing has nothing to count: the bar says what is behind it.
    fraction = 0.0 if scan.step == CLOSING else scan.fraction
    result: dict[str, Any] = {
        "step": scan.step,
        "done": None if scan.done is None else int(scan.done),
        "total": None if scan.total is None else int(scan.total),
        "percent": None, "remaining_seconds": None, "steps": [],
    }
    if start is None or fraction is None:
        return result
    scan.shown = max(scan.shown, min(_MAX_PERCENT, start + (scan.end - start) * fraction))
    result["percent"] = round(scan.shown, 1)
    result["steps"] = _segments(scan, start, fraction)
    if scan.step != VERIFICATION:
        # While fingerprints are read the Expected Finish of the Vault says it.
        result["remaining_seconds"] = round(_remaining(scan, fraction, now))
    return result


def _segments(scan: _Scan, start: float, fraction: float) -> list[dict[str, Any]]:
    """The steps of the bar with their share, in percent, and how full each is."""
    entered = [name for name in STEPS if name in scan.starts]
    segments = []
    for name, following in zip(entered, [*entered[1:], None]):
        upper = scan.starts[following] if following is not None else scan.end
        segments.append({
            "step": name, "share": round(upper - scan.starts[name], 1),
            "filled": 100.0 if following is not None else round(100 * fraction, 1),
        })
    to_come = {name: scan.expected.get(name) or 0.0 for name in _left(scan)[1:]
               if name != VERIFICATION}
    seconds = sum(to_come.values())
    segments.extend(
        {"step": name, "filled": 0.0,
         "share": round((100.0 - scan.end) * (value / seconds if seconds else 1 / len(to_come)), 1)}
        for name, value in to_come.items()
    )
    return segments


def _remaining(scan: _Scan, fraction: float, now: float) -> float:
    spent = scan.spent.get(REGISTRATION, 0.0) if scan.registered and scan.step == REGISTRATION \
        else now - scan.began
    expected = scan.expected.get(scan.step) or 0.0
    if scan.step == CLOSING:
        current = max(0.0, expected - spent)
    elif fraction >= _PACE_FRACTION:
        current = spent * (1 - fraction) / fraction
    else:
        current = expected * (1 - fraction)
    return current + sum(scan.expected.get(name) or 0.0 for name in _left(scan)[1:])


def previous_durations(connection: Any, vault_id: int, *, after_registration: bool) -> dict[str, float]:
    """Seconds of each step of the Vault's previous scan; empty without one.

    A scan of the other kind stands in for a missing one. It does not know how
    long the registration takes: that share is known once it has ended.
    """
    row = connection.execute(
        """
        SELECT registration_seconds, traversal_seconds, cloud_seconds, closing_seconds
        FROM vault_scan_durations WHERE vault_id=%s
        ORDER BY after_registration = %s DESC LIMIT 1
        """,
        (int(vault_id), after_registration),
    ).fetchone()
    if row is None:
        return {}
    return {step: float(row[f"{step}_seconds"])
            for step in (REGISTRATION, TRAVERSAL, CLOUD, CLOSING)
            if row[f"{step}_seconds"] is not None}


def remember_durations(connection: Any, vault_id: int, finished: Mapping[str, Any]) -> None:
    """Keep the durations of a scan that succeeded, for the bar of the next one."""
    seconds = finished["seconds"]
    connection.execute(
        """
        INSERT INTO vault_scan_durations AS kept(
            vault_id, after_registration, registration_seconds,
            traversal_seconds, cloud_seconds, closing_seconds, finished_at
        ) VALUES (%s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (vault_id, after_registration) DO UPDATE SET
            registration_seconds = excluded.registration_seconds,
            traversal_seconds = excluded.traversal_seconds,
            cloud_seconds = excluded.cloud_seconds,
            closing_seconds = excluded.closing_seconds,
            finished_at = excluded.finished_at
        """,
        (int(vault_id), bool(finished["after_registration"]),
         seconds.get(REGISTRATION) if finished["after_registration"] else None,
         seconds.get(TRAVERSAL, 0.0), seconds.get(CLOUD, 0.0), seconds.get(CLOSING, 0.0)),
    )
