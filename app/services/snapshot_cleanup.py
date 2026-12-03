"""Exact cleanup of what a verified keeper superseded (#591, ADR-0016/0024/0035).

Interface: ``cleanup(worker, job, keeper_id, client)`` after the keeper became
the file's verified Current and before the Job completes. It deletes from S3,
by exact VersionId, the superseded application writes of this Vault File and
then removes their Archive Version rows together with the completed proof.

Authority is a frozen batch (``cleanup_batches`` / ``cleanup_candidates``):

- candidates are the file's Archive Versions that are neither Current nor the
  replacement in progress and that a landed upload attempt of this file wrote
  (exact VersionId and token). Nothing is adopted by reading equal bytes, no
  batch is selected by time and nothing is rebuilt from Job history;
- the batch is committed once, with the keeper and the pinned target, before
  any DELETE; a resumed cleanup (another Job, after the original one was
  collected) reuses it unchanged and never sends again;
- every listing of the batch's keys must show only the keeper, frozen
  candidates and versions known not to be this file's (retained by a
  Retention Lock, or the exact versions the catalog names for other Vault
  Files: a Kept Cloud Key shared with a new file at that path, ADR-0057), and
  no Delete Marker: anything unknown stops the cleanup and nothing is deleted;
- each DELETE runs inside a transaction that holds the Job row, its lease
  (renewed), the Vault and the file's Current, after a fresh Source Volume/root
  check: cancellation, takeover, expiry, a root change or an invalid Vault stop
  the effect even after the keeper is committed. The DELETE is never inside a
  replayed DB unit; recording it is a separate DB-only unit;
- the final postcondition (the keeper is the only version of this file left
  at its key, the other frozen keys hold none of its versions) is checked
  before the rows are removed and the Job may complete. A keeper may live
  under the key of a previous path (a Kept Cloud Key, ADR-0057).

Without superseded versions and without ``keeper_id`` nothing is done. With a
keeper the postcondition is still checked: an unknown object at the keeper's
key blocks completion. With nothing to delete that check is one complete
listing of the keeper's key (#622).

No provider request here runs while an upload catalog permit is held: every
DB unit is entered and left around the listings and DELETEs, never across
them, so S3 latency never occupies a Vault's catalog slot (#622).

Retention Lock (#736, ADR-0050): in a Vault Bucket with a Governance Retention
Lock a frozen candidate may still be locked. It is not deleted (FrostVault has
no bypass) but handed over, by exact key and VersionId, to
``retained_versions`` with its RetainUntilDate: the estimate (``created_at``
plus the bucket default days) when it is still ahead, or the observed
retention when S3 refuses the DELETE (an hour later when S3 refuses to read
it, with a Problem, #749). Its candidate is recorded as handled in
the same fenced unit, so the batch completes, the Job never fails and the file
is not held for months; the background sweep deletes the version after that
date. Every listing check accepts the exact retained versions of its keys.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import psycopg
from botocore.exceptions import ClientError

from . import retention_lock, root_pins
from . import upload_provenance as provenance
from .database_retry import owned_connection
from .directory_aggregates import mark_file_id_dirty
from .s3 import delete_version, error_code
from .upload_provenance import UploadBlocked
from .worker_seam import CopyWorker


def _superseded(connection: Any, file_id: str) -> list[dict[str, Any]]:
    """The file's versions that are neither Current nor the replacement in progress."""
    return connection.execute(
        """SELECT av.id, av.object_key, av.provider_version_id, av.integrity,
                  av.created_at, av.size, av.storage_class,
                  COALESCE(av.upload_attempt_id, av.copy_attempt_id) AS producer_id,
                  COALESCE(a.outcome, ca.outcome) AS outcome,
                  COALESCE(a.landed_version_id, ca.landed_version_id) AS landed_version_id,
                  c.batch_id, c.deleted_at
           FROM archive_versions av
           JOIN files f ON f.id = av.file_id
           LEFT JOIN upload_attempts a ON a.id = av.upload_attempt_id
           LEFT JOIN copy_attempts ca ON ca.id = av.copy_attempt_id
           LEFT JOIN cleanup_candidates c ON c.archive_version_id = av.id
           WHERE av.file_id = %s
             AND av.id IS DISTINCT FROM f.current_version_id
             AND av.id IS DISTINCT FROM f.replacing_version_id
           ORDER BY av.object_key, av.provider_version_id""",
        (file_id,)).fetchall()


