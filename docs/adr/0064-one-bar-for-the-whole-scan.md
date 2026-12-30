# One bar for the whole scan

Status: accepted by the Owner on 2026-12-30 (issue #930).

## Context

A full scan showed three phases, each with its own progress. Registering the
watches, which comes first after a restart, was not shown at all, and listing
the cloud was a phase with no number. The Owner could not tell how far the scan
was, nor whether it was still going on.

## Decision

- **One bar, divided into the steps of the scan**: registration of the watches,
  folders, fingerprints when there are any to read, cloud, closing. It covers
  every scan, whatever started it, and exists from the first watch to the end.
- **Each step is as wide as the time it took in the Vault's previous scan.**
  Those seconds are kept in `vault_scan_durations`, one row for the scans that
  follow a registration and one for the others. Only a scan that succeeded
  leaves them.
- **Fingerprints are the exception.** Their work depends on what changed, so
  their share is estimated from the files and bytes to read, once they are
  counted.
- **The bar never goes back.** A step starts where the one before it ended, and
  what is left of the bar is divided again among the steps to come. A scan with
  much to read slows down; it does not jump. While it runs it stops at 99%.
- **No invented percentage.** Without a previous scan, or in a step whose total
  is unknown, the bar only says that something is running. A Reconnect runs its
  steps in another order and has no percentage.
- **The registration is counted from outside.** The observer adds its watches in
  one call that reports nothing. The number of watches held by its process is
  in `/proc/<pid>/fdinfo`, read only when somebody looks at the page. Where it
  cannot be read, that step has no total.
- **While fingerprints are read, the Vault's Expected Finish stays the one
  estimate.** The bar adds no second one.

The state is in memory and belongs to the process, like the rest of the runtime
status. A scan that fails, or is superseded, removes the bar.

## Considered and rejected

- **Fixed shares for every Vault**: wrong for most. The registration is a third
  of the time for a Vault of many folders on a fast disk, and nothing for a
  periodic scan.
- **One bar for each step**: each one is exact, but none tells how much is left.
- **Registering folder by folder to count them**: slower than one recursive
  call, in the step the same issue made shorter.

## Consequences

- The first scan after this version has no percentage: there are no durations
  yet.
- A scan much slower than the previous one makes the bar slow, not wrong.
- The page of a Vault and the Overview refresh every ten seconds while a scan
  runs. They read no more from the catalog than before.
