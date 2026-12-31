"""Public job board and RSS discovery adapters (no auth/CAPTCHA bypass)."""

import re
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

import httpx
import structlog
from dateutil import parser as date_parser

from applications.jobscout.models import RawDiscoveredItem, SourceType


def _parse_dt(val: str | float | None) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        ts = val / 1000.0 if val > 1e12 else float(val)
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    try:
        dt = date_parser.parse(str(val))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


class DiscoverySourceAdapter(ABC):
    """Base adapter for a public job board, career page, or RSS feed."""

    adapter_name: str

    @abstractmethod
    async def fetch(
        self,
        config: dict[str, Any],
        client: httpx.AsyncClient | None = None,
    ) -> list[RawDiscoveredItem]:
        """Fetch raw discovered items from the configured public source."""


async def _get_json(url: str, client: httpx.AsyncClient | None) -> Any:
    headers = {"User-Agent": "JobScout/0.1 (public-career-aggregator)"}
    if client is not None:
        resp = await client.get(url, headers=headers, timeout=20.0)
        resp.raise_for_status()
        return resp.json()
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as own_client:
        resp = await own_client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.json()


async def _get_text(url: str, client: httpx.AsyncClient | None) -> str:
    headers = {"User-Agent": "JobScout/0.1 (public-career-aggregator)"}
    if client is not None:
        resp = await client.get(url, headers=headers, timeout=20.0)
        resp.raise_for_status()
        return resp.text
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as own_client:
        resp = await own_client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.text


class GreenhouseAdapter(DiscoverySourceAdapter):
    """Fetches public postings from Greenhouse Boards API."""

    adapter_name = "greenhouse"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        board = config["board_token"]
        company = config.get("company", board.title())
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
        data = await _get_json(url, client)
        items: list[RawDiscoveredItem] = []
        for job in data.get("jobs", []):
            loc = (job.get("location") or {}).get("name") or "Unspecified"
            items.append(
                RawDiscoveredItem(
                    source_name=f"greenhouse:{board}",
                    source_type=SourceType.JOB_BOARD,
                    source_url=job.get("absolute_url", url),
                    application_url=job.get("absolute_url"),
                    company=company,
                    title=job.get("title", ""),
                    raw_html=job.get("content", ""),
                    location=loc,
                    published_at=_parse_dt(job.get("updated_at")),
                    metadata={"external_id": str(job.get("id", ""))},
                )
            )
        return items


class LeverAdapter(DiscoverySourceAdapter):
    """Fetches public postings from Lever Postings API."""

    adapter_name = "lever"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        slug = config["company_slug"]
        company = config.get("company", slug.title())
        url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        data = await _get_json(url, client)
        items: list[RawDiscoveredItem] = []
        for job in data if isinstance(data, list) else []:
            cats = job.get("categories") or {}
            items.append(
                RawDiscoveredItem(
                    source_name=f"lever:{slug}",
                    source_type=SourceType.JOB_BOARD,
                    source_url=job.get("hostedUrl", url),
                    application_url=job.get("applyUrl") or job.get("hostedUrl"),
                    company=company,
                    title=job.get("text", ""),
                    raw_text=job.get("descriptionPlain", ""),
                    raw_html=job.get("description"),
                    location=cats.get("location") or "Unspecified",
                    work_mode=job.get("workplaceType") or "unspecified",
                    employment_type=cats.get("commitment") or "full_time",
                    published_at=_parse_dt(job.get("createdAt")),
                    metadata={"external_id": str(job.get("id", ""))},
                )
            )
        return items


class RemoteOKAdapter(DiscoverySourceAdapter):
    """Fetches public postings from RemoteOK JSON feed."""

    adapter_name = "remoteok"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        url = config.get("url", "https://remoteok.com/api")
        data = await _get_json(url, client)
        items: list[RawDiscoveredItem] = []
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict) or "position" not in row:
                continue
            items.append(
                RawDiscoveredItem(
                    source_name="remoteok",
                    source_type=SourceType.JOB_BOARD,
                    source_url=row.get("url", url),
                    application_url=row.get("apply_url") or row.get("url"),
                    company=row.get("company", ""),
                    title=row.get("position", ""),
                    raw_html=row.get("description", ""),
                    location=row.get("location") or "Remote",
                    work_mode="remote",
                    published_at=_parse_dt(row.get("date")),
                    metadata={"tags": row.get("tags", []), "external_id": str(row.get("id", ""))},
                )
            )
        return items