def _keeper(connection: Any, job: dict[str, Any], keeper_id: str, key: str) -> dict[str, Any]:
    """The keeper must be the file's verified, available Current at the pinned key.

    A Current that kept the key of one of the file's previous paths (a Kept
    Cloud Key, ADR-0057) is the keeper at that key: it moves only with a copy.
    """
    row = connection.execute(
        """SELECT av.id, av.object_key, av.provider_version_id,
                  av.object_key = %s OR EXISTS (
                      SELECT 1 FROM file_path_history h
                      WHERE h.file_id = f.id AND h.vault_id = f.vault_id
                        AND vault_key_prefix(f.vault_id) || h.path = av.object_key) AS keyed
           FROM files f JOIN archive_versions av ON av.id = f.current_version_id
           WHERE f.id = %s AND av.id = %s AND av.integrity = 'verified'
             AND av.availability = 'available' AND f.replacing_version_id IS NULL
           FOR SHARE OF f""",
        (key, job["file_id"], keeper_id)).fetchone()
    if row is None or not row["provider_version_id"]:
        raise UploadBlocked("keeper_missing")
    if not row.pop("keyed"):
        raise UploadBlocked("identity_changed")
    return dict(row)


def _others_at(connection: Any, job: dict[str, Any], keys: Any) -> set[tuple[str, str]]:
    """The exact versions other Vault Files of this Vault keep at ``keys``.

    One key may hold versions of two files: a Current under a Kept Cloud Key
    and a new file at that old path (ADR-0057). They are known, by exact key
    and VersionId, never this file's to delete and never an unknown write.
    The key of this file's Current is always included.
    """
    rows = connection.execute(
        """SELECT av.object_key, av.provider_version_id
           FROM archive_versions av JOIN files o ON o.id = av.file_id
           WHERE o.vault_id = %(vault)s AND av.file_id <> %(file)s
             AND av.provider_version_id IS NOT NULL
             AND av.object_key = ANY(%(keys)s::text[] || ARRAY(
                 SELECT cur.object_key FROM files f
                 JOIN archive_versions cur ON cur.id = f.current_version_id
                 WHERE f.id = %(file)s))""",
        {"vault": int(job["vault_id"]), "file": job["file_id"], "keys": sorted(keys)}).fetchall()
    return {(str(r["object_key"]), str(r["provider_version_id"])) for r in rows}


def _current_id(connection: Any, file_id: str) -> str | None:
    row = connection.execute(
        "SELECT current_version_id FROM files WHERE id=%s", (file_id,)).fetchone()
    return str(row["current_version_id"]) if row and row["current_version_id"] else None


# Whether ``cleanup(keeper_id=None)`` has anything to do, over a ``files f``
# row: an open batch, or a superseded version while a Current exists. The
# same decision ``cleanup`` takes from its own load, for callers (the upload's
# first unit) that read the file row anyway.
RESUME_NEEDED_SQL = """(EXISTS (SELECT 1 FROM cleanup_batches WHERE file_id = f.id)
                  OR (f.current_version_id IS NOT NULL AND EXISTS (
                      SELECT 1 FROM archive_versions av
                      WHERE av.file_id = f.id
                        AND av.id IS DISTINCT FROM f.current_version_id
                        AND av.id IS DISTINCT FROM f.replacing_version_id)))"""


def _require_candidate(row: dict[str, Any]) -> None:
    """Only a superseded application write of this file can be deleted."""
    if row["integrity"] == "mismatch":
        raise UploadBlocked("proof_mismatch")
    # A landed upload attempt or a landed server-side copy (#595) of this file.
    if (row["producer_id"] is None or row["outcome"] != "landed"
            or row["landed_version_id"] != row["provider_version_id"]
            or not row["provider_version_id"]):
        raise UploadBlocked("expected_evidence_missing")


