"""One complete listing of the object versions of a Vault (#930).

Reading it is apart from applying it to the catalog. The listing depends on
nothing local, so the check after a start reads it while the watcher registers
its folders; its proof is dated when the reading began. S3 lists are strongly
consistent: a version written before that moment is in the listing, one written
later is not contradicted by its absence.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .vault_paths import object_key_to_path, vault_object_prefix

# An older listing is read again instead of being applied.
PREPARED_MAX_AGE_SECONDS = 15 * 60


@dataclass
class CloudListing:
    bucket: str
    prefix: str
    started_at: datetime
    started: float
    # (object key, VersionId, storage class) of every recognised version.
    versions: list[tuple[str, str, str]] = field(default_factory=list)
    delete_markers: int = 0
    # A key that is neither a file of the Vault nor a directory marker: the
    # listing is no evidence that anything else disappeared.
    unrecognized_keys: bool = False
    # Kept only for a metadata restore: the newest entry of each key, and the
    # whole listing to adopt orphaned Retained Versions (#749).
    latest: dict[str, dict[str, Any]] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)
    marker_keys: set[str] = field(default_factory=set)

    @property
    def proof_at(self) -> datetime:
        """The date of what this listing proves, for one prepared in advance.

        The catalog dates its facts in whole seconds, rounded down: one second
        earlier, a version written just after the listing began is still newer.
        """
        return self.started_at - timedelta(seconds=1)

    def usable_for(self, vault: dict[str, Any]) -> bool:
        return (
            self.bucket == vault["s3_bucket"] and self.prefix == vault_object_prefix(vault)
            and time.monotonic() - self.started <= PREPARED_MAX_AGE_SECONDS
        )


def read(
    client: Any, vault: dict[str, Any], *, checkpoint: Callable[[], None],
    latest: bool = False, entries: bool = False,
    on_page: Callable[[int], None] = lambda _versions: None,
) -> CloudListing:
    """List every version of the Vault; ``checkpoint`` may stop it at each page.

    ``on_page`` is told how many versions have been seen so far.
    """
    # The target's prefix: empty in a Vault Bucket, vaults/<uuid>/ in a shared one.
    prefix = vault_object_prefix(vault)
    listing = CloudListing(
        vault["s3_bucket"], prefix,
        datetime.now(timezone.utc).replace(microsecond=0), time.monotonic(),
    )
    on_page(0)
    paginator = client.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=listing.bucket, Prefix=prefix):
        checkpoint()
        markers = page.get("DeleteMarkers", [])
        for item in page.get("Versions", []):
            object_key = str(item["Key"])
            if object_key_to_path(object_key, prefix) is None:
                # Directory marker objects contain no file content. Any other
                # unrecognised key prevents the missing transition.
                if not object_key.endswith("/"):
                    listing.unrecognized_keys = True
                continue
            listing.versions.append((
                object_key, str(item["VersionId"]),
                str(item.get("StorageClass") or "STANDARD"),
            ))
            if latest:
                _note_latest(listing.latest, item)
            if entries:
                listing.entries.append(item)
        listing.delete_markers += len(markers)
        if entries:
            listing.marker_keys.update(str(marker["Key"]) for marker in markers)
        if latest:
            for marker in markers:
                _note_latest(listing.latest, {**marker, "_delete_marker": True})
        on_page(len(listing.versions))
    return listing


def _note_latest(latest: dict[str, dict[str, Any]], item: dict[str, Any]) -> None:
    """Keep the newest listed entry per key (``IsLatest``, else LastModified)."""
    key = str(item["Key"])
    seen = latest.get(key)
    if item.get("IsLatest") is True:
        latest[key] = item
        return
    if seen is not None and seen.get("IsLatest") is True:
        return
    if seen is None or (
        item.get("LastModified") is not None
        and (seen.get("LastModified") is None or item["LastModified"] > seen["LastModified"])
    ):
        latest[key] = item


class PreparedListings:
    """At most one listing per Vault, read ahead of the full scan that uses it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listings: dict[int, tuple[float, Future[CloudListing]]] = {}

    def prepare(self, vault_id: int, submit: Callable[[], Future[CloudListing]]) -> None:
        """Start one through ``submit``, unless a recent one is there already.

        A failed one counts too: a watcher that registers again and again does
        not list the bucket each time.
        """
        with self._lock:
            held = self._listings.get(vault_id)
            if held is not None and time.monotonic() - held[0] <= PREPARED_MAX_AGE_SECONDS:
                return
            self._listings[vault_id] = (time.monotonic(), submit())

    def take(self, vault_id: int) -> Future[CloudListing] | None:
        """The Vault's listing, which only one scan can use."""
        with self._lock:
            held = self._listings.pop(vault_id, None)
        return held[1] if held is not None else None
