"""Read-only Owner overview. No cloud requests, filesystem walks or Session writes."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from . import notifications, cloud_preflight_gate, metadata_backups
from .monthly_estimate import monthly_estimate
from ..runtime_privileges import holds_dac_override, read_status


def overview(connection: Any, *, locale: str | None = None) -> dict[str, Any]:
    notifications.reconcile_problem_states(connection)
    estimate = monthly_estimate(connection)
    prices = estimate.prices
    rows = connection.execute(
        "SELECT id, uuid::text AS uuid, name, lifecycle FROM vaults ORDER BY lower(name), id"
    ).fetchall()
    problems = connection.execute(
        "SELECT vault_id, count(*) AS total FROM notifications "
        "WHERE problem_status='open' AND in_app_enabled GROUP BY vault_id",
    ).fetchall()
    counts = {row["vault_id"]: int(row["total"]) for row in problems}
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    previous_start = (month_start - timedelta(days=1)).replace(day=1)
    previous = connection.execute(
        "SELECT message_params FROM notifications WHERE event='weekly_summary' "
        "AND created_at >= %s AND created_at < %s ORDER BY created_at DESC LIMIT 1",
        (previous_start, month_start),
    ).fetchone()
    baseline = None
    if previous:
        params = previous["message_params"]
        if isinstance(params, str):
            params = json.loads(params)
        # Absent from summaries measured before #915: they left out the
        # backups and AWS's overhead, so no comparison is better than a wrong one.
        baseline = params.get("monthly_estimate_usd")
    verification = metadata_backups.verification_overview(connection, now=now)
    backup = verification["last_verified"]
    total = estimate.total
    costs = {**estimate.vaults, **estimate.archived}
    return {
        "vaults": [{**row, "monthly_estimate": round(costs.get(row["id"], 0), 6),
                    "open_problem_count": counts.get(row["id"], 0)} for row in rows],
        "open_problem_count": sum(counts.values()), "month": month,
        "monthly_estimate": round(total, 6),
        "archived_vaults": {"count": len(estimate.archived), "bytes": estimate.archived_bytes,
                            "monthly_estimate": round(sum(estimate.archived.values()), 6)},
        "metadata_backups": {"copies": estimate.backups.copies, "bytes": estimate.backups.bytes,
                             "monthly_estimate": round(estimate.backups.cost, 6)},
        "previous_month_delta": round(total - float(baseline), 6) if baseline is not None else None,
        "currency": prices.currency, "pricing_effective_at": prices.effective_at,
        "email_configured": notifications.email_configured(),
        # #679: PUID=0 is an explicit choice; the System page says so.
        "runs_as_root": os.geteuid() == 0,
        # #681: root that bypasses file permissions by explicit opt-in.
        "dac_override": os.geteuid() == 0 and holds_dac_override(read_status()),
        "cloud_preflight": cloud_preflight_gate.localized_snapshot(
            cloud_preflight_gate.snapshot(connection), locale),
        "last_verified_backup": backup["verified_at"] if backup else None,
        "metadata_backup_verification": verification,
    }
