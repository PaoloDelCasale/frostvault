"""The Display Currency: how amounts are shown (#916, ADR-0059).

``display_currency`` holds exactly one row: the currency and VAT percentage the
Owner chose (US dollars and no VAT until then) and the last reference rates of
the European Central Bank, as units per euro, with the day they are for.

- ``read_at`` is when those rates were last read, ``checked_at`` when FrostVault
  last tried; a failed try keeps the rates. While the Display Currency is the
  dollar nothing is read and all of these stay as they are.

Cost Estimates were always AWS list prices in US dollars, but were labelled as
euros without a conversion. The preview kept with a requested Vault Deletion is
the only stored estimate still read as current: its label is corrected, its
amounts do not change. Sent notifications stay as they were sent.
"""
from __future__ import annotations

from alembic import op


revision = "0023_display_currency"
down_revision = "0022_optional_reason"
branch_labels = None
depends_on = None


SCHEMA = """
CREATE TABLE display_currency (
    id smallint PRIMARY KEY DEFAULT 1,
    currency text COLLATE "C" NOT NULL DEFAULT 'USD',
    vat_percent numeric(5, 2) NOT NULL DEFAULT 0,
    rates jsonb,
    rates_date date,
    read_at timestamptz,
    checked_at timestamptz,
    CONSTRAINT display_currency_single_row_ck CHECK (id = 1),
    CONSTRAINT display_currency_currency_ck CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT display_currency_vat_ck CHECK (vat_percent BETWEEN 0 AND 100),
    CONSTRAINT display_currency_rates_ck CHECK (
        (rates IS NULL) = (rates_date IS NULL) AND (rates IS NULL) = (read_at IS NULL)
    )
);

INSERT INTO display_currency (id) VALUES (1);

UPDATE vault_deletions SET preview = jsonb_set(preview, '{currency}', '"USD"')
WHERE preview->>'currency' = 'EUR';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0023_display_currency has no downgrade: restore a metadata backup instead"
    )