class RssFeedAdapter(DiscoverySourceAdapter):
    """Parses RSS 2.0 or Atom feeds for job boards and recruitment news articles."""

    adapter_name = "rss"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        url = config["url"]
        source_type = SourceType(config.get("source_type", SourceType.RSS.value))
        xml_text = await _get_text(url, client)
        root = ET.fromstring(xml_text)
        items: list[RawDiscoveredItem] = []

        # RSS 2.0 <channel><item>
        for entry in root.findall(".//item"):
            title = (entry.findtext("title") or "").strip()
            link = (entry.findtext("link") or "").strip()
            desc = (entry.findtext("description") or "").strip()
            pub = _parse_dt(entry.findtext("pubDate"))
            items.append(
                RawDiscoveredItem(
                    source_name=config.get("name", url),
                    source_type=source_type,
                    source_url=link or url,
                    application_url=link if source_type != SourceType.ARTICLE else None,
                    company=config.get("company", ""),
                    title=title,
                    raw_html=desc,
                    article_published_at=pub if source_type == SourceType.ARTICLE else None,
                    published_at=pub if source_type != SourceType.ARTICLE else None,
                )
            )

        # Atom <entry>
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
            link_el = entry.find("atom:link", ns)
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            summary = (entry.findtext("atom:summary", default="", namespaces=ns) or "").strip()
            pub = _parse_dt(entry.findtext("atom:updated", default="", namespaces=ns))
            items.append(
                RawDiscoveredItem(
                    source_name=config.get("name", url),
                    source_type=source_type,
                    source_url=link or url,
                    application_url=link if source_type != SourceType.ARTICLE else None,
                    company=config.get("company", ""),
                    title=title,
                    raw_html=summary,
                    article_published_at=pub if source_type == SourceType.ARTICLE else None,
                    published_at=pub if source_type != SourceType.ARTICLE else None,
                )
            )
        return items


_INDIA_FRIENDLY_TOKENS = (
    "worldwide",
    "anywhere",
    "global",
    "remote",
    "india",
    "asia",
    "apac",
    "utc+5",
    "utc+05",
)


def _is_india_friendly_remote(
    location_str: str = "", restrictions: list[str] | None = None
) -> bool:
    """Return True if a remote job is open worldwide or to India/APAC (filtering US/EU-only)."""
    if restrictions:
        joined = " ".join(str(r).lower() for r in restrictions)
        return any(tok in joined for tok in _INDIA_FRIENDLY_TOKENS)
    loc = (location_str or "").strip().lower()
    if not loc:
        return True
    if any(tok in loc for tok in ("worldwide", "anywhere", "global", "india", "asia", "apac")):
        return True
    # Explicitly US/EU/UK/Canada/LATAM restricted
    restricted_only = ("usa", "united states", "us only", "europe", "eu only", "uk only", "canada", "latam", "emea")
    return not any(r in loc for r in restricted_only)


class RemotiveAdapter(DiscoverySourceAdapter):
    """Fetches public remote job postings from Remotive public API."""

    adapter_name = "remotive"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        url = config.get("url", "https://remotive.com/api/remote-jobs?limit=50")
        india_friendly = bool(config.get("india_friendly", True))
        data = await _get_json(url, client)
        items: list[RawDiscoveredItem] = []
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            req_loc = job.get("candidate_required_location") or "Remote"
            if india_friendly and not _is_india_friendly_remote(req_loc):
                continue
            items.append(
                RawDiscoveredItem(
                    source_name="remotive",
                    source_type=SourceType.JOB_BOARD,
                    source_url=job.get("url", url),
                    application_url=job.get("url"),
                    company=job.get("company_name", ""),
                    title=job.get("title", ""),
                    raw_html=job.get("description", ""),
                    location=req_loc,
                    work_mode="remote",
                    employment_type=job.get("job_type") or "full_time",
                    salary_info=job.get("salary") or None,
                    published_at=_parse_dt(job.get("publication_date")),
                    metadata={"tags": job.get("tags", []), "external_id": str(job.get("id", ""))},
                )
            )
        return items


