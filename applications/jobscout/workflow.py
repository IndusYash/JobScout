"""JobScout daily discovery workflow orchestrated via the Agentic Harness Runtime."""

from typing import Any

import httpx
from pydantic import BaseModel, Field

from applications.jobscout.extraction.article_intel import ArticleIntelligenceExtractor
from applications.jobscout.extraction.normalizer import normalize_raw_item
from applications.jobscout.matching.engine import EligibilityEngine
from applications.jobscout.models import EligibilityStatus, RawDiscoveredItem, SourceType
from applications.jobscout.reporting.digest import build_daily_digest_markdown
from applications.jobscout.sources.adapters import SourceRegistry
from applications.jobscout.store import JobScoutStore
from applications.jobscout.verification.verifier import OpportunityVerifier
from framework.budgets.manager import BudgetManager
from framework.models.gateway import ModelGateway
from framework.observability.tracer import TraceLogger
from framework.policies.engine import ExecutionPolicyEngine, TaskPolicyRequest
from framework.runtime.engine import AgentRuntime, RuntimeContext
from framework.state.store import StateStore
from framework.tasks.models import SessionSpec, TaskOutcome, TaskRecord, TaskSpec
from framework.tools.contracts import ExecutionMode, ToolExecutionError, ToolSpec
from framework.tools.executor import ToolExecutionEngine
from framework.tools.registry import ToolRegistry


class _FetchSourceIn(BaseModel):
    adapter_name: str
    config: dict[str, Any] = Field(default_factory=dict)


class _FetchSourceOut(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)


class _VerifyUrlIn(BaseModel):
    url: str


class _VerifyUrlOut(BaseModel):
    status: str
    http_status: int | None = None
    reason: str


