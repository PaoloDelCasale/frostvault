"""The Monthly Estimate: a month of everything FrostVault keeps in the cloud (#915).

It is the sum of its parts: one per Vault, Vault Tombstones included, and one
for the metadata backups in the System Bucket. The Overview, the Vault page and
the weekly summary read it here, so they agree.

A part counts the storage AWS bills, not only the files' bytes:

- a version whose availability is ``unknown`` counts: it is billed until
  proven gone;
- in GLACIER and DEEP_ARCHIVE every object adds 32 KB in its class and 8 KB
  in STANDARD;
- in STANDARD_IA, ONEZONE_IA and GLACIER_IR an object under 128 KB is billed
  as 128 KB;
- a version the Storage Plan is about to move counts in the class where it
  spends most of the next month (``SETTLES_WITHIN``). A file uploaded today
  under a plan that moves it at once would otherwise count at the STANDARD
  price for a day or two, and the estimate would swing with every upload.

One-time charges (requests, class changes, retrievals, early deletions) are
not storage and are not counted. Amounts are AWS list prices in US dollars.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .cost_estimates import PriceList, estimate_storage_month, list_prices
from .lifecycle_profiles import LifecycleProfile, profile_from_json
from .minimum_storage import SMALL_OBJECT_BYTES, class_entry
from .storage_classes import normalize_storage_class

# What AWS adds to every object of an archive class: the index is billed in
# the class itself, the name and metadata in STANDARD.
ARCHIVE_CLASSES = frozenset({"GLACIER", "DEEP_ARCHIVE"})
ARCHIVE_INDEX_BYTES = 32 * 1024
ARCHIVE_NAME_BYTES = 8 * 1024
# Classes that bill a smaller object as this many bytes.
MINIMUM_SIZE_CLASSES = frozenset({"STANDARD_IA", "ONEZONE_IA", "GLACIER_IR"})
MINIMUM_BILLED_BYTES = 128 * 1024
# A transition due within half a month decides the class of the whole month.
SETTLES_WITHIN = timedelta(days=15)
ARCHIVED_LIFECYCLES = frozenset({"stopping", "tombstone"})


@dataclass
class ClassPart:
    """Versions of one Vault in one class: ``billed_bytes`` counts each at the
    128 KB minimum, ``bytes`` as it is."""

    versions: int = 0
    bytes: int = 0
    billed_bytes: int = 0

    def add(self, versions: int, size: int, billed: int) -> None:
        self.versions += versions
        self.bytes += size
        self.billed_bytes += billed


def storage_month_cost(prices: PriceList, storage_class: str, part: ClassPart) -> float:
    """A month of ``part`` in ``storage_class``, with the bytes AWS adds."""
    def cost(size: int, billed_as: str) -> float:
        return estimate_storage_month(prices, size_bytes=size,
                                      storage_class=billed_as).estimated_cost_eur

    if storage_class in ARCHIVE_CLASSES:
        return (cost(part.bytes + part.versions * ARCHIVE_INDEX_BYTES, storage_class)
                + cost(part.versions * ARCHIVE_NAME_BYTES, "STANDARD"))
    if storage_class in MINIMUM_SIZE_CLASSES:
        return cost(part.billed_bytes, storage_class)
    return cost(part.bytes, storage_class)


# The billed versions, grouped so a large catalog reads few rows. Only a
# version the lifecycle may still move keeps its creation day: the current or
# replacing one, of at least 128 KiB, not yet in the coldest class.
_VERSIONS_SQL = """
    SELECT vault_id, storage_class, created_at, count(*) AS versions,
           sum(size) AS bytes, sum(greatest(size, %(minimum)s)) AS billed_bytes
    FROM (
        SELECT f.vault_id, COALESCE(upper(av.storage_class), 'STANDARD') AS storage_class, av.size,
               CASE WHEN av.size >= %(small)s
                         AND COALESCE(upper(av.storage_class), 'STANDARD') <> 'DEEP_ARCHIVE'
                         AND av.id IN (f.current_version_id, f.replacing_version_id)
                    THEN date_trunc('day', av.created_at) END AS created_at
        FROM archive_versions av JOIN files f ON f.id = av.file_id
        WHERE av.availability <> 'missing' AND (%(vault)s::bigint IS NULL OR f.vault_id = %(vault)s)
    ) billed
    GROUP BY vault_id, storage_class, created_at