class HimalayasAdapter(DiscoverySourceAdapter):
    """Fetches India-friendly & worldwide remote jobs from Himalayas API."""

    adapter_name = "himalayas"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        profile = config.get("profile") or {}
        skills = profile.get("skills") or []
        query = config.get("q") or (skills[0].lower() if skills else "software")
        base = config.get("url", "https://himalayas.app/jobs/api/search")
        params: dict[str, str] = {
            "q": query,
            "worldwide": "true",
        }
        if config.get("timezone"):
            params["timezone"] = str(config["timezone"])
        headers = {"User-Agent": "JobScout/0.1 (public-career-aggregator)"}
        if client is not None:
            resp = await client.get(base, params=params, headers=headers, timeout=20.0)
            resp.raise_for_status()
            data = resp.json()
        else:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as own:
                resp = await own.get(base, params=params, headers=headers)
                resp.raise_for_status()
                data = resp.json()

        items: list[RawDiscoveredItem] = []
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            restrictions = job.get("locationRestrictions") or []
            if not _is_india_friendly_remote(restrictions=restrictions):
                continue
            loc = ", ".join(restrictions) if restrictions else "Worldwide Remote"
            app_url = job.get("applicationLink") or job.get("guid") or base
            items.append(
                RawDiscoveredItem(
                    source_name="himalayas",
                    source_type=SourceType.JOB_BOARD,
                    source_url=app_url,
                    application_url=app_url,
                    company=job.get("companyName", ""),
                    title=job.get("title", ""),
                    raw_html=job.get("description", ""),
                    raw_text=job.get("excerpt", "") if not job.get("description") else "",
                    location=loc,
                    work_mode="remote",
                    employment_type=job.get("employmentType") or "full_time",
                    published_at=_parse_dt(job.get("pubDate")),
                    metadata={
                        "seniority": job.get("seniority", []),
                        "categories": job.get("categories", []),
                        "locationRestrictions": restrictions,
                    },
                )
            )
        return items


class JobicyAdapter(DiscoverySourceAdapter):
    """Fetches APAC & worldwide remote jobs from Jobicy public API."""

    adapter_name = "jobicy"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        geos = config.get("geos", ["apac", "anywhere"])
        base = config.get("url", "https://jobicy.com/api/v2/remote-jobs")
        count = int(config.get("count", 50))
        items: list[RawDiscoveredItem] = []
        seen_urls: set[str] = set()

        for geo in geos:
            url = f"{base}?count={count}&geo={geo}"
            data = await _get_json(url, client)
            for job in data.get("jobs", []) if isinstance(data, dict) else []:
                job_url = job.get("url", "")
                if not job_url or job_url in seen_urls:
                    continue
                seen_urls.add(job_url)
                items.append(
                    RawDiscoveredItem(
                        source_name=f"jobicy:{geo}",
                        source_type=SourceType.JOB_BOARD,
                        source_url=job_url,
                        application_url=job_url,
                        company=job.get("companyName", ""),
                        title=job.get("jobTitle", ""),
                        raw_html=job.get("jobDescription", ""),
                        raw_text=job.get("jobExcerpt", "") if not job.get("jobDescription") else "",
                        location=job.get("jobGeo") or geo.upper(),
                        work_mode="remote",
                        employment_type=str(job.get("jobType") or "full_time"),
                        published_at=_parse_dt(job.get("pubDate")),
                        metadata={"jobLevel": job.get("jobLevel", ""), "external_id": str(job.get("id", ""))},
                    )
                )
        return items


