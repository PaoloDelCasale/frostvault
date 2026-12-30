# The Release Check is on by default and only informs

Status: accepted by the Owner on 2026-12-30; amended in part by
[ADR-0062](0062-a-new-release-is-one-notification.md): GitHub is asked every
hour, and a newer release is also one in-app notification.

## Context

FrostVault did not know its own version, and an Owner learned of a new release
only from GitHub. Releases can be several in a week and some fix how files are
protected. FrostVault otherwise contacts only what the Owner configured: AWS,
their mail and sign-in servers, and the European Central Bank once they choose
a currency ([ADR-0059](0059-amounts-stay-in-dollars-until-shown.md)).

## Decision

- **On by default, one switch to turn it off**, on the System page. This is the
  first request to a third party made without being asked for, accepted because
  an Owner who never opens the System page is the one who needs the notice.
- **Once a day the server asks GitHub's API for the latest release**, without
  the version in use or anything else about the installation. GitHub sees the
  server's address.
- **Only the version number is used.** The link to the notes is built by
  FrostVault, and their text is not shown, so an answer that was tampered with
  cannot bring a link or markup into the app.
- **The notice is the version itself**, always at the bottom of the navigation
  and highlighted when a newer one exists. No notification and no email.
- **FrostVault never updates itself.** That needs control over Docker, which
  would undo the unprivileged container.
- **The version comes from the release build.** An image built from `main` or by
  hand has none and never asks.

## Considered and rejected

- **Off by default** (as an opt-in setting): most Owners would never find it.
- **The browser asks GitHub**: needs a wider Content Security Policy and shows
  GitHub the address of every device that opens the app.
- **A notification for each release**: noise at the current pace.
- **An environment variable instead of a switch**: a restart to stop a request
  the Owner did not ask for.