def _require_pin(batch: dict[str, Any], pinned: dict[str, Any], vault: dict[str, Any]) -> None:
    frozen = (batch["provider"], batch["path_since"], batch["source_root"])
    live = (pinned["provider"], pinned["path_since"], pinned["source_root"])
    if frozen != live or not root_pins.same_root(batch["root_identity"], pinned["root_identity"], vault):
        raise UploadBlocked("identity_changed")


def _listing(client: Any, bucket: str, keys: set[str]) -> dict[str, dict[str, list[str]]]:
    """Two equal complete listings of every key, or the inventory is unconfirmed."""
    first = {key: provenance.inventory(client, bucket, key) for key in sorted(keys)}
    if first != {key: provenance.inventory(client, bucket, key) for key in sorted(keys)}:
        raise UploadBlocked("inventory_changed")
    return first


def _require_known(observed: dict[str, dict[str, list[str]]], allowed: set[tuple[str, str]],
                   keeper: tuple[str, str]) -> None:
    """Only the keeper, the frozen candidates and retained versions, no marker."""
    if any(value["markers"] for value in observed.values()):
        # Replacement has no Delete Marker consent.
        raise UploadBlocked("markers_present")
    if keeper[1] not in observed[keeper[0]]["versions"]:
        raise UploadBlocked("keeper_missing")
    for key, value in observed.items():
        if any((key, version) not in allowed for version in value["versions"]):
            raise UploadBlocked("inventory_changed")


def _require_sole(observed: dict[str, list[str]], keeper_version: str,
                  retained: set[str] = frozenset()) -> None:
    """The postcondition: the keeper is the only version at its key, no marker.

    ``retained``: the exact versions of that key a Retention Lock holds back
    (#736); they wait for their date and are not the keeper's concern.
    """
    if observed["markers"]:
        raise UploadBlocked("markers_present")
    if keeper_version not in observed["versions"]:
        raise UploadBlocked("keeper_missing")
    if [v for v in observed["versions"] if v not in retained] != [keeper_version]:
        raise UploadBlocked("inventory_changed")


def _held_at(held: set[tuple[str, str]], key: str) -> set[str]:
    return {version for object_key, version in held if object_key == key}


def require_sole_keeper(worker: CopyWorker, job: dict[str, Any], keeper: dict[str, Any], *,
                        client: Any, bucket: str) -> None:
    """Check the postcondition of a keeper that superseded nothing (#622).

    The publication unit that made ``keeper`` Current found no other version
    of the file and no open batch, so there is nothing to freeze or delete:
    one complete listing of the keeper's key must show the keeper alone. An
    unknown object there (an external writer, a send of another file that may
    have landed) still blocks completion, as in ``cleanup``.

    ``client`` may be None: a Job taken over after the publication skipped
    every step that opens one, so the listing opens its own, as ``cleanup``
    does (#628).
    """
    if keeper["object_key"] != worker.upload_key(job):
        raise UploadBlocked("identity_changed")
    if client is None:
        client = worker.s3_client()
    observed = provenance.inventory(client, bucket, keeper["object_key"])
    if (not observed["markers"] and keeper["provider_version_id"] in observed["versions"]
            and len(observed["versions"]) > 1):
        # Other versions at the key: only retained ones (#736) and exact
        # versions of other Vault Files (a Kept Cloud Key, ADR-0057) may stay.
        # Read only now, so an ordinary upload costs no extra catalog unit.
        def retained(catalog: Any) -> set[str]:
            key = keeper["object_key"]
            return _held_at(retention_lock.retained_at_keys(
                catalog.connection, int(job["vault_id"]), [key])
                | _others_at(catalog.connection, job, [key]), key)

        _require_sole(observed, keeper["provider_version_id"],
                      worker.catalog_unit(job, retained, shared=True))
        return
    _require_sole(observed, keeper["provider_version_id"])


