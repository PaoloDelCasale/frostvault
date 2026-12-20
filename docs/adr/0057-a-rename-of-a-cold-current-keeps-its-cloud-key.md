# A rename of a cold Current keeps its cloud key

Status: accepted by the Owner on 2026-12-03 (issue #877). Amends the rename
copy of #595 ([ADR-0035](0035-database-rebuilt-from-scratch.md)); the
catalogless emergency recovery of [ADR-0018](0018-plaintext-vaults.md) gains
one documented exception.

## Context

A confirmed rename moves the Vault File to its new path in the catalog, then a
`rename` Job copies its verified Current, server side, to the key of the new
path and removes the old key's version by exact VersionId. A copy needs a
readable source. When a bucket lifecycle rule has moved the Current to GLACIER
or DEEP_ARCHIVE, it is not readable until restored, and the Job failed with
"restore it explicitly, then retry the rename".

Applications such as Immich rename files on their own and continuously
(storage templates, metadata edits). Failed rename Jobs accumulated although
every one of those files was protected: its verified Current was intact under
the old key. The only way out offered was a paid restore (up to 48 hours for
DEEP_ARCHIVE), file by file, just to move a key; the copy would also start a
new minimum storage duration and leave the old version, still inside its own,
to an exact cleanup.

## Decision

- **The rename Job still reads the exact Current.** It HEADs the verified
  Current by key and VersionId, as before. When the object is in a cold class
  (`storage_class_requires_restore`: GLACIER, DEEP_ARCHIVE) and no restored
  copy is available, the Job **completes** with "Cloud key kept: the Current is
  in {storage_class}" (`job.rename_key_kept`). No restore is requested, no copy
  attempt is opened, no Problem is raised; an upload-reconciliation Problem of
  the file is cleared, as on a successful rename. A warm Current, or a cold one
  whose restore is already available, is copied to the new key as before.
- **Kept Cloud Key.** The file's Current then lives under the key of one of its
  previous paths. It stays the file's verified Current: recovery, downloads,
  deletions, cleanups and audits address it by its exact catalog key and
  VersionId, never by a key built from the current path. The exact cleanup
  accepts a keeper under the key of a path in the file's Path History.
- **No automatic key move.** The key moves only with a copy that happens
  anyway: a storage-class change of such a Current, manual or a Vault move
  (`colder_only`), copies it straight to the key of the **current** path in
  the target class, in one copy, and the superseded version is removed by exact
  VersionId. The copy rules are unchanged: a manual change may warm the file
  through one explicit restore of the exact source; a Vault move never
  restores. A change to the class the Current already has is no change: a
  storage-class Job never moves a key on its own. Migration
  `0020_kept_cloud_key_copies` lets a storage-class copy attempt target the key
  of the frozen path besides its own key (a rename still must change the key).
  A changed content upload already goes to the key of the current path.
- **Two files may share a key.** A new, different file that later appears at
  the earlier path uploads to that same key, as another S3 version. Every
  listing check of an upload or cleanup accepts, besides its own versions and
  versions a Retention Lock holds back, the exact versions (key + VersionId)
  the catalog names for other Vault Files of the Vault. Nothing is deleted on
  their behalf, nothing supersedes them in the catalog, and they block no one:
  both files end protected, each by its own exact VersionId. An unknown version
  (one the catalog names for no file) still blocks as before.
- **Job history stays.** The rename Jobs that failed before this decision are
  not rewritten; a later rename or storage-class change of those files follows
  the rules above.

## Trade-off

A catalogless emergency recovery (any S3 tool on `vaults/<uuid>/<path>` or the
root of a Vault Bucket) finds such a file under its **earlier name** until its
key moves. When another file later took that name, the renamed file is an older
VersionId of the key, which `aws s3 cp --recursive` skips; `list-object-versions`
shows it. The Recovery Kit and the user documentation say so. Recovery through
FrostVault, with the catalog, is unaffected.

A Current under a key that another file has since written is a noncurrent
version in S3: the Vault's lifecycle transitions (which apply to current
versions only) no longer move it to a colder class. No lifecycle rule expires
noncurrent versions, so it stays protected; only its class stops following the
Storage Plan until its key moves.

## Rejected alternatives

- **Implicit restore.** Restoring every renamed cold file costs retrieval fees
  and up to 48 hours per file, and the copy restarts the minimum storage
  duration. A restore stays an explicit Owner decision.
- **Skipping the Job from the catalog's class.** The catalog's storage class
  can lag a lifecycle transition (or a restore). Only the HEAD of the exact
  VersionId decides; the Job is queued and reads it.
- **An automatic key move after the minimum storage duration** (Bulk restore,
  then copy). Possible later, as an opt-in; left to a follow-up issue.

## Amendment: kept keys are shown, never moved (#880, 2026-12-20)

The follow-up weighed moving Kept Cloud Keys after the Minimum Storage
Duration, automatically (opt-in, Bulk restore, copy, exact cleanup) or by an
explicit Owner action. Neither is built. On the Owner's installation, a month
after this decision, 5 of about 225,000 cold Immich files had a kept key
(24 MB). Moving them would add FrostVault's first restore made without a
recovery request, which has no Restore Approval, and a new minimum storage
period for each copy. All that would only help the emergency route without a
catalog, and the metadata backup already names every key and VersionId.

What changes is visibility:
- a file's details name the earlier path whose key holds its Current;
- the Recovery Kit section counts kept keys per Vault, beside its text on the
  route without a catalog, and links to those files.

A key still moves only with a copy that happens anyway: changed content, or a
storage-class change.
