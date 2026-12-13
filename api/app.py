"""FastAPI application exposing Harness Control Plane and JobScout endpoints."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from applications.jobscout.models import CandidateProfile, UserOpportunityStatus
from applications.jobscout.profile.resume_parser import (
    extract_text_from_pdf_bytes,
    parse_resume_text,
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
) -> FastAPI:
    """Create and configure the FastAPI control plane application."""
    settings = HarnessSettings()
    db_url = database_url or settings.database_url
    state_store = StateStore(db_url, default_owner_id=settings.default_owner_id)
    job_store = JobScoutStore(state_store)
    gateway = model_gateway or _build_default_gateway(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await state_store.init_db()
        yield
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
        }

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
        return saved.model_dump()

    @app.post("/api/jobscout/profile/parse-resume")
    async def parse_resume_endpoint(
        resume_text: Annotated[str | None, Form()] = None,
        file: Annotated[UploadFile | None, File()] = None,
        user_id: str = Depends(get_current_user_id),
    ) -> dict[str, Any]:
        extracted_text = (resume_text or "").strip()
        if file is not None:
            raw_bytes = await file.read()
            if (file.filename or "").lower().endswith(".pdf"):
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
        after_ids = {
            o["opportunity_id"] for o in await job_store.list_user_opportunities(user_id)
        }
        return {
            "session_id": session_id,
            "status": session.status.value if session else "UNKNOWN",
            "newly_added_count": len(after_ids - before_ids),
            "total_count": len(after_ids),
        }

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
