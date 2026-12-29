"""Job admission: its per-Vault serialization, its rules, the Job status vocabulary.

``lock_vault`` takes a PostgreSQL row lock before reading Job state, so
concurrent admissions never decide from
one stale snapshot. It also rejects normal work for a Vault whose single
``lifecycle`` is not ``active`` (reconnect required, stopping, tombstone).

``JobAdmission.queue_jobs`` is the arbiter: one Job per eligible File, at
most one active operation per File. Every path that queues work calls it.

``queue_jobs`` admits one request of the Owner (upload, Recovery, local
release): it validates it, chooses the Archive Version, prices it, holds a
high-impact restore for Restore Approval (ADR-0032) and queues its Jobs.
``estimate_recovery`` is the Cost Estimate of the same request, from the same
code. A refusal is an ``AdmissionError``; the HTTP routes choose its status.
"""
from __future__ import annotations

import posixpath
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..config import settings
from ..database import db
from ..errors import DomainError
from . import catalog_incidents as catalog_incident_service
from . import display_currency
from . import notifications as notification_service
from . import protection_stop as protection_stop_service
from . import recovery_approval
from . import vault_relocation as vault_relocation_service
from . import vault_locks
from . import write_access
from .job_queue import open_job_sql
from .cost_estimates import CostEstimate, PriceList, estimate_restore_cost, list_prices
from .display_currency import DisplayCurrency
from .directory_aggregates import (
    local_copy_is_upload_eligible,
    mark_path_dirty,
    mark_paths_dirty,
)
from .file_listing import FileListing
from .operation_policies import blocking_path_for, local_release_blocking_paths
from .protection_states import current_is_recoverable, local_copy_matches_current
from .restore_estimates import is_high_impact_restore, normalize_restore_tier
from .s3 import storage_class_requires_restore
from .source_layout import vault_local_access
from .vault_paths import safe_relative_path


def lock_vault(
    connection: Any, vault_id: int
) -> None:
    """Serialize admission and reject normal work for a non-active Vault.

    ``FOR NO KEY UPDATE`` serializes admissions on one Vault without
    rewriting its row and still lets claims hold their shared ``KEY SHARE``
    fence (ADR-0031).
    """
    row = vault_locks.lock_vault(
        connection, vault_id, vault_locks.NO_KEY_UPDATE, columns="id, lifecycle",
    )
    if not row:
        raise LookupError("vault_not_found")
    if row["lifecycle"] != "active":
        raise LookupError("vault_quiesced")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def lock_vault_decisions(connection: Any, vault_id: int) -> None:
    """Serialize the decisions on a Vault's queued work: approve, cancel.

    The exclusive row lock also waits for a claim's ``KEY SHARE`` fence, so a
    decision and a claim never act on the same Jobs at once.
    """
    vault_locks.lock_vault(connection, vault_id, vault_locks.UPDATE)


# -- Admission of Files: the arbiter every request and policy queues through ----

