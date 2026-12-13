"""Autonomous profile-driven internet search and page fetching."""

import asyncio
import re
from collections.abc import Callable
from typing import Any

import httpx
import structlog
from bs4 import BeautifulSoup
from ddgs import DDGS

from applications.jobscout.models import CandidateProfile, RawDiscoveredItem, SourceType
from applications.jobscout.sources.adapters import DiscoverySourceAdapter

_ATS_HOST_RE = re.compile(
    r"(boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|wellfound\.com|remoteok\.com|internshala\.com)",
    re.IGNORECASE,
)

SearchFn = Callable[[str, int], list[dict[str, str]]]


def _default_ddg_search(query: str, max_results: int = 8) -> list[dict[str, str]]:
    with DDGS() as ddgs:
        results = ddgs.text(query, max_results=max_results)
        return [
            {
                "title": str(r.get("title", "")),
                "href": str(r.get("href", "")),
                "body": str(r.get("body", "")),
            }
            for r in results
            if r.get("href")
        ]


def build_profile_search_queries(profile: CandidateProfile) -> list[dict[str, str]]:
    """Deterministically generate targeted internet search queries from a candidate profile."""
    top_skill = profile.skills[0] if profile.skills else "python"
    second_skill = profile.skills[1] if len(profile.skills) > 1 else "backend"
    primary_role = profile.target_roles[0] if profile.target_roles else "Software Engineer"
    loc = profile.preferred_locations[-1] if profile.preferred_locations else "India"

    queries = [
        {
            "kind": "ats",
            "query": f"site:boards.greenhouse.io software engineer {top_skill}",
        },
        {
            "kind": "ats",
            "query": f"site:jobs.lever.co software engineer {top_skill}",
        },
        {
            "kind": "ats",
            "query": f"site:jobs.ashbyhq.com {top_skill} {second_skill}",
        },
        {
            "kind": "jobs",
            "query": f"software engineer fresher {top_skill} jobs {loc}",
        },
        {
            "kind": "article",
            "query": f"{profile.graduation_year} fresher hiring {primary_role} {loc}",
        },
    ]
    if profile.experience_years <= 1:
        queries.append(
            {
                "kind": "jobs",
                "query": f"site:internshala.com {top_skill} internship {loc}",
            }
        )
    return queries


class WebSearchAdapter(DiscoverySourceAdapter):
    """Autonomously searches the open web for jobs & hiring articles matching a user profile."""

    adapter_name = "web_search"

    def __init__(self, search_fn: SearchFn | None = None) -> None:
        self._search_fn = search_fn or _default_ddg_search

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        profile_raw = config.get("profile")
        if not profile_raw:
            return []
        profile = CandidateProfile.model_validate(profile_raw)
        max_per_query = int(config.get("max_results_per_query", 5))
        max_pages = int(config.get("max_pages_to_fetch", 15))

        queries = build_profile_search_queries(profile)
        seen_urls: set[str] = set()
        candidates: list[dict[str, str]] = []

        for q in queries:
            try:
                hits = await asyncio.to_thread(self._search_fn, q["query"], max_per_query)
            except Exception as exc:  # noqa: BLE001 - search engine rate-limit/network fallback
                structlog.get_logger().warning(
                    "web_search_query_failed", query=q["query"], error=str(exc)
                )
                continue
            for hit in hits:
                href = hit.get("href", "").strip()
                if not href or href in seen_urls:
                    continue
                seen_urls.add(href)
                candidates.append({**hit, "kind": q["kind"]})
                if len(candidates) >= max_pages:
                    break
            if len(candidates) >= max_pages:
                break

        items: list[RawDiscoveredItem] = []
        for cand in candidates:
            url = cand["href"]
            html = await self._fetch_page(url, client)
            is_ats = bool(_ATS_HOST_RE.search(url))
            has_jsonld = "JobPosting" in html if html else False

            source_type = (
                SourceType.JOB_BOARD
                if is_ats or has_jsonld
                else (SourceType.ARTICLE if cand["kind"] == "article" else SourceType.CAREER_PAGE)
            )
            page_title = cand.get("title", "")
            if html and not page_title:
                soup = BeautifulSoup(html, "html.parser")
                if soup.title:
                    page_title = soup.title.get_text(strip=True)

            items.append(
                RawDiscoveredItem(
                    source_name="auto:web_search",
                    source_type=source_type,
                    source_url=url,
                    application_url=url if source_type != SourceType.ARTICLE else None,
                    title=page_title,
                    raw_text=cand.get("body", "") if not html else "",
                    raw_html=html or None,
                    metadata={"search_kind": cand["kind"]},
                )
            )
        return items

    @staticmethod
    async def _fetch_page(url: str, client: httpx.AsyncClient | None) -> str:
        headers = {"User-Agent": "JobScout/0.1 (public-career-aggregator)"}
        try:
            if client is not None:
                resp = await client.get(url, headers=headers, timeout=10.0, follow_redirects=True)
            else:
                async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as own:
                    resp = await own.get(url, headers=headers)
            if resp.status_code == 200 and "text/html" in resp.headers.get("content-type", "text/html"):
                return resp.text[:250_000]
        except httpx.HTTPError:
            return ""
        return ""
