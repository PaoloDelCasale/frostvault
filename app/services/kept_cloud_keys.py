"""Kept Cloud Keys: where a Current is still in the cloud under an earlier name (ADR-0057, #880).

A Vault File has a Kept Cloud Key when the key of its Current is not the key
of its path, ``vault_key_prefix(vault) || path`` (migration 0010): ``''`` in a
Vault Bucket, ``vaults/<uuid>/`` in a shared bucket. A rename of a cold
Current leaves it so; only a copy that happens anyway moves it (changed
content, a storage-class change). Nothing here moves a key: the catalog only
shows them, in the file details and per Vault in the Recovery Kit section.

The SQL needs a file ``f`` and its Current joined as ``cur``
(``protection_states.CURRENT_JOIN_SQL``).
"""
from __future__ import annotations

from typing import Any


def vault_prefix_sql(vault_id: int) -> str:
    """The key prefix of one Vault, evaluated once per statement (an InitPlan)."""
    return f"(SELECT vault_key_prefix({int(vault_id)}::bigint))"


def kept_cloud_key_sql(prefix: str) -> str:
    """True when the Current of ``f`` lives under a key other than its path's.

    ``prefix`` is a SQL expression of the Vault's key prefix. Without a
    Current the predicate is NULL, false in a WHERE.
    """
    return f"(cur.object_key <> (({prefix}) || f.path))"


def kept_cloud_key_path_sql(prefix: str) -> str:
    """The earlier path whose key holds the Current of ``f``; NULL otherwise.

    The key without the Vault's prefix; a key outside the prefix (never
    written by FrostVault) is named whole rather than cut.
    """
    return (f"CASE WHEN {kept_cloud_key_sql(prefix)} THEN "
            f"CASE WHEN starts_with(cur.object_key, {prefix}) "
            f"THEN substr(cur.object_key, length({prefix}) + 1) "
            f"ELSE cur.object_key END END")


def counts_by_vault(connection: Any) -> list[dict[str, Any]]:
    """The Vaults holding Kept Cloud Keys and how many files each has.

    Every Vault the Owner sees on the General page, a Vault Tombstone
    included: its cloud content stays and the route without a catalog still
    matters. ``browsable`` says whether its file list opens (an operational
    Vault, as ``/api/vaults/{id}/files`` requires). Vaults without kept keys
    are left out.
    """
    rows = connection.execute(
        f"""
        SELECT v.id AS vault_id, v.name AS vault_name,
               v.lifecycle IN ('active', 'reconnect_required') AS browsable,
               count(*) AS files
        FROM vaults v
        CROSS JOIN LATERAL (SELECT vault_key_prefix(v.id) AS prefix) k
        JOIN files f ON f.vault_id = v.id
        JOIN archive_versions cur ON cur.id = f.current_version_id
        WHERE {kept_cloud_key_sql("k.prefix")}
        GROUP BY v.id, v.name, v.lifecycle
        ORDER BY lower(v.name), v.id
        """
    ).fetchall()
    return [{"vault_id": int(row["vault_id"]), "vault_name": row["vault_name"],
             "browsable": bool(row["browsable"]), "files": int(row["files"])}
            for row in rows]
