"""Lightweight Telegram Bot notifier for JobScout summaries, applications, and manual tasks."""

import os
from typing import Any

import httpx


def is_telegram_configured() -> bool:
    """Return True when both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set."""
    return bool(
        os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        and os.getenv("TELEGRAM_CHAT_ID", "").strip()
    )


async def send_telegram_message(
    text: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send a plain-text message to the configured Telegram chat (zero extra dependencies)."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return {"sent": False, "error": "telegram_not_configured"}

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text[:4000],
        "disable_web_page_preview": True,
    }
    try:
        if client is not None:
            resp = await client.post(url, json=payload, timeout=15.0)
        else:
            async with httpx.AsyncClient(timeout=15.0) as own:
                resp = await own.post(url, json=payload)
        if resp.status_code != 200:
            return {"sent": False, "error": f"telegram_http_{resp.status_code}: {resp.text[:200]}"}
        return {"sent": True}
    except httpx.HTTPError as exc:
        return {"sent": False, "error": str(exc)}


def format_discovery_summary(
    *,
    newly_added_count: int,
    total_count: int,
    funding_leads: list[dict[str, Any]] | None = None,
) -> str:
    """Format a compact discovery summary with optional newly funded startup leads."""
    lines = [
        f"JobScout Discovery: +{newly_added_count} new ({total_count} total in inbox).",
    ]
    leads = funding_leads or []
    if leads:
        lines.append("")
        lines.append(f"Funded Startup Leads ({len(leads)}):")
        for lead in leads[:5]:
            lines.append(f"- {lead.get('company', 'Startup')}: {lead.get('title', '')[:90]}")
            if lead.get("canonical_url"):
                lines.append(f"  {lead['canonical_url']}")
    return "\n".join(lines)


def format_application_update(
    *,
    company: str,
    title: str,
    status: str,
    reason: str | None = None,
    url: str = "",
) -> str:
    """Format a crisp 1-2 line update when an application is submitted or needs action."""
    if status == "SUBMITTED":
        line = f"Applied: {title} @ {company}"
    else:
        why = f" ({reason})" if reason else ""
        line = f"Action needed: {title} @ {company}{why}"
    return f"{line}\n{url}" if url else line


def format_batch_summary(results: list[dict[str, Any]]) -> str:
    """Format batch apply results into short applied updates and 1-2 line manual tasks."""
    applied = [r for r in results if r.get("status") == "SUBMITTED"]
    manual = [r for r in results if r.get("status") != "SUBMITTED"]

    lines = [
        f"JobScout Batch: {len(applied)} applied, {len(manual)} need your action.",
    ]
    if applied:
        lines.append("")
        lines.append("Applied:")
        for item in applied[:10]:
            lines.append(f"- {item.get('title', '')} @ {item.get('company', '')}")

    if manual:
        lines.append("")
        lines.append("Manual tasks (1-2 min):")
        for item in manual[:10]:
            reason = item.get("reason") or item.get("status") or "review"
            lines.append(f"- {item.get('title', '')} @ {item.get('company', '')} [{reason}]")
            if item.get("application_url"):
                lines.append(f"  {item['application_url']}")
    return "\n".join(lines)
