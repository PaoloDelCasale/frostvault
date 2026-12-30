"""The version in use and the Release Check (#924, ADR-0060).

The release build writes its version into the image (``FROSTVAULT_VERSION``);
an image built from ``main`` or by hand has none. Once a day a versioned
installation asks GitHub which release is the newest, unless the Owner turned
the check off (``release_check``, one row). A failed read keeps the last answer.

Only the version number is taken from the answer. The address of the release
notes is built here, so nothing GitHub sends is ever a link in the app.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from ..config import settings


LATEST_RELEASE_URL = "https://api.github.com/repos/PaoloDelCasale/frostvault/releases/latest"
RELEASE_NOTES_URL = "https://github.com/PaoloDelCasale/frostvault/releases/tag/v{version}"
READ_INTERVAL = timedelta(days=1)
RETRY_INTERVAL = timedelta(hours=1)
# After this long without an answer, "the newest" is no longer claimed.
STALE_AFTER = timedelta(days=4)
POLL_SECONDS = 15 * 60
_TIMEOUT_SECONDS = 5.0
# GitHub allows release notes of 125,000 characters; the answer carries them.
_MAX_BYTES = 1024 * 1024
_VERSION = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})")

_logger = logging.getLogger(__name__)


class ReleaseUnreadable(Exception):
    """GitHub did not answer with a usable release."""


def _parts(version: str | None) -> tuple[int, ...] | None:
    match = _VERSION.fullmatch(version or "")
    return tuple(map(int, match.groups())) if match else None


def current_version() -> str | None:
    """The release this image was built from; None for any other build."""
    return settings.app_version if _parts(settings.app_version) else None


@dataclass(frozen=True)
class ReleaseCheck:
    """The switch and the last answer."""

    enabled: bool = True
    latest_version: str | None = None
    read_at: datetime | None = None
    checked_at: datetime | None = None

    def update_available(self) -> bool:
        current, latest = _parts(current_version()), _parts(self.latest_version)
        return bool(self.enabled and current and latest and latest > current)

    def state(self, now: datetime | None = None) -> str:
        if current_version() is None:
            return "unversioned"
        if not self.enabled:
            return "off"
        if self.update_available():
            return "available"
        moment = now or datetime.now(timezone.utc)
        return "current" if self.read_at and moment - self.read_at <= STALE_AFTER else "unknown"

    def due(self, now: datetime) -> bool:
        """Whether to ask now: a day after an answer, an hour after a failure."""
        if not self.enabled or current_version() is None:
            return False
        if self.checked_at is None:
            return True
        waited = READ_INTERVAL if self.read_at == self.checked_at else RETRY_INTERVAL
        return now - self.checked_at >= waited


def load(connection: Any) -> ReleaseCheck:
    row = connection.execute(
        "SELECT enabled, latest_version, read_at, checked_at FROM release_check WHERE id = 1").fetchone()
    return ReleaseCheck(**row) if row else ReleaseCheck()


def save(connection: Any, *, enabled: bool) -> None:
    connection.execute(
        "INSERT INTO release_check(id, enabled) VALUES (1, %s) "
        "ON CONFLICT (id) DO UPDATE SET enabled = EXCLUDED.enabled", (enabled,))


def view(check: ReleaseCheck, now: datetime | None = None) -> dict[str, Any]:
    """The answer of ``/api/version``."""
    version, newest = current_version(), check.latest_version if check.update_available() else None
    shown = newest or version
    return {
        "version": version, "state": check.state(now), "check_enabled": check.enabled,
        "available_version": newest,
        "release_notes_url": RELEASE_NOTES_URL.format(version=shown) if shown else None,
    }


def parse_release(content: bytes) -> str:
    """The version of GitHub's release document: ``{"tag_name": "v0.27.0", …}``."""
    try:
        release = json.loads(content)
    except ValueError as exc:
        raise ReleaseUnreadable("not a release") from exc
    tag = release.get("tag_name") if isinstance(release, dict) else None
    version = tag.removeprefix("v") if isinstance(tag, str) else None
    if version is None or _parts(version) is None:
        raise ReleaseUnreadable("not a release")
    return version


def fetch_latest() -> str:
    """Read the newest release. The request says nothing about this installation."""
    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, follow_redirects=False) as client, \
                client.stream("GET", LATEST_RELEASE_URL,
                              headers={"Accept": "application/vnd.github+json"}) as response:
            if response.status_code != 200:
                raise ReleaseUnreadable(f"HTTP {response.status_code}")
            content = b""
            for chunk in response.iter_bytes():
                content += chunk
                if len(content) > _MAX_BYTES:
                    raise ReleaseUnreadable("unexpected document")
    except httpx.HTTPError as exc:
        raise ReleaseUnreadable(type(exc).__name__) from exc
    return parse_release(content)


def run_due(database: Callable[[], Any], *, now: datetime | None = None) -> bool:
    """Ask for the newest release when it is due; True when GitHub was asked.

    No connection is held while it answers. A failure is only logged: the last
    answer stays, and the System page says when it is too old.
    """
    moment = now or datetime.now(timezone.utc)
    with database() as connection:
        if not load(connection).due(moment):
            return False
    try:
        latest = fetch_latest()
    except ReleaseUnreadable as exc:
        _logger.warning("Newest FrostVault release not read (%s): the last answer stays", exc)
        with database() as connection:
            connection.execute("UPDATE release_check SET checked_at = %s WHERE id = 1", (moment,))
        return True
    with database() as connection:
        connection.execute(
            "UPDATE release_check SET latest_version = %s, read_at = %s, checked_at = %s WHERE id = 1",
            (latest, moment, moment))
    return True