"""


def settled_class(storage_class: str, created_at: datetime | None, plan: LifecycleProfile,
                  now: datetime) -> str:
    """The class where a version spends most of the next month; ``created_at``
    is None for one the lifecycle never moves."""
    if created_at is None:
        return storage_class
    return class_entry(storage_class=storage_class, since=None, created_at=created_at,
                       size=SMALL_OBJECT_BYTES, plan=plan, now=now + SETTLES_WITHIN).storage_class


def vault_classes(connection: Any, vault_id: int | None = None, *,
                  now: datetime | None = None) -> dict[int, dict[str, ClassPart]]:
    """What every Vault (or one) keeps in the cloud, by the class it settles in."""
    moment = now or datetime.now(timezone.utc)
    plans = {int(row["id"]): profile_from_json(row["plan"]) for row in connection.execute(
        "SELECT id, storage_plan::text AS plan FROM vaults "
        "WHERE %(vault)s::bigint IS NULL OR id = %(vault)s", {"vault": vault_id}).fetchall()}
    vaults: dict[int, dict[str, ClassPart]] = {}
    for row in connection.execute(_VERSIONS_SQL, {
            "vault": vault_id, "small": SMALL_OBJECT_BYTES,
            "minimum": MINIMUM_BILLED_BYTES}).fetchall():
        owner = int(row["vault_id"])
        settled = settled_class(normalize_storage_class(row["storage_class"]), row["created_at"],
                                plans.get(owner, LifecycleProfile()), moment)
        vaults.setdefault(owner, {}).setdefault(settled, ClassPart()).add(
            int(row["versions"]), int(row["bytes"]), int(row["billed_bytes"]))
    return vaults


@dataclass(frozen=True)
class BackupPart:
    copies: int = 0
    bytes: int = 0
    cost: float = 0.0


def metadata_backups(connection: Any, prices: PriceList) -> BackupPart:
    """The metadata backups kept in the current System Bucket, in STANDARD.

    Remote retention keeps the newest ones and never the last one less; the
    catalog keeps every run, so older runs are not counted. Backups left in an
    earlier bucket are outside FrostVault's care and are not counted either.
    """
    from ..config import settings
    from . import system_bucket

    bucket = system_bucket.location(connection=connection)
    if bucket is None:
        return BackupPart()
    row = connection.execute(
        "SELECT count(*) AS copies, COALESCE(sum(size_bytes), 0) AS bytes FROM ("
        "  SELECT size_bytes FROM metadata_backup_runs"
        "  WHERE s3_key IS NOT NULL AND s3_bucket = %s AND status IN ('succeeded', 'verified')"
        "  ORDER BY id DESC LIMIT %s) kept",
        (bucket.name, max(1, settings.metadata_backup_retention)),
    ).fetchone()
    size = int(row["bytes"])
    return BackupPart(int(row["copies"]), size, estimate_storage_month(
        prices, size_bytes=size, storage_class="STANDARD").estimated_cost_eur)


@dataclass(frozen=True)
class MonthlyEstimate:
    """The parts of a Monthly Estimate, in US dollars at list prices."""

    prices: PriceList
    vaults: dict[int, float]
    archived: dict[int, float]
    archived_bytes: int
    backups: BackupPart = field(default_factory=BackupPart)

    @property
    def total(self) -> float:
        return sum(self.vaults.values()) + sum(self.archived.values()) + self.backups.cost

    def shown_total(self, shown: Callable[[float], float] = lambda amount: amount) -> float:
        """The total as the Owner reads it: the sum of its rows, each converted
        by ``shown`` and rounded to the cent, so it always matches them."""
        rows: Iterable[float] = (*self.vaults.values(), sum(self.archived.values()),
                                 self.backups.cost)
        return float(sum((to_cents(shown(amount)) for amount in rows), Decimal(0)))


def to_cents(amount: float) -> Decimal:
    return Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def monthly_estimate(connection: Any, *, now: datetime | None = None) -> MonthlyEstimate:
    prices = list_prices()
    classes = vault_classes(connection, now=now)
    active: dict[int, float] = {}
    archived: dict[int, float] = {}
    archived_bytes = 0
    for row in connection.execute("SELECT id, lifecycle FROM vaults").fetchall():
        parts = classes.get(int(row["id"]), {})
        cost = sum(storage_month_cost(prices, name, part) for name, part in parts.items())
        if row["lifecycle"] in ARCHIVED_LIFECYCLES:
            archived[int(row["id"])] = cost
            archived_bytes += sum(part.bytes for part in parts.values())
        else:
            active[int(row["id"])] = cost
    return MonthlyEstimate(prices, active, archived, archived_bytes,
                           metadata_backups(connection, prices))
