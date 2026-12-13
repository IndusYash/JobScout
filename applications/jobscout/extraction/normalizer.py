"""Deterministic HTML, JSON-LD, skill, and eligibility extraction + URL canonicalization."""

import hashlib
import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from applications.jobscout.models import NormalizedOpportunity, RawDiscoveredItem

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "source",
    "gh_src",
    "lever-source",
    "trk",
}

DEFAULT_KNOWN_SKILLS = [
    "Python",
    "Java",
    "C++",
    "JavaScript",
    "TypeScript",
    "HTML",
    "CSS",
    "FastAPI",
    "Django",
    "Flask",
    "PostgreSQL",
    "MySQL",
    "Redis",
    "Docker",
    "Kubernetes",
    "LangChain",
    "LangGraph",
    "RAG",
    "Machine Learning",
    "Computer Vision",
    "Deep Learning",
    "REST APIs",
    "React",
    "Node.js",
    "Git",
    "AWS",
    "SQL",
]


def canonicalize_url(url: str) -> str:
    """Normalize a URL by stripping tracking query parameters and trailing slashes."""
    parsed = urlparse(url.strip())
    query_pairs = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False) if k.lower() not in _TRACKING_PARAMS
    ]
    clean_query = urlencode(sorted(query_pairs))
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower() or "https",
            parsed.netloc.lower(),
            clean_path,
            "",
            clean_query,
            "",
        )
    )


def html_to_clean_text(html: str) -> str:
    """Extract readable plain text from HTML using BeautifulSoup."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text("\n").splitlines()]
    return "\n".join(line for line in lines if line)


def extract_jsonld_job_postings(html: str) -> list[dict[str, Any]]:
    """Extract schema.org JobPosting objects from JSON-LD script tags."""
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    postings: list[dict[str, Any]] = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                postings.append(item)
            elif isinstance(item, dict) and "@graph" in item and isinstance(item["@graph"], list):
                for node in item["@graph"]:
                    if isinstance(node, dict) and node.get("@type") == "JobPosting":
                        postings.append(node)
    return postings


def extract_skills_from_text(
    text: str, extra_skills: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Deterministically extract required vs preferred skills from job description text."""
    catalog = list(dict.fromkeys([*DEFAULT_KNOWN_SKILLS, *(extra_skills or [])]))
    lowered = text.lower()

    # Split preferred/nice-to-have section if present
    pref_match = re.search(
        r"(?:preferred|nice to have|good to have|bonus|plus)\s*:?", lowered
    )
    req_section = lowered[: pref_match.start()] if pref_match else lowered
    pref_section = lowered[pref_match.start() :] if pref_match else ""

    required: list[str] = []
    preferred: list[str] = []

    for skill in catalog:
        pattern = re.compile(rf"(?<!\w){re.escape(skill.lower())}(?!\w)")
        if pattern.search(req_section):
            required.append(skill)
        elif pref_section and pattern.search(pref_section):
            preferred.append(skill)

    return required, preferred


def extract_graduation_years(text: str) -> list[int]:
    """Extract mentioned graduation/batch years (e.g., 2026, 2027)."""
    years: set[int] = set()
    for match in re.finditer(r"\b(202[4-9]|2030)\b", text):
        years.add(int(match.group(1)))
    return sorted(years)


def extract_experience_req(text: str) -> str:
    """Deterministically extract experience requirements from text."""
    lowered = text.lower()
    if any(kw in lowered for kw in ("fresher", "freshers", "new grad", "graduate engineer", "0-1 year", "0 to 1 year")):
        return "0-1 years (Fresher/Graduate)"
    match = re.search(r"(\d+)\s*(?:\+|to|-)\s*(\d+)?\s*(?:years?|yrs?)", lowered)
    if match:
        low = match.group(1)
        high = match.group(2)
        return f"{low}-{high} years" if high else f"{low}+ years"
    single = re.search(r"(\d+)\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience", lowered)
    if single:
        return f"{single.group(1)}+ years"
    return "unspecified"


def compute_content_hash(company: str, title: str, location: str) -> str:
    """Compute a stable deduplication hash from normalized company, title, and location."""
    norm = f"{company.strip().lower()}|{title.strip().lower()}|{location.strip().lower()}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def normalize_raw_item(
    raw: RawDiscoveredItem, candidate_skills: list[str] | None = None
) -> NormalizedOpportunity:
    """Convert a RawDiscoveredItem into a NormalizedOpportunity using deterministic rules."""
    description = raw.raw_text.strip() or html_to_clean_text(raw.raw_html or "")
    jsonld_list = extract_jsonld_job_postings(raw.raw_html or "")
    jsonld = jsonld_list[0] if jsonld_list else {}

    company = raw.company.strip()
    if not company and isinstance(jsonld.get("hiringOrganization"), dict):
        company = str(jsonld["hiringOrganization"].get("name", "")).strip()
    company = company or "Unknown Company"

    title = raw.title.strip() or str(jsonld.get("title", "")).strip() or "Untitled Role"
    target_url = raw.application_url or raw.source_url
    canon_url = canonicalize_url(target_url)

    deadline_at = raw.deadline_at
    if deadline_at is None and jsonld.get("validThrough"):
        try:
            deadline_at = date_parser.parse(str(jsonld["validThrough"]))
        except (ValueError, TypeError):
            deadline_at = None

    req_skills, pref_skills = extract_skills_from_text(
        f"{title}\n{description}", extra_skills=candidate_skills
    )
    grad_years = extract_graduation_years(f"{title}\n{description}")
    exp_req = extract_experience_req(f"{title}\n{description}")

    work_mode = raw.work_mode
    if work_mode == "unspecified" and "remote" in f"{raw.location} {title}".lower():
        work_mode = "remote"

    emp_type = (raw.employment_type or "full_time").lower()
    if any(kw in f"{title} {emp_type}".lower() for kw in ("intern", "internship", "trainee")):
        emp_type = "internship"

    return NormalizedOpportunity(
        canonical_url=canon_url,
        content_hash=compute_content_hash(company, title, raw.location),
        company=company,
        title=title,
        description=description,
        location=raw.location,
        work_mode=work_mode,
        experience_req=exp_req,
        grad_eligibility=grad_years,
        skills_required=req_skills,
        skills_preferred=pref_skills,
        salary_info=raw.salary_info,
        employment_type=emp_type,
        published_at=raw.published_at,
        deadline_at=deadline_at,
        source_url=raw.source_url,
        source_type=raw.source_type,
        article_published_at=raw.article_published_at,
        raw_metadata=raw.metadata,
    )
