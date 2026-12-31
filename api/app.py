"""FastAPI application exposing Harness Control Plane and JobScout endpoints."""

import asyncio
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from applications.jobscout.applying.answer_engine import RecruiterAnswerEngine
from applications.jobscout.applying.cold_email import (
    draft_cold_email,
    fetch_post_text_from_url,
    is_smtp_configured,
    revise_cold_email,
    send_smtp_email,
)
from applications.jobscout.applying.engine import ApplicationEngine
from applications.jobscout.models import (
    ApplicationStatus,
    ApplicationVault,
    CandidateProfile,
    UserOpportunityStatus,
)
from applications.jobscout.profile.resume_parser import (
    extract_contact_info_from_resume,
    extract_text_from_pdf_bytes,
    parse_resume_text,
)
from applications.jobscout.reporting.telegram import (
    format_application_update,
    format_batch_summary,
    format_discovery_summary,
    is_telegram_configured,
    send_telegram_message,
)
from applications.jobscout.store import JobScoutStore
from applications.jobscout.workflow import build_jobscout_runtime, run_daily_discovery
from framework.auth import (
    create_access_token,
    hash_password,
    verify_access_token,
    verify_password,
)
from framework.config import HarnessSettings
from framework.evaluation.runner import HarnessBenchmarkRunner
from framework.models.gateway import ModelGateway
from framework.models.providers import GroqProvider, OpenRouterProvider
from framework.state.store import StateStore


class ApprovalDecisionBody(BaseModel):
    approved: bool
    decided_by: str = "user"
    note: str | None = None


class OpportunityPatchBody(BaseModel):
    user_status: UserOpportunityStatus
    notes: str | None = None


class SourceCreateBody(BaseModel):
    name: str
    source_type: str = "JOB_BOARD"
    adapter_name: str
    base_url: str
    config: dict[str, Any] = Field(default_factory=dict)
    poll_interval_hours: int = 24


class AuthRegisterBody(BaseModel):
    email: str
    password: str = Field(min_length=6)
    display_name: str = ""


class AuthLoginBody(BaseModel):
    email: str
    password: str


class CustomQABody(BaseModel):
    question: str
    answer: str


class SubmitApplicationBody(BaseModel):
    dry_run: bool = False


class ApplyBatchBody(BaseModel):
    dry_run: bool = False
    limit: int | None = None


class ColdEmailDraftBody(BaseModel):
    post_text: str = ""
    post_url: str = ""


class ColdEmailReviseBody(BaseModel):
    subject: str
    body: str
    instruction: str
    post_text: str = ""


def _build_default_gateway(settings: HarnessSettings) -> ModelGateway:
    load_dotenv()
    gw = ModelGateway()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        gw.register_provider(
            GroqProvider(
                api_key=groq_key,
                default_models={
                    "fast": settings.groq_fast_model,
                    "reasoning": settings.groq_reasoning_model,
                },
            )
        )
    or_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if or_key:
        gw.register_provider(
            OpenRouterProvider(
                api_key=or_key,
                default_models={
                    "fast": settings.openrouter_fast_model,
                    "reasoning": settings.openrouter_reasoning_model,
                },
            )
        )
    return gw