class JobSpyAdapter(DiscoverySourceAdapter):
    """Scrapes Naukri, Indeed India, and LinkedIn concurrently via python-jobspy."""

    adapter_name = "jobspy"

    def __init__(self, scrape_fn: Any = None) -> None:
        self._scrape_fn = scrape_fn

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        import asyncio

        if self._scrape_fn is not None:
            scrape_fn = self._scrape_fn
        else:
            from jobspy import scrape_jobs  # type: ignore[import-not-found]

            scrape_fn = scrape_jobs

        profile = config.get("profile") or {}
        roles = profile.get("target_roles") or []
        skills = profile.get("skills") or []
        exp_years = int(profile.get("experience_years", 0))
        location = config.get("location", "India")
        sites = config.get("site_name", ["naukri", "indeed", "linkedin"])
        results_wanted = int(config.get("results_wanted", 15))

        if config.get("search_term"):
            search_terms = [config["search_term"]]
        elif exp_years <= 1:
            top_skill = skills[0] if skills else "Python"
            search_terms = [
                "software engineer fresher",
                f"{top_skill} developer intern",
                roles[0] if roles else "software developer",
            ]
        else:
            search_terms = [roles[0] if roles else "software engineer"]

        items: list[RawDiscoveredItem] = []
        seen_urls: set[str] = set()

        for term in search_terms:
            try:
                df = await asyncio.to_thread(
                    scrape_fn,
                    site_name=sites,
                    search_term=term,
                    location=location,
                    country_indeed=config.get("country_indeed", "India"),
                    results_wanted=results_wanted,
                )
            except Exception as exc:  # noqa: BLE001 - continue if one site/query rate-limits
                structlog.get_logger().warning("jobspy_query_failed", term=term, error=str(exc))
                continue

            records = df.to_dict(orient="records") if hasattr(df, "to_dict") else list(df)
            for row in records:
                job_url = str(row.get("job_url") or row.get("job_url_direct") or "").strip()
                if not job_url or job_url == "nan" or job_url in seen_urls:
                    continue
                seen_urls.add(job_url)
                title = str(row.get("title") or "").strip()
                company = str(row.get("company") or "").strip()
                desc = str(row.get("description") or "").strip()
                loc = str(row.get("location") or location).strip()
                site = str(row.get("site") or "jobspy")
                is_remote = bool(row.get("is_remote")) if row.get("is_remote") is not None else False
                items.append(
                    RawDiscoveredItem(
                        source_name=f"jobspy:{site}",
                        source_type=SourceType.JOB_BOARD,
                        source_url=job_url,
                        application_url=str(row.get("job_url_direct") or job_url),
                        company="" if company == "nan" else company,
                        title="" if title == "nan" else title,
                        raw_text="" if desc == "nan" else desc,
                        location="India" if loc == "nan" else loc,
                        work_mode="remote" if is_remote else "unspecified",
                        employment_type="internship" if "intern" in term.lower() or "intern" in title.lower() else "full_time",
                        published_at=_parse_dt(row.get("date_posted")),
                        metadata={"site": site, "search_term": term},
                    )
                )
        return items


class ArbeitnowAdapter(DiscoverySourceAdapter):
    """Fetches public postings from Arbeitnow public job board API."""

    adapter_name = "arbeitnow"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        url = config.get("url", "https://www.arbeitnow.com/api/job-board-api")
        data = await _get_json(url, client)
        items: list[RawDiscoveredItem] = []
        for job in data.get("data", []) if isinstance(data, dict) else []:
            items.append(
                RawDiscoveredItem(
                    source_name="arbeitnow",
                    source_type=SourceType.JOB_BOARD,
                    source_url=job.get("url", url),
                    application_url=job.get("url"),
                    company=job.get("company_name", ""),
                    title=job.get("title", ""),
                    raw_html=job.get("description", ""),
                    location=job.get("location") or "Unspecified",
                    work_mode="remote" if job.get("remote") else "onsite",
                    published_at=_parse_dt(job.get("created_at")),
                    metadata={"tags": job.get("tags", []), "slug": job.get("slug", "")},
                )
            )
        return items


