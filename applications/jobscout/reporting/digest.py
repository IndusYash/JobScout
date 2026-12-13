"""Daily digest generator separating newly discovered, newly published, and still open jobs."""

from datetime import datetime, timedelta, timezone
from typing import Any


def build_daily_digest_markdown(
    opportunities: list[dict[str, Any]],
    newly_discovered_ids: set[str],
) -> tuple[str, dict[str, int]]:
    """Build a truthful markdown digest without fabricating openings when none exist."""
    now = datetime.now(timezone.utc)
    recent_cutoff = now - timedelta(days=2)

    newly_discovered: list[dict[str, Any]] = []
    newly_published: list[dict[str, Any]] = []
    still_open: list[dict[str, Any]] = []

    for opp in opportunities:
        if opp["verification_status"] in ("CLOSED", "EXPIRED"):
            continue
        if opp["eligibility_status"] == "INELIGIBLE":
            continue

        opp_id = opp["opportunity_id"]
        pub_raw = opp.get("published_at")
        is_recent_pub = False
        if pub_raw:
            try:
                pub_dt = datetime.fromisoformat(pub_raw)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                is_recent_pub = pub_dt >= recent_cutoff
            except ValueError:
                is_recent_pub = False

        if opp_id in newly_discovered_ids:
            newly_discovered.append(opp)
        if is_recent_pub:
            newly_published.append(opp)
        elif opp_id not in newly_discovered_ids:
            still_open.append(opp)

    counts = {
        "new_discovered_count": len(newly_discovered),
        "newly_published_count": len(newly_published),
        "still_open_count": len(still_open),
    }

    if not (newly_discovered or newly_published or still_open):
        return (
            "# Daily JobScout Digest\n\nNo suitable open opportunities matched your profile today.",
            counts,
        )

    lines = ["# Daily JobScout Digest", ""]

    def _append_section(heading: str, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        lines.append(f"## {heading} ({len(items)})")
        for item in items[:20]:
            lines.append(
                f"- **{item['title']}** at **{item['company']}** "
                f"({item['location']} | {item['verification_status']} | "
                f"Match: {item['match_score']}%) — {item['canonical_url']}"
            )
        lines.append("")

    _append_section("Newly Discovered Today", newly_discovered)
    _append_section("Newly Published", newly_published)
    _append_section("Previously Discovered & Still Open", still_open)

    return "\n".join(lines).strip(), counts
