# Interface texts

How FrostVault writes to its Owner: screens, dialogs, notifications and emails,
in English and Italian. Where a string lives and how it is translated is in
[translation-workflow.md](translation-workflow.md).

The Owner reads on a phone, often in a hurry. A text says what happens and what
to do. Everything else is a detail, one tap away.

## Rules

1. **Visible text: at most 25 words.** One or two sentences: the outcome, then
   the action if there is one.
2. **Details: at most 45 words per paragraph**, in a closed "More details"
   («Altri dettagli») block. They hold what helps to diagnose or to understand a
   cost. Longer explanations belong in a guide under `docs/`.
3. **Common words when visible.** Write "copies in the cloud", not "versions and
   delete markers under the prefix". Storage classes use their readable name
   (Deep Archive, not `DEEP_ARCHIVE`).
4. **Technical names where they let the Owner act.** A missing AWS permission is
   named exactly. Identifiers, users, groups and modes go in the details.
5. **Zero is silence.** Do not list states with no files or checks that passed.
   Say that everything is fine, then only what is not.
6. **Names, not numbers.** A Vault is called by its name, never by its id. No raw
   values such as `False`.
7. **Say it once.** A dialog does not repeat its title, its button or another
   paragraph.
8. **Never hide a consequence.** Permanent loss, a cost, or a wait stays visible
   and comes before the button, however short the text is.

`tests.test_i18n.TextLengthTests` checks rules 1 and 2 in both languages. A line
break starts a new paragraph, and a key ending in `.details` is a detail. A text
that cannot be shorter goes in `LONG_TEXT_EXCEPTIONS` (`tests/i18n_checks.py`)
with its reason.

## Patterns

**Error or Problem**: what happened, then what to do. The email carries the
details at the end of the message.

> FrostVault cannot write to /photos. Give it write access to the folder, then
> press Recover.
>
> *More details*: user, groups, owner and mode of the folder.

**Deletion dialog**: what stays, what is lost, what it costs, how long it can be
cancelled. Tables, counts and the explanation of the cost are details. The
reason is an optional note, also in the details.

> Files on the server stay where they are.
> 539.3 GiB in the cloud are deleted for good.
> Estimated cost: €2.34.
> You have 7 days to cancel.

**Setting**: a row with its name and current state, opened by a tap. Inside: one
sentence, the controls, then the details.

**Weekly summary**: one line when all is well, plus one line for each thing that
is not (open Problems, late backup, blocked releases, waiting files).

> All is well. 266,592 files protected, 3,344 only in the cloud. Estimated cost:
> €2.59 per month.
