# A new release is one notification, looked for every hour

Status: accepted by the Owner on 2026-12-30. Amends
[ADR-0060](0060-the-release-check-is-on-by-default.md) on how often GitHub is
asked and on the notification; the rest of it stands.

## Context

The day the Release Check shipped, a release published three hours after the
daily look was not shown until the next afternoon, while the System page said
the older one was the newest. And the highlighted version at the bottom of the
navigation is inside a closed menu on a phone, where it is easy to miss.

## Decision

- **GitHub is asked once an hour**, answered or not. Its limit for requests
  without an account is 60 an hour for each address. The request still says
  nothing about the installation.
- **One in-app notification for each newer release**, which opens System →
  Version. No email: it is news, not a Problem.
- **Only the newest is unread.** The notification is marked read by itself when
  that release is in use, when a newer one replaces it, or when the check is
  turned off. Several releases in a week leave one unread notification.

## Considered and rejected

- **A «Check now» button instead**: the Owner would have to know there is
  something to look for.
- **An open Problem**: nothing is wrong with the protection of the files.
