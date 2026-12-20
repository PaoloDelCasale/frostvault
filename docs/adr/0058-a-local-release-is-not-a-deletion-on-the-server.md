# A Local Release is not a deletion on the server

Status: accepted by the Owner on 2026-12-20 (issue #893). Amends the Cloud
Duplicate candidates of [ADR-0048](0048-automatic-duplicate-cleanup.md) and
the candidates of Mirror Cleanup ([ADR-0052](0052-mirror-cleanup.md)).

## Context

«Free local space» (a `free-space` Job, manual or from the Vault's automatic
rule) unlinks a Local Copy after re-checking its verified cloud content. The
catalog then recorded the file exactly as one the user or an application
deleted: Local Copy missing, last sighting before the release. Only the Job
row said otherwise, and it is collected after 30 days; a manual release wrote
no audit event.

Both automatic cleanups read "missing" as "gone from the server":

- Automatic Duplicate Cleanup took a freed file as a Cloud Duplicate whenever
  identical content was protected at another path, and deleted its only
  version. The content survived elsewhere, but the path the Owner chose to
  keep in the cloud could no longer be recovered (Recover reads only the
  file's own Current).
- Mirror Cleanup took every freed file in its scope and deleted the only
  cloud copy of its content.

A Local Release is the opposite of a deletion: the Owner asked to keep the
file only in the cloud.

## Decision

- **Durable record.** The catalog records on the file that its Local Copy was
  released by FrostVault, and when (migration 0021). Every release sets it:
  the manual and automatic `free-space` Job and its reconciliation after a
  restart. It ends whenever a Local Copy is observed at the file again:
  recovery, a copy put back by hand, a replacement during the release, or an
  inferred rename that moves the file onto a present Local Copy. A scan or the
  watcher seeing the path still absent does not end it.
- **Never a cleanup candidate.** A released file is not a Cloud Duplicate,
  and Mirror Cleanup never schedules it. The manual «Only Cloud Duplicates»
  filter therefore excludes it too; with the filter off it remains selectable
  as Cloud-only, and the preview counts released files apart. Explicit
  deletions (manual cloud deletion, Stop Protection's cloud deletion, Vault
  Deletion) are unchanged.
- **Already scheduled automatic deletions.** At execution, a released member
  of an automatic group is skipped alone and recorded, like a member that
  reappeared; manual groups stay all-or-nothing.
- **Backfill.** The migration marks the files absent today whose latest
  completed `free-space` Job targeted their current version. Older releases
  left no trace and stay indistinguishable from deletions.
- **Visibility.** The file keeps the Cloud-only state; its details say when
  FrostVault freed it and that automatic cleanups do not delete it, and both
  cleanup panels state the exclusion.

Rejected: recovering a purged duplicate's path from the kept identical file
(a new cross-file recovery that leaves Mirror Cleanup unsafe), and warnings
only (the silent loss of a path stays).

## Consequences

"Free local space" means "keep it in the cloud" under every setting, so the
automatic release's promise that cloud copies stay recoverable holds with
either cleanup on. A file released and later removed by its producing tool
(a rotated dump in a Vault with both the automatic release and Mirror Cleanup
on) is never removed automatically: the tool cannot delete a file that is no
longer on disk, so the Owner deletes such files from the cloud by hand.
