"""JobScout persistence operations built on top of the framework StateStore."""

import base64
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from applications.jobscout.models import (
    ApplicationAnswer,
    ApplicationStatus,
    ApplicationVault,
    ApplicationVaultORM,
    CandidateProfile,
    CandidateProfileORM,
    ColdEmailLogORM,
    DailyDigestORM,
    DiscoverySourceORM,
    EligibilityAssessment,
    JobApplicationORM,
    JobApplicationRecord,
    NormalizedOpportunity,
    OpportunityORM,
    OpportunitySourceORM,
    UserOpportunityStateORM,
    UserOpportunityStatus,
    VerificationResult,
    VerificationStatus,
)
from applications.jobscout.profile.seed import default_mmmut_2027_profile
from framework.state.models import utc_now
from framework.state.store import StateStore


def _jaccard_similarity(text_a: str, text_b: str) -> float:
    toks_a = set(re.findall(r"[a-z0-9]+", text_a.lower()))
    toks_b = set(re.findall(r"[a-z0-9]+", text_b.lower()))
    if not toks_a or not toks_b:
        return 0.0
    return len(toks_a & toks_b) / len(toks_a | toks_b)


class JobScoutStore:
    """Domain repository for JobScout profiles, opportunities, provenance, and user trackers."""

    def __init__(self, state_store: StateStore) -> None:
        self.state_store = state_store

    async def get_or_seed_profile(self, user_id: str) -> CandidateProfile:
        """Fetch a user's candidate profile, seeding the default MMMUT 2027 profile if absent."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(CandidateProfileORM).where(CandidateProfileORM.user_id == user_id)
                )
            ).scalar_one_or_none()
            if row is not None:
                return CandidateProfile(
                    user_id=row.user_id,
                    name=row.name,
                    college=row.college,
                    degree=row.degree,
                    branch=row.branch,
                    graduation_year=row.graduation_year,
                    experience_years=row.experience_years,
                    skills=list(row.skills or []),
                    projects=list(row.projects or []),
                    target_roles=list(row.target_roles or []),
                    preferred_locations=list(row.preferred_locations or []),
                )

        seed = default_mmmut_2027_profile(user_id=user_id)
        await self.upsert_profile(seed)
        return seed

    async def upsert_profile(self, profile: CandidateProfile) -> CandidateProfile:
        """Create or update a user's candidate profile."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(CandidateProfileORM).where(
                        CandidateProfileORM.user_id == profile.user_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = CandidateProfileORM(
                    user_id=profile.user_id,
                    name=profile.name,
                    college=profile.college,
                    degree=profile.degree,
                    branch=profile.branch,
                    graduation_year=profile.graduation_year,
                    experience_years=profile.experience_years,
                    skills=profile.skills,
                    projects=profile.projects,
                    target_roles=profile.target_roles,
                    preferred_locations=profile.preferred_locations,
                )
                db.add(row)
            else:
                row.name = profile.name
                row.college = profile.college
                row.degree = profile.degree
                row.branch = profile.branch
                row.graduation_year = profile.graduation_year
                row.experience_years = profile.experience_years
                row.skills = profile.skills
                row.projects = profile.projects
                row.target_roles = profile.target_roles
                row.preferred_locations = profile.preferred_locations
                row.updated_at = utc_now()
            await db.commit()
            return profile

    async def register_source(
        self,
        *,
        name: str,
        source_type: str,
        adapter_name: str,
        base_url: str,
        config: dict[str, Any] | None = None,
        poll_interval_hours: int = 24,
    ) -> str:
        """Register or update a discovery source and return its ID."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(DiscoverySourceORM).where(DiscoverySourceORM.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                row = DiscoverySourceORM(
                    name=name,
                    source_type=source_type,
                    adapter_name=adapter_name,
                    base_url=base_url,
                    config_json=config or {},
                    poll_interval_hours=poll_interval_hours,
                )
                db.add(row)
                await db.flush()
            else:
                row.source_type = source_type
                row.adapter_name = adapter_name
                row.base_url = base_url
                row.config_json = config or {}
                row.poll_interval_hours = poll_interval_hours
            await db.commit()
            return row.id

    async def list_enabled_sources(self) -> list[dict[str, Any]]:
        """List all enabled discovery sources."""
        async with self.state_store.session_factory() as db:
            rows = (
                await db.execute(
                    select(DiscoverySourceORM).where(DiscoverySourceORM.enabled.is_(True))
                )
            ).scalars().all()
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "source_type": r.source_type,
                    "adapter_name": r.adapter_name,
                    "base_url": r.base_url,
                    "config": r.config_json or {},
                    "poll_interval_hours": r.poll_interval_hours,
                    "last_polled_at": r.last_polled_at,
                }
                for r in rows
            ]

    async def ensure_default_sources(self, *, sync_missing: bool = False) -> None:
        """Seed autonomous web search and free public job boards/forums."""
        existing = await self.list_enabled_sources()
        if existing and not sync_missing:
            return
        existing_names = {s["name"] for s in existing}
        defaults = [
            {
                "name": "startup_funding_radar",
                "source_type": "JOB_BOARD",
                "adapter_name": "hiring_news_rss",
                "base_url": "https://news.google.com/rss",
                "config": {"mode": "funding", "max_per_query": 15},
            },
            {
                "name": "google_news_hiring",
                "source_type": "ARTICLE",
                "adapter_name": "hiring_news_rss",
                "base_url": "https://news.google.com/rss",
                "config": {"mode": "hiring", "max_per_query": 15},
            },
            {
                "name": "hn_hiring",
                "source_type": "JOB_BOARD",
                "adapter_name": "hn_hiring",
                "base_url": "https://hn.algolia.com/api/v1",
                "config": {"max_comments": 30},
            },
            {
                "name": "weworkremotely",
                "source_type": "JOB_BOARD",
                "adapter_name": "weworkremotely",
                "base_url": "https://weworkremotely.com/categories/remote-programming-jobs.rss",
                "config": {},
            },
            {
                "name": "reddit_hiring",
                "source_type": "ARTICLE",
                "adapter_name": "reddit_hiring",
                "base_url": "https://www.reddit.com/r/developersIndia",
                "config": {
                    "subreddits": ["developersIndia", "forhire", "internships", "RemoteJobs"]
                },
            },
            {
                "name": "himalayas",
                "source_type": "JOB_BOARD",
                "adapter_name": "himalayas",
                "base_url": "https://himalayas.app/jobs/api/search",
                "config": {},
            },
            {
                "name": "jobicy",
                "source_type": "JOB_BOARD",
                "adapter_name": "jobicy",
                "base_url": "https://jobicy.com/api/v2/remote-jobs",
                "config": {"geos": ["apac", "anywhere"], "count": 50},
            },
            {
                "name": "jobspy_india",
                "source_type": "JOB_BOARD",
                "adapter_name": "jobspy",
                "base_url": "https://www.naukri.com",
                "config": {
                    "site_name": ["naukri", "indeed", "linkedin", "glassdoor", "google"],
                    "location": "India",
                    "country_indeed": "India",
                    "results_wanted": 15,
                },
            },
            {
                "name": "auto:web_search",
                "source_type": "JOB_BOARD",
                "adapter_name": "web_search",
                "base_url": "https://duckduckgo.com",
                "config": {"max_results_per_query": 5, "max_pages_to_fetch": 15},
            },
            {
                "name": "remoteok",
                "source_type": "JOB_BOARD",
                "adapter_name": "remoteok",
                "base_url": "https://remoteok.com/api",
                "config": {},
            },
            {
                "name": "remotive",
                "source_type": "JOB_BOARD",
                "adapter_name": "remotive",
                "base_url": "https://remotive.com/api/remote-jobs",
                "config": {"india_friendly": True},
            },
            {
                "name": "arbeitnow",
                "source_type": "JOB_BOARD",
                "adapter_name": "arbeitnow",
                "base_url": "https://www.arbeitnow.com/api/job-board-api",
                "config": {},
            },
        ]
        for src in defaults:
            if src["name"] not in existing_names:
                await self.register_source(**src)

    async def upsert_opportunity(
        self, opp: NormalizedOpportunity, source_id: str | None = None
    ) -> tuple[str, bool]:
        """Deduplicate by canonical_url or content_hash, persist provenance, return (id, is_new)."""
        async with self.state_store.session_factory() as db:
            existing = (
                await db.execute(
                    select(OpportunityORM).where(OpportunityORM.canonical_url == opp.canonical_url)
                )
            ).scalar_one_or_none()
            if existing is None:
                existing = (
                    await db.execute(
                        select(OpportunityORM).where(
                            OpportunityORM.content_hash == opp.content_hash
                        )
                    )
                ).scalar_one_or_none()
            if existing is None and opp.company:
                same_company = (
                    await db.execute(
                        select(OpportunityORM).where(
                            func.lower(OpportunityORM.company) == opp.company.strip().lower()
                        )
                    )
                ).scalars().all()
                for cand in same_company:
                    title_sim = _jaccard_similarity(cand.title, opp.title)
                    if title_sim < 0.75:
                        continue
                    # Require BOTH similar title and very similar description (or exact location if no desc)
                    if cand.description and opp.description:
                        desc_sim = _jaccard_similarity(
                            cand.description[:600], opp.description[:600]
                        )
                        if desc_sim >= 0.85:
                            existing = cand
                            break
                    elif cand.location.strip().lower() == opp.location.strip().lower():
                        existing = cand
                        break

            is_new = existing is None
            if existing is None:
                row = OpportunityORM(
                    canonical_url=opp.canonical_url,
                    content_hash=opp.content_hash,
                    company=opp.company,
                    title=opp.title,
                    description=opp.description,
                    location=opp.location,
                    work_mode=opp.work_mode,
                    experience_req=opp.experience_req,
                    grad_eligibility=opp.grad_eligibility,
                    skills_required=opp.skills_required,
                    skills_preferred=opp.skills_preferred,
                    salary_info=opp.salary_info,
                    employment_type=opp.employment_type,
                    published_at=opp.published_at,
                    deadline_at=opp.deadline_at,
                    verification_status=VerificationStatus.UNVERIFIED.value,
                    raw_metadata=opp.raw_metadata,
                )
                db.add(row)
                await db.flush()
                opp_id = row.id
            else:
                opp_id = existing.id
                if opp.description and len(opp.description) > len(existing.description):
                    existing.description = opp.description
                if opp.deadline_at and existing.deadline_at is None:
                    existing.deadline_at = opp.deadline_at

            # Record provenance link if not already recorded for this source_url
            prov_exists = (
                await db.execute(
                    select(OpportunitySourceORM).where(
                        OpportunitySourceORM.opportunity_id == opp_id,
                        OpportunitySourceORM.source_url == opp.source_url,
                    )
                )
            ).scalar_one_or_none()
            if prov_exists is None:
                db.add(
                    OpportunitySourceORM(
                        opportunity_id=opp_id,
                        source_id=source_id,
                        source_url=opp.source_url,
                        source_type=opp.source_type.value,
                        article_published_at=opp.article_published_at,
                    )
                )
            await db.commit()
            return opp_id, is_new

    async def update_verification(
        self, opportunity_id: str, result: VerificationResult
    ) -> None:
        """Persist independent verification outcome on an opportunity."""
        async with self.state_store.session_factory() as db:
            row = await db.get(OpportunityORM, opportunity_id)
            if row is None:
                return
            row.verification_status = result.status.value
            row.last_verified_at = utc_now()
            await db.commit()

    async def upsert_user_match(
        self, user_id: str, opportunity_id: str, assessment: EligibilityAssessment
    ) -> None:
        """Persist or refresh per-user eligibility match without clobbering user_status/notes."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(UserOpportunityStateORM).where(
                        UserOpportunityStateORM.user_id == user_id,
                        UserOpportunityStateORM.opportunity_id == opportunity_id,
                    )
                )
            ).scalar_one_or_none()
            explanation = assessment.model_dump(mode="json")
            if row is None:
                db.add(
                    UserOpportunityStateORM(
                        user_id=user_id,
                        opportunity_id=opportunity_id,
                        match_score=assessment.match_score,
                        eligibility_status=assessment.eligibility_status.value,
                        explanation=explanation,
                        user_status=UserOpportunityStatus.NEW.value,
                    )
                )
            else:
                row.match_score = assessment.match_score
                row.eligibility_status = assessment.eligibility_status.value
                row.explanation = explanation
            await db.commit()

    async def update_user_opportunity_status(
        self,
        user_id: str,
        opportunity_id: str,
        user_status: UserOpportunityStatus,
        notes: str | None = None,
    ) -> None:
        """Update a user's personal tracker status (e.g., SAVED, APPLIED) for an opportunity."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(UserOpportunityStateORM).where(
                        UserOpportunityStateORM.user_id == user_id,
                        UserOpportunityStateORM.opportunity_id == opportunity_id,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise KeyError(f"User opportunity state not found for {opportunity_id}")
            row.user_status = user_status.value
            if user_status == UserOpportunityStatus.APPLIED and row.applied_at is None:
                row.applied_at = utc_now()
            if notes is not None:
                row.notes = notes
            await db.commit()

    async def delete_user_opportunity(self, user_id: str, opportunity_id: str) -> None:
        """Soft-delete an opportunity from a user's inbox so future searches won't re-add it."""
        await self.update_user_opportunity_status(
            user_id, opportunity_id, UserOpportunityStatus.DELETED
        )

    async def list_user_opportunities(
        self, user_id: str, *, min_score: float = 0.0
    ) -> list[dict[str, Any]]:
        """List matched opportunities for a user ordered by match_score descending."""
        async with self.state_store.session_factory() as db:
            stmt = (
                select(UserOpportunityStateORM, OpportunityORM)
                .join(
                    OpportunityORM,
                    UserOpportunityStateORM.opportunity_id == OpportunityORM.id,
                )
                .where(
                    UserOpportunityStateORM.user_id == user_id,
                    UserOpportunityStateORM.match_score >= min_score,
                    UserOpportunityStateORM.user_status != UserOpportunityStatus.DELETED.value,
                )
                .order_by(UserOpportunityStateORM.match_score.desc())
            )
            rows = (await db.execute(stmt)).all()
            results: list[dict[str, Any]] = []
            for state_row, opp_row in rows:
                loc_lower = f"{opp_row.location} {opp_row.work_mode}".lower()
                if any(
                    city in loc_lower
                    for city in (
                        "india",
                        "bengaluru",
                        "bangalore",
                        "hyderabad",
                        "pune",
                        "delhi",
                        "noida",
                        "gurgaon",
                        "mumbai",
                        "chennai",
                        "kolkata",
                    )
                ):
                    loc_category = "India"
                elif "remote" in loc_lower or "worldwide" in loc_lower or "anywhere" in loc_lower:
                    loc_category = "Remote"
                else:
                    loc_category = "Other"

                results.append(
                    {
                        "opportunity_id": opp_row.id,
                        "company": opp_row.company,
                        "title": opp_row.title,
                        "location": opp_row.location,
                        "location_category": loc_category,
                        "work_mode": opp_row.work_mode,
                        "employment_type": opp_row.employment_type,
                        "canonical_url": opp_row.canonical_url,
                        "verification_status": opp_row.verification_status,
                        "published_at": opp_row.published_at.isoformat()
                        if opp_row.published_at
                        else None,
                        "first_discovered_at": opp_row.first_discovered_at.isoformat(),
                        "deadline_at": opp_row.deadline_at.isoformat()
                        if opp_row.deadline_at
                        else None,
                        "match_score": state_row.match_score,
                        "eligibility_status": state_row.eligibility_status,
                        "explanation": state_row.explanation,
                        "user_status": state_row.user_status,
                        "notes": state_row.notes,
                    }
                )
            return results

    async def save_daily_digest(
        self,
        *,
        user_id: str,
        session_id: str | None,
        new_discovered_count: int,
        newly_published_count: int,
        still_open_count: int,
        summary_markdown: str,
    ) -> str:
        """Persist a daily digest record and return its ID."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        async with self.state_store.session_factory() as db:
            row = DailyDigestORM(
                user_id=user_id,
                session_id=session_id,
                digest_date=today,
                new_discovered_count=new_discovered_count,
                newly_published_count=newly_published_count,
                still_open_count=still_open_count,
                summary_markdown=summary_markdown,
            )
            db.add(row)
            await db.commit()
            return row.id

    async def list_digests(self, user_id: str, limit: int = 14) -> list[dict[str, Any]]:
        """List recent daily digests for a user."""
        async with self.state_store.session_factory() as db:
            stmt = (
                select(DailyDigestORM)
                .where(DailyDigestORM.user_id == user_id)
                .order_by(DailyDigestORM.created_at.desc())
                .limit(limit)
            )
            rows = (await db.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "session_id": r.session_id,
                    "digest_date": r.digest_date,
                    "new_discovered_count": r.new_discovered_count,
                    "newly_published_count": r.newly_published_count,
                    "still_open_count": r.still_open_count,
                    "summary_markdown": r.summary_markdown,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    # --- Application Vault & Autonomous Applying Persistence ---

    async def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None:
        """Fetch a canonical opportunity record including its description."""
        async with self.state_store.session_factory() as db:
            row = await db.get(OpportunityORM, opportunity_id)
            if row is None:
                return None
            return {
                "opportunity_id": row.id,
                "canonical_url": row.canonical_url,
                "company": row.company,
                "title": row.title,
                "description": row.description,
                "location": row.location,
                "work_mode": row.work_mode,
                "employment_type": row.employment_type,
                "verification_status": row.verification_status,
            }

    @staticmethod
    def _vault_from_orm(row: ApplicationVaultORM) -> ApplicationVault:
        return ApplicationVault(
            user_id=row.user_id,
            full_name=row.full_name,
            email=row.email,
            phone=row.phone,
            location=row.location,
            linkedin_url=row.linkedin_url,
            github_url=row.github_url,
            portfolio_url=row.portfolio_url,
            work_authorization=row.work_authorization,
            needs_sponsorship=row.needs_sponsorship,
            willing_to_relocate=row.willing_to_relocate,
            notice_period=row.notice_period,
            availability_date=row.availability_date,
            expected_ctc=row.expected_ctc,
            cgpa=row.cgpa,
            resume_filename=row.resume_filename,
            resume_text=row.resume_text,
            resume_path=row.resume_path,
            has_stored_resume=bool(row.resume_content_b64 or row.resume_path),
            custom_qa=dict(row.custom_qa or {}),
            auto_apply_enabled=row.auto_apply_enabled,
            auto_apply_min_score=row.auto_apply_min_score,
            auto_apply_daily_limit=row.auto_apply_daily_limit,
        )

    async def get_or_create_vault(self, user_id: str) -> ApplicationVault:
        """Fetch a user's application vault, creating an empty default if absent."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(ApplicationVaultORM).where(ApplicationVaultORM.user_id == user_id)
                )
            ).scalar_one_or_none()
            if row is not None:
                return self._vault_from_orm(row)
        default_vault = ApplicationVault(user_id=user_id)
        return await self.upsert_vault(default_vault)

    async def upsert_vault(self, vault: ApplicationVault) -> ApplicationVault:
        """Create or update a user's application vault."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(ApplicationVaultORM).where(
                        ApplicationVaultORM.user_id == vault.user_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = ApplicationVaultORM(
                    user_id=vault.user_id,
                    full_name=vault.full_name,
                    email=vault.email,
                    phone=vault.phone,
                    location=vault.location,
                    linkedin_url=vault.linkedin_url,
                    github_url=vault.github_url,
                    portfolio_url=vault.portfolio_url,
                    work_authorization=vault.work_authorization,
                    needs_sponsorship=vault.needs_sponsorship,
                    willing_to_relocate=vault.willing_to_relocate,
                    notice_period=vault.notice_period,
                    availability_date=vault.availability_date,
                    expected_ctc=vault.expected_ctc,
                    cgpa=vault.cgpa,
                    resume_filename=vault.resume_filename,
                    resume_text=vault.resume_text,
                    resume_path=vault.resume_path,
                    custom_qa=vault.custom_qa,
                    auto_apply_enabled=vault.auto_apply_enabled,
                    auto_apply_min_score=vault.auto_apply_min_score,
                    auto_apply_daily_limit=vault.auto_apply_daily_limit,
                )
                db.add(row)
            else:
                row.full_name = vault.full_name
                row.email = vault.email
                row.phone = vault.phone
                row.location = vault.location
                row.linkedin_url = vault.linkedin_url
                row.github_url = vault.github_url
                row.portfolio_url = vault.portfolio_url
                row.work_authorization = vault.work_authorization
                row.needs_sponsorship = vault.needs_sponsorship
                row.willing_to_relocate = vault.willing_to_relocate
                row.notice_period = vault.notice_period
                row.availability_date = vault.availability_date
                row.expected_ctc = vault.expected_ctc
                row.cgpa = vault.cgpa
                row.resume_filename = vault.resume_filename
                row.resume_text = vault.resume_text
                row.resume_path = vault.resume_path
                row.custom_qa = vault.custom_qa
                row.auto_apply_enabled = vault.auto_apply_enabled
                row.auto_apply_min_score = vault.auto_apply_min_score
                row.auto_apply_daily_limit = vault.auto_apply_daily_limit
                row.updated_at = utc_now()
            await db.commit()
            return vault

    async def save_custom_qa(
        self, user_id: str, question: str, answer: str
    ) -> ApplicationVault:
        """Persist a reusable recruiter question/answer pair in the user's vault."""
        vault = await self.get_or_create_vault(user_id)
        updated_qa = dict(vault.custom_qa)
        updated_qa[question.strip()] = answer.strip()
        return await self.upsert_vault(vault.model_copy(update={"custom_qa": updated_qa}))

    async def save_stored_resume(
        self,
        user_id: str,
        *,
        filename: str,
        resume_bytes: bytes | None,
        resume_text: str,
    ) -> ApplicationVault:
        """Persist uploaded resume bytes (base64) and text directly in the database."""
        await self.get_or_create_vault(user_id)
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(ApplicationVaultORM).where(ApplicationVaultORM.user_id == user_id)
                )
            ).scalar_one()
            if filename:
                row.resume_filename = filename
            if resume_text:
                row.resume_text = resume_text
            if resume_bytes:
                row.resume_content_b64 = base64.b64encode(resume_bytes).decode("ascii")
            row.updated_at = utc_now()
            await db.commit()
            return self._vault_from_orm(row)

    async def get_stored_resume(self, user_id: str) -> tuple[bytes | None, str | None]:
        """Return (resume_bytes, resume_filename) stored in Postgres/SQLite for a user."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(ApplicationVaultORM).where(ApplicationVaultORM.user_id == user_id)
                )
            ).scalar_one_or_none()
            if row is None or not row.resume_content_b64:
                return None, (row.resume_filename if row and row.resume_filename else None)
            return base64.b64decode(row.resume_content_b64.encode("ascii")), (
                row.resume_filename or "resume.pdf"
            )

    @staticmethod
    def _app_from_orm(row: JobApplicationORM) -> JobApplicationRecord:
        return JobApplicationRecord(
            id=row.id,
            user_id=row.user_id,
            opportunity_id=row.opportunity_id,
            status=ApplicationStatus(row.status),
            adapter_used=row.adapter_used,
            application_url=row.application_url,
            answers=[ApplicationAnswer.model_validate(a) for a in (row.answers_json or [])],
            cover_note=row.cover_note,
            requires_manual_reason=row.requires_manual_reason,
            external_confirmation=row.external_confirmation,
            error_message=row.error_message,
            submitted_at=row.submitted_at.isoformat() if row.submitted_at else None,
        )

    async def upsert_application(self, app_rec: JobApplicationRecord) -> JobApplicationRecord:
        """Create or update a user's application draft or submission record."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(JobApplicationORM).where(
                        JobApplicationORM.user_id == app_rec.user_id,
                        JobApplicationORM.opportunity_id == app_rec.opportunity_id,
                    )
                )
            ).scalar_one_or_none()
            answers_dump = [a.model_dump(mode="json") for a in app_rec.answers]
            if row is None:
                row = JobApplicationORM(
                    user_id=app_rec.user_id,
                    opportunity_id=app_rec.opportunity_id,
                    status=app_rec.status.value,
                    adapter_used=app_rec.adapter_used,
                    application_url=app_rec.application_url,
                    answers_json=answers_dump,
                    cover_note=app_rec.cover_note,
                    requires_manual_reason=app_rec.requires_manual_reason,
                    external_confirmation=app_rec.external_confirmation,
                    error_message=app_rec.error_message,
                    submitted_at=utc_now()
                    if app_rec.status == ApplicationStatus.SUBMITTED
                    else None,
                )
                db.add(row)
                await db.flush()
            else:
                row.status = app_rec.status.value
                row.adapter_used = app_rec.adapter_used
                row.application_url = app_rec.application_url
                row.answers_json = answers_dump
                row.cover_note = app_rec.cover_note
                row.requires_manual_reason = app_rec.requires_manual_reason
                row.external_confirmation = app_rec.external_confirmation
                row.error_message = app_rec.error_message
                if app_rec.status == ApplicationStatus.SUBMITTED and row.submitted_at is None:
                    row.submitted_at = utc_now()
                row.updated_at = utc_now()
            await db.commit()
            return self._app_from_orm(row)

    async def get_application(
        self, user_id: str, opportunity_id: str
    ) -> JobApplicationRecord | None:
        """Fetch an application record for a given user and opportunity."""
        async with self.state_store.session_factory() as db:
            row = (
                await db.execute(
                    select(JobApplicationORM).where(
                        JobApplicationORM.user_id == user_id,
                        JobApplicationORM.opportunity_id == opportunity_id,
                    )
                )
            ).scalar_one_or_none()
            return self._app_from_orm(row) if row is not None else None

    async def list_applications(self, user_id: str) -> list[dict[str, Any]]:
        """List all drafted/submitted applications for a user with company and title."""
        async with self.state_store.session_factory() as db:
            stmt = (
                select(JobApplicationORM, OpportunityORM)
                .join(OpportunityORM, JobApplicationORM.opportunity_id == OpportunityORM.id)
                .where(JobApplicationORM.user_id == user_id)
                .order_by(JobApplicationORM.updated_at.desc())
            )
            rows = (await db.execute(stmt)).all()
            return [
                {
                    **self._app_from_orm(app_row).model_dump(mode="json"),
                    "company": opp_row.company,
                    "title": opp_row.title,
                    "location": opp_row.location,
                }
                for app_row, opp_row in rows
            ]

    async def count_submitted_today(self, user_id: str) -> int:
        """Count how many applications were submitted by this user in the current UTC day."""
        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        async with self.state_store.session_factory() as db:
            rows = (
                await db.execute(
                    select(JobApplicationORM.id).where(
                        JobApplicationORM.user_id == user_id,
                        JobApplicationORM.status == ApplicationStatus.SUBMITTED.value,
                        JobApplicationORM.submitted_at >= today_start,
                    )
                )
            ).all()
            return len(rows)

    async def log_cold_email(
        self,
        *,
        user_id: str,
        to_email: str,
        subject: str,
        body: str,
        resume_filename: str | None = None,
        status: str = "SENT",
        error_message: str | None = None,
    ) -> dict[str, Any]:
        """Persist a cold email send attempt in SQLite/PostgreSQL."""
        async with self.state_store.session_factory() as db:
            row = ColdEmailLogORM(
                user_id=user_id,
                to_email=to_email.strip().lower(),
                subject=subject,
                body=body,
                resume_filename=resume_filename,
                status=status,
                error_message=error_message,
            )
            db.add(row)
            await db.commit()
            return {
                "id": row.id,
                "to_email": row.to_email,
                "subject": row.subject,
                "resume_filename": row.resume_filename,
                "status": row.status,
                "error_message": row.error_message,
                "sent_at": row.sent_at.isoformat(),
            }

    async def list_cold_emails(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """List recent cold emails sent by this user."""
        async with self.state_store.session_factory() as db:
            stmt = (
                select(ColdEmailLogORM)
                .where(ColdEmailLogORM.user_id == user_id)
                .order_by(ColdEmailLogORM.sent_at.desc())
                .limit(limit)
            )
            rows = (await db.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "to_email": r.to_email,
                    "subject": r.subject,
                    "resume_filename": r.resume_filename,
                    "status": r.status,
                    "error_message": r.error_message,
                    "sent_at": r.sent_at.isoformat(),
                }
                for r in rows
            ]
