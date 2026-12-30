# A full scan costs what changed, and overlaps what does not depend on order

Status: accepted by the Owner on 2026-12-30 (issue #930). Amends
[ADR-0027](0027-watcher-start-is-paired-with-a-scan.md) and
[ADR-0053](0053-native-observer-in-a-child-process.md).

## Context

After a restart a Vault of 142,000 files and 10,900 folders was checked in
about seven minutes, though nothing had changed: 126 s to register the watches,
189 s to read the folders, 93 s to list the cloud. Every scan marked every
folder to be computed again and rewrote every rollup, sent one statement per
file and one per version, and did one step after the other.

## Decision

- **Every row is still stamped, only a change marks its folders.** A full scan
  stamps each file and version it sees, as before: the transition to `missing`
  reads that stamp and feeds the automatic cleanups. A folder is computed again
  only for a file whose observation changed.
- **One rebuild per scan stays, as a net.** It corrects a mark some writer
  forgot. It is computed before the Vault row is locked and writes only the
  rows that differ. If another request was committed in the meantime it writes
  nothing and leaves the work to the next flush.
- **A large Vault registers with up to four observers.** From 3,000 folders on,
  the heaviest folders are opened until the subtrees divide into two or three
  groups of similar size; one more observer watches the opened folders without
  recursion. The disk decides what is registered, the catalog only how heavy it
  is. After the barrier the opened folders are listed once more, so one created
  meanwhile goes through the usual handoff.
- **The division never takes the last inotify instances.** Their number is
  limited for each user over the whole server
  (`fs.inotify.max_user_instances`, often 128). Eight are left free; with fewer
  the Vault registers with one observer, as it does after a refused division.
- **The cloud listing is read while the watches register.** The scan itself
  still starts after the barrier (ADR-0027) and applies the listing where it
  always did, after the folders. What the listing proves is dated when its
  reading began:
  - a version created since is never marked missing. S3 lists are strongly
    consistent, so one written before is in the listing;
  - a version observed since (audited, moved to another class) keeps that
    observation, for its presence and its class separately;
  - it serves one scan. Older than fifteen minutes, of another bucket, or
    failed, it is read again and the scan reports what is wrong as before.
  - every Vault wants its listing at a start, while S3 is probed once for the
    whole installation: a listing that finds the probe running waits for its
    answer, two minutes at most, instead of failing (#933). A refusal still
    fails at once.

## Considered and rejected

- **Skipping the stamp of unchanged rows**: fewer writes, but `missing` would
  need another proof, for the transition where a mistake costs the most.
- **Dropping the rebuild that ends a scan**: a forgotten mark would then stay
  wrong until the file changes again.
- **Applying the listing before the folders are read**: nothing to gain, and
  the catalog would briefly hold a new cloud state against an old local one.

## Consequences

- A second scan that finds nothing changed adds no dirty mark and writes no
  rollup; its statements grow with its batches.
- During the registration of a large Vault there are up to four observer
  processes of about 20 MB, and twice as many during a handoff.