def cleanup(worker: CopyWorker, job: dict[str, Any], keeper_id: str | None, client: Any) -> None:
    """Delete exactly what ``keeper_id`` superseded, then remove the rows with the proof.

    ``keeper_id=None`` resumes an open cleanup of the file's Current (a Job that
    did not produce the keeper itself) and does nothing when none is needed.
    """
    w = worker
    active = lambda: w.ensure_job_active(job["id"], "Snapshot cleanup stopped")
    provider = provenance.provider_identity(client) if client is not None else None
    key = w.upload_key(job)

    def load(catalog: Any) -> tuple[Any, ...]:
        connection = catalog.connection
        batch = connection.execute(
            "SELECT * FROM cleanup_batches WHERE file_id=%s", (job["file_id"],)).fetchone()
        # A published keeper is read in the same unit (#597): no second unit
        # only to find the row the publication just committed.
        keeper = _keeper(connection, job, str(keeper_id), key) if keeper_id is not None else None
        # The keeper is the file's Current by construction.
        current = str(keeper["id"]) if keeper is not None else _current_id(connection, job["file_id"])
        superseded = _superseded(connection, job["file_id"])
        # A Retention Lock (#736): the bucket default days and the versions
        # already held back at these keys.
        days = retention_lock.vault_lock_days(connection, int(job["vault_id"]))
        keys = {key} | {r["object_key"] for r in superseded}
        held = retention_lock.retained_at_keys(
            connection, int(job["vault_id"]), keys) if days else set()
        # Versions that stay at these keys and are not this file's: the
        # retained ones above and the exact versions of other Vault Files
        # (ADR-0057). Every listing check accepts them; none is a candidate.
        held |= _others_at(connection, job, keys)
        return (provenance.validated_pin(connection, job), provenance.validated_vault(connection, job),
                current, batch, superseded, keeper, days, held)

    pinned, vault, current, batch, superseded, keeper, days, held = w.catalog_unit(
        job, load, shared=True)
    if keeper_id is None:
        if batch is None and (not superseded or current is None):
            # Nothing to resume, or no Current to keep yet: the next verified
            # keeper's own cleanup decides (a proven mismatch then blocks it).
            return
        if current is None:
            raise UploadBlocked("keeper_missing")
        keeper_id = current
    if client is None:
        client = w.s3_client()
        provider = provenance.provider_identity(client)
    pinned = {**pinned, "provider": provider}
    if batch is not None:
        if str(batch["keeper_id"]) != str(keeper_id):
            # Another keeper's batch is still open: it is never re-pointed.
            raise UploadBlocked("target_superseded")
        _require_pin(batch, pinned, vault)
    if any(row["batch_id"] is None for row in superseded) and batch is not None:
        # Nothing joins a frozen batch.
        raise UploadBlocked("inventory_changed")
    for row in superseded:
        _require_candidate(row)
    if superseded or batch is not None:
        # Before the batch is frozen or anything is deleted. Each DELETE checks
        # the Source Volume/root again; listings alone are no effect.
        w.require_upload_source_identity(job)
    if keeper is None:
        def keeper_row(catalog: Any) -> dict[str, Any]:
            return _keeper(catalog.connection, job, str(keeper_id), key)

        keeper = w.catalog_unit(job, keeper_row, shared=True)
    keep = (keeper["object_key"], keeper["provider_version_id"])
    candidates = {(row["object_key"], row["provider_version_id"]): row for row in superseded}
    allowed = set(candidates) | {keep}
    keys = {keep[0]} | {object_key for object_key, _ in candidates}
    bucket = pinned["bucket"]
    if not candidates and batch is None:
        # Nothing to freeze or delete: the first and the final listing would
        # be the same check back to back. One listing is the postcondition.
        _require_sole(provenance.inventory(client, bucket, keep[0]), keep[1],
                      _held_at(held, keep[0]))
        return
    observed = _listing(client, bucket, keys)
    _require_known(observed, allowed | held, keep)

    if candidates and batch is None:
        def freeze(catalog: Any) -> dict[str, Any]:
            connection = catalog.connection
            _keeper(connection, job, str(keeper_id), key)
            if {(r["object_key"], r["provider_version_id"]) for r in _superseded(connection, job["file_id"])} != set(candidates):
                raise UploadBlocked("inventory_changed")
            frozen = connection.execute(
                """INSERT INTO cleanup_batches(vault_id, file_id, keeper_id, job_id, provider,
                                               path_since, source_root, root_identity)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                (job["vault_id"], job["file_id"], keeper_id, job["id"], provider,
                 pinned["path_since"], pinned["source_root"], pinned["root_identity"])).fetchone()
            connection.execute(
                """INSERT INTO cleanup_candidates(batch_id, file_id, archive_version_id)
                   SELECT %s, %s, unnest(%s::uuid[])""",
                (frozen["id"], job["file_id"], [str(r["id"]) for r in candidates.values()]))
            return frozen

        batch = w.catalog_unit(job, freeze)

    for (object_key, version), row in sorted(candidates.items()):
        if row["deleted_at"] is not None or version not in observed[object_key]["versions"]:
            continue
        active()
        w.require_upload_source_identity(job)
        w.validate_cloud_vault(job)
        current_listing = _listing(client, bucket, keys)
        _require_known(current_listing, allowed | held, keep)
        if version in current_listing[object_key]["versions"]:
            until, unreadable = _locked_until(w, job, pinned, batch, keep, client, row, days)
            if until is not None:
                _hand_over(w, job, batch, row, until, unreadable=unreadable)
                held.add((object_key, version))
                observed = current_listing
                continue
        _record_deleted(w, job, batch, [str(row["id"])])
        observed = current_listing
        observed[object_key] = {**observed[object_key],
                                "versions": [v for v in observed[object_key]["versions"] if v != version]}

    if candidates:
        active()
    final = _listing(client, bucket, keys)
    if any(value["markers"] for value in final.values()):
        raise UploadBlocked("markers_present")
    # What a Retention Lock holds back stays; nothing else may (#736).
    left = {object_key: [v for v in value["versions"] if (object_key, v) not in held]
            for object_key, value in final.items()}
    if left[keep[0]] != [keep[1]] or any(
            versions for object_key, versions in left.items() if object_key != keep[0]):
        raise UploadBlocked("inventory_changed")
    if batch is None:
        return
    w.require_upload_source_identity(job)

    def complete(catalog: Any) -> None:
        connection = catalog.connection
        _keeper(connection, job, str(keeper_id), key)
        live = connection.execute(
            "SELECT * FROM cleanup_batches WHERE id=%s AND keeper_id=%s FOR UPDATE",
            (batch["id"], keeper_id)).fetchone()
        if live is None:
            raise UploadBlocked("identity_changed")
        # The frozen versions are all absent from the complete final listing.
        connection.execute(
            "UPDATE cleanup_candidates SET deleted_at=now() WHERE batch_id=%s AND deleted_at IS NULL",
            (batch["id"],))
        connection.execute(
            """DELETE FROM archive_versions
               WHERE id IN (SELECT archive_version_id FROM cleanup_candidates WHERE batch_id=%s)""",
            (batch["id"],))
        connection.execute("DELETE FROM cleanup_batches WHERE id=%s", (batch["id"],))
        mark_file_id_dirty(connection, int(job["vault_id"]), str(job["file_id"]))

    w.catalog_unit(job, complete)


def _locked_until(w: CopyWorker, job: dict[str, Any], pinned: dict[str, Any], batch: dict[str, Any],
                  keep: tuple[str, str], client: Any, row: dict[str, Any],
                  days: int | None) -> tuple[datetime | None, bool]:
    """Delete one frozen candidate, or say until when a Retention Lock keeps it.

    Without a lock this is the exact DELETE. With one, a candidate whose
    estimated RetainUntilDate is still ahead is not sent at all; otherwise the
    DELETE is sent, and a refusal is explained by the version's observed
    retention (#736). A retention S3 refuses to read defers it an hour; the
    second value says so (#749). A refusal a Retention Lock does not explain
    propagates.
    """
    object_key, version = str(row["object_key"]), str(row["provider_version_id"])
    if not days:
        _delete_fenced(w, job, pinned, batch, keep, client, object_key, version)
        return None, False
    now = datetime.now(timezone.utc)
    until = retention_lock.locked_at(row["created_at"], days, now)
    if until is not None:
        return until, False
    try:
        _delete_fenced(w, job, pinned, batch, keep, client, object_key, version)
    except ClientError as exc:
        try:
            until = retention_lock.refused_until(
                client, bucket=pinned["bucket"], key=object_key, version_id=version,
                code=error_code(exc), now=now)
        except retention_lock.VersionGone:
            return None, False
        except retention_lock.RetentionUnreadable as unreadable:
            return unreadable.until, True
        except Exception:
            until = None
        if until is None:
            raise
    return until, False


def _hand_over(w: CopyWorker, job: dict[str, Any], batch: dict[str, Any], row: dict[str, Any],
               until: datetime, *, unreadable: bool = False) -> None:
    """Hand a locked candidate to ``retained_versions`` and record it handled (#736).

    ``unreadable``: S3 refused ``GetObjectRetention``; the Vault gets a Problem (#749).
    """
    def record(catalog: Any) -> None:
        connection = catalog.connection
        live = connection.execute(
            """SELECT 1 FROM cleanup_candidates
               WHERE batch_id=%s AND archive_version_id=%s AND deleted_at IS NULL""",
            (batch["id"], str(row["id"]))).fetchone()
        if live is None:
            return
        retention_lock.hand_over(
            connection, vault_id=int(job["vault_id"]), object_key=str(row["object_key"]),
            version_id=str(row["provider_version_id"]), size=int(row["size"] or 0),
            storage_class=row["storage_class"], retain_until=until)
        connection.execute(
            """UPDATE cleanup_candidates SET deleted_at=now()
               WHERE batch_id=%s AND archive_version_id=%s AND deleted_at IS NULL""",
            (batch["id"], str(row["id"])))
        if unreadable:
            retention_lock.report_unreadable(connection, int(job["vault_id"]))

    w.catalog_unit(job, record, shared=True)


def _delete_fenced(w: CopyWorker, job: dict[str, Any], pinned: dict[str, Any], batch: dict[str, Any],
                   keep: tuple[str, str], client: Any, object_key: str, version: str) -> None:
    """One exact DELETE while every fence is held; never replayed by a DB retry.

    The transaction locks the Vault (SHARE), the Job row and its lease (a
    conditional renewal that fails after cancellation, takeover or expiry) and
    the file's Current, so none of them can change before the DELETE returns.
    A failure to COMMIT afterwards (the transaction only renewed the lease)
    neither repeats the DELETE nor hides it: recording it is the next,
    separately fenced DB unit, and a later run finds the frozen version absent.
    """
    deleted = False
    try:
        with owned_connection(w.db()) as connection:
            deleted = _delete_holding_fences(w, connection, job, pinned, batch, keep, client,
                                             object_key, version)
    except psycopg.Error:
        if not deleted:
            raise


def _delete_holding_fences(w: CopyWorker, connection: Any, job: dict[str, Any], pinned: dict[str, Any],
                           batch: dict[str, Any], keep: tuple[str, str], client: Any,
                           object_key: str, version: str) -> bool:
    provenance.require_target(connection, job, pinned, shared=True)
    w.ensure_job_claim_owned_in_transaction(connection, job, "Snapshot cleanup claim lost")
    keeper_id = str(batch["keeper_id"])
    _keeper(connection, job, keeper_id, keep[0])
    grant = connection.execute(
        """SELECT 1 FROM cleanup_candidates c
           JOIN cleanup_batches b ON b.id = c.batch_id
           JOIN archive_versions av ON av.id = c.archive_version_id
           WHERE b.id=%s AND b.keeper_id=%s AND b.file_id=%s
             AND av.object_key=%s AND av.provider_version_id=%s""",
        (batch["id"], keeper_id, job["file_id"], object_key, version)).fetchone()
    if grant is None or (object_key, version) == keep:
        raise UploadBlocked("ambiguous_receipt")
    if w.job_cancelled(job["id"]):
        raise w.OperationCancelled("Snapshot cleanup stopped")
    delete_version(client, bucket=pinned["bucket"], object_key=object_key, version_id=version)
    return True


def _record_deleted(w: CopyWorker, job: dict[str, Any], batch: dict[str, Any], version_ids: list[str]) -> None:
    def record(catalog: Any) -> None:
        catalog.connection.execute(
            """UPDATE cleanup_candidates SET deleted_at=now()
               WHERE batch_id=%s AND archive_version_id = ANY(%s::uuid[]) AND deleted_at IS NULL""",
            (batch["id"], version_ids))

    w.catalog_unit(job, record, shared=True)