class HackerNewsHiringAdapter(DiscoverySourceAdapter):
    """Fetches startup jobs from HN Jobs and monthly 'Who is hiring?' threads via Algolia API."""

    adapter_name = "hn_hiring"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        algolia_base = config.get("url", "https://hn.algolia.com/api/v1")
        max_comments = int(config.get("max_comments", 30))
        items: list[RawDiscoveredItem] = []

        # 1. YC / HN Jobs stories
        jobs_data = await _get_json(f"{algolia_base}/search_by_date?tags=job&hitsPerPage=20", client)
        for hit in jobs_data.get("hits", []) if isinstance(jobs_data, dict) else []:
            title = str(hit.get("title") or "").strip()
            job_url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}")
            if not title:
                continue
            company = title.split(" is hiring")[0].split(" Is Hiring")[0][:120]
            items.append(
                RawDiscoveredItem(
                    source_name="hn_jobs",
                    source_type=SourceType.JOB_BOARD,
                    source_url=job_url,
                    application_url=job_url,
                    company=company,
                    title=title,
                    raw_text=str(hit.get("story_text") or title),
                    location="Remote / Startup",
                    work_mode="remote" if "remote" in title.lower() else "unspecified",
                    published_at=_parse_dt(hit.get("created_at")),
                )
            )

        # 2. Latest "Ask HN: Who is hiring?" thread comments
        story_data = await _get_json(
            f"{algolia_base}/search_by_date?query=%22Who%20is%20hiring%22&tags=story&hitsPerPage=1",
            client,
        )
        hits = story_data.get("hits", []) if isinstance(story_data, dict) else []
        if hits:
            story_id = hits[0].get("objectID")
            thread = await _get_json(f"{algolia_base}/items/{story_id}", client)
            for child in (thread.get("children") or [])[:max_comments]:
                raw_html = str(child.get("text") or "")
                if not raw_html:
                    continue
                first_line = re.sub(r"<[^>]+>", " ", raw_html.split("<p>")[0]).strip()
                parts = [p.strip() for p in first_line.split("|") if p.strip()]
                company = parts[0][:120] if parts else "HN Startup"
                role = parts[1][:180] if len(parts) > 1 else "Software Engineer"
                loc = parts[2][:120] if len(parts) > 2 else "Remote / Global"
                comment_url = f"https://news.ycombinator.com/item?id={child.get('id')}"
                url_match = re.search(r'href="(https?://[^"]+)"', raw_html)
                app_url = url_match.group(1) if url_match else comment_url
                items.append(
                    RawDiscoveredItem(
                        source_name="hn_who_is_hiring",
                        source_type=SourceType.JOB_BOARD,
                        source_url=comment_url,
                        application_url=app_url,
                        company=company,
                        title=role,
                        raw_html=raw_html,
                        location=loc,
                        work_mode="remote" if "remote" in first_line.lower() else "unspecified",
                        published_at=_parse_dt(child.get("created_at")),
                    )
                )
        return items


class WeWorkRemotelyAdapter(DiscoverySourceAdapter):
    """Fetches India-friendly remote programming jobs from We Work Remotely RSS."""

    adapter_name = "weworkremotely"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        url = config.get(
            "url", "https://weworkremotely.com/categories/remote-programming-jobs.rss"
        )
        rss = RssFeedAdapter()
        raw_items = await rss.fetch(
            {"url": url, "name": "weworkremotely", "source_type": SourceType.JOB_BOARD.value},
            client=client,
        )
        filtered: list[RawDiscoveredItem] = []
        for item in raw_items:
            # WWR titles are often "Company: Role"
            if ":" in item.title and not item.company:
                comp, _, role = item.title.partition(":")
                item.company = comp.strip()[:120]
                item.title = role.strip()[:180]
            if not _is_india_friendly_remote(f"{item.title} {item.raw_html or ''}"):
                continue
            item.work_mode = "remote"
            item.location = "Worldwide Remote"
            filtered.append(item)
        return filtered


class RedditHiringAdapter(DiscoverySourceAdapter):
    """Fetches hiring & internship posts from developer/Indian tech subreddits via public RSS."""

    adapter_name = "reddit_hiring"

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        subreddits = config.get(
            "subreddits", ["developersIndia", "forhire", "internships", "RemoteJobs"]
        )
        rss = RssFeedAdapter()
        items: list[RawDiscoveredItem] = []
        for sub in subreddits:
            url = (
                f"https://www.reddit.com/r/{sub}/search.rss"
                "?q=hiring+OR+internship+OR+fresher&restrict_sr=1&sort=new"
            )
            try:
                raw_items = await rss.fetch(
                    {
                        "url": url,
                        "name": f"reddit:r/{sub}",
                        "source_type": SourceType.ARTICLE.value,
                    },
                    client=client,
                )
            except Exception as exc:  # noqa: BLE001 - continue if one subreddit rate-limits
                structlog.get_logger().warning("reddit_rss_failed", subreddit=sub, error=str(exc))
                continue
            for item in raw_items:
                title_lower = item.title.lower()
                if "[for hire]" in title_lower or "for hire" in title_lower:
                    continue
                if any(
                    kw in title_lower
                    for kw in ("hiring", "intern", "fresher", "opening", "referral", "job")
                ):
                    item.location = "India" if sub == "developersIndia" else "Remote / Global"
                    items.append(item)
        return items


