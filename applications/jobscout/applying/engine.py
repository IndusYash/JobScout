"""Universal application engine supporting ATS forms, generic pages, and gated-portal handoffs."""

import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from applications.jobscout.applying.answer_engine import RecruiterAnswerEngine
from applications.jobscout.models import (
    ApplicationAnswer,
    ApplicationFormField,
    ApplicationStatus,
    ApplicationVault,
    CandidateProfile,
    JobApplicationRecord,
)

_GATE_MARKERS = (
    ("captcha_detected", ("g-recaptcha", "hcaptcha", "cf-turnstile", "verify you are human", "captcha")),
    ("login_required", ("sign in to apply", "log in to continue", "login to apply", "create an account to apply")),
)

_AUTH_GATED_PORTALS = {"linkedin", "naukri", "internshala", "workday", "indeed", "wellfound"}


@dataclass(frozen=True)
class PortalClassification:
    """Identifies the target portal and whether direct automated submission is feasible."""

    portal: str
    supports_direct_form: bool
    default_reason: str | None = None


def classify_portal(url: str) -> PortalClassification:
    """Classify any job application URL across ATS boards and major job portals."""
    host = urlparse(url).netloc.lower()
    if "greenhouse.io" in host:
        return PortalClassification("greenhouse", True)
    if "lever.co" in host:
        return PortalClassification("lever", True)
    if "ashbyhq.com" in host:
        return PortalClassification("ashby", True)
    if "linkedin.com" in host:
        return PortalClassification("linkedin", False, "login_required")
    if "naukri.com" in host:
        return PortalClassification("naukri", False, "login_required")
    if "internshala.com" in host:
        return PortalClassification("internshala", False, "login_required")
    if "myworkdayjobs.com" in host or "workday.com" in host:
        return PortalClassification("workday", False, "login_required")
    if "indeed." in host:
        return PortalClassification("indeed", False, "login_required")
    if "wellfound.com" in host:
        return PortalClassification("wellfound", False, "login_required")
    return PortalClassification("generic", True)


def detect_access_gate(html: str, http_status: int | None = None) -> str | None:
    """Detect CAPTCHA or login walls without attempting to bypass them."""
    if http_status in (401, 403):
        return f"access_blocked_http_{http_status}"
    lowered = (html or "").lower()
    for reason, markers in _GATE_MARKERS:
        if any(m in lowered for m in markers):
            return reason
    return None


def _default_standard_fields() -> list[ApplicationFormField]:
    return [
        ApplicationFormField(field_name="full_name", question="Full Name", field_type="text", required=True),
        ApplicationFormField(field_name="email", question="Email Address", field_type="email", required=True),
        ApplicationFormField(field_name="phone", question="Phone Number", field_type="tel", required=True),
        ApplicationFormField(field_name="resume", question="Resume / CV", field_type="file", required=True),
        ApplicationFormField(field_name="linkedin_url", question="LinkedIn URL", field_type="url"),
        ApplicationFormField(field_name="github_url", question="GitHub URL", field_type="url"),
        ApplicationFormField(field_name="why_company", question="Why do you want to join this role?", field_type="textarea"),
    ]


def extract_form_fields_from_html(html: str) -> list[ApplicationFormField]:
    """Deterministically extract <input>, <textarea>, and <select> fields from an application page."""
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    labels_by_for: dict[str, str] = {}
    for lbl in soup.find_all("label"):
        for_id = lbl.get("for")
        if for_id:
            labels_by_for[str(for_id)] = lbl.get_text(" ", strip=True)

    fields: list[ApplicationFormField] = []
    seen_names: set[str] = set()

    for el in soup.find_all(["input", "textarea", "select"]):
        tag = el.name
        input_type = str(el.get("type") or ("textarea" if tag == "textarea" else "select" if tag == "select" else "text")).lower()
        if input_type in ("hidden", "submit", "button", "reset", "image"):
            continue

        field_name = str(el.get("name") or el.get("id") or "").strip()
        if not field_name or field_name in seen_names:
            continue
        seen_names.add(field_name)

        el_id = str(el.get("id") or "")
        question = labels_by_for.get(el_id, "")
        if not question:
            question = str(el.get("aria-label") or el.get("placeholder") or field_name).strip()
        question = re.sub(r"\s+", " ", question)

        options: list[str] = []
        if tag == "select":
            options = [
                opt.get_text(" ", strip=True)
                for opt in el.find_all("option")
                if opt.get_text(" ", strip=True) and opt.get("value", "") != ""
            ]

        fields.append(
            ApplicationFormField(
                field_name=field_name,
                question=question,
                field_type=input_type,
                required=el.has_attr("required") or el.get("aria-required") == "true",
                options=options,
            )
        )
    return fields


