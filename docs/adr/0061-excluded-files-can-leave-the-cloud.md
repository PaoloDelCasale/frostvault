# Excluded files can leave the cloud while they stay on the server

Status: accepted by the Owner on 2026-12-30. Builds on Delayed Cloud Deletion
(#428, #594) and on Excluded Folders
([ADR-0044](0044-excluded-folders-are-not-observed.md)). Every other deletion
still covers Cloud-only files alone.

## Context

A folder uploaded by mistake (a cache, a build folder, temporary exports) can be
excluded, but its copies stay in the cloud and keep costing. «Delete from cloud»
takes only files with no Local Copy, so the only way to get the space back was to
move the folder out of the Vault, remove the rule, wait for a scan, delete, and
move the folder back.

## Decision

- **A separate request, on the Owner's word.** Excluding still deletes nothing.
  The exclusion dialog offers «Also delete the copies in the cloud», off by
  default, and the menu of an excluded file or folder offers the same later. The
  rule is saved first; the deletion has its own preview and confirmation (Vault
  name, fresh authentication). Closing it leaves only the exclusion.
- **Only excluded files still on the server.** A member is excluded by the
  Vault's current upload rules, its Local Copy is a regular file on disk now, and
  its Current is exact and verified. An Excluded Folder is not observed, so the
  disk decides, not the catalog. A Cloud-only file in the same folder may be the
  only copy of its content: it is counted as skipped and left to «Delete from
  cloud».
- **Named files and folders only**, never a whole list view or Vault.
- **24 hours, cancellable** (seven days until 0.29.0; see below), with Minimum
  Storage Duration and Retention Lock shown and applied as in every other
  deletion.
- **Checked again one by one.** At execution a file no longer on the server, or no
  longer excluded, is skipped alone and keeps its cloud copy; the others proceed,
  as in an automatic group (ADR-0048). A folder with a busy cache would otherwise
  never be deleted. Problems of the whole Vault still cancel everything.
- **Including again withdraws it.** Changing the rules cancels at once the pending
  deletion of the files that are included again: they are wanted in the cloud,
  and a waiting deletion would hold back their next upload.
- **Observing the file does not withdraw it.** A present Local Copy is what this
  request expects, unlike in the others, where a reappearance revokes it. Changed
  content does not either: the request names the exact cloud version.
- **The schema says so too.** `cloud_purge_requests.excluded_files` (migration
  0025) marks the request; `cleanup_batches_guard` still refuses a grant for a
  file with a Local Copy in any other request, and requires one in this.

## Why 24 hours and not seven days

Changed by the Owner on 2026-12-30. Seven days protect the only copy of a file;
here the file stays on the server, and a mistake is undone by including it
again and uploading it. A day is enough to notice the wrong folder, and the space
comes back the next day. The delay is fixed, not a setting. A request made while
it was seven days keeps the date it was given.

Rejected: no delay, since a deletion could no longer be cancelled; a choice in
each dialog, one more decision for little gain.

## Consequences

After the deletion the file has a single copy, on the server, and shows as
Excluded. Its content on the server may differ from what the cloud held: only
presence is checked, not equality, since the Owner chose not to protect it.
Including it again uploads it from scratch.

## Considered options

- Deleting as part of excluding: one mistaken rule would remove a backup.
- Covering the Cloud-only files of the folder too: it would destroy the only copy
  of files the Owner may not remember are gone from the server.
- Hashing every file again before deleting: reads the whole folder from disk to
  protect content the Owner excluded.