class HiringNewsRssAdapter(DiscoverySourceAdapter):
    """Monitors Google News RSS for 2027 batch hiring drives and newly funded CS/AI startups."""

    adapter_name = "hiring_news_rss"

    _DEFAULT_HIRING_QUERIES = (
        '"2027 batch" (hiring OR internship OR "off campus" OR "software engineer" OR AI) India',
        '(AI OR ML OR GenAI OR LLM OR "software engineering") internship 2027 India',
    )
    _DEFAULT_FUNDING_QUERIES = (
        '(AI OR GenAI OR LLM OR agentic OR "machine learning" OR SaaS OR DevTools OR startup) ("pre-seed" OR seed OR angel OR "raises" OR funding) India',
        '(AI OR LLM OR "AI agent" OR SaaS OR developer) startup ("pre-seed" OR "seed round" OR "raises $")',
    )

    async def fetch(
        self, config: dict[str, Any], client: httpx.AsyncClient | None = None
    ) -> list[RawDiscoveredItem]:
        from urllib.parse import quote_plus

        mode = str(config.get("mode", "funding")).lower()
        queries = list(
            config.get("queries")
            or (self._DEFAULT_FUNDING_QUERIES if mode == "funding" else self._DEFAULT_HIRING_QUERIES)
        )
        max_per_query = int(config.get("max_per_query", 15))
        rss = RssFeedAdapter()
        items: list[RawDiscoveredItem] = []
        seen_urls: set[str] = set()

        for query in queries:
            encoded = quote_plus(query)
            url = f"https://news.google.com/rss/search?q={encoded}&hl=en-IN&gl=IN&ceid=IN:en"
            try:
                raw_items = await rss.fetch(
                    {
                        "url": url,
                        "name": f"google_news:{mode}",
                        "source_type": SourceType.ARTICLE.value,
                    },
                    client=client,
                )
            except Exception as exc:  # noqa: BLE001 - continue if one feed request fails
                structlog.get_logger().warning("google_news_rss_failed", query=query, error=str(exc))
                continue

            for item in raw_items[:max_per_query]:
                if not item.source_url or item.source_url in seen_urls:
                    continue
                seen_urls.add(item.source_url)
                clean_title = re.sub(r"\s+-\s+[^-]+$", "", item.title).strip()
                if mode == "funding":
                    company_guess = clean_title.split(" raises")[0].split(" raised")[0].split(" secures")[0][:100].strip()
                    items.append(
                        RawDiscoveredItem(
                            source_name="startup_funding_radar",
                            source_type=SourceType.JOB_BOARD,
                            source_url=item.source_url,
                            application_url=item.source_url,
                            company=company_guess or "Funded Startup",
                            title=f"[Funding Lead] {clean_title}"[:220],
                            raw_html=item.raw_html,
                            raw_text=item.raw_text or clean_title,
                            location="India / Remote",
                            work_mode="remote",
                            employment_type="funding_lead",
                            published_at=item.article_published_at or item.published_at,
                            metadata={"kind": "funding_lead", "query": query},
                        )
                    )
                else:
                    items.append(
                        item.model_copy(
                            update={
                                "source_name": "google_news_hiring",
                                "location": "India / Remote",
                                "metadata": {"kind": "hiring_news", "query": query},
                            }
                        )
                    )
        return items


class SourceRegistry:
    """Registry mapping adapter_name -> DiscoverySourceAdapter."""

    def __init__(self) -> None:
        self._adapters: dict[str, DiscoverySourceAdapter] = {}

    def register(self, adapter: DiscoverySourceAdapter) -> None:
        self._adapters[adapter.adapter_name] = adapter

    def get(self, adapter_name: str) -> DiscoverySourceAdapter:
        if adapter_name not in self._adapters:
            raise KeyError(f"Unknown discovery adapter: {adapter_name}")
        return self._adapters[adapter_name]

    @classmethod
    def default(cls) -> "SourceRegistry":
        from applications.jobscout.sources.web_search import WebSearchAdapter

        reg = cls()
        reg.register(WebSearchAdapter())
        reg.register(HiringNewsRssAdapter())
        reg.register(HackerNewsHiringAdapter())
        reg.register(WeWorkRemotelyAdapter())
        reg.register(RedditHiringAdapter())
        reg.register(HimalayasAdapter())
        reg.register(JobicyAdapter())
        reg.register(JobSpyAdapter())
        reg.register(GreenhouseAdapter())
        reg.register(LeverAdapter())
        reg.register(RemoteOKAdapter())
        reg.register(RemotiveAdapter())
        reg.register(ArbeitnowAdapter())
        reg.register(RssFeedAdapter())
        return reg
