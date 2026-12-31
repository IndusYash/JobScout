"""Deterministic-first + grounded LLM engine for recruiter screening questions."""

import re

from pydantic import BaseModel

from applications.jobscout.models import (
    ApplicationAnswer,
    ApplicationFormField,
    ApplicationVault,
    CandidateProfile,
)
from framework.models.contracts import (
    AllProvidersUnavailableError,
    ModelMessage,
    ModelRequest,
)
from framework.models.gateway import ModelGateway
from framework.policies.engine import ExecutionPolicyEngine, TaskPolicyRequest

_OPEN_ENDED_RE = re.compile(
    r"(why\s+(?:do you want|are you interested|us|this role|this company)|"
    r"tell us about|describe|project|proud of|cover letter|additional information|"
    r"what excites you|how would you|experience with|fit for this role|about yourself|"
    r"motivation|challenge you solved|summary|pitch|why should we hire)",
    re.IGNORECASE,
)

_SENSITIVE_UNKNOWN_RE = re.compile(
    r"(ssn|social security|passport|aadhaar|pan number|visa number|"
    r"background check|criminal|disability|veteran|ethnicity|race|gender)",
    re.IGNORECASE,
)


class _LLMAnswerOutput(BaseModel):
    answer: str
    cannot_answer_safely: bool = False


class _CoverNoteOutput(BaseModel):
    cover_note: str