class JobAdmission:
    """Queue one Job per eligible File of a Vault, in the caller's transaction.

    Every path that queues work goes through :meth:`queue_jobs`: the Owner's
    requests below, bulk Upload admission, the automatic policies, the rename
    analysis and Vault moves. It takes the Vault admission lock first, so each
    admission decides from one serialized Vault state.
    """

    def __init__(self, connection: Any):
        self.connection = connection

    def _upload_verification_mode(self, vault_id: int) -> str:
        from .operation_policies import get_policy
        return get_policy(self.connection, vault_id).effective_upload_verification()

    @staticmethod
    def _carries_restore(action: str, row: Any) -> bool:
        """Only recoveries of archived classes persist a restore tier/days.

        A directory request applies one tier to every Job, but files already in
        an instant-access class never restore (#532).
        """
        if action == "storage-class":
            return True
        return action == "recover" and storage_class_requires_restore(
            row["storage_class"]
        )

    @staticmethod
    def recovery_selection_scope(
        selection: Sequence[tuple[str, bool]], column: str = "f.path",
    ) -> tuple[str, list[Any]]:
        """One union of paths, never a concatenation that duplicates overlaps.

        Callers normalize paths first. The surrounding query must bind the
        Vault. starts_with treats SQL wildcard characters literally; the empty
        directory is the whole Vault.
        """
        clauses, params = [], []
        for path, is_directory in selection:
            if not is_directory:
                clauses.append(f"{column}=%s")
                params.append(path)
            elif not path:
                clauses.append("TRUE")
            else:
                clauses.append(f"starts_with({column}, %s)")
                params.append(path + "/")
        return "(" + " OR ".join(clauses) + ")", params

    @staticmethod
    def _queue_candidate_allowed(action: str, row: Mapping[str, Any]) -> bool:
        current = row["current_version_id"] is not None
        available = current and row["availability"] == "available"
        recoverable = current_is_recoverable(row)
        present_regular = (
            row["local_presence"] == "present" and row["local_file_type"] == "regular"
        )
        if action == "upload":
            # Cloud history is not protection. Admit a new Archive Version
            # when the present Local Copy is not matched to a verified,
            # available Current. Unchanged protected content stays
            # ineligible so duplicates are not queued.
            return local_copy_is_upload_eligible(row)
        if action == "recover":
            return row["local_presence"] != "present" and recoverable
        if action == "free-space":
            return present_regular and recoverable and local_copy_matches_current(row)
        if action == "rename":
            # The File already points at its new path. A rename Job migrates
            # verified cloud content to that path's key.
            return present_regular and recoverable
        if action == "storage-class":
            return available
        raise ValueError(f"Unsupported job action: {action}")

    def queue_jobs(
        self,
        *,
        vault_id: int,
        path: str,
        action: str,
        requested_at: str,
        group_id: str,
        is_directory: bool,
        archive_version_id: str | None = None,
        restore_tier: str | None = None,
        restore_days: int | None = None,
        estimated_cost_eur: float | None = None,
        estimated_hours: float | None = None,
        origin: str = "manual",
        target_storage_class: str | None = None,
        colder_only: bool = False,
        whole_vault: bool = False,
        recovery_selection: Sequence[tuple[str, bool]] | None = None,
        admission_file_ids: Sequence[str] | None = None,
        admission_verification_mode: str | None = None,
    ) -> tuple[list[int], int, int]:
        """Admit one Job per eligible File into one Job group.

        A File has at most one active operation (the schema's partial unique
        index); a File that already has one is skipped, never queued twice.
        Per-action details go to their own tables: upload verification to
        ``job_uploads``, restore tier/days to ``job_restores``, the target
        class to ``job_storage_class_changes``, the restore estimate to the
        group's ``restore_requests``. Returns (job ids, bytes, eligible count).
        """
        # This lock is deliberately first: take the Vault row lock before
        # the candidate read and inserts.
        # Every manual upload/recovery/free-space admission therefore observes
        # one serialized Vault state.
        lock_vault(self.connection, vault_id)
        if origin not in {"manual", "automatic"}:
            raise ValueError("Unsupported Job origin")
        if action not in {"upload", "recover", "free-space", "rename", "storage-class"}:
            raise ValueError(f"Unsupported job action: {action}")
        if admission_verification_mode not in {None, "s3_checksum", "read_back"}:
            raise ValueError("Invalid admission verification mode")
        clauses = [
            "f.vault_id=%s",
            f"""NOT EXISTS (
                SELECT 1 FROM jobs open_job
                WHERE open_job.file_id=f.id
                  AND {open_job_sql("open_job")}
            )""",
        ]
        params: list[Any] = [vault_id]
        if admission_file_ids is not None:
            if action != "upload":
                raise ValueError("Bounded admission is only for uploads")
            clauses.append("f.id=ANY(%s::uuid[])")
            params.append([str(file_id) for file_id in admission_file_ids])
        if recovery_selection:
            if action != "recover":
                raise ValueError("Selections are only supported for recovery")
            scope, scope_params = self.recovery_selection_scope(recovery_selection)
            clauses.append(scope)
            params.extend(scope_params)
        elif whole_vault:
            pass
        elif is_directory:
            scope, scope_params = self.recovery_selection_scope([(path, True)])
            clauses.append(scope)
            params.extend(scope_params)
        else:
            clauses.append("f.path=%s")
            params.append(path)
        if archive_version_id and action != "upload":
            # Exact IDs pin the current snapshot; they cannot select history.
            clauses.append("f.current_version_id=%s")
            params.append(archive_version_id)
        candidates = self.connection.execute(
            f"""
            SELECT
                f.id AS file_id,
                f.path,
                f.local_presence,
                f.local_file_type,
                f.local_size,
                f.local_sha256,
                f.matched_version_id,
                f.held_version_id,
                f.current_version_id,
                cur.size AS cloud_size,
                cur.plaintext_sha256 AS version_sha256,
                cur.integrity,
                cur.availability,
                cur.storage_class
            FROM files f
            LEFT JOIN archive_versions cur ON cur.id = f.current_version_id
            WHERE {" AND ".join(clauses)}
            ORDER BY f.path
            """,
            params,
        ).fetchall()
        eligible = []
        remediation_job_ids: list[int] = []
        target_class = (target_storage_class or "").upper() or None
        group_path = "" if whole_vault or recovery_selection else path
        # Only files that ever had an Upload Remediation episode go to its
        # arbiter: one indexed read, nothing per file in the normal case.
        with_episode: set[str] = set()
        if action == "upload" and candidates:
            from . import upload_remediation
            with_episode = upload_remediation.episode_files(
                self.connection, [row["file_id"] for row in candidates])
        for row in candidates:
            allowed = self._queue_candidate_allowed(action, row)
            if allowed and str(row["file_id"]) in with_episode:
                handled, resumed = upload_remediation.intercept_upload(
                    self.connection, vault_id=vault_id, file_id=row["file_id"],
                    stamp=requested_at, automatic=origin == "automatic",
                    group_id=group_id, group_path=group_path,
                )
                if handled:
                    if resumed:
                        remediation_job_ids.append(int(resumed["job_id"]))
                        mark_path_dirty(self.connection, vault_id, row["path"])
                    allowed = False
            if allowed and action == "storage-class" and target_class:
                current = (row["storage_class"] or "STANDARD").upper()
                if current == target_class:
                    allowed = False
            if allowed:
                eligible.append(row)
        job_ids = list(remediation_job_ids)
        if not eligible:
            return job_ids, 0, len(remediation_job_ids)
        sizes = [
            int(
                (row["local_size"] if action == "upload" else row["cloud_size"])
                or 0
            )
            for row in eligible
        ]
        self.connection.execute(
            """
            INSERT INTO job_groups(id, vault_id, path, created_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (group_id, vault_id, group_path, requested_at),
        )
        # ON CONFLICT: a File that gained an active operation since the read
        # (one per File) is skipped, not failed.
        inserted = self.connection.execute(
            """
            INSERT INTO jobs(
                vault_id, file_id, archive_version_id, group_id, action,
                status, origin, total_bytes, requested_at, updated_at
            )
            SELECT %s, item.file_id, item.version_id, %s, %s,
                   'queued', %s, item.size, %s, %s
            FROM unnest(%s::uuid[], %s::uuid[], %s::bigint[], %s::int[])
                 AS item(file_id, version_id, size, ord)
            ORDER BY item.ord
            ON CONFLICT DO NOTHING
            RETURNING id, file_id
            """,
            (
                vault_id, group_id, action, origin, requested_at, requested_at,
                [str(row["file_id"]) for row in eligible],
                [
                    None if action == "upload" else row["current_version_id"]
                    for row in eligible
                ],
                sizes,
                list(range(len(eligible))),
            ),
        ).fetchall()
        by_file = {str(row["file_id"]): int(row["id"]) for row in inserted}
        admitted = [
            (by_file[str(row["file_id"])], row, size)
            for row, size in zip(eligible, sizes)
            if str(row["file_id"]) in by_file
        ]
        new_ids = [job_id for job_id, _row, _size in admitted]
        if action == "upload" and new_ids:
            self.connection.execute(
                """
                INSERT INTO job_uploads(job_id, verification_mode)
                SELECT job_id, %s FROM unnest(%s::bigint[]) AS job_id
                """,
                (
                    admission_verification_mode
                    or self._upload_verification_mode(vault_id),
                    new_ids,
                ),
            )
            mark_paths_dirty(
                self.connection, vault_id,
                [row["path"] for _job_id, row, _size in admitted],
            )
        restoring = [
            job_id for job_id, row, _size in admitted
            if restore_tier and restore_days and self._carries_restore(action, row)
        ]
        if restoring:
            self.connection.execute(
                """
                INSERT INTO job_restores(job_id, action, tier, days)
                SELECT job_id, %s, %s, %s FROM unnest(%s::bigint[]) AS job_id
                """,
                (action, restore_tier, int(restore_days), restoring),
            )
        if action == "storage-class" and target_class and new_ids:
            self.connection.execute(
                """
                INSERT INTO job_storage_class_changes(job_id, target_storage_class, colder_only)
                SELECT job_id, %s, %s FROM unnest(%s::bigint[]) AS job_id
                """,
                (target_class, bool(colder_only), new_ids),
            )
        if (
            action in {"recover", "storage-class"}
            and new_ids
            and (estimated_cost_eur is not None or estimated_hours is not None)
        ):
            self.connection.execute(
                """
                INSERT INTO restore_requests(group_id, estimated_cost_eur, estimated_hours)
                VALUES (%s, %s, %s)
                ON CONFLICT (group_id) DO UPDATE
                SET estimated_cost_eur=EXCLUDED.estimated_cost_eur,
                    estimated_hours=EXCLUDED.estimated_hours
                """,
                (group_id, estimated_cost_eur, estimated_hours),
            )
        job_ids.extend(new_ids)
        total_bytes = sum(size for _job_id, _row, size in admitted)
        return job_ids, total_bytes, len(eligible) + len(remediation_job_ids)


# -- Admission of a request: validate, choose the version, price, hold, queue ----

class AdmissionError(DomainError):
    """A request Job admission refuses; ``str()`` is the reason, in English."""


class InvalidAdmission(AdmissionError):
    """The request contradicts itself or names an unknown operation."""

    code = "invalid"


class AdmissionTargetNotFound(AdmissionError):
    """The Vault or the recoverable Archive Version asked for does not exist."""

    code = "not_found"


class AdmissionRefused(AdmissionError):
    """The request is well formed, but the Vault's state does not allow it now."""

    code = "conflict"


class LocalStorageUnavailable(AdmissionError):
    """The Source Volume of the Vault cannot take local work."""

    code = "unavailable"


# A Vault directory may mix GLACIER and DEEP_ARCHIVE versions, so one request
# tier must be valid for every class that needs a restore (no Expedited).
DIRECTORY_RESTORE_TIERS = ("Standard", "Bulk")


def resolve_directory_restore(
    tier: str | None, days: int | None
) -> tuple[str, int]:
    """Resolve the tier and days one directory recovery applies to every Job.

    The directory Cost Estimate and the queued Jobs share this so the dialog,
    the estimate and the actual restore agree (#532).
    """
    runtime = settings
    requested = (tier or "").strip()
    if requested:
        if requested not in DIRECTORY_RESTORE_TIERS:
            raise InvalidAdmission("api.admission.restore_tier")
        resolved_tier = requested
    else:
        resolved_tier = normalize_restore_tier(
            runtime.restore_tier, storage_class="DEEP_ARCHIVE"
        )
    resolved_days = int(days if days is not None else runtime.restore_days)
    return resolved_tier, resolved_days


# A version whose cloud restore is already requested or done costs nothing more
# to recover, so it never counts toward a Restore Approval (#534).
_RESTORE_ALREADY_REQUESTED = frozenset({"restoring", "available"})


def _is_high_impact(size_bytes: int, estimated_cost_eur: float, display: DisplayCurrency) -> bool:
    """The cost limit is compared with what the Owner reads: Display Currency, VAT included."""
    return is_high_impact_restore(
        size_bytes=size_bytes,
        estimated_cost_eur=display.shown(estimated_cost_eur),
        size_threshold_gib=settings.restore_high_impact_gib,
        cost_threshold_eur=settings.restore_high_impact_eur,
    )


def recovery_request_impact(
    rows: Iterable[Mapping[str, Any]],
    *,
    tier: str | None = None,
    days: int | None = None,
    prices: PriceList | None = None,
    display: DisplayCurrency = DisplayCurrency(),
) -> dict[str, Any]:
    """Price one whole recovery request and decide if it needs Restore Approval.

    ``rows`` carry ``bytes``, ``storage_class`` and ``restore_state`` (one per
    file or aggregated per class), optionally with their own ``restore_tier``
    and ``restore_days``. The thresholds apply to the request's total, so a
    folder of many small archived files is held like one large file (#533).
    The directory Cost Estimate and queueing share this so the dialog and the
    queued Jobs agree on ``high_impact``.

    Every row is priced once. ``archived`` and ``archived_hours`` describe all
    the rows of an archived class; the amounts, ``requires_restore`` and
    ``high_impact`` only those whose restore is not requested yet.
    """
    runtime = settings
    if prices is None:
        prices = list_prices(runtime.aws_region)
    size_bytes = 0
    cost = 0.0
    hours = 0.0
    priced = False
    archived = False
    archived_hours: float = 0
    for row in rows:
        storage_class = row.get("storage_class")
        if not storage_class_requires_restore(storage_class):
            continue
        estimate = estimate_restore_cost(
            prices,
            size_bytes=int(row.get("bytes") or 0),
            storage_class=str(storage_class),
            tier=str(row.get("restore_tier") or tier or runtime.restore_tier or "Bulk"),
            days=int(row.get("restore_days") or days or runtime.restore_days or 3),
        )
        archived = True
        archived_hours = max(archived_hours, estimate.estimated_hours or 0)
        if (row.get("restore_state") or "") in _RESTORE_ALREADY_REQUESTED:
            continue
        priced = True
        size_bytes += estimate.size_bytes
        cost += estimate.estimated_cost_eur
        hours = max(hours, float(estimate.estimated_hours or 0))
    return {
        "requires_restore": priced,
        "size_bytes": size_bytes,
        "estimated_cost_eur": cost,
        "estimated_hours": hours,
        "high_impact": priced and _is_high_impact(size_bytes, cost, display),
        "archived": archived,
        "archived_hours": archived_hours,
    }


def _price_current(
    version: Mapping[str, Any], *, restore_tier: str | None, restore_days: int | None,
    prices: PriceList | None,
) -> tuple[str, int, CostEstimate | None]:
    """Tier, days and Cost Estimate of recovering one file's Current.

    The Cost Estimate dialog and the queued Job share this. There is no
    estimate, and no price list is read, without ``prices``.
    """
    storage_class = str(version.get("storage_class") or "")
    days = int(restore_days if restore_days is not None else settings.restore_days)
    tier = normalize_restore_tier(
        restore_tier or settings.restore_tier, storage_class=storage_class,
    )
    if prices is None:
        return tier, days, None
    return tier, days, estimate_restore_cost(
        prices,
        size_bytes=int(version.get("size") or 0),
        storage_class=storage_class,
        tier=tier,
        days=days,
    )


def estimate_recovery(
    vault_id: int,
    *,
    path: str = "",
    is_directory: bool = False,
    selection: list[tuple[str, bool]] | None = None,
    archive_version_id: str | None = None,
    restore_tier: str | None = None,
    restore_days: int | None = None,
) -> dict[str, Any]:
    """The Cost Estimate of one recovery request, before it is queued."""
    selection = [
        (safe_relative_path(item).as_posix(), directory) for item, directory in selection
    ] if selection else None
    logical_path = "" if selection else safe_relative_path(path).as_posix()
    if is_directory or selection:
        # Current only: an explicit reference, never the latest available
        # version; its restore progress keeps a pending restore unpriced.
        scope_sql, scope_params = JobAdmission.recovery_selection_scope(
            selection or [(logical_path, True)], column="f.path",
        )
        with db() as connection:
            classes = connection.execute(
                f"""SELECT cur.storage_class, cur.restore_state, sum(cur.size) AS bytes
                FROM files f JOIN archive_versions cur ON cur.id=f.current_version_id
                WHERE f.vault_id=%s AND {scope_sql}
                  AND cur.integrity='verified' AND cur.availability='available'
                  AND NOT EXISTS (SELECT 1 FROM jobs pending WHERE pending.file_id=f.id
                      AND {open_job_sql("pending")})
                  AND coalesce(f.local_presence, 'missing')<>'present'
                GROUP BY cur.storage_class, cur.restore_state
                """,
                [vault_id, *scope_params],
            ).fetchall()
            display = display_currency.load(connection)
        tier, days = resolve_directory_restore(restore_tier, restore_days)
        # Only new cloud restores are charged; already-requested versions must
        # not inflate the selection's price or approval threshold (#534).
        impact = recovery_request_impact(classes, tier=tier, days=days, display=display)
        archived = impact["archived"]
        return {
            "path": logical_path,
            "archive_version_id": None,
            "requires_restore": archived,
            "restore_object_irreversible": archived,
            "high_impact": impact["high_impact"],
            "estimate": {
                "tier": tier,
                "days": days,
                "estimated_cost_eur": impact["estimated_cost_eur"],
                "estimated_hours": impact["archived_hours"],
            } if archived else None,
        }
    with db() as connection:
        versions = FileListing(connection).list_versions(vault_id, logical_path)
        display = display_currency.load(connection)
    selected = next((row for row in versions if row["recoverable"]), None)
    if selected is None:
        raise AdmissionTargetNotFound("api.admission.no_recoverable_version")
    if archive_version_id and archive_version_id != selected["id"]:
        raise AdmissionRefused("api.admission.snapshot_changed")
    requires_restore = storage_class_requires_restore(selected.get("storage_class"))
    tier, days, priced = _price_current(
        selected, restore_tier=restore_tier, restore_days=restore_days,
        prices=list_prices(settings.aws_region) if requires_restore else None,
    )
    estimate_payload = None
    high_impact = False
    if priced is not None:
        high_impact = (
            (selected.get("restore_state") or "") not in _RESTORE_ALREADY_REQUESTED
            and _is_high_impact(priced.size_bytes, priced.estimated_cost_eur, display)
        )
        estimate_payload = {
            "tier": priced.tier,
            "days": days,
            "estimated_cost_eur": priced.estimated_cost_eur,
            "estimated_hours": priced.estimated_hours,
            "pricing_note": str(
                priced.assumptions.get(
                    "disclaimer",
                    "Estimate from AWS list prices; not an AWS Billing quote.",
                )
            ),
            "region": priced.region,
            "pricing_effective_at": priced.pricing_effective_at,
            "assumptions": priced.assumptions,
            "restore_object_irreversible": True,
        }
    return {
        "path": logical_path,
        "archive_version_id": selected["id"],
        "storage_class": selected.get("storage_class"),
        "requires_restore": requires_restore,
        "restore_object_irreversible": requires_restore,
        "high_impact": high_impact,
        "estimate": estimate_payload,
    }


HIGH_IMPACT_RESTORE_HELD_MESSAGE = (
    "High-impact Glacier restore held for primary-owner approval; "
    "RestoreObject cannot be cancelled after AWS accepts it"
)


def _hold_high_impact_recovery(
    connection: Any, job_ids: list[int], group_id: str,
    prices: PriceList | None = None,
) -> dict[str, Any]:
    """Evaluate Restore Approval once, at queue time, for a whole group.

    Runs in the queueing transaction, so no worker can claim a Job before the
    group is either released as ``queued`` or held as ``pending_approval``.
    The worker never re-evaluates the thresholds (#534): one approval per
    ``group_id`` releases every Job.
    """
    rows = connection.execute(
        """
        SELECT av.storage_class, av.restore_state, r.tier AS restore_tier,
               r.days AS restore_days, sum(j.total_bytes) AS bytes
        FROM jobs j JOIN archive_versions av ON av.id=j.archive_version_id
        LEFT JOIN job_restores r ON r.job_id=j.id
        WHERE j.id=ANY(%s)
        GROUP BY av.storage_class, av.restore_state, r.tier, r.days
        """,
        (job_ids,),
    ).fetchall()
    impact = recovery_request_impact(rows, prices=prices, display=display_currency.load(connection))
    if not impact["requires_restore"]:
        return impact
    timestamp = _now_iso()
    # The request carries one Cost Estimate, which the group shows.
    recovery_approval.record_estimate(
        connection, group_id=group_id,
        estimated_cost_eur=impact["estimated_cost_eur"],
        estimated_hours=impact["estimated_hours"],
    )
    if impact["high_impact"]:
        hold_seconds = int(settings.restore_approval_hold_seconds)
        deadline = (
            datetime.now(timezone.utc) + timedelta(seconds=hold_seconds)
        ).isoformat()
        recovery_approval.hold(
            connection, group_id=group_id, job_ids=job_ids, deadline=deadline,
            message=HIGH_IMPACT_RESTORE_HELD_MESSAGE, now=timestamp,
        )
        notification_service.enqueue_recovery_approval_best_effort(connection, job_ids=job_ids)
    return impact


def require_local_release(connection: Any, vault_id: int, path: str) -> None:
    """Refuse a local release the gate does not confirm, naming the path (#681)."""
    blocking = local_release_blocking_paths(connection, vault_id)
    if blocking is None:
        raise AdmissionRefused("api.local_release_unconfirmed")
    blocked_by = blocking_path_for(path, blocking)
    if blocked_by is not None:
        raise AdmissionRefused("api.local_release_blocked_path", path=blocked_by)


def require_writable_destinations(connection: Any, source_root: str, job_ids: list[int]) -> None:
    """Refuse local work in a folder FrostVault may not write (#681).

    Checked when the request is queued, so a Recovery never asks S3 for a
    restore that its final step could not publish; the worker checks again.
    """
    rows = connection.execute(
        "SELECT DISTINCT f.path FROM jobs j JOIN files f ON f.id=j.file_id WHERE j.id=ANY(%s)",
        (job_ids,),
    ).fetchall()
    root = Path(source_root)
    folders = {
        write_access.nearest_existing_directory(root / parent / "entry", root)
        for parent in {posixpath.dirname(str(row["path"])) for row in rows}
    }
    for folder in sorted(folders):
        try:
            write_access.require_writable_directory(folder)
        except write_access.DestinationNotWritable as exc:
            raise AdmissionRefused(exc.message_key, **exc.message_params) from exc


def queue_jobs(
    path: str,
    action: str,
    vault_id: int,
    is_directory: bool = False,
    *,
    archive_version_id: str | None = None,
    restore_tier: str | None = None,
    restore_days: int | None = None,
    recovery_selection: list[tuple[str, bool]] | None = None,
) -> dict[str, Any]:
    """Admit one upload, Recovery or local release request as a group of Jobs."""
    if recovery_selection:
        recovery_selection = [(safe_relative_path(p).as_posix(), directory) for p, directory in recovery_selection]
        if action != "recover" or archive_version_id:
            raise InvalidAdmission("api.admission.invalid_recovery_selection")
        logical_path = ""
    else:
        logical_path = safe_relative_path(path).as_posix()
    if action not in {"upload", "recover", "free-space"}:
        raise InvalidAdmission("api.invalid_operation")
    with db() as connection:
        vault_row = connection.execute(
            "SELECT source_root, lifecycle FROM vaults WHERE id=%s",
            (vault_id,),
        ).fetchone()
    if vault_row is None:
        raise AdmissionTargetNotFound("api.vault_not_found")
    if protection_stop_service.local_work_suspended(vault_row):
        raise AdmissionRefused("api.vault_no_longer_protected")
    if vault_relocation_service.local_work_suspended(vault_row):
        raise AdmissionRefused("api.admission.reconnect_scan_pending")
    access = vault_local_access(vault_row["source_root"])
    if not access.local_operations_allowed:
        if access.volume_health:
            raise LocalStorageUnavailable("api.admission.local_storage_health", health=access.volume_health)
        raise LocalStorageUnavailable("api.admission.local_storage_unavailable")
    if archive_version_id and (action != "recover" or is_directory):
        raise InvalidAdmission("api.admission.version_single_file")
    group_id = uuid.uuid4().hex
    estimated_cost_eur = None
    estimated_hours = None
    resolved_tier = None
    resolved_days = None
    # One price list for the whole request: the pinned file and its approval.
    prices = None
    directory_recover = action == "recover" and (is_directory or bool(recovery_selection))
    if directory_recover:
        resolved_tier, resolved_days = resolve_directory_restore(
            restore_tier, restore_days
        )
    with db() as connection:
        if action == "free-space":
            require_local_release(connection, vault_id, logical_path)
        if action == "recover" and not is_directory and not recovery_selection:
            versions = FileListing(connection).list_versions(vault_id, logical_path)
            selectable = [row for row in versions if row["recoverable"]]
            if archive_version_id:
                selected = next(
                    (
                        row
                        for row in versions
                        if row["id"] == archive_version_id
                    ),
                    None,
                )
                if selected is None or not selectable or selected["id"] != selectable[0]["id"]:
                    raise AdmissionRefused("api.admission.version_not_recoverable")
            elif selectable:
                selected = selectable[0]
                archive_version_id = selected["id"]
            else:
                selected = None
            if selected is not None and storage_class_requires_restore(
                selected.get("storage_class")
            ):
                prices = list_prices(settings.aws_region)
                resolved_tier, resolved_days, estimate = _price_current(
                    selected, restore_tier=restore_tier, restore_days=restore_days,
                    prices=prices,
                )
                # What the Job records before its request is priced as a whole
                # has always been rounded; it stays when the restore is
                # already requested and the request adds no charge.
                estimated_cost_eur = round(estimate.estimated_cost_eur, 6)
                estimated_hours = estimate.estimated_hours
        job_ids, total_bytes, eligible_count = JobAdmission(connection).queue_jobs(
            vault_id=vault_id,
            path=logical_path,
            action=action,
            requested_at=_now_iso(),
            group_id=group_id,
            is_directory=is_directory,
            archive_version_id=archive_version_id,
            restore_tier=resolved_tier,
            restore_days=resolved_days,
            estimated_cost_eur=estimated_cost_eur,
            estimated_hours=estimated_hours,
            recovery_selection=recovery_selection,
        )
        if action in {"recover", "free-space"} and job_ids:
            require_writable_destinations(connection, vault_row["source_root"], job_ids)
        if directory_recover and not (
            job_ids
            and connection.execute(
                "SELECT 1 FROM job_restores WHERE job_id=ANY(%s) LIMIT 1",
                (job_ids,),
            ).fetchone()
        ):
            # Nothing queued needs a cloud restore; echo what was persisted.
            resolved_tier = resolved_days = None
        approval_required = False
        if action == "recover" and job_ids:
            impact = _hold_high_impact_recovery(connection, job_ids, group_id, prices)
            approval_required = bool(impact["high_impact"])
            if impact["requires_restore"]:
                estimated_cost_eur = impact["estimated_cost_eur"]
                estimated_hours = impact["estimated_hours"]
        if not eligible_count:
            raise AdmissionRefused("api.admission.none_eligible")
    if not job_ids:
        raise AdmissionRefused("api.admission.already_running")
    result = {
        "group_id": group_id,
        "job_ids": job_ids,
        "item_count": len(job_ids),
        "total_bytes": total_bytes,
        "archive_version_id": archive_version_id,
        "restore_tier": resolved_tier,
        "restore_days": resolved_days,
        "estimated_cost_eur": estimated_cost_eur,
        "estimated_hours": estimated_hours,
    }
    if action == "recover":
        result["approval_required"] = approval_required
    return result


def confirm_cloud_only_replacement(
    path: str, vault_id: int, actor: str
) -> dict[str, Any]:
    """Release held-back content and queue the upload that replaces the copy.

    The previous Archive Version was the only cloud copy; Current Snapshot
    deletes it only after the new upload is verified (#411, #363 D7).
    """
    logical_path = safe_relative_path(path).as_posix()
    with db() as connection:
        try:
            catalog_incident_service.confirm_cloud_only_replacement(
                connection,
                vault_id=vault_id,
                path=logical_path,
                actor=actor,
            )
        except catalog_incident_service.NoCloudOnlyConflict as exc:
            raise AdmissionRefused("api.admission.no_cloud_only_conflict") from exc
    return queue_jobs(logical_path, "upload", vault_id)
