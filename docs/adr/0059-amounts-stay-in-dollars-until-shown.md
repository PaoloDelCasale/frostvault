# Amounts stay in US dollars until they are shown

Status: accepted by the Owner on 2026-12-29. Changes how
[ADR-0051](0051-billed-cost-from-the-billing-export.md) shows a Billed Cost.

## Context

AWS publishes list prices, and bills this installation, in US dollars before
tax. FrostVault labelled the dollar figures as euros without converting them,
so every Cost Estimate was wrong by the exchange rate and left out VAT. The
Owner wants to read what they really pay, in a currency and with a VAT rate
that can be chosen.

## Decision

- **Dollars before tax inside, Display Currency outside.** Prices, stored
  estimates, comparisons between months and Billed Costs stay in the currency
  AWS uses. Conversion and VAT are applied only when an amount is shown or sent.
  A change of rate or setting therefore never rewrites history, and a month is
  never "cheaper" only because the exchange rate moved.
- **One installation-wide setting** on the System page: a currency among those
  the European Central Bank publishes, and a VAT percentage. The default is US
  dollars and no VAT, which is exactly the AWS list price.
- **ECB daily reference rates**, read once a day by a worker and when the
  setting is saved, only while the Display Currency is not the dollar. The last rate is stored
  with its date and used while the ECB does not answer. With no rate yet,
  amounts are shown in dollars, labelled as dollars.
- **The Restore Approval threshold** (`RESTORE_HIGH_IMPACT_EUR`) is compared
  with the amount the Owner sees: Display Currency, VAT included.
- **A Billed Cost** is shown converted, comparable with the estimate, with the
  exact amount and currency of the AWS bill in the details.

## Considered and rejected

- **Dollars only**: correct and without an external service, but not what the
  Owner pays.
- **A rate typed by hand**: no external service, but silently out of date.
- **Storing converted amounts**: comparisons would mix rates of different days.

## Consequences

FrostVault makes one new outbound request, to `www.ecb.europa.eu`, which carries
no data about the installation. The euro amount differs slightly from the
card statement, which uses the rate of the payment day.