def _normalize_question(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", text.lower())).strip()


def _pick_best_option(desired: str, options: list[str]) -> str:
    if not options:
        return desired
    desired_low = desired.strip().lower()
    for opt in options:
        if opt.strip().lower() == desired_low:
            return opt
    for opt in options:
        if desired_low and (desired_low in opt.lower() or opt.lower() in desired_low):
            return opt
    if desired_low in ("yes", "true", "authorized"):
        for opt in options:
            if opt.strip().lower().startswith("yes"):
                return opt
    if desired_low in ("no", "false"):
        for opt in options:
            if opt.strip().lower().startswith("no"):
                return opt
    return options[0]


class RecruiterAnswerEngine:
    """Answers job application form fields using the candidate vault first, then grounded LLM."""

    def __init__(
        self,
        model_gateway: ModelGateway | None = None,
        policy_engine: ExecutionPolicyEngine | None = None,
    ) -> None:
        self.model_gateway = model_gateway
        self.policy_engine = policy_engine

    def _match_vault_field(
        self,
        field: ApplicationFormField,
        profile: CandidateProfile,
        vault: ApplicationVault,
    ) -> ApplicationAnswer | None:
        q = f"{field.field_name} {field.question}".lower()

        if field.field_type == "file" or "resume" in q or "cv" in q:
            if vault.resume_filename or vault.resume_path:
                return ApplicationAnswer(
                    field_name=field.field_name,
                    question=field.question,
                    answer=vault.resume_path or vault.resume_filename,
                    source="resume_file",
                    confidence=1.0,
                )
            return ApplicationAnswer(
                field_name=field.field_name,
                question=field.question,
                answer="",
                source="needs_user_input",
                confidence=0.0,
                needs_user_input=True,
            )

        mappings: list[tuple[tuple[str, ...], str]] = [
            (("first name", "first_name", "firstname"), (vault.full_name or profile.name).split()[0] if (vault.full_name or profile.name).strip() else ""),
            (("last name", "last_name", "lastname"), " ".join((vault.full_name or profile.name).split()[1:]) if len((vault.full_name or profile.name).split()) > 1 else ""),
            (("full name", "your name", "candidate name", "name"), vault.full_name or profile.name),
            (("email", "e-mail"), vault.email),
            (("phone", "mobile", "contact number", "tel"), vault.phone),
            (("linkedin",), vault.linkedin_url),
            (("github",), vault.github_url),
            (("portfolio", "website", "personal site"), vault.portfolio_url),
            (("college", "university", "school", "institution"), profile.college),
            (("degree",), profile.degree),
            (("branch", "major", "field of study", "discipline"), profile.branch),
            (("graduation year", "grad year", "batch", "year of graduation"), str(profile.graduation_year)),
            (("cgpa", "gpa", "grade"), vault.cgpa),
            (("years of experience", "total experience", "experience years", "how many years"), str(profile.experience_years)),
            (("work authorization", "authorized to work", "legally authorized"), vault.work_authorization),
            (("sponsorship", "visa sponsor"), vault.needs_sponsorship),
            (("relocate", "relocation"), "Yes" if vault.willing_to_relocate else "No"),
            (("notice period",), vault.notice_period),
            (("available", "availability", "start date", "earliest start"), vault.availability_date or vault.notice_period),
            (("expected ctc", "expected salary", "salary expectation", "compensation"), vault.expected_ctc),
            (("current location", "city", "location", "address"), vault.location),
        ]

        for keywords, value in mappings:
            if any(kw in q for kw in keywords):
                if not value:
                    return ApplicationAnswer(
                        field_name=field.field_name,
                        question=field.question,
                        answer="",
                        source="needs_user_input",
                        confidence=0.0,
                        needs_user_input=True,
                    )
                final_val = (
                    _pick_best_option(value, field.options)
                    if field.field_type in ("select", "radio") and field.options
                    else value
                )
                return ApplicationAnswer(
                    field_name=field.field_name,
                    question=field.question,
                    answer=final_val,
                    source="vault",
                    confidence=1.0,
                )

        # Check saved custom Q&A pairs
        norm_q = _normalize_question(field.question)
        for saved_q, saved_a in vault.custom_qa.items():
            norm_saved = _normalize_question(saved_q)
            if not norm_saved:
                continue
            if norm_saved in norm_q or norm_q in norm_saved:
                final_val = (
                    _pick_best_option(saved_a, field.options)
                    if field.field_type in ("select", "radio") and field.options
                    else saved_a
                )
                return ApplicationAnswer(
                    field_name=field.field_name,
                    question=field.question,
                    answer=final_val,
                    source="custom_qa",
                    confidence=0.95,
                )
        return None

    async def answer_fields(
        self,
        fields: list[ApplicationFormField],
        profile: CandidateProfile,
        vault: ApplicationVault,
        *,
        company: str,
        title: str,
        job_description: str = "",
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> list[ApplicationAnswer]:
        """Answer every field deterministically where possible, escalating open-ended questions to LLM."""
        answers: list[ApplicationAnswer] = []
        for field in fields:
            direct = self._match_vault_field(field, profile, vault)
            if direct is not None:
                answers.append(direct)
                continue

            if _SENSITIVE_UNKNOWN_RE.search(f"{field.field_name} {field.question}"):
                answers.append(
                    ApplicationAnswer(
                        field_name=field.field_name,
                        question=field.question,
                        answer="",
                        source="needs_user_input",
                        confidence=0.0,
                        needs_user_input=True,
                    )
                )
                continue

            if _OPEN_ENDED_RE.search(field.question) or field.field_type == "textarea":
                llm_ans = await self._answer_with_llm(
                    field,
                    profile,
                    vault,
                    company=company,
                    title=title,
                    job_description=job_description,
                    session_id=session_id,
                    task_id=task_id,
                )
                answers.append(llm_ans)
                continue

            # Unknown factual field: never fabricate
            answers.append(
                ApplicationAnswer(
                    field_name=field.field_name,
                    question=field.question,
                    answer="",
                    source="needs_user_input",
                    confidence=0.0,
                    needs_user_input=True,
                )
            )
        return answers

    async def _answer_with_llm(
        self,
        field: ApplicationFormField,
        profile: CandidateProfile,
        vault: ApplicationVault,
        *,
        company: str,
        title: str,
        job_description: str,
        session_id: str | None,
        task_id: str | None,
    ) -> ApplicationAnswer:
        llm_available = bool(self.model_gateway and self.model_gateway.has_available_provider())
        if self.policy_engine is not None:
            decision = await self.policy_engine.evaluate(
                TaskPolicyRequest(
                    task_type="jobscout_answer_question",
                    session_id=session_id,
                    task_id=task_id,
                    deterministic_available=False,
                    external_llm_available=llm_available,
                    requires_reasoning=True,
                    estimated_tokens=900,
                )
            )
            if not decision.allowed:
                return self._fallback_draft(field, profile, company=company, title=title)
        elif not llm_available:
            return self._fallback_draft(field, profile, company=company, title=title)

        assert self.model_gateway is not None
        projects_str = "; ".join(
            f"{p.get('name', '')} ({p.get('area', '')})" for p in profile.projects
        )
        options_hint = f"\nAllowed options: {field.options}" if field.options else ""
        prompt = (
            "Answer the recruiter's application question truthfully and concisely (2-5 sentences) "
            "using ONLY the candidate facts below. Do NOT invent employers, GPAs, salaries, or visas. "
            "If the question asks for a personal fact missing below, set cannot_answer_safely=true.\n\n"
            f"Target Role: {title} at {company}\n"
            f"Job Description Snippet: {job_description[:1200]}\n\n"
            f"Candidate: {vault.full_name or profile.name}, {profile.degree} {profile.branch} ({profile.graduation_year}), {profile.college}\n"
            f"Experience: {profile.experience_years} years\n"
            f"Skills: {', '.join(profile.skills)}\n"
            f"Projects: {projects_str}\n"
            f"Resume Excerpt: {vault.resume_text[:1500]}\n\n"
            f"Question: {field.question}{options_hint}"
        )
        try:
            resp = await self.model_gateway.generate(
                ModelRequest(
                    messages=[
                        ModelMessage(
                            role="system",
                            content='Return JSON matching: {"answer": str, "cannot_answer_safely": bool}',
                        ),
                        ModelMessage(role="user", content=prompt),
                    ],
                    capability_tier="fast",
                    response_schema=_LLMAnswerOutput,
                    estimated_tokens=900,
                ),
                session_id=session_id,
                task_id=task_id,
                agent_id="jobscout-answer-engine",
            )
            parsed = _LLMAnswerOutput.model_validate(resp.parsed_output or {"answer": ""})
            if parsed.cannot_answer_safely or not parsed.answer.strip():
                return ApplicationAnswer(
                    field_name=field.field_name,
                    question=field.question,
                    answer="",
                    source="needs_user_input",
                    confidence=0.0,
                    needs_user_input=True,
                )
            ans_text = parsed.answer.strip()
            if field.options:
                ans_text = _pick_best_option(ans_text, field.options)
            return ApplicationAnswer(
                field_name=field.field_name,
                question=field.question,
                answer=ans_text,
                source="llm_grounded",
                confidence=0.85,
            )
        except AllProvidersUnavailableError:
            return self._fallback_draft(field, profile, company=company, title=title)

    @staticmethod
    def _fallback_draft(
        field: ApplicationFormField,
        profile: CandidateProfile,
        *,
        company: str,
        title: str,
    ) -> ApplicationAnswer:
        skills_preview = ", ".join(profile.skills[:5]) or "software engineering"
        proj_names = ", ".join(p.get("name", "") for p in profile.projects[:2] if p.get("name"))
        proj_clause = f", including {proj_names}" if proj_names else ""
        draft = (
            f"I am excited to apply for the {title} role at {company}. "
            f"As a {profile.degree} {profile.branch} ({profile.graduation_year}) candidate with hands-on "
            f"experience in {skills_preview}{proj_clause}, I am eager to contribute and learn quickly on the team."
        )
        return ApplicationAnswer(
            field_name=field.field_name,
            question=field.question,
            answer=draft,
            source="template_draft",
            confidence=0.6,
            needs_user_input=False,
        )

    async def generate_cover_note(
        self,
        profile: CandidateProfile,
        vault: ApplicationVault,
        *,
        company: str,
        title: str,
        job_description: str = "",
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> str:
        """Generate a short, tailored application note grounded in the candidate's profile."""
        if self.model_gateway and self.model_gateway.has_available_provider():
            try:
                projects_str = ", ".join(
                    p.get("name", "") for p in profile.projects[:3] if p.get("name")
                )
                resp = await self.model_gateway.generate(
                    ModelRequest(
                        messages=[
                            ModelMessage(
                                role="system",
                                content='Return JSON matching: {"cover_note": str}',
                            ),
                            ModelMessage(
                                role="user",
                                content=(
                                    f"Write a concise 3-sentence recruiter note for {title} at {company}. "
                                    f"Candidate: {vault.full_name or profile.name}, {profile.degree} {profile.branch} "
                                    f"({profile.graduation_year}), skills: {', '.join(profile.skills[:10])}, "
                                    f"projects: {projects_str}. JD snippet: {job_description[:800]}"
                                ),
                            ),
                        ],
                        capability_tier="fast",
                        response_schema=_CoverNoteOutput,
                        estimated_tokens=500,
                    ),
                    session_id=session_id,
                    task_id=task_id,
                    agent_id="jobscout-cover-note",
                )
                parsed = _CoverNoteOutput.model_validate(resp.parsed_output or {"cover_note": ""})
                if parsed.cover_note.strip():
                    return parsed.cover_note.strip()
            except AllProvidersUnavailableError:
                pass

        return self._fallback_draft(
            ApplicationFormField(field_name="cover_note", question="Cover note"),
            profile,
            company=company,
            title=title,
        ).answer
