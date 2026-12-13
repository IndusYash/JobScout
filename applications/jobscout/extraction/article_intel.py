"""Article intelligence: split multi-vacancy news articles with deterministic-first + LLM escalation."""

import re

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from applications.jobscout.extraction.normalizer import html_to_clean_text
from applications.jobscout.models import RawDiscoveredItem, SourceType
from framework.models.contracts import (
    AllProvidersUnavailableError,
    ModelMessage,
    ModelRequest,
)
from framework.models.gateway import ModelGateway
from framework.policies.engine import ExecutionPolicyEngine, TaskPolicyRequest

_HIRING_KEYWORDS = (
    "hiring",
    "recruitment",
    "fresher",
    "freshers",
    "graduate",
    "internship",
    "openings",
    "off-campus",
    "apply",
    "careers",
)

_CAREER_LINK_RE = re.compile(
    r"(boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|careers\.|/careers|/jobs)",
    re.IGNORECASE,
)


class ExtractedVacancy(BaseModel):
    """Single vacancy extracted from a news or recruitment article."""

    company: str
    title: str
    application_url: str | None = None
    location: str = "Unspecified"
    summary: str = ""
    grad_years: list[int] = Field(default_factory=list)


class ArticleExtractionOutput(BaseModel):
    """Structured output schema for LLM-assisted article splitting."""

    vacancies: list[ExtractedVacancy] = Field(default_factory=list)


class ArticleIntelligenceExtractor:
    """Extracts individual job opportunities from recruitment articles."""

    def __init__(
        self,
        policy_engine: ExecutionPolicyEngine | None = None,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.policy_engine = policy_engine
        self.model_gateway = model_gateway

    def is_recruitment_article(self, item: RawDiscoveredItem) -> bool:
        """Deterministically check whether an article discusses hiring or vacancies."""
        text = f"{item.title} {item.raw_text} {html_to_clean_text(item.raw_html or '')}".lower()
        return any(kw in text for kw in _HIRING_KEYWORDS)

    def _deterministic_split(self, item: RawDiscoveredItem) -> list[RawDiscoveredItem]:
        """Extract vacancies deterministically when the article has clear career links in <li>/<p>."""
        if not item.raw_html:
            return []
        soup = BeautifulSoup(item.raw_html, "html.parser")
        results: list[RawDiscoveredItem] = []
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"]).strip()
            if not _CAREER_LINK_RE.search(href):
                continue
            parent_text = anchor.parent.get_text(" ", strip=True) if anchor.parent else anchor.get_text(" ", strip=True)
            link_text = anchor.get_text(" ", strip=True)
            # Heuristic: "Company - Role" or parent text
            company = item.company or ""
            title = link_text or item.title
            if " - " in parent_text:
                parts = [p.strip() for p in parent_text.split(" - ", 1)]
                company = company or parts[0][:120]
                title = parts[1][:180]
            elif " at " in parent_text.lower():
                idx = parent_text.lower().index(" at ")
                title = parent_text[:idx].strip()[:180]
                company = company or parent_text[idx + 4 :].split("(")[0].strip()[:120]

            results.append(
                RawDiscoveredItem(
                    source_name=item.source_name,
                    source_type=SourceType.ARTICLE,
                    source_url=item.source_url,
                    application_url=href,
                    company=company or "Unknown Company",
                    title=title,
                    raw_text=parent_text,
                    article_published_at=item.article_published_at,
                    published_at=None,  # Never confuse article date with original vacancy date
                    metadata={"extracted_by": "deterministic_link_parser"},
                )
            )
        return results

    async def extract_vacancies(
        self,
        item: RawDiscoveredItem,
        *,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> list[RawDiscoveredItem]:
        """Split an article into individual RawDiscoveredItems using deterministic-first + LLM escalation."""
        if not self.is_recruitment_article(item):
            return []

        det_items = self._deterministic_split(item)
        if det_items:
            return det_items

        # Escalate to LLM via policy engine when deterministic splitting cannot resolve vacancies
        llm_available = bool(self.model_gateway and self.model_gateway.has_available_provider())
        if self.policy_engine is not None:
            decision = await self.policy_engine.evaluate(
                TaskPolicyRequest(
                    task_type="article_vacancy_extraction",
                    session_id=session_id,
                    task_id=task_id,
                    deterministic_available=False,
                    external_llm_available=llm_available,
                    requires_reasoning=True,
                    estimated_tokens=1200,
                )
            )
            if not decision.allowed:
                return []
        elif not llm_available:
            return []

        assert self.model_gateway is not None
        clean_text = item.raw_text or html_to_clean_text(item.raw_html or "")
        prompt = (
            "Extract individual job/internship vacancies mentioned in this article. "
            "Do NOT invent application URLs; omit application_url if not explicitly present.\n\n"
            f"Article Title: {item.title}\n"
            f"Article URL: {item.source_url}\n"
            f"Content:\n{clean_text[:4000]}"
        )
        try:
            resp = await self.model_gateway.generate(
                ModelRequest(
                    messages=[
                        ModelMessage(
                            role="system",
                            content="Return JSON matching schema: {\"vacancies\": [{\"company\": str, \"title\": str, \"application_url\": str|null, \"location\": str, \"summary\": str, \"grad_years\": [int]}]}",
                        ),
                        ModelMessage(role="user", content=prompt),
                    ],
                    capability_tier="fast",
                    response_schema=ArticleExtractionOutput,
                    estimated_tokens=1200,
                ),
                session_id=session_id,
                task_id=task_id,
                agent_id="jobscout-article-intel",
            )
        except AllProvidersUnavailableError:
            return []

        parsed = ArticleExtractionOutput.model_validate(resp.parsed_output or {"vacancies": []})
        extracted: list[RawDiscoveredItem] = []
        for vac in parsed.vacancies:
            extracted.append(
                RawDiscoveredItem(
                    source_name=item.source_name,
                    source_type=SourceType.ARTICLE,
                    source_url=item.source_url,
                    application_url=vac.application_url,
                    company=vac.company,
                    title=vac.title,
                    raw_text=vac.summary or clean_text[:800],
                    location=vac.location,
                    article_published_at=item.article_published_at,
                    published_at=None,  # Keep article date strictly separate from vacancy date
                    metadata={
                        "extracted_by": "llm_escalation",
                        "grad_years": vac.grad_years,
                    },
                )
            )
        return extracted
