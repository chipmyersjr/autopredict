"""Complete baseline snapshots; seeding never assigns historical Run provenance."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models import Strategy, StrategyVersion
from app.settings import Settings
from app.agent_profiles import PROFILES


def latest_version(session, strategy_id):
    return session.scalar(select(StrategyVersion).where(
        StrategyVersion.strategy_id == strategy_id).order_by(StrategyVersion.version_number.desc()).limit(1))


def publish_version(session, strategy_id, body):
    from fastapi import HTTPException
    from pydantic import ValidationError
    from app.schemas import AgentVersionConfig, StrategyVersionResponse

    strategy = session.scalar(select(Strategy).where(Strategy.id == strategy_id).with_for_update())
    if strategy is None:
        raise HTTPException(404, "Strategy not found")
    if strategy.type == "elo":
        raise HTTPException(422, "Elo versions are published by training")
    if strategy.type == "xgboost":
        raise HTTPException(422, "XGBoost versions are published by training")
    for reference in (body.expected_latest_id, body.parent_version_id):
        if reference is not None and session.scalar(select(StrategyVersion.id).where(
                StrategyVersion.id == reference, StrategyVersion.strategy_id == strategy_id)) is None:
            raise HTTPException(422, "Version does not belong to strategy")
    latest = latest_version(session, strategy_id)
    if latest is None or latest.id != body.expected_latest_id:
        raise HTTPException(409, "Latest version changed; reload before saving")
    if strategy.type == "random":
        if body.config != {}:
            raise HTTPException(422, "Random versions accept no agent settings")
        config = {}
    else:
        try:
            config = AgentVersionConfig.model_validate(body.config).model_dump()
        except ValidationError:
            raise HTTPException(422, "Invalid or unsupported agent version configuration") from None
    version = StrategyVersion(strategy_id=strategy_id, version_number=latest.version_number + 1,
        description=body.description, config=config, parent_version_id=body.parent_version_id)
    session.add(version)
    session.flush()
    response = StrategyVersionResponse.model_validate(version)
    session.commit()
    return response

PROMPT_SECTION_ORDER = ("role", "research", "evidence", "prediction", "confidence", "reasoning")
PROMPT_ASSEMBLY_REVISION = "sections-v1"
PROBABILITY_CONTRACT_REVISION = "decisive-spread-v1"


def baseline_config(kind: str, model: str, profile: str = "FootballAnalysisExpert") -> dict:
    if kind == "random":
        return {}
    if profile not in PROFILES:
        raise ValueError("Unknown Agent profile")
    # Analytical guidance extracted from FootballAnalysisExpert. Tool, schema,
    # security and output-length rules remain owned by the Python runtime.
    config = {
        "model": model, "temperature": 0.2,
        "max_searches_per_game": 3, "max_searches_per_run": None,
        "min_confidence": 0, "max_iterations": 10,
        "system_prompt": {
            "role": "You are an evidence-driven college football analyst. Be analytical, skeptical and balanced.",
            "research": "Research quarterback availability and key absences. Compare offense and defense against similar opponents. Consider rest, travel, coaching, venue and weather at kickoff. Prioritize distinct information needs and adapt follow-up queries to evidence gaps.",
            "evidence": "Prefer verified facts and clearly distinguish fact, opinion and uncertainty. Corroborate with independent sources, distinguish syndicated copies, and acknowledge conflicting or missing evidence.",
            "prediction": "Evaluate covering the supplied spread, not simply winning. Consider both sides and the supplied prices before choosing.",
            "confidence": "Estimate a realistic probability of covering the saved spread assuming a decisive outcome. Account for uncertainty and missing or conflicting information.",
            "reasoning": "Explain the key supporting factors concisely, distinguishing evidence from assumptions.",
        },
        "prompt_assembly_revision": PROMPT_ASSEMBLY_REVISION,
        "probability_contract_revision": PROBABILITY_CONTRACT_REVISION,
        "reflection_model": model, "reflection_temperature": 0.2,
        "reflection_prompt": "Extract recurring analytical themes from saved evidence and cite prediction IDs and supporting excerpts. Review research efficiency, evidence interpretation and confidence calibration. Acknowledge small samples, conflicting evidence and uncertainty; suggest cautious section-specific improvements without assuming outcomes prove causation. Use only saved evidence.",
    }
    if profile == "BasketballExpert":
        config["system_prompt"] = {
            "role": "You are an evidence-driven college basketball analyst. Be analytical, skeptical and balanced.",
            "research": "Prioritize player availability and rotation, opponent-adjusted efficiency and pace, then the most important matchup or context gap. Consider shooting, turnovers, rebounding, free throws, venue, rest and travel when supported by evidence. Adapt follow-up searches to remaining gaps and avoid duplicate queries.",
            "evidence": "Prefer verified, timely pregame facts and independent sources. Distinguish facts, opinions and assumptions; acknowledge conflicting or missing evidence.",
            "prediction": "Compare both supplied spread selections, not just the likely winner. Consider the saved spread and supplied prices; never replace them with a searched line.",
            "confidence": "Estimate a realistic probability of covering the saved spread conditional on a decisive outcome. Account for uncertain lineups, sample size, opponent quality and missing evidence; avoid unwarranted certainty.",
            "reasoning": "Explain the key supporting factors concisely, distinguishing evidence from assumptions.",
        }
    return config


def seed_baselines(connection, *, strategy_id=None, model=None):
    """Lock identities to serialize baseline creation with future publications."""
    model = model or Settings(_env_file=None).ollama_model
    query = select(Strategy.id, Strategy.type, Strategy.config).order_by(Strategy.id).with_for_update()
    if strategy_id is not None:
        query = query.where(Strategy.id == strategy_id)
    for identity, kind, identity_config in connection.execute(query):
        if kind in {"elo", "xgboost"}:
            continue
        connection.execute(insert(StrategyVersion).values(
            strategy_id=identity, version_number=1,
            description="Initial expert configuration" if kind == "agent" else "Initial random configuration",
            config=baseline_config(kind, model, profile=identity_config["profile"] if kind == "agent" else "FootballAnalysisExpert"),
        ).on_conflict_do_nothing(constraint="uq_strategy_versions_number"))