class ApplicationEngine:
    """Prepares answers for every website and submits directly where safe and permitted."""

    def __init__(self, answer_engine: RecruiterAnswerEngine) -> None:
        self.answer_engine = answer_engine

    async def prepare_application(
        self,
        *,
        user_id: str,
        opportunity_id: str,
        application_url: str,
        company: str,
        title: str,
        job_description: str,
        profile: CandidateProfile,
        vault: ApplicationVault,
        client: httpx.AsyncClient | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> JobApplicationRecord:
        """Inspect the application page, answer all recruiter questions, and draft a cover note."""
        portal_info = classify_portal(application_url)
        html = ""
        gate_reason: str | None = portal_info.default_reason

        if portal_info.supports_direct_form and application_url.startswith(("http://", "https://")):
            html, status_code = await self._fetch_html(application_url, client)
            detected = detect_access_gate(html, status_code)
            if detected:
                gate_reason = detected

        fields = extract_form_fields_from_html(html) if html else []
        if not fields:
            fields = _default_standard_fields()

        answers = await self.answer_engine.answer_fields(
            fields,
            profile,
            vault,
            company=company,
            title=title,
            job_description=job_description,
            session_id=session_id,
            task_id=task_id,
        )
        cover_note = await self.answer_engine.generate_cover_note(
            profile,
            vault,
            company=company,
            title=title,
            job_description=job_description,
            session_id=session_id,
            task_id=task_id,
        )

        needs_input = any(a.needs_user_input for a in answers)
        if gate_reason:
            status = ApplicationStatus.HANDOFF_REQUIRED
            manual_reason = gate_reason
        elif needs_input:
            status = ApplicationStatus.AWAITING_APPROVAL
            manual_reason = "missing_candidate_answers"
        else:
            status = ApplicationStatus.DRAFTED
            manual_reason = None

        return JobApplicationRecord(
            user_id=user_id,
            opportunity_id=opportunity_id,
            status=status,
            adapter_used=portal_info.portal,
            application_url=application_url,
            answers=answers,
            cover_note=cover_note,
            requires_manual_reason=manual_reason,
        )

    @staticmethod
    def can_auto_submit(
        *,
        vault: ApplicationVault,
        application: JobApplicationRecord,
        match_score: float,
        eligibility_status: str,
        verification_status: str,
        submitted_today: int,
    ) -> tuple[bool, str]:
        """Enforce strict guardrails before automatically submitting any application."""
        if not vault.auto_apply_enabled:
            return False, "auto_apply_disabled"
        if submitted_today >= vault.auto_apply_daily_limit:
            return False, "daily_limit_reached"
        if verification_status in ("CLOSED", "EXPIRED"):
            return False, f"opportunity_{verification_status.lower()}"
        if eligibility_status != "ELIGIBLE":
            return False, f"eligibility_{eligibility_status.lower()}"
        if match_score < vault.auto_apply_min_score:
            return False, "below_min_score"
        if application.adapter_used in _AUTH_GATED_PORTALS:
            return False, "portal_requires_login_handoff"
        if application.requires_manual_reason:
            return False, application.requires_manual_reason
        if any(a.needs_user_input for a in application.answers):
            return False, "missing_candidate_answers"
        return True, "ok"

    async def submit_application(
        self,
        application: JobApplicationRecord,
        *,
        dry_run: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> JobApplicationRecord:
        """Submit a prepared application where supported; never bypass CAPTCHA or login walls."""
        if application.requires_manual_reason or application.adapter_used in _AUTH_GATED_PORTALS:
            return application.model_copy(
                update={
                    "status": ApplicationStatus.HANDOFF_REQUIRED,
                    "requires_manual_reason": application.requires_manual_reason or "portal_requires_login_handoff",
                }
            )
        if any(a.needs_user_input for a in application.answers):
            return application.model_copy(
                update={
                    "status": ApplicationStatus.AWAITING_APPROVAL,
                    "requires_manual_reason": "missing_candidate_answers",
                }
            )

        if dry_run:
            return application.model_copy(
                update={
                    "status": ApplicationStatus.SUBMITTED,
                    "external_confirmation": f"dry-run:{application.adapter_used}",
                    "error_message": None,
                }
            )

        # Attempt browser submission via Playwright if installed for live direct forms
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError:
            return application.model_copy(
                update={
                    "status": ApplicationStatus.HANDOFF_REQUIRED,
                    "requires_manual_reason": "playwright_not_installed",
                }
            )

        return await self._submit_with_playwright(async_playwright, application, application.answers)

    @staticmethod
    async def _launch_browser(p):
        """Launch Playwright Chromium if present, otherwise fall back to installed Chrome or Edge."""
        last_err: Exception | None = None
        for kwargs in ({"headless": True}, {"headless": True, "channel": "chrome"}, {"headless": True, "channel": "msedge"}):
            try:
                return await p.chromium.launch(**kwargs)
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        raise last_err or RuntimeError("No Chromium/Chrome/Edge browser available")

    @staticmethod
    async def _submit_with_playwright(
        async_playwright_fn,
        application: JobApplicationRecord,
        answers: list[ApplicationAnswer],
    ) -> JobApplicationRecord:
        try:
            async with async_playwright_fn() as p:
                browser = await ApplicationEngine._launch_browser(p)
                page = await browser.new_page()
                await page.goto(application.application_url, wait_until="domcontentloaded", timeout=25000)
                html = await page.content()
                gate = detect_access_gate(html)
                if gate:
                    await browser.close()
                    return application.model_copy(
                        update={
                            "status": ApplicationStatus.HANDOFF_REQUIRED,
                            "requires_manual_reason": gate,
                        }
                    )

                for ans in answers:
                    if not ans.answer:
                        continue
                    selector = f'[name="{ans.field_name}"], #{ans.field_name}'
                    locator = page.locator(selector).first
                    if await locator.count() == 0:
                        continue
                    if ans.source == "resume_file":
                        try:
                            await locator.set_input_files(ans.answer)
                        except Exception:  # noqa: BLE001
                            await browser.close()
                            return application.model_copy(
                                update={
                                    "status": ApplicationStatus.HANDOFF_REQUIRED,
                                    "requires_manual_reason": "resume_upload_failed",
                                }
                            )
                    else:
                        tag = await locator.evaluate("el => el.tagName.toLowerCase()")
                        if tag == "select":
                            await locator.select_option(label=ans.answer)
                        else:
                            await locator.fill(ans.answer)

                submit_btn = page.locator(
                    'button[type="submit"], input[type="submit"], button:has-text("Submit"), button:has-text("Apply")'
                ).first
                if await submit_btn.count() == 0:
                    await browser.close()
                    return application.model_copy(
                        update={
                            "status": ApplicationStatus.HANDOFF_REQUIRED,
                            "requires_manual_reason": "submit_button_not_found",
                        }
                    )
                await submit_btn.click()
                await page.wait_for_timeout(1500)
                final_url = page.url
                await browser.close()
                return application.model_copy(
                    update={
                        "status": ApplicationStatus.SUBMITTED,
                        "external_confirmation": f"submitted:{final_url}",
                        "requires_manual_reason": None,
                        "error_message": None,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            return application.model_copy(
                update={
                    "status": ApplicationStatus.FAILED,
                    "error_message": str(exc),
                }
            )

    @staticmethod
    async def _fetch_html(url: str, client: httpx.AsyncClient | None) -> tuple[str, int | None]:
        headers = {"User-Agent": "JobScout/0.1 (public-career-assistant)"}
        try:
            if client is not None:
                resp = await client.get(url, headers=headers, timeout=15.0, follow_redirects=True)
            else:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as own:
                    resp = await own.get(url, headers=headers)
            return resp.text[:300_000], resp.status_code
        except httpx.HTTPError:
            return "", None
