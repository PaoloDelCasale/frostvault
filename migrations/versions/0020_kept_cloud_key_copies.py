"""A storage-class copy may move a Kept Cloud Key (#877, ADR-0057).

A rename of a Current in a cold class (GLACIER, DEEP_ARCHIVE) that is not
restored keeps its cloud key: the file's path changes, its Current stays under
the previous path's key. A later storage-class change (manual, or a Vault
move) of that Current copies it straight to the key of the current path in the
target class, in one copy, instead of in place.

``copy_attempts_keys_ck`` required a storage-class copy to stay in place; it now
only requires a rename to change the key. ``copy_attempts_guard`` accepts a
storage-class copy either in place or to the key of the file's frozen path, as
a rename already was. Nothing else changes and no row is rewritten: every
existing attempt satisfies the new rules.
"""
from __future__ import annotations

from alembic import op


revision = "0020_kept_cloud_key_copies"
down_revision = "0019_retired_root_identities"
branch_labels = None
depends_on = None


SCHEMA = """
ALTER TABLE copy_attempts
    DROP CONSTRAINT copy_attempts_keys_ck,
    ADD CONSTRAINT copy_attempts_keys_ck CHECK (
        source_key <> '' AND destination_key <> '' AND source_provider_version_id <> ''
        AND (purpose = 'storage-class' OR source_key <> destination_key)
    );

CREATE OR REPLACE FUNCTION copy_attempts_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (
            SELECT 1 FROM files f
            JOIN archive_versions cur ON cur.id = f.current_version_id
            JOIN vaults v ON v.id = f.vault_id
            JOIN jobs j ON j.id = NEW.job_id AND j.file_id = f.id AND j.vault_id = f.vault_id
            WHERE f.id = NEW.file_id AND f.vault_id = NEW.vault_id
              AND j.action = NEW.purpose
              AND cur.integrity = 'verified'
              AND cur.object_key = NEW.source_key
              AND cur.provider_version_id = NEW.source_provider_version_id
              AND cur.plaintext_sha256 = NEW.plaintext_sha256
              AND cur.size = NEW.size
              AND f.replacing_version_id IS NULL
              AND f.path = NEW.path AND f.path_since = NEW.path_since
              -- The key of the frozen path; a storage-class copy also in
              -- place (a Current under a Kept Cloud Key moves only with a
              -- class change, to the key of the current path).
              AND (NEW.destination_key = vault_key_prefix(v.id) || f.path
                   OR (NEW.purpose = 'storage-class'
                       AND NEW.destination_key = NEW.source_key))
        ) THEN
            RAISE EXCEPTION 'a copy starts from the verified Current of its own Vault File'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM upload_attempts WHERE file_id = NEW.file_id AND settled_at IS NULL
        ) THEN
            RAISE EXCEPTION 'a copy never overlaps an unsettled upload'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.send_started_at IS NOT NULL OR NEW.settled_at IS NOT NULL THEN
            RAISE EXCEPTION 'a copy attempt starts unsent and unsettled'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF OLD.settled_at IS NULL
           OR EXISTS (
               SELECT 1 FROM copy_multiparts
               WHERE attempt_id = OLD.id AND closed_at IS NULL
           )
           OR EXISTS (
               SELECT 1 FROM copy_receipts
               WHERE attempt_id = OLD.id
                 AND (OLD.outcome <> 'landed'
                      OR (response ->> 'VersionId') IS DISTINCT FROM OLD.landed_version_id)
           ) THEN
            RAISE EXCEPTION 'a copy attempt with open uncertainty is never collected'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN OLD;
    END IF;
    IF (NEW.id, NEW.vault_id, NEW.file_id, NEW.purpose, NEW.source_key,
        NEW.source_provider_version_id, NEW.destination_key, NEW.storage_class, NEW.size,
        NEW.plaintext_sha256, NEW.path, NEW.path_since, NEW.source_root, NEW.root_identity,
        NEW.provider, NEW.token, NEW.inventory_versions, NEW.inventory_markers, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.vault_id, OLD.file_id, OLD.purpose, OLD.source_key,
        OLD.source_provider_version_id, OLD.destination_key, OLD.storage_class, OLD.size,
        OLD.plaintext_sha256, OLD.path, OLD.path_since, OLD.source_root, OLD.root_identity,
        OLD.provider, OLD.token, OLD.inventory_versions, OLD.inventory_markers, OLD.created_at)
       OR (NEW.job_id IS NOT NULL AND NEW.job_id IS DISTINCT FROM OLD.job_id
           AND NOT EXISTS (
               SELECT 1 FROM jobs WHERE id = NEW.job_id AND file_id = OLD.file_id
                 AND action = OLD.purpose
           ))
       OR (OLD.composite_checksum IS NOT NULL
           AND NEW.composite_checksum IS DISTINCT FROM OLD.composite_checksum)
       OR (OLD.send_started_at IS NOT NULL AND (
           NEW.send_started_at IS DISTINCT FROM OLD.send_started_at
           OR NEW.composite_checksum IS DISTINCT FROM OLD.composite_checksum))
       OR (OLD.settled_at IS NOT NULL AND (
           (NEW.settled_at, NEW.outcome, NEW.no_write_operation, NEW.landed_version_id,
            NEW.send_started_at)
           IS DISTINCT FROM
           (OLD.settled_at, OLD.outcome, OLD.no_write_operation, OLD.landed_version_id,
            OLD.send_started_at)
       )) THEN
        RAISE EXCEPTION 'copy attempt history is immutable'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0020_kept_cloud_key_copies has no downgrade: restore a metadata backup instead"
    )
