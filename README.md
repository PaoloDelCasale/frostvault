<h1 align="center"><img src="docs/images/logo.svg" width="88" height="88" alt="FrostVault logo"><br>FrostVault</h1>

<div align="center">

**Self-hosted cold storage for your server's files.**

FrostVault watches your folders, archives them to Amazon S3, proves every upload
with SHA-256, frees local space only when it is safe, and recovers the exact bytes.

[![CI](https://github.com/PaoloDelCasale/frostvault/actions/workflows/migrations.yml/badge.svg)](https://github.com/PaoloDelCasale/frostvault/actions/workflows/migrations.yml)
[![Latest release](https://img.shields.io/github/v/release/PaoloDelCasale/frostvault?sort=semver)](https://github.com/PaoloDelCasale/frostvault/releases/latest)
[![Container image](https://img.shields.io/badge/ghcr.io-frostvault-2496ED?logo=docker&logoColor=white)](https://github.com/PaoloDelCasale/frostvault/pkgs/container/frostvault)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)](#compatibility)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](#compatibility)

[Features](#features) ·
[Screenshots](#screenshots) ·
[Installation](#installation) ·
[Configuration](#configuration) ·
[How it works](#how-it-works) ·
[Compatibility](#compatibility) ·
[Troubleshooting](#troubleshooting) ·
[Documentation](#documentation)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img alt="FrostVault Overview: protection status, sizes and estimated monthly cost of every Vault" src="docs/images/overview-light.png" width="100%">
</picture>

</div>

S3 Glacier Deep Archive costs about a dollar per terabyte per month, which makes
it ideal for photo libraries, documents and server backups that almost never
change. Using it safely is the hard part: knowing what is really in the cloud,
deciding when a local copy can be deleted, and getting the right bytes back months
later.

FrostVault is a small web application you run next to your files (a NAS, an
Unraid server, any Linux box with Docker). It keeps a catalog of every file in
your **Vaults**, uploads new and changed files on its own, and shows a clear
protection state for each one. **Nothing is called *Protected* until FrostVault
has proved that the exact content is in S3, and nothing is deleted on the server
until that proof is checked again.**

It is a personal archive: one Owner, no accounts to manage, no client-side
encryption to lose keys for. Your files keep their names and bytes in your own
AWS account, readable by any S3 tool even without FrostVault.

## Features

### Automatic, verified protection

- Real-time folder watching with a stability window, so files are uploaded once
  they stop changing, plus a periodic full scan as a safety net.
- Every upload is proved with an S3 SHA-256 checksum of the exact object version,
  or an optional full read-back. A failed or ambiguous upload never replaces the
  last good copy.
- Clear per-file [protection states](#protection-states), counted on every folder.
- Exclusion and inclusion rules per Vault, with fixed noise exclusions
  (`.DS_Store`, `Thumbs.db`, `*.lock`, …) and a rule tester.

### Cost-aware cloud storage

- A dedicated, private, versioned S3 bucket for each Vault, created and checked
  by FrostVault.
- Storage plans per Vault, from *Always accessible* to *Tiered archive*
  (Standard-IA → Glacier Instant Retrieval → Deep Archive), and on-demand moves
  of a whole Vault to a colder class.
- Monthly cost estimates from AWS list prices, sizes measured by CloudWatch and the
  real billed cost from the AWS billing export, side by side.
- Minimum storage duration tracking, so you see what an early deletion still costs.

### Safe local space and recovery

- Free local space by hand or automatically after 3 months to 2 years, only for
  files whose cloud copy is verified; the local file is hashed again just before
  removal.
- Recover single files or whole folders. Cold recoveries show an estimate first,
  use the economical Bulk tier by default, and large ones wait for your approval.
- Conflict protection: if different content appears where a cloud-only file used
  to be, nothing is overwritten until you decide.

### Built for unattended operation

- Optional S3 Object Lock (Governance mode) per Vault against stolen keys and
  ransomware: FrostVault itself cannot delete a locked version early.
- Cloud deletion always waits seven days and can be cancelled; optional Mirror
  Cleanup for data that is already a backup.
- Encrypted metadata backups to a separate System Bucket and a **Recovery Kit**
  to rebuild everything on a new server.
- Notification center with optional email alerts and a weekly summary.
- Single sign-on with OIDC (for example Pocket ID), an emergency password limited
  to your LAN, responsive UI in English and Italian, light and dark themes.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/file-browser.png" alt="File browser with protection states and a selection offering Recover and Free space now"><br><sub><b>File browser.</b> Protection state per file and folder, filters, search, bulk actions.</sub></td>
    <td width="50%"><img src="docs/images/recover.png" alt="Recover dialog for three Deep Archive files with cost and time estimate"><br><sub><b>Recovery.</b> Cold copies come back with an estimate, the return path and a choice of speed.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/storage-plan.png" alt="Vault storage plan options and catalog cost estimate per storage class"><br><sub><b>Storage plans.</b> One plan per Vault, explained in plain language, with cost per class.</sub></td>
    <td width="50%"><img src="docs/images/file-details.png" alt="File details panel in dark mode showing verification date, cloud class and recovery time"><br><sub><b>File details.</b> When it was verified, which class it is in and how fast it comes back.</sub></td>
  </tr>
</table>

## Installation

| Requirement | Notes |
| --- | --- |
| Docker Engine with Compose v2 | The image is published on the GitHub Container Registry; nothing is built locally |
| PostgreSQL 16 | The only supported database; FrostVault needs one empty database |
| AWS account | One IAM user with the FrostVault buckets policy; FrostVault creates its own buckets |
| HTTPS reverse proxy or Tailscale | For anything beyond localhost; the app is published on `127.0.0.1` only |

### Docker Compose

1. **Get the Compose files** and create your configuration:

   ```bash
   git clone https://github.com/PaoloDelCasale/frostvault.git
   cd frostvault
   cp .env.example .env
   ```

2. **Prepare the data directory** with the identity the container runs as. The
   image runs directly as the numeric `PUID:PGID` (default `99:100`, the Unraid
   `nobody:users`) and never creates an account at runtime, so the directory must
   exist with the right owner before the first start. See
   [Compose identity and fresh host data directory](docs/deployment.md#compose-identity-and-fresh-host-data-directory).

   ```bash
   PUID=99
   PGID=100
   mkdir -p ./data
   sudo chown "${PUID}:${PGID}" ./data
   sudo chmod 0750 ./data
   ```

3. **Create the database** (as a PostgreSQL administrator):

   ```sql
   CREATE USER frostvault WITH PASSWORD 'A-LONG-PASSWORD';
   CREATE DATABASE frostvault OWNER frostvault;
   ```

4. **Create an IAM user** with the
   [FrostVault buckets policy](infra/terraform/archive-bucket/iam/frostvault-buckets-policy.json).
   FrostVault creates its own buckets (`frostvault-*`); you do not create one.

5. **Fill in `.env`** following [Configuration](#configuration). Values
   containing `REPLACE` are placeholders.

6. **Start it.** An empty database is initialized on first start.

   ```bash
   docker compose pull
   docker compose up -d
   docker compose logs -f frostvault
   ```

### First run

1. Open port `8080` through your reverse proxy or an SSH tunnel and sign in with
   the emergency password or OIDC.
2. Create your first Vault: keep the default empty folder or adopt an existing
   directory in place, without moving or rewriting anything.
3. Download the **Recovery Kit** from **System** and keep it outside the server.
4. Before archiving terabytes, run the
   [recommended first smoke test](docs/deployment.md#recommended-first-smoke-test)
   on a folder with two unimportant files.

### Behind Traefik with OIDC

Use [`compose.traefik.yaml`](compose.traefik.yaml): FrostVault stays on a private
Docker network with no host ports, and Traefik terminates TLS.

1. Set `COOKIE_SECURE=true`, `ALLOWED_HOSTS` (the public hostname),
   `TRUSTED_PROXIES` and `FORWARDED_ALLOW_IPS` (both the narrow IPs of your proxy,
   never `*` or a whole network).
2. Set `OIDC_ENABLED=true`, `OIDC_ISSUER`, `OIDC_CLIENT_ID` and
   `OIDC_CLIENT_SECRET`, and register `https://<public-host>/auth/oidc/callback`
   at your provider.
3. Start it with `docker compose -f compose.traefik.yaml up -d`, then follow
   [Verify before relying on sign-in](docs/traefik.md#verify-before-relying-on-sign-in).

With `COOKIE_SECURE=true` the app refuses to start without `ALLOWED_HOSTS` and
`TRUSTED_PROXIES`; the Traefik template also requires `FORWARDED_ALLOW_IPS`.
The full topology is in the [Traefik guide](docs/traefik.md).

### Updating

```bash
docker compose pull
docker compose up -d
```

On every start FrostVault checks the database before any write: a database from
an earlier v0.6+ release is upgraded in place, and any other is refused. Images
are tagged `latest`, `X.Y.Z`, `X.Y` and `sha-<commit>`; pin `X.Y` in your Compose
file to receive only patch releases. Read the
[release notes](https://github.com/PaoloDelCasale/frostvault/releases) before a
minor upgrade.

## Configuration

All configuration lives in the environment and takes effect on restart; there is
no settings page to drift from it. Start from [`.env.example`](.env.example).

| Area | Variables | Notes |
| --- | --- | --- |
| Folders | `SOURCES_ROOT`, `PUID`, `PGID` | Host folder mounted at `/sources`; the identity the container runs as |
| Database | `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` | `PGHOST=host.docker.internal` when PostgreSQL runs on the host |
| AWS | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` | The region of every new Vault Bucket |
| Sign-in | `OIDC_*`, `BOOTSTRAP_ADMIN_*`, `BREAK_GLASS_ALLOWED_CIDRS` | Emergency password of at least 12 characters, accepted only from loopback and the listed LANs |
| Network | `APP_PORT`, `COOKIE_SECURE`, `ALLOWED_HOSTS`, `TRUSTED_PROXIES`, `FORWARDED_ALLOW_IPS` | Required behind HTTPS; see [Behind Traefik](#behind-traefik-with-oidc) |
| Backups | `ARCHIVE_MASTER_KEY`, `METADATA_BACKUP_*` | The command to generate the key is in `.env.example`; keep a copy outside the server |
| Email | `SMTP_*`, `APP_PUBLIC_URL`, `TZ` | Optional alerts and weekly summary |
| Performance | `OPERATION_CONCURRENCY`, `SCAN_HASH_CONCURRENCY`, `SOURCE_DEVICE_READ_CONCURRENCY` | Parallel operations, scan hashing and reads per disk |

Every variable is described in [Configuration](docs/configuration.md).

## How it works

### Protection flow

```mermaid
flowchart LR
    A[Files on your server] -->|watcher + periodic scan| B[Catalog<br/>PostgreSQL]
    B -->|stable for 5 min| C[Upload to the<br/>Vault Bucket]
    C -->|SHA-256 proof of the<br/>exact S3 version| D((Protected))
    D -->|storage plan| E[Standard-IA → Glacier IR<br/>→ Deep Archive]
    D -->|free local space,<br/>rehash first| F((Cloud only))
    F -->|Recover: restore, download,<br/>verify SHA-256| A
```

1. **Observe.** FrostVault watches each Vault folder and records what it sees in
   its catalog. A full scan every six hours catches anything the watcher missed.
2. **Upload.** Once a file has been stable for five minutes it is queued and
   uploaded to the Vault's own S3 bucket, with bounded bandwidth and parallelism.
3. **Verify.** The upload is accepted only when S3's SHA-256 checksum of that exact
   object version matches the bytes that were read. Then the file is *Protected*,
   and only then is the previous cloud copy cleaned up.
4. **Age.** The Vault's storage plan moves objects to cheaper classes over time.
5. **Release.** Freeing local space re-checks the cloud version and re-hashes the
   local file first. The file stays in the catalog as *Cloud only*.
6. **Recover.** FrostVault restores the object from cold storage if needed,
   downloads the exact version, checks its SHA-256 and puts the file back in place.

### Protection states

| State | Meaning |
| --- | --- |
| **Protected** | The local file matches a cloud version FrostVault has verified |
| **Pending** | New or changed content that is not verified in the cloud yet |
| **Cloud only** | No local copy; the verified cloud copy is available to recover |
| **Excluded** | Skipped on purpose by a noise exclusion or a Vault rule |
| **Stopped by you** | You stopped its upload; automatic upload leaves it alone and **Upload now** sends it |
| **Unconfirmed** | The folder or the cloud cannot be checked right now; nothing is released or deleted meanwhile |
| **Problem** | A failed upload or verification, a missing cloud version, an unsupported entry or a conflict to decide |

### Architecture

| Component | Responsibility |
| --- | --- |
| **Server** | A single-process Uvicorn entrypoint that stops streams and workers cleanly before HTTP drains ([`app/server.py`](app/server.py)) |
| **API** | FastAPI routes with Host, Origin and CSRF checks, OIDC and emergency sign-in ([`app/main.py`](app/main.py), [`app/routes/`](app/routes/)) |
| **Watcher** | One watcher per Vault; the native observer runs in a child process so thousands of folders never stall the API ([`app/services/filesystem_watcher.py`](app/services/filesystem_watcher.py), [ADR-0053](docs/adr/0053-native-observer-in-a-child-process.md)) |
| **Catalog** | Local Copies, Archive Versions and protection states in PostgreSQL 16, with a schema check before any write ([`app/services/local_copies.py`](app/services/local_copies.py), [`app/schema_guard.py`](app/schema_guard.py), [`migrations/`](migrations/)) |
| **Jobs and workers** | Leased Jobs for uploads, recoveries, freeing space and storage-class moves; periodic workers for automatic upload, cleanups, bucket sizes and billed cost ([`app/services/job_queue.py`](app/services/job_queue.py), [`app/services/periodic_workers.py`](app/services/periodic_workers.py)) |
| **S3 transfer** | Uploads with a shared bandwidth budget and the exact version identity from S3 ([`app/services/s3_upload.py`](app/services/s3_upload.py)) |
| **Metadata backups** | Encrypted catalog backups to the System Bucket and the Recovery Kit ([`app/services/metadata_backups.py`](app/services/metadata_backups.py), [`app/services/recovery_kit.py`](app/services/recovery_kit.py)) |
| **Web UI** | A React SPA built with Vite, served by the same process ([`frontend/`](frontend/)) |

The full model, including every protection state and upload guarantee, is in
[How FrostVault works](docs/how-it-works.md). The domain vocabulary (Vault, Local
Copy, Archive Version, …) is defined in [CONTEXT.md](CONTEXT.md), and the
reasons behind each design choice in the [architecture decisions](docs/adr/).

## Safety principles

- **Proof before trust.** A file is Protected only after S3 proves the exact
  object version; a missing source volume never turns files into Cloud only.
- **Nothing irreversible by accident.** Local copies are removed only after a fresh
  check, cloud deletion waits seven days, and deletions on the server never reach
  the cloud unless you turn on Mirror Cleanup.
- **Your data stays yours.** Files are stored with their original names and bytes
  in your own buckets, protected by S3 versioning, SSE-S3 and Block Public Access,
  and recoverable with any S3 tool using the Recovery Kit.
- **Small attack surface.** One Owner, OIDC or a LAN-only emergency password,
  read-only root filesystem, no Linux capabilities, diagnostics closed by default.

FrostVault does not replace independent, tested backups.

## Compatibility

| Area | Supported |
| --- | --- |
| Host | Linux with Docker Engine and Compose v2, Unraid included; Docker Desktop on macOS and Windows ([details](docs/filesystem-permissions.md#docker-desktop-macos--windows)) |
| Container image | `linux/amd64`, Python 3.12, on `ghcr.io/paolodelcasale/frostvault` |
| Database | PostgreSQL 16 only |
| Cloud storage | Amazon S3: Standard, Standard-IA, Glacier Instant Retrieval and Glacier Deep Archive |
| Sign-in | Any OIDC provider (for example Pocket ID) and a LAN-only emergency password |
| Interface | English and Italian, light and dark themes, desktop and mobile browsers |
| Upgrades | In place from any v0.6 or later release; v0.5.x catalogs need the [previous release](docs/metadata-backups.md#older-formats) |

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The container cannot write to `/data` on first start | `./data` did not exist, so Docker created it as root. Run the [data directory preflight](docs/deployment.md#compose-identity-and-fresh-host-data-directory) with your `PUID`/`PGID` |
| Docker or the entrypoint rejects the identity | `PUID` and `PGID` must be decimal IDs from 1 to 2147483647, or both `0`. Inspect the rendered `user` with `docker compose config` |
| `ALLOWED_HOSTS is required when COOKIE_SECURE is enabled` | Behind HTTPS set `ALLOWED_HOSTS` and `TRUSTED_PROXIES`; see [Behind Traefik](#behind-traefik-with-oidc) |
| The browser shows `Host not allowed` | The hostname you open is missing from `ALLOWED_HOSTS` (bare hostnames, no scheme or port) |
| OIDC sends you back to an `http://` callback | Your proxy's IP is missing from `FORWARDED_ALLOW_IPS` |
| The emergency password is refused with 403 | Your network is not in `BREAK_GLASS_ALLOWED_CIDRS`; empty means loopback only |
| Startup refuses the database | It was written by v0.5.x, by a newer release or by another app. Use an empty database or the release that wrote it |
| A Vault stays *Unconfirmed* with a "not readable" problem | Align `PUID`/`PGID` with the owner shown in the problem ([permissions](docs/filesystem-permissions.md#filesystem-problems)). FrostVault rechecks the path every minute and closes the problem by itself, with no restart |
| A Source Volume is reported absent or different | Restore the Compose mount, or use **Reconnect Folder** on that Vault |
| New files are not picked up on Docker Desktop for Windows | Set `FILESYSTEM_WATCH_FORCE_POLLING=true` |
| The container is `unhealthy` | Run `docker compose exec -T frostvault python -m app.readiness_probe`; `/ready` fails on database, worker, configuration or Source Volume problems. Find the cause before restarting |

When you open an issue, include the FrostVault version, how you deploy it
(Compose, Traefik, Unraid) and the relevant lines of
`docker compose logs frostvault`, with secrets removed. Report vulnerabilities
privately as described in [SECURITY.md](SECURITY.md), never in a public issue.

[Report an issue](https://github.com/PaoloDelCasale/frostvault/issues) ·
[Release history](https://github.com/PaoloDelCasale/frostvault/releases) ·
[Security policy](SECURITY.md)

## Documentation

| Guide | What it covers |
| --- | --- |
| [How FrostVault works](docs/how-it-works.md) | Owner and Vaults, protection states, automatic upload, upload verification |
| [Archive lifecycle and recovery](docs/cloud-lifecycle.md) | Storage plans, Retention Lock, cloud deletion, Mirror Cleanup, freeing space, recovery |
| [Deployment and operations](docs/deployment.md) | Requirements, production setup, healthcheck, diagnostics, shutdown, AWS permissions |
| [Configuration](docs/configuration.md) | Every environment variable, notifications and email |
| [AWS S3 buckets](docs/aws-s3-bucket.md) | Buckets FrostVault creates, storage plans, Object Lock, CloudWatch sizes |
| [Billed cost](docs/billed-cost.md) | Setting up the AWS billing export |
| [Metadata backups](docs/metadata-backups.md) | Encrypted backups, Recovery Kit and manual disaster recovery |
| [Filesystem permissions](docs/filesystem-permissions.md) | `PUID`/`PGID`, Source Volumes, Unraid and Docker Desktop, running as root |
| [Traefik](docs/traefik.md) | Reverse proxy topology, trusted proxies, OIDC over HTTPS |
| [Development](docs/development.md) | Native setup, tests, frontend, CI, translations |
| [Architecture decisions](docs/adr/) | The ADRs behind each design choice |

## Known limits

- FrostVault is a single self-hosted application, not a managed multi-region service.
- It supports Amazon S3; AWS operations may incur storage, retrieval, request and
  transfer charges, and Glacier restores cannot be cancelled once AWS accepts them.
- There are no previews and no version history: each Vault keeps the last verified
  content of each file.
- Installations from v0.5.x and earlier (including SQLite) need the previous
  release to read their catalog; see
  [older formats and upgrades](docs/metadata-backups.md#older-formats).

## Contributing

Issues and pull requests are welcome. Start with [Development](docs/development.md)
for the native setup with an isolated PostgreSQL 16; CI runs the full Python,
migration, S3-compatible, Playwright and image checks on every pull request.

## License

Licensed under the [Apache License 2.0](LICENSE). FrostVault is an independent
project, not affiliated with or endorsed by Amazon Web Services.