def build_jobscout_runtime(
    state_store: StateStore,
    job_store: JobScoutStore,
    *,
    source_registry: SourceRegistry | None = None,
    http_client: httpx.AsyncClient | None = None,
    model_gateway: ModelGateway | None = None,
    use_local_embeddings: bool = False,
) -> AgentRuntime:
    """Register JobScout deterministic tools and task handlers on an AgentRuntime."""
    sources = source_registry or SourceRegistry.default()
    eligibility = EligibilityEngine(use_local_embeddings=use_local_embeddings)
    verifier = OpportunityVerifier()

    registry = ToolRegistry()

    async def _fetch_source_tool(args: _FetchSourceIn) -> _FetchSourceOut:
        adapter = sources.get(args.adapter_name)
        raw_items = await adapter.fetch(args.config, client=http_client)
        return _FetchSourceOut(items=[item.model_dump(mode="json") for item in raw_items])

    async def _verify_url_tool(args: _VerifyUrlIn) -> _VerifyUrlOut:
        res = await verifier.verify(args.url, client=http_client)
        return _VerifyUrlOut(
            status=res.status.value, http_status=res.http_status, reason=res.reason
        )

    registry.register(
        ToolSpec(
            tool_id="jobscout.fetch_source",
            name="Fetch Discovery Source",
            description="Fetch public job listings or RSS items from a registered source",
            input_schema=_FetchSourceIn,
            output_schema=_FetchSourceOut,
            execution_mode=ExecutionMode.DETERMINISTIC,
            required_permissions=["net:public_read"],
        ),
        _fetch_source_tool,
    )
    registry.register(
        ToolSpec(
            tool_id="jobscout.verify_url",
            name="Verify Opportunity URL",
            description="Independently verify whether a job application URL is still open",
            input_schema=_VerifyUrlIn,
            output_schema=_VerifyUrlOut,
            execution_mode=ExecutionMode.DETERMINISTIC,
            required_permissions=["net:public_read"],
        ),
        _verify_url_tool,
    )

    tracer = TraceLogger(state_store)
    budget_manager = BudgetManager()
    policy_engine = ExecutionPolicyEngine(budget_manager=budget_manager, tracer=tracer)
    article_extractor = ArticleIntelligenceExtractor(
        policy_engine=policy_engine, model_gateway=model_gateway
    )
    tool_engine = ToolExecutionEngine(registry, tracer=tracer)
    runtime = AgentRuntime(
        state_store,
        tool_engine=tool_engine,
        budget_manager=budget_manager,
        policy_engine=policy_engine,
        tracer=tracer,
    )

    async def handle_discover(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        user_id = ctx.session.owner_id
        profile = await job_store.get_or_seed_profile(user_id)
        await job_store.ensure_default_sources()
        enabled_sources = await job_store.list_enabled_sources()

        if policy_engine:
            await policy_engine.evaluate(
                TaskPolicyRequest(
                    task_type="jobscout_discover",
                    session_id=ctx.session.id,
                    task_id=task.id,
                    deterministic_available=True,
                )
            )

        newly_discovered_ids: list[str] = []
        matched_opp_ids: list[str] = []
        source_errors: dict[str, str] = {}

        for src in enabled_sources:
            cfg = dict(src["config"])
            if src["adapter_name"] in {"web_search", "himalayas", "jobspy"}:
                cfg["profile"] = profile.model_dump(mode="json")
            try:
                res = await ctx.invoke_tool(
                    "jobscout.fetch_source",
                    {"adapter_name": src["adapter_name"], "config": cfg},
                    granted_permissions=["net:public_read"],
                    agent_id="jobscout-discover",
                )
            except ToolExecutionError as exc:
                source_errors[src["name"]] = str(exc)
                continue
            for raw_dict in res.output.model_dump()["items"]:
                raw_item = RawDiscoveredItem.model_validate(raw_dict)
                expanded_items = (
                    await article_extractor.extract_vacancies(
                        raw_item, session_id=ctx.session.id, task_id=task.id
                    )
                    if raw_item.source_type == SourceType.ARTICLE
                    else [raw_item]
                )
                for candidate_item in expanded_items:
                    norm = normalize_raw_item(candidate_item, candidate_skills=profile.skills)
                    opp_id, is_new = await job_store.upsert_opportunity(norm, source_id=src["id"])
                    if is_new:
                        newly_discovered_ids.append(opp_id)
                    assessment = eligibility.assess(profile, norm)
                    await job_store.upsert_user_match(user_id, opp_id, assessment)
                    if assessment.eligibility_status != EligibilityStatus.INELIGIBLE:
                        matched_opp_ids.append(opp_id)

        verify_task = TaskSpec(
            title="verify_opportunities",
            task_type="jobscout_verify",
            parent_task_id=task.id,
            input_data={
                "opportunity_ids": list(dict.fromkeys(matched_opp_ids)),
                "newly_discovered_ids": newly_discovered_ids,
            },
        )
        digest_task = TaskSpec(
            title="generate_daily_digest",
            task_type="jobscout_digest",
            parent_task_id=task.id,
            depends_on=[verify_task.id],
            input_data={"newly_discovered_ids": newly_discovered_ids},
        )
        return TaskOutcome(
            result_data={
                "sources_polled": len(enabled_sources),
                "newly_discovered": len(newly_discovered_ids),
                "source_errors": source_errors,
            },
            spawn_tasks=[verify_task, digest_task],
        )

    async def handle_verify(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        opp_ids: list[str] = list(task.input_data.get("opportunity_ids", []))
        verified_count = 0
        user_opps = {
            o["opportunity_id"]: o
            for o in await job_store.list_user_opportunities(ctx.session.owner_id)
        }
        for opp_id in opp_ids:
            opp = user_opps.get(opp_id)
            if opp is None:
                continue
            res = await ctx.invoke_tool(
                "jobscout.verify_url",
                {"url": opp["canonical_url"]},
                granted_permissions=["net:public_read"],
                agent_id="jobscout-verifier",
            )
            out = res.output.model_dump()
            from applications.jobscout.models import VerificationResult, VerificationStatus

            await job_store.update_verification(
                opp_id,
                VerificationResult(
                    status=VerificationStatus(out["status"]),
                    http_status=out.get("http_status"),
                    reason=out["reason"],
                ),
            )
            verified_count += 1
        return TaskOutcome(result_data={"verified_count": verified_count})

    async def handle_digest(task: TaskRecord, ctx: RuntimeContext) -> TaskOutcome:
        user_id = ctx.session.owner_id
        newly_discovered_ids = set(task.input_data.get("newly_discovered_ids", []))
        opps = await job_store.list_user_opportunities(user_id)
        markdown, counts = build_daily_digest_markdown(opps, newly_discovered_ids)
        digest_id = await job_store.save_daily_digest(
            user_id=user_id,
            session_id=ctx.session.id,
            summary_markdown=markdown,
            **counts,
        )
        return TaskOutcome(
            result_data={"digest_id": digest_id, **counts, "summary_markdown": markdown}
        )

    runtime.register_handler("jobscout_discover", handle_discover)
    runtime.register_handler("jobscout_verify", handle_verify)
    runtime.register_handler("jobscout_digest", handle_digest)
    return runtime


async def run_daily_discovery(
    runtime: AgentRuntime, *, user_id: str = "local-default-user"
) -> str:
    """Create and execute a JobScout daily discovery session, returning the session_id."""
    session = await runtime.create_session(
        SessionSpec(
            owner_id=user_id,
            app_name="jobscout",
            objective="Run daily autonomous job discovery, verification, and digest generation",
        ),
        initial_tasks=[TaskSpec(title="discover_sources", task_type="jobscout_discover")],
    )
    await runtime.run_session(session.id)
    return session.id