def create_app(
    *,
    database_url: str | None = None,
    model_gateway: ModelGateway | None = None,
    http_client: httpx.AsyncClient | None = None,
    enable_scheduler: bool | None = None,
) -> FastAPI:
    """Create and configure the FastAPI control plane application."""
    settings = HarnessSettings()
    db_url = database_url or settings.database_url
    scheduler_enabled = (
        enable_scheduler
        if enable_scheduler is not None
        else (settings.auto_schedule_enabled and database_url is None)
    )
    state_store = StateStore(db_url, default_owner_id=settings.default_owner_id)
    job_store = JobScoutStore(state_store)
    gateway = model_gateway or _build_default_gateway(settings)

    async def _run_scheduled_cycle(user_id: str) -> None:
        runtime = build_jobscout_runtime(
            state_store,
            job_store,
            http_client=http_client,
            model_gateway=gateway,
        )
        await run_daily_discovery(runtime, user_id=user_id)
        vault = await job_store.get_or_create_vault(user_id)
        if not vault.auto_apply_enabled:
            return
        profile = await job_store.get_or_seed_profile(user_id)
        user_opps = await job_store.list_user_opportunities(user_id)
        submitted_today = await job_store.count_submitted_today(user_id)
        engine = ApplicationEngine(RecruiterAnswerEngine(model_gateway=gateway))
        for item in user_opps:
            if submitted_today >= vault.auto_apply_daily_limit:
                break
            if item["user_status"] in ("APPLIED", "INTERVIEWING", "REJECTED", "ARCHIVED"):
                continue
            if item["verification_status"] in ("CLOSED", "EXPIRED"):
                continue
            if item["eligibility_status"] != "ELIGIBLE":
                continue
            opp_full = await job_store.get_opportunity_by_id(item["opportunity_id"])
            if opp_full is None:
                continue
            draft = await engine.prepare_application(
                user_id=user_id,
                opportunity_id=item["opportunity_id"],
                application_url=opp_full["canonical_url"],
                company=opp_full["company"],
                title=opp_full["title"],
                job_description=opp_full["description"],
                profile=profile,
                vault=vault,
                client=http_client,
            )
            allowed, _reason = engine.can_auto_submit(
                vault=vault,
                application=draft,
                match_score=item["match_score"],
                eligibility_status=item["eligibility_status"],
                verification_status=item["verification_status"],
                submitted_today=submitted_today,
            )
            final = (
                await engine.submit_application(draft, dry_run=False, client=http_client)
                if allowed
                else draft
            )
            saved = await job_store.upsert_application(final)
            if saved.status == ApplicationStatus.SUBMITTED:
                submitted_today += 1
                await job_store.update_user_opportunity_status(
                    user_id, item["opportunity_id"], UserOpportunityStatus.APPLIED
                )

    async def _scheduler_loop() -> None:
        interval_seconds = max(60.0, settings.discovery_interval_hours * 3600.0)
        while True:
            with suppress(Exception):
                await _run_scheduled_cycle(settings.default_owner_id)
            await asyncio.sleep(interval_seconds)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await state_store.init_db()
        scheduler_task: asyncio.Task[None] | None = None
        if scheduler_enabled:
            scheduler_task = asyncio.create_task(_scheduler_loop())
        try:
            yield
        finally:
            if scheduler_task is not None:
                scheduler_task.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler_task
            await state_store.close()

    app = FastAPI(
        title="Agentic Harness & JobScout Control Plane",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_current_user_id(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    ) -> str:
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1].strip()
            uid = verify_access_token(token, settings.auth_secret)
            if uid is None:
                raise HTTPException(status_code=401, detail="Invalid or expired session token")
            return uid
        return x_user_id or settings.default_owner_id

    # --- Auth Endpoints ---

    @app.post("/api/auth/register")
    async def register(body: AuthRegisterBody) -> dict[str, Any]:
        try:
            user = await state_store.register_user(
                email=body.email,
                display_name=body.display_name,
                password_hash=hash_password(body.password),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        token = create_access_token(user["id"], settings.auth_secret)
        return {"token": token, "user": user}

    @app.post("/api/auth/login")
    async def login(body: AuthLoginBody) -> dict[str, Any]:
        user = await state_store.get_user_by_email(body.email)
        if user is None or not verify_password(body.password, user.get("password_hash")):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        token = create_access_token(user["id"], settings.auth_secret)
        return {
            "token": token,
            "user": {
                "id": user["id"],
                "email": user["email"],
                "display_name": user["display_name"],
                "role": user["role"],
            },
        }

    @app.get("/api/auth/me")
    async def auth_me(user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
        user = await state_store.get_user_by_id(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        return user

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "database_backend": "sqlite" if db_url.startswith("sqlite") else "postgresql",
            "providers": [p.model_dump() for p in gateway.health_report()],
            "auto_schedule_enabled": settings.auto_schedule_enabled,
            "discovery_interval_hours": settings.discovery_interval_hours,
            "telegram_configured": is_telegram_configured(),
        }

    @app.post("/api/jobscout/telegram/test")
    async def telegram_test() -> dict[str, Any]:
        return await send_telegram_message(
            "JobScout Telegram connected! You will receive discovery summaries, auto-apply updates, and 1-2 line manual tasks here.",
            client=http_client,
        )

    @app.post("/api/jobscout/telegram/noon-note")
    async def telegram_noon_note() -> dict[str, Any]:
        return await send_telegram_message(
            "Vashmika: Ruk Jaana Nahi!",
            client=http_client,
        )

    @app.post("/api/benchmarks/run")
    async def run_benchmarks() -> dict[str, Any]:
        runner = HarnessBenchmarkRunner()
        report = await runner.run_all()
        return report.model_dump()

    # --- Harness Control Plane Endpoints ---

    @app.get("/api/sessions")
    async def list_sessions(user_id: str = Depends(get_current_user_id)) -> list[dict[str, Any]]:
        sessions = await state_store.list_sessions(owner_id=user_id)
        return [s.model_dump(mode="json") for s in sessions]

    @app.get("/api/sessions/{session_id}")
    async def get_session_detail(session_id: str) -> dict[str, Any]:
        session = await state_store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        tasks = await state_store.list_tasks(session_id)
        traces = await state_store.list_traces(session_id)
        return {
            "session": session.model_dump(mode="json"),
            "tasks": [t.model_dump(mode="json") for t in tasks],
            "traces": traces,
        }

    @app.get("/api/approvals")
    async def list_approvals(status: str | None = None) -> list[dict[str, Any]]:
        return await state_store.list_approval_requests(status=status)

    @app.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, body: ApprovalDecisionBody) -> dict[str, Any]:
        try:
            task = await state_store.decide_approval_request(
                approval_id,
                approved=body.approved,
                decided_by=body.decided_by,
                note=body.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return task.model_dump(mode="json")

    # --- JobScout Application Endpoints ---

    @app.get("/api/jobscout/profile")
    async def get_profile(user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
        profile = await job_store.get_or_seed_profile(user_id)
        return profile.model_dump()

    @app.put("/api/jobscout/profile")
    async def update_profile(
        profile: CandidateProfile, user_id: str = Depends(get_current_user_id)
    ) -> dict[str, Any]:
        updated = profile.model_copy(update={"user_id": user_id})
        saved = await job_store.upsert_profile(updated)
        # Keep Application Vault name in sync so users don't enter it twice
        vault = await job_store.get_or_create_vault(user_id)
        if updated.name and vault.full_name != updated.name:
            await job_store.upsert_vault(vault.model_copy(update={"full_name": updated.name}))
        return saved.model_dump()

    @app.post("/api/jobscout/profile/parse-resume")
    async def parse_resume_endpoint(
        resume_text: Annotated[str | None, Form()] = None,
        file: Annotated[UploadFile | None, File()] = None,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        extracted_text = (resume_text or "").strip()
        raw_bytes: bytes | None = None
        filename = ""
        if file is not None:
            raw_bytes = await file.read()
            filename = file.filename or "resume.pdf"
            if filename.lower().endswith(".pdf"):
                try:
                    extracted_text = extract_text_from_pdf_bytes(raw_bytes)
                except Exception as exc:
                    raise HTTPException(
                        status_code=400, detail=f"Failed to read PDF: {exc}"
                    ) from exc
                if not extracted_text:
                    raise HTTPException(
                        status_code=400,
                        detail="PDF has no selectable text (it may be a scanned image). Please paste your resume text instead.",
                    )
            else:
                extracted_text = raw_bytes.decode("utf-8", errors="ignore")
        if not extracted_text:
            raise HTTPException(status_code=400, detail="Provide resume_text or a PDF/TXT file.")
        parsed_profile = parse_resume_text(extracted_text, user_id=user_id)
        saved = await job_store.upsert_profile(parsed_profile)

        # Single source of truth: auto-sync extracted contact info & resume file into Vault
        contact = extract_contact_info_from_resume(extracted_text)
        vault = await job_store.get_or_create_vault(user_id)
        vault_updates: dict[str, Any] = {}
        if parsed_profile.name and parsed_profile.name != "Candidate":
            vault_updates["full_name"] = parsed_profile.name
        for field in ("email", "phone", "linkedin_url", "github_url", "cgpa"):
            if contact.get(field) and not getattr(vault, field):
                vault_updates[field] = contact[field]
        if vault_updates:
            await job_store.upsert_vault(vault.model_copy(update=vault_updates))
        await job_store.save_stored_resume(
            user_id,
            filename=filename or vault.resume_filename,
            resume_bytes=raw_bytes,
            resume_text=extracted_text,
        )
        return saved.model_dump()

    @app.get("/api/jobscout/opportunities")
    async def list_opportunities(
        min_score: float = 0.0, user_id: str = Depends(get_current_user_id)
    ) -> list[dict[str, Any]]:
        return await job_store.list_user_opportunities(user_id, min_score=min_score)

    @app.patch("/api/jobscout/opportunities/{opportunity_id}")
    async def patch_opportunity(
        opportunity_id: str,
        body: OpportunityPatchBody,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        try:
            await job_store.update_user_opportunity_status(
                user_id, opportunity_id, body.user_status, notes=body.notes
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if body.user_status == UserOpportunityStatus.APPLIED and is_telegram_configured():
            opp = await job_store.get_opportunity_by_id(opportunity_id)
            if opp is not None:
                await send_telegram_message(
                    format_application_update(
                        company=opp["company"],
                        title=opp["title"],
                        status="SUBMITTED",
                        url=opp["canonical_url"],
                    ),
                    client=http_client,
                )
        return {"ok": True, "opportunity_id": opportunity_id, "user_status": body.user_status.value}

    @app.delete("/api/jobscout/opportunities/{opportunity_id}")
    async def delete_opportunity(
        opportunity_id: str,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        try:
            await job_store.delete_user_opportunity(user_id, opportunity_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "opportunity_id": opportunity_id, "deleted": True}

    @app.get("/api/jobscout/digests")
    async def list_digests(user_id: str = Depends(get_current_user_id)) -> list[dict[str, Any]]:
        return await job_store.list_digests(user_id)

    @app.get("/api/jobscout/sources")
    async def list_sources() -> list[dict[str, Any]]:
        return await job_store.list_enabled_sources()

    @app.post("/api/jobscout/sources/sync-defaults")
    async def sync_default_sources() -> list[dict[str, Any]]:
        await job_store.ensure_default_sources(sync_missing=True)
        return await job_store.list_enabled_sources()

    @app.post("/api/jobscout/sources")
    async def create_source(body: SourceCreateBody) -> dict[str, Any]:
        src_id = await job_store.register_source(
            name=body.name,
            source_type=body.source_type,
            adapter_name=body.adapter_name,
            base_url=body.base_url,
            config=body.config,
            poll_interval_hours=body.poll_interval_hours,
        )
        return {"id": src_id, "name": body.name}

    @app.post("/api/jobscout/discover")
    async def trigger_discovery(user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
        before_ids = {
            o["opportunity_id"] for o in await job_store.list_user_opportunities(user_id)
        }
        runtime = build_jobscout_runtime(
            state_store,
            job_store,
            http_client=http_client,
            model_gateway=gateway,
        )
        session_id = await run_daily_discovery(runtime, user_id=user_id)
        session = await state_store.get_session(session_id)
        after_opps = await job_store.list_user_opportunities(user_id)
        after_ids = {o["opportunity_id"] for o in after_opps}
        newly_added_ids = after_ids - before_ids
        if is_telegram_configured() and newly_added_ids:
            new_funding_leads = [
                o for o in after_opps
                if o["opportunity_id"] in newly_added_ids and o.get("employment_type") == "funding_lead"
            ]
            await send_telegram_message(
                format_discovery_summary(
                    newly_added_count=len(newly_added_ids),
                    total_count=len(after_ids),
                    funding_leads=new_funding_leads,
                ),
                client=http_client,
            )
        return {
            "session_id": session_id,
            "status": session.status.value if session else "UNKNOWN",
            "newly_added_count": len(newly_added_ids),
            "total_count": len(after_ids),
        }

    # --- Application Vault & Autonomous Applying Endpoints ---

    @app.get("/api/jobscout/vault")
    async def get_vault(user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
        vault = await job_store.get_or_create_vault(user_id)
        return vault.model_dump()

    @app.put("/api/jobscout/vault")
    async def update_vault(
        vault: ApplicationVault, user_id: str = Depends(get_current_user_id)
    ) -> dict[str, Any]:
        saved = await job_store.upsert_vault(vault.model_copy(update={"user_id": user_id}))
        return saved.model_dump()

    @app.post("/api/jobscout/vault/qa")
    async def save_vault_qa(
        body: CustomQABody, user_id: str = Depends(get_current_user_id)
    ) -> dict[str, Any]:
        saved = await job_store.save_custom_qa(user_id, body.question, body.answer)
        return saved.model_dump()

    @app.post("/api/jobscout/vault/resume")
    async def upload_resume_only(
        file: Annotated[UploadFile, File()],
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        """Store/replace the user's resume PDF in the database without overwriting profile fields."""
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        filename = file.filename or "resume.pdf"
        extracted_text = ""
        if filename.lower().endswith(".pdf"):
            try:
                extracted_text = extract_text_from_pdf_bytes(raw_bytes)
            except Exception:  # noqa: BLE001 - still save the raw PDF bytes even if text extraction fails
                extracted_text = ""
        else:
            extracted_text = raw_bytes.decode("utf-8", errors="ignore")
        saved = await job_store.save_stored_resume(
            user_id,
            filename=filename,
            resume_bytes=raw_bytes,
            resume_text=extracted_text,
        )
        return saved.model_dump()

    @app.get("/api/jobscout/vault/resume")
    async def download_stored_resume(
        user_id: str = Depends(get_current_user_id),
    ) -> Response:
        """Return the user's stored resume PDF/file for inline viewing."""
        resume_bytes, filename = await job_store.get_stored_resume(user_id)
        if not resume_bytes:
            raise HTTPException(status_code=404, detail="No resume stored yet.")
        name = filename or "resume.pdf"
        media_type = "application/pdf" if name.lower().endswith(".pdf") else "text/plain"
        return Response(
            content=resume_bytes,
            media_type=media_type,
            headers={"Content-Disposition": f'inline; filename="{name}"'},
        )

    @app.get("/api/jobscout/applications")
    async def list_applications(user_id: str = Depends(get_current_user_id)) -> list[dict[str, Any]]:
        return await job_store.list_applications(user_id)

    @app.post("/api/jobscout/opportunities/{opportunity_id}/prepare-application")
    async def prepare_application(
        opportunity_id: str, user_id: str = Depends(get_current_user_id)
    ) -> dict[str, Any]:
        opp = await job_store.get_opportunity_by_id(opportunity_id)
        if opp is None:
            raise HTTPException(status_code=404, detail="Opportunity not found")
        profile = await job_store.get_or_seed_profile(user_id)
        vault = await job_store.get_or_create_vault(user_id)
        engine = ApplicationEngine(RecruiterAnswerEngine(model_gateway=gateway))
        draft = await engine.prepare_application(
            user_id=user_id,
            opportunity_id=opportunity_id,
            application_url=opp["canonical_url"],
            company=opp["company"],
            title=opp["title"],
            job_description=opp["description"],
            profile=profile,
            vault=vault,
            client=http_client,
        )
        saved = await job_store.upsert_application(draft)
        return saved.model_dump(mode="json")

    @app.post("/api/jobscout/opportunities/{opportunity_id}/submit-application")
    async def submit_application(
        opportunity_id: str,
        body: SubmitApplicationBody | None = None,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        req = body or SubmitApplicationBody()
        app_rec = await job_store.get_application(user_id, opportunity_id)
        if app_rec is None:
            raise HTTPException(
                status_code=404, detail="Application draft not found; prepare it first."
            )
        engine = ApplicationEngine(RecruiterAnswerEngine(model_gateway=gateway))
        updated = await engine.submit_application(
            app_rec, dry_run=req.dry_run, client=http_client
        )
        saved = await job_store.upsert_application(updated)
        if saved.status == ApplicationStatus.SUBMITTED:
            await job_store.update_user_opportunity_status(
                user_id, opportunity_id, UserOpportunityStatus.APPLIED
            )
        if is_telegram_configured():
            opp = await job_store.get_opportunity_by_id(opportunity_id)
            await send_telegram_message(
                format_application_update(
                    company=(opp or {}).get("company", ""),
                    title=(opp or {}).get("title", ""),
                    status=saved.status.value,
                    reason=saved.requires_manual_reason,
                    url=saved.application_url,
                ),
                client=http_client,
            )
        return saved.model_dump(mode="json")

    @app.post("/api/jobscout/apply-batch")
    async def apply_batch(
        body: ApplyBatchBody | None = None,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        req = body or ApplyBatchBody()
        profile = await job_store.get_or_seed_profile(user_id)
        vault = await job_store.get_or_create_vault(user_id)
        user_opps = await job_store.list_user_opportunities(user_id)
        submitted_today = await job_store.count_submitted_today(user_id)
        max_items = req.limit if req.limit is not None else vault.auto_apply_daily_limit

        engine = ApplicationEngine(RecruiterAnswerEngine(model_gateway=gateway))
        results: list[dict[str, Any]] = []
        submitted_count = 0
        handoff_count = 0
        drafted_count = 0

        for item in user_opps:
            if len(results) >= max_items:
                break
            if item["user_status"] in ("APPLIED", "INTERVIEWING", "REJECTED", "ARCHIVED"):
                continue
            if item["verification_status"] in ("CLOSED", "EXPIRED"):
                continue
            if item["eligibility_status"] != "ELIGIBLE":
                continue

            opp_full = await job_store.get_opportunity_by_id(item["opportunity_id"])
            if opp_full is None:
                continue
            draft = await engine.prepare_application(
                user_id=user_id,
                opportunity_id=item["opportunity_id"],
                application_url=opp_full["canonical_url"],
                company=opp_full["company"],
                title=opp_full["title"],
                job_description=opp_full["description"],
                profile=profile,
                vault=vault,
                client=http_client,
            )

            allowed, reason = engine.can_auto_submit(
                vault=vault,
                application=draft,
                match_score=item["match_score"],
                eligibility_status=item["eligibility_status"],
                verification_status=item["verification_status"],
                submitted_today=submitted_today,
            )
            if allowed:
                final = await engine.submit_application(
                    draft, dry_run=req.dry_run, client=http_client
                )
            else:
                final = draft
                if final.status == ApplicationStatus.DRAFTED and not final.requires_manual_reason:
                    final = final.model_copy(update={"requires_manual_reason": reason})

            saved = await job_store.upsert_application(final)
            if saved.status == ApplicationStatus.SUBMITTED:
                submitted_today += 1
                submitted_count += 1
                await job_store.update_user_opportunity_status(
                    user_id, item["opportunity_id"], UserOpportunityStatus.APPLIED
                )
            elif saved.status == ApplicationStatus.HANDOFF_REQUIRED:
                handoff_count += 1
            else:
                drafted_count += 1

            results.append(
                {
                    "opportunity_id": item["opportunity_id"],
                    "company": item["company"],
                    "title": item["title"],
                    "status": saved.status.value,
                    "adapter_used": saved.adapter_used,
                    "reason": saved.requires_manual_reason,
                    "application_url": saved.application_url,
                }
            )

        if is_telegram_configured() and results:
            await send_telegram_message(format_batch_summary(results), client=http_client)

        return {
            "processed": len(results),
            "submitted": submitted_count,
            "handoff_required": handoff_count,
            "drafted_for_review": drafted_count,
            "results": results,
        }

    # --- Cold Email from LinkedIn / Hiring Post Endpoints ---

    @app.post("/api/jobscout/cold-email/draft")
    async def cold_email_draft(
        body: ColdEmailDraftBody,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        post_text = body.post_text.strip()
        fetch_note: str | None = None
        if not post_text and body.post_url.strip():
            fetched, gate = await fetch_post_text_from_url(body.post_url.strip(), client=http_client)
            if gate:
                raise HTTPException(
                    status_code=422,
                    detail=f"Could not read post URL ({gate}). Please paste the post text directly.",
                )
            post_text = fetched
            fetch_note = "fetched_from_url"
        if not post_text:
            raise HTTPException(status_code=400, detail="Provide post_text or post_url.")

        profile = await job_store.get_or_seed_profile(user_id)
        vault = await job_store.get_or_create_vault(user_id)
        draft = await draft_cold_email(post_text, profile, vault, model_gateway=gateway)
        return {
            **draft,
            "post_text": post_text,
            "fetch_note": fetch_note,
            "smtp_configured": is_smtp_configured(),
        }

    @app.post("/api/jobscout/cold-email/revise")
    async def cold_email_revise(
        body: ColdEmailReviseBody,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        if not body.instruction.strip():
            raise HTTPException(status_code=400, detail="Provide a revision instruction.")
        profile = await job_store.get_or_seed_profile(user_id)
        vault = await job_store.get_or_create_vault(user_id)
        return await revise_cold_email(
            subject=body.subject,
            body=body.body,
            instruction=body.instruction,
            post_text=body.post_text,
            profile=profile,
            vault=vault,
            model_gateway=gateway,
        )

    @app.get("/api/jobscout/cold-email/history")
    async def cold_email_history(user_id: str = Depends(get_current_user_id)) -> list[dict[str, Any]]:
        return await job_store.list_cold_emails(user_id)

    @app.post("/api/jobscout/cold-email/send")
    async def cold_email_send(
        to_email: Annotated[str, Form()],
        subject: Annotated[str, Form()],
        body: Annotated[str, Form()],
        file: Annotated[UploadFile | None, File()] = None,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        recipient = to_email.strip()
        if "@" not in recipient:
            raise HTTPException(status_code=400, detail="Provide a valid recipient email address.")
        vault = await job_store.get_or_create_vault(user_id)
        resume_bytes: bytes | None = None
        resume_filename: str | None = vault.resume_filename or None
        if file is not None:
            resume_bytes = await file.read()
            resume_filename = file.filename or resume_filename or "resume.pdf"
        else:
            stored_bytes, stored_name = await job_store.get_stored_resume(user_id)
            if stored_bytes:
                resume_bytes = stored_bytes
                resume_filename = stored_name or resume_filename or "resume.pdf"
        result = await send_smtp_email(
            to_email=recipient,
            subject=subject.strip(),
            body=body.strip(),
            resume_path=vault.resume_path or None,
            resume_bytes=resume_bytes,
            resume_filename=resume_filename,
        )
        await job_store.log_cold_email(
            user_id=user_id,
            to_email=recipient,
            subject=subject.strip(),
            body=body.strip(),
            resume_filename=result.get("attached_resume") or resume_filename,
            status="SENT" if result.get("sent") else "NEEDS_MANUAL",
            error_message=result.get("error"),
        )
        if result.get("sent") and is_telegram_configured():
            await send_telegram_message(
                f"Cold email sent to {recipient}: {subject.strip()}",
                client=http_client,
            )
        return result

    # Serve built React SPA when frontend/dist exists (single-URL production mode)
    frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if frontend_dist.is_dir():
        assets_dir = frontend_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = frontend_dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(frontend_dist / "index.html")

    return app


app = create_app()
