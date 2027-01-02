"""Canonical games and spreads; schema changes are managed by Alembic."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Boolean, UniqueConstraint, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Identity, Index, Integer, Numeric, String, Text, Uuid, event, func, text, true
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import JSONB


class Base(DeclarativeBase):
    pass


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Game(Timestamps, Base):
    __tablename__ = "games"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_games_league"),
        UniqueConstraint("id", "league", name="uq_games_id_league"),
        Index("ix_games_league_start_time", "league", "start_time"),
        CheckConstraint("status IN ('scheduled', 'in_progress', 'completed', 'canceled')", name="ck_games_status"),
        CheckConstraint("home_score >= 0", name="ck_games_home_score"),
        CheckConstraint("away_score >= 0", name="ck_games_away_score"),
        CheckConstraint("(date_precision = 'exact' AND start_time IS NOT NULL) OR "
                        "(date_precision = 'day' AND start_time IS NULL AND game_date IS NOT NULL)",
                        name="ck_games_date_precision"),
        CheckConstraint("home_team_id <> away_team_id", name="ck_games_distinct_teams"),
        ForeignKeyConstraint(["home_team_id", "league"], ["teams.id", "teams.league"],
                             name="fk_games_home_team_league", ondelete="RESTRICT"),
        ForeignKeyConstraint(["away_team_id", "league"], ["teams.id", "teams.league"],
                             name="fk_games_away_team_league", ondelete="RESTRICT"),
        Index("ix_games_canonical_match", "league", "season", "home_team_id", "away_team_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    season: Mapped[int] = mapped_column(Integer)
    league: Mapped[str] = mapped_column(String(16), default="ncaaf", server_default="ncaaf")
    week: Mapped[int | None] = mapped_column(Integer)
    home_team: Mapped[str] = mapped_column(String(255))
    away_team: Mapped[str] = mapped_column(String(255))
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    game_date: Mapped[date | None] = mapped_column(Date)
    date_precision: Mapped[str] = mapped_column(String(8), server_default="exact")
    home_team_id: Mapped[UUID | None] = mapped_column(Uuid)
    away_team_id: Mapped[UUID | None] = mapped_column(Uuid)
    neutral_site: Mapped[bool | None] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(50))
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    venue: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    markets: Mapped[list["Market"]] = relationship(back_populates="game", order_by="Market.id")


class Market(Timestamps, Base):
    __tablename__ = "markets"
    __table_args__ = (
        CheckConstraint("type = 'spread'", name="ck_markets_type"),
        CheckConstraint("status IN ('active', 'closed', 'settled')", name="ck_markets_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id"), index=True)
    type: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(50))
    description: Mapped[str | None] = mapped_column(Text)
    game: Mapped[Game] = relationship(back_populates="markets")
    current_quote: Mapped["QuoteObservation | None"] = relationship(
        primaryjoin="and_(Market.id == QuoteObservation.market_id, QuoteObservation.is_current)",
        viewonly=True,
    )
    selections: Mapped[list["Selection"]] = relationship(back_populates="market", order_by="Selection.id")


class Selection(Timestamps, Base):
    __tablename__ = "selections"
    __table_args__ = (CheckConstraint("price > 1", name="ck_selections_price"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"), index=True)
    side: Mapped[str] = mapped_column(String(100))
    line: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    market: Mapped[Market] = relationship(back_populates="selections")


class Strategy(Timestamps, Base):
    brave_daily_usage: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    __tablename__ = "strategies"
    __table_args__ = (
        CheckConstraint("type IN ('random', 'agent', 'elo', 'xgboost')", name="ck_strategies_type"),
        CheckConstraint("length(trim(name)) > 0", name="ck_strategies_name"),
        CheckConstraint("(type IN ('random', 'elo', 'xgboost') AND (config IS NULL OR config = '{}'::jsonb)) OR (type = 'agent' AND config IS NOT NULL AND config IN ('{\"profile\":\"FootballAnalysisExpert\"}'::jsonb, '{\"profile\":\"BasketballExpert\"}'::jsonb))", name="ck_strategies_config"),
        Index("uq_strategies_elo", "type", unique=True, postgresql_where=text("type = 'elo'")),
        Index("uq_strategies_xgboost", "type", unique=True, postgresql_where=text("type = 'xgboost'")),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(255))
    type: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    config: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class User(Timestamps, Base):
    __tablename__ = "users"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255))


class StrategyVersion(Timestamps, Base):
    __tablename__ = "strategy_versions"
    __table_args__ = (
        UniqueConstraint("strategy_id", "version_number", name="uq_strategy_versions_number"),
        UniqueConstraint("strategy_id", "id", name="uq_strategy_versions_pair"),
        ForeignKeyConstraint(["strategy_id", "parent_version_id"],
                             ["strategy_versions.strategy_id", "strategy_versions.id"],
                             ondelete="RESTRICT", name="fk_strategy_versions_parent"),
        CheckConstraint("version_number > 0", name="ck_strategy_versions_number"),
        CheckConstraint("length(description) BETWEEN 1 AND 250 AND description !~ '^[[:space:]]|[[:space:]]$'", name="ck_strategy_versions_description"),
        CheckConstraint("jsonb_typeof(config) = 'object'", name="ck_strategy_versions_config"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id", ondelete="RESTRICT"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(250))
    config: Mapped[dict] = mapped_column(JSONB)
    parent_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    reflection_id: Mapped[UUID | None] = mapped_column(Uuid)


class StatisticalTrainingJob(Timestamps, Base):
    # Preserve the original Elo table and constraint names in PostgreSQL.
    __tablename__ = "elo_training_jobs"
    __table_args__ = (
        UniqueConstraint("strategy_id", "id", name="uq_elo_training_jobs_pair"),
        ForeignKeyConstraint(["strategy_id", "version_id"], ["strategy_versions.strategy_id", "strategy_versions.id"],
                             name="fk_elo_training_version"),
        Index("uq_elo_training_active", "strategy_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        CheckConstraint("league = 'ncaab'", name="ck_elo_training_league"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
                        name="ck_elo_training_status"),
        CheckConstraint("(status = 'running') = (owner_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="ck_elo_training_owner"),
        CheckConstraint("(status = 'completed') = (version_id IS NOT NULL)", name="ck_elo_training_version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id", ondelete="RESTRICT"))
    league: Mapped[str] = mapped_column(String(16))
    settings: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), deferred=True)
    owner_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version_id: Mapped[UUID | None] = mapped_column(Uuid)
    error: Mapped[str | None] = mapped_column(String(64))


class StatisticalTrainingRequest(Base):
    __tablename__ = "elo_training_requests"
    __table_args__ = (
        ForeignKeyConstraint(["strategy_id", "job_id"], ["elo_training_jobs.strategy_id", "elo_training_jobs.id"],
                             name="fk_elo_training_request_job", ondelete="CASCADE"),
    )

    strategy_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    job_id: Mapped[UUID] = mapped_column(Uuid)


EloTrainingJob = StatisticalTrainingJob
EloTrainingRequest = StatisticalTrainingRequest


class Reflection(Timestamps, Base):
    __tablename__ = "reflections"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_reflection_request"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_reflection_status"),
        CheckConstraint("attempts BETWEEN 0 AND 2", name="ck_reflection_attempts"),
        CheckConstraint("(status = 'running') = (owner_token IS NOT NULL AND lease_expires_at IS NOT NULL)", name="ck_reflection_owner"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id"))
    source_run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"))
    base_version_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_versions.id"))
    request_id: Mapped[UUID] = mapped_column(Uuid)
    request_payload: Mapped[dict] = mapped_column(JSONB)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    generation: Mapped[int] = mapped_column(Integer, default=0)
    owner_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(100))


class ReflectionReview(Timestamps, Base):
    __tablename__ = "reflection_reviews"
    __table_args__ = (
        CheckConstraint("(action = 'approved' AND approval_version_id IS NOT NULL) OR "
                        "(action = 'rejected' AND approval_version_id IS NULL)", name="ck_review_action"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    reflection_id: Mapped[UUID] = mapped_column(ForeignKey("reflections.id"), unique=True)
    action: Mapped[str] = mapped_column(String(20))
    request_payload: Mapped[dict] = mapped_column(JSONB)
    approval_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("strategy_versions.id"), unique=True)


class ReflectionTheme(Timestamps, Base):
    __tablename__ = "reflection_themes"
    __table_args__ = (UniqueConstraint("strategy_id", "name", name="uq_reflection_theme_name"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id"))
    name: Mapped[str] = mapped_column(String(160))
    aliases: Mapped[list] = mapped_column(JSONB, default=list)


class ReflectionEvidence(Timestamps, Base):
    __tablename__ = "reflection_evidence"
    __table_args__ = (UniqueConstraint("theme_id", "run_game_id", "revision_key", name="uq_reflection_evidence"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    theme_id: Mapped[UUID] = mapped_column(ForeignKey("reflection_themes.id"))
    reflection_id: Mapped[UUID] = mapped_column(ForeignKey("reflections.id"))
    run_game_id: Mapped[UUID] = mapped_column(ForeignKey("run_games.id"))
    revision_key: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSONB)


@event.listens_for(Strategy, "after_insert")
def create_strategy_baseline(mapper, connection, strategy):
    from app.strategy_versions import seed_baselines
    seed_baselines(connection, strategy_id=strategy.id)


class Run(Timestamps, Base):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_runs_user_request"),
        ForeignKeyConstraint(["strategy_id", "strategy_version_id"],
                             ["strategy_versions.strategy_id", "strategy_versions.id"],
                             ondelete="RESTRICT", name="fk_runs_strategy_version"),
        CheckConstraint("starting_bankroll > 0 AND stake_per_bet > 0", name="ck_runs_money"),
        CheckConstraint("status IN ('open', 'completed')", name="ck_runs_status"),
        CheckConstraint("execution_status IN ('queued', 'running', 'completed', 'failed')", name="ck_runs_execution_status"),
        CheckConstraint("execution_generation >= 0", name="ck_runs_execution_generation"),
        CheckConstraint("(execution_status = 'running' AND execution_owner_token IS NOT NULL AND execution_lease_expires_at IS NOT NULL AND execution_started_at IS NOT NULL AND execution_generation > 0) OR (execution_status <> 'running' AND execution_owner_token IS NULL AND execution_lease_expires_at IS NULL)", name="ck_runs_execution_owner"),
        CheckConstraint("(execution_status IN ('queued', 'running') AND execution_finished_at IS NULL AND execution_message IS NULL AND status = 'open') OR (execution_status IN ('completed', 'failed') AND execution_finished_at IS NOT NULL)", name="ck_runs_execution_terminal"),
        CheckConstraint("execution_status <> 'queued' OR execution_started_at IS NULL", name="ck_runs_execution_queued"),
        CheckConstraint("execution_status <> 'failed' OR (status = 'open' AND final_bankroll IS NULL AND total_profit IS NULL AND roi IS NULL AND end_time IS NULL)", name="ck_runs_execution_failed"),
        CheckConstraint("execution_finished_at IS NULL OR execution_started_at IS NULL OR execution_finished_at >= execution_started_at", name="ck_runs_execution_times"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id", ondelete="RESTRICT"), index=True)
    strategy_version_id: Mapped[UUID | None] = mapped_column(Uuid, index=True)
    strategy_version: Mapped["StrategyVersion | None"] = relationship(
        foreign_keys=[strategy_version_id], viewonly=True)
    request_id: Mapped[UUID] = mapped_column(Uuid)
    request_payload: Mapped[dict] = mapped_column(JSONB)
    name: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(50), default="open")
    execution_status: Mapped[str] = mapped_column(String(20), server_default="completed")
    execution_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())
    search_calls: Mapped[int] = mapped_column(Integer, server_default="0")
    research_stop_message: Mapped[str | None] = mapped_column(String(255))
    execution_message: Mapped[str | None] = mapped_column(String(255))
    execution_owner_token: Mapped[UUID | None] = mapped_column(Uuid)
    execution_generation: Mapped[int] = mapped_column(BigInteger, server_default="0")
    execution_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    starting_bankroll: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    stake_per_bet: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    final_bankroll: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    total_profit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    roi: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    games: Mapped[list["RunGame"]] = relationship(order_by="RunGame.position")
    bets: Mapped[list["Bet"]] = relationship()


class RunGame(Timestamps, Base):
    game: Mapped["Game"] = relationship()
    search_calls: Mapped[int] = mapped_column(Integer, server_default="0")
    __tablename__ = "run_games"
    __table_args__ = (
        UniqueConstraint("run_id", "game_id", name="uq_run_games_game"),
        UniqueConstraint("run_id", "position", name="uq_run_games_position"),
        CheckConstraint("position >= 0", name="ck_run_games_position"),
        CheckConstraint("skip_reason IN ('game_not_scheduled', 'kickoff_reached', 'spread_unavailable', "
                        "'agent_unavailable', 'research_failed', 'invalid_agent_decision', 'quote_changed', "
                        "'elo_missing_rating', 'xgboost_missing_inputs', 'xgboost_missing_artifact', "
                        "'xgboost_invalid_artifact', 'xgboost_exact_tie', 'xgboost_insufficient_calibration')",
                        name="ck_run_games_skip"),
        CheckConstraint("state IN ('queued', 'analysing', 'retrying', 'predicted', 'bet_created', 'abstained', 'skipped')", name="ck_run_games_state"),
        CheckConstraint("attempts BETWEEN 0 AND 2", name="ck_run_games_attempts"),
        CheckConstraint("(state = 'skipped' AND skip_reason IS NOT NULL) OR (state <> 'skipped' AND skip_reason IS NULL)", name="ck_run_games_state_skip"),
        CheckConstraint("state NOT IN ('analysing', 'retrying', 'predicted') OR attempts > 0", name="ck_run_games_state_attempts"),
        CheckConstraint("state <> 'retrying' OR attempts = 1", name="ck_run_games_retry"),
        CheckConstraint("prediction_input IS NULL OR jsonb_typeof(prediction_input) = 'object'", name="ck_run_games_input"),
        CheckConstraint("validated_prediction IS NULL OR jsonb_typeof(validated_prediction) = 'object'", name="ck_run_games_prediction"),
        CheckConstraint("state <> 'predicted' OR (prediction_input IS NOT NULL AND validated_prediction IS NOT NULL)", name="ck_run_games_predicted"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="RESTRICT"), index=True)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    included_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    position: Mapped[int] = mapped_column(Integer)
    skip_reason: Mapped[str | None] = mapped_column(String(50))
    state: Mapped[str] = mapped_column(String(20), server_default="bet_created")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    prediction_input: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    validated_prediction: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class PredictionSearch(Base):
    __tablename__ = "prediction_searches"
    __table_args__ = (
        UniqueConstraint("execution_attempt_id", "search_number", name="uq_prediction_search_number"),
        CheckConstraint("search_number > 0", name="ck_prediction_search_number"),
        CheckConstraint("status IN ('reserved', 'unknown', 'successful', 'empty', 'failed')", name="ck_prediction_search_status"),
        CheckConstraint("length(query) BETWEEN 1 AND 500 AND length(research_purpose) BETWEEN 1 AND 160", name="ck_prediction_search_text"),
        CheckConstraint("jsonb_typeof(results) = 'array' AND jsonb_array_length(results) <= 5", name="ck_prediction_search_results"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_game_id: Mapped[UUID] = mapped_column(ForeignKey("run_games.id", ondelete="RESTRICT"), index=True)
    execution_attempt_id: Mapped[UUID] = mapped_column(Uuid)
    search_number: Mapped[int] = mapped_column(Integer)
    query: Mapped[str] = mapped_column(String(500))
    research_purpose: Mapped[str] = mapped_column(String(160))
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), server_default="reserved")
    results: Mapped[list] = mapped_column(JSONB, default=list)
    evidence_complete: Mapped[bool] = mapped_column(Boolean, server_default="false")


class PredictionOutcome(Timestamps, Base):
    """Append-only result evidence; only the greatest revision is current.

    Evaluation and reflection must key evidence by prediction_id and revision,
    and exclude older revisions when consuming current facts.
    """
    __tablename__ = "prediction_outcomes"
    __table_args__ = (
        UniqueConstraint("prediction_id", "revision", name="uq_prediction_outcome_revision"),
        CheckConstraint("revision > 0", name="ck_prediction_outcome_revision"),
        CheckConstraint("outcome IN ('unresolved', 'won', 'lost', 'pushed', 'void')", name="ck_prediction_outcome_value"),
        CheckConstraint("game_status IN ('scheduled', 'in_progress', 'completed', 'canceled')", name="ck_prediction_outcome_status"),
        CheckConstraint("home_score >= 0 AND away_score >= 0", name="ck_prediction_outcome_scores"),
        CheckConstraint("(outcome = 'void' AND game_status = 'canceled') OR "
                        "(outcome IN ('won', 'lost', 'pushed') AND game_status = 'completed' AND home_score IS NOT NULL AND away_score IS NOT NULL) OR "
                        "(outcome = 'unresolved' AND (game_status IN ('scheduled', 'in_progress') OR "
                        "(game_status = 'completed' AND (home_score IS NULL OR away_score IS NULL))))",
                        name="ck_prediction_outcome_evidence"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    prediction_id: Mapped[UUID] = mapped_column(ForeignKey("predictions.id", ondelete="RESTRICT"))
    revision: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(20))
    game_status: Mapped[str] = mapped_column(String(50))
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Prediction(Timestamps, Base):
    """Immutable final forecast, independent of simulated stake exposure."""
    __tablename__ = "predictions"
    __table_args__ = (
        UniqueConstraint("run_game_id", name="uq_predictions_run_game"),
        CheckConstraint("disposition IN ('accepted', 'abstained')", name="ck_predictions_disposition"),
        CheckConstraint("confidence BETWEEN 0 AND 100", name="ck_predictions_confidence"),
        CheckConstraint("price > 1 AND price < 'Infinity'::numeric AND line > '-Infinity'::numeric AND line < 'Infinity'::numeric", name="ck_predictions_quote"),
        CheckConstraint("reasoning IS NULL OR (length(reasoning) BETWEEN 1 AND 1000 AND reasoning !~ '^[[:space:]]|[[:space:]]$')", name="ck_predictions_reasoning"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_game_id: Mapped[UUID] = mapped_column(ForeignKey("run_games.id", ondelete="RESTRICT"))
    execution_attempt_id: Mapped[UUID] = mapped_column(Uuid)
    disposition: Mapped[str] = mapped_column(String(20))
    effective_model: Mapped[str | None] = mapped_column(String(200))
    prompt_assembly_revision: Mapped[str | None] = mapped_column(String(50))
    probability_contract_revision: Mapped[str | None] = mapped_column(String(50))
    selection_id: Mapped[UUID] = mapped_column(ForeignKey("selections.id", ondelete="RESTRICT"))
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id", ondelete="RESTRICT"))
    side: Mapped[str] = mapped_column(String(100))
    line: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    confidence: Mapped[int | None] = mapped_column(Integer)
    reasoning: Mapped[str | None] = mapped_column(String(1000))
    home_team: Mapped[str] = mapped_column(String(255))
    away_team: Mapped[str] = mapped_column(String(255))
    kickoff_at_prediction: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observation_id: Mapped[UUID | None] = mapped_column(Uuid)
    bookmaker: Mapped[str | None] = mapped_column(String(255))
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    predicted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Bet(Timestamps, Base):
    __tablename__ = "bets"
    __table_args__ = (
        UniqueConstraint("run_id", "game_id", name="uq_bets_run_game"),
        UniqueConstraint("prediction_id", name="uq_bets_prediction"),
        CheckConstraint("stake > 0 AND price > 1", name="ck_bets_money"),
        CheckConstraint("status IN ('open', 'won', 'lost', 'pushed', 'void')", name="ck_bets_status"),
        CheckConstraint("result IN ('won', 'lost', 'pushed', 'void')", name="ck_bets_result"),
        CheckConstraint(
            "(status = 'open' AND result IS NULL AND profit IS NULL AND settled_at IS NULL "
            "AND settlement_game_status IS NULL AND settlement_home_score IS NULL AND settlement_away_score IS NULL) OR "
            "(status <> 'open' AND result IS NOT NULL AND result = status AND profit IS NOT NULL "
            "AND profit > '-Infinity'::numeric AND profit < 'Infinity'::numeric AND settled_at IS NOT NULL "
            "AND settlement_game_status IS NOT NULL AND "
            "((status = 'void' AND settlement_game_status = 'canceled' AND profit = 0) OR "
            "(status IN ('won', 'lost', 'pushed') AND settlement_game_status = 'completed' "
            "AND settlement_home_score IS NOT NULL AND settlement_away_score IS NOT NULL "
            "AND ((status = 'won' AND profit >= 0) OR (status = 'lost' AND profit = -stake) "
            "OR (status = 'pushed' AND profit = 0)))))",
            name="ck_bets_settlement_consistency",
        ),
        CheckConstraint("settlement_home_score >= 0 AND settlement_away_score >= 0", name="ck_bets_settlement_scores"),
        CheckConstraint("reasoning IS NULL OR (length(reasoning) BETWEEN 1 AND 1000 AND reasoning !~ '^[[:space:]]|[[:space:]]$')", name="ck_bets_reasoning"),
        CheckConstraint("confidence BETWEEN 0 AND 100", name="ck_bets_confidence"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    prediction_id: Mapped[UUID | None] = mapped_column(ForeignKey("predictions.id", ondelete="RESTRICT"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="RESTRICT"), index=True)
    selection_id: Mapped[UUID] = mapped_column(ForeignKey("selections.id", ondelete="RESTRICT"), index=True)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id", ondelete="RESTRICT"), index=True)
    side: Mapped[str] = mapped_column(String(100))
    line: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    confidence: Mapped[int | None] = mapped_column(Integer)
    reasoning: Mapped[str | None] = mapped_column(String(1000))
    home_team: Mapped[str] = mapped_column(String(255))
    away_team: Mapped[str] = mapped_column(String(255))
    kickoff_at_placement: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observation_id: Mapped[UUID | None] = mapped_column(Uuid)
    bookmaker: Mapped[str | None] = mapped_column(String(255))
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stake: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    status: Mapped[str] = mapped_column(String(50), default="open")
    result: Mapped[str | None] = mapped_column(String(50))
    profit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settlement_home_score: Mapped[int | None] = mapped_column(Integer)
    settlement_away_score: Mapped[int | None] = mapped_column(Integer)
    settlement_game_status: Mapped[str | None] = mapped_column(String(50))


class WeeklyRefreshBucket(Timestamps, Base):
    __tablename__ = "weekly_refresh_buckets"
    __table_args__ = (
        UniqueConstraint("week_start", name="uq_refresh_bucket_week"),
        CheckConstraint("week_end > week_start", name="ck_refresh_bucket_window"),
        CheckConstraint("accepted_attempts BETWEEN 0 AND 20", name="ck_refresh_bucket_attempts"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    week_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    week_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RefreshRun(Timestamps, Base):
    """Durable ownership and safe stage summaries; never store keys/raw responses."""
    __tablename__ = "refresh_runs"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_refresh_runs_league"),
        UniqueConstraint("generation", name="uq_refresh_run_generation"),
        CheckConstraint("generation > 0", name="ck_refresh_run_generation"),
        CheckConstraint("status IN ('reserved', 'running', 'succeeded', 'partial_failure', 'failed', 'abandoned', 'rejected')", name="ck_refresh_run_status"),
        CheckConstraint("deadline_at > started_at", name="ck_refresh_run_deadline"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="ck_refresh_run_finished"),
        CheckConstraint("jsonb_typeof(stage_outcomes) = 'object' AND jsonb_typeof(item_failures) = 'array'", name="ck_refresh_run_summaries"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    bucket_id: Mapped[UUID] = mapped_column(ForeignKey("weekly_refresh_buckets.id", ondelete="RESTRICT"), index=True)
    league: Mapped[str] = mapped_column(String(16), default="ncaaf", server_default="ncaaf")
    # Database-issued monotonic fence; advisory-lock ownership is enforced in BE-07.
    generation: Mapped[int] = mapped_column(BigInteger, Identity())
    status: Mapped[str] = mapped_column(String(32), server_default="reserved")
    reason: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data_changed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    stage_outcomes: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    item_failures: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class ProviderQuotaPeriod(Timestamps, Base):
    """Provider-defined periods; unknown reset/start times stay null."""
    __tablename__ = "provider_quota_periods"
    __table_args__ = (
        UniqueConstraint("provider", "period_key", name="uq_provider_quota_period"),
        Index("uq_provider_quota_current", "provider", unique=True, postgresql_where=text("is_current")),
        CheckConstraint("provider IN ('cfbd', 'odds')", name="ck_provider_quota_provider"),
        CheckConstraint("allowance > 0 AND used >= 0 AND reserved >= 0", name="ck_provider_quota_counts"),
        CheckConstraint("reserve_fraction >= 0 AND reserve_fraction < 1", name="ck_provider_quota_reserve"),
        CheckConstraint("reported_remaining IS NULL OR reported_remaining >= 0", name="ck_provider_quota_remaining"),
        CheckConstraint("resets_at IS NULL OR starts_at IS NULL OR resets_at > starts_at", name="ck_provider_quota_window"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(16))
    period_key: Mapped[str] = mapped_column(String(128))
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resets_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_current: Mapped[bool] = mapped_column(Boolean, server_default=true())
    allowance: Mapped[int] = mapped_column(Integer)
    reserve_fraction: Mapped[Decimal] = mapped_column(Numeric(5, 4), server_default="0.1")
    used: Mapped[int] = mapped_column(Integer, server_default="0")
    reserved: Mapped[int] = mapped_column(Integer, server_default="0")
    reported_remaining: Mapped[int | None] = mapped_column(Integer)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderCallReservation(Timestamps, Base):
    __tablename__ = "provider_call_reservations"
    __table_args__ = (
        CheckConstraint("estimated_cost >= 0 AND (actual_cost IS NULL OR actual_cost >= 0)", name="ck_provider_call_cost"),
        CheckConstraint("status IN ('reserved', 'dispatched', 'succeeded', 'failed', 'unknown', 'released')", name="ck_provider_call_status"),
        CheckConstraint("http_status IS NULL OR http_status BETWEEN 100 AND 599", name="ck_provider_call_http"),
        CheckConstraint("num_nonnulls(run_id, historical_run_id) = 1", name="ck_provider_call_owner"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID | None] = mapped_column(ForeignKey("refresh_runs.id", ondelete="RESTRICT"), index=True)
    historical_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("historical_sync_runs.id", name="fk_provider_call_historical_run", ondelete="RESTRICT"), index=True)
    quota_period_id: Mapped[UUID] = mapped_column(ForeignKey("provider_quota_periods.id", ondelete="RESTRICT"), index=True)
    # Endpoint label only, never a URL containing an API key.
    endpoint: Mapped[str] = mapped_column(String(64))
    estimated_cost: Mapped[int] = mapped_column(Integer)
    actual_cost: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), server_default="reserved")
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)


class ProviderCalendar(Timestamps, Base):
    __tablename__ = "provider_calendars"
    __table_args__ = (
        UniqueConstraint("provider", "season", name="uq_provider_calendar_season"),
        CheckConstraint("provider = 'cfbd'", name="ck_provider_calendar_provider"),
        CheckConstraint("jsonb_typeof(weeks) = 'array'", name="ck_provider_calendar_weeks"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(16), server_default="cfbd")
    season: Mapped[int] = mapped_column(Integer)
    weeks: Mapped[list] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TeamAlias(Timestamps, Base):
    __tablename__ = "team_aliases"
    __table_args__ = (
        UniqueConstraint("provider", "season", "source_identity", name="uq_team_alias_identity"),
        CheckConstraint("provider IN ('cfbd', 'odds')", name="ck_team_alias_provider"),
        CheckConstraint("length(trim(source_identity)) > 0 AND length(trim(source_name)) > 0 AND length(trim(canonical_team)) > 0", name="ck_team_alias_names"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(16))
    season: Mapped[int] = mapped_column(Integer)
    source_identity: Mapped[str] = mapped_column(String(255))
    source_name: Mapped[str] = mapped_column(String(255))
    canonical_team: Mapped[str] = mapped_column(String(255), index=True)
    classification: Mapped[str | None] = mapped_column(String(32))


class ProviderGameLink(Timestamps, Base):
    __tablename__ = "provider_game_links"
    __table_args__ = (
        UniqueConstraint("provider", "league", "external_id", name="uq_provider_game_identity"),
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_provider_game_links_league"),
        ForeignKeyConstraint(["game_id", "league"], ["games.id", "games.league"],
                             name="fk_provider_game_links_game_league", ondelete="RESTRICT"),
        CheckConstraint("provider IN ('cfbd', 'odds', 'espn', 'cbbd')", name="ck_provider_game_provider"),
        CheckConstraint("length(trim(external_id)) > 0", name="ck_provider_game_external_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(128))
    game_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    league: Mapped[str] = mapped_column(String(16), default="ncaaf", server_default="ncaaf")
    season: Mapped[int] = mapped_column(Integer)
    week: Mapped[int | None] = mapped_column(Integer)
    season_type: Mapped[str | None] = mapped_column(String(32))
    home_identity: Mapped[str] = mapped_column(String(255))
    away_identity: Mapped[str] = mapped_column(String(255))
    home_classification: Mapped[str | None] = mapped_column(String(32))
    away_classification: Mapped[str | None] = mapped_column(String(32))
    source_state: Mapped[str | None] = mapped_column(String(64))
    source_kickoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_game_date: Mapped[date | None] = mapped_column(Date)
    neutral_site: Mapped[bool | None] = mapped_column(Boolean)
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class QuoteObservation(Timestamps, Base):
    """Paired saved prices; changing availability must retain historical rows."""
    __tablename__ = "quote_observations"
    __table_args__ = (
        UniqueConstraint("market_id", "content_hash", name="uq_quote_observation_content"),
        Index("uq_quote_current_game", "game_id", unique=True, postgresql_where=text("is_current")),
        Index("uq_quote_current_market", "market_id", unique=True, postgresql_where=text("is_current")),
        CheckConstraint("home_line = -away_line", name="ck_quote_opposite_lines"),
        CheckConstraint("home_price > 1 AND away_price > 1 AND home_price < 'Infinity'::numeric AND away_price < 'Infinity'::numeric", name="ck_quote_prices"),
        CheckConstraint("home_line > '-Infinity'::numeric AND home_line < 'Infinity'::numeric", name="ck_quote_finite_line"),
        CheckConstraint("length(trim(bookmaker)) > 0 AND length(trim(external_event_id)) > 0 AND content_hash ~ '^[0-9a-f]{64}$'", name="ck_quote_identity"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id", ondelete="RESTRICT"), index=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("refresh_runs.id", ondelete="RESTRICT"), index=True)
    external_event_id: Mapped[str] = mapped_column(String(128))
    bookmaker: Mapped[str] = mapped_column(String(128))
    home_line: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    away_line: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    home_price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    away_price: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    is_current: Mapped[bool] = mapped_column(Boolean, server_default="false")


class GameResultChange(Timestamps, Base):
    __tablename__ = "game_result_changes"
    __table_args__ = (
        CheckConstraint("old_home_score >= 0 AND old_away_score >= 0 AND new_home_score >= 0 AND new_away_score >= 0", name="ck_result_change_scores"),
        CheckConstraint("new_status != 'completed' OR (new_home_score IS NOT NULL AND new_away_score IS NOT NULL)", name="ck_result_change_final"),
        CheckConstraint("num_nonnulls(run_id, historical_sync_run_id) = 1", name="ck_result_change_provenance"),
        CheckConstraint("historical_sync_run_id IS NULL OR provider_game_link_id IS NOT NULL",
                        name="ck_result_change_historical_source"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    run_id: Mapped[UUID | None] = mapped_column(ForeignKey("refresh_runs.id", ondelete="RESTRICT"), index=True)
    historical_sync_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("historical_sync_runs.id", ondelete="RESTRICT", name="fk_result_change_historical_run"),
        index=True)
    provider_game_link_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("provider_game_links.id", ondelete="RESTRICT", name="fk_result_change_provider_game_link"))
    old_status: Mapped[str] = mapped_column(String(50))
    new_status: Mapped[str] = mapped_column(String(50))
    old_home_score: Mapped[int | None] = mapped_column(Integer)
    old_away_score: Mapped[int | None] = mapped_column(Integer)
    new_home_score: Mapped[int | None] = mapped_column(Integer)
    new_away_score: Mapped[int | None] = mapped_column(Integer)
    source_state: Mapped[str] = mapped_column(String(64))
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Team(Timestamps, Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_teams_league"),
        UniqueConstraint("id", "league", name="uq_teams_id_league"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))


class Player(Timestamps, Base):
    __tablename__ = "players"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_players_league"),
        UniqueConstraint("id", "league", name="uq_players_id_league"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))


class ProviderTeamLink(Timestamps, Base):
    __tablename__ = "provider_team_links"
    __table_args__ = (
        UniqueConstraint("provider", "league", "external_id", name="uq_provider_team_identity"),
        ForeignKeyConstraint(["team_id", "league"], ["teams.id", "teams.league"],
                             name="fk_provider_team_league", ondelete="RESTRICT"),
        CheckConstraint("length(trim(external_id)) > 0", name="ck_provider_team_external_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    league: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(255))


class ProviderPlayerLink(Timestamps, Base):
    __tablename__ = "provider_player_links"
    __table_args__ = (
        UniqueConstraint("provider", "league", "external_id", name="uq_provider_player_identity"),
        ForeignKeyConstraint(["player_id", "league"], ["players.id", "players.league"],
                             name="fk_provider_player_league", ondelete="RESTRICT"),
        CheckConstraint("length(trim(external_id)) > 0", name="ck_provider_player_external_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    player_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    league: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(255))


class Conference(Timestamps, Base):
    __tablename__ = "conferences"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_conferences_league"),
        UniqueConstraint("league", "name", name="uq_conference_name"),
        UniqueConstraint("id", "league", name="uq_conferences_id_league"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))


class TeamSeason(Timestamps, Base):
    __tablename__ = "team_seasons"
    __table_args__ = (
        ForeignKeyConstraint(["team_id", "league"], ["teams.id", "teams.league"],
                             name="fk_team_season_team_league", ondelete="RESTRICT"),
        ForeignKeyConstraint(["conference_id", "league"], ["conferences.id", "conferences.league"],
                             name="fk_team_season_conference_league", ondelete="RESTRICT"),
    )
    team_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    season: Mapped[int] = mapped_column(Integer, primary_key=True)
    league: Mapped[str] = mapped_column(String(16))
    conference_id: Mapped[UUID | None] = mapped_column(Uuid)
    division: Mapped[str | None] = mapped_column(String(32))


class TeamGameStat(Timestamps, Base):
    __tablename__ = "team_game_stats"
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="RESTRICT"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    stats: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlayerGameStat(Timestamps, Base):
    __tablename__ = "player_game_stats"
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), primary_key=True)
    player_id: Mapped[UUID] = mapped_column(ForeignKey("players.id", ondelete="RESTRICT"), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="RESTRICT"))
    source: Mapped[str] = mapped_column(String(32))
    stats: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TeamSnapshot(Timestamps, Base):
    __tablename__ = "team_snapshots"
    __table_args__ = (UniqueConstraint("team_id", "season", "kind", "source", "source_period",
                                       name="uq_team_snapshot_source_period"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="RESTRICT"))
    season: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32))
    source_period: Mapped[str] = mapped_column(String(128))
    as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSONB)


class HistoricalRecord(Timestamps, Base):
    __tablename__ = "historical_records"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_historical_records_league"),
        UniqueConstraint("league", "dataset", "provider", "source_key", name="uq_historical_record_source"),
        Index("ix_historical_records_league_season", "league", "season"),
        Index("ix_historical_team_crosswalk_season", "season",
              postgresql_where=text("dataset='team_crosswalk' AND provider='hoopr'")),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    game_id: Mapped[UUID | None] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"))
    team_id: Mapped[UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="RESTRICT"))
    player_id: Mapped[UUID | None] = mapped_column(ForeignKey("players.id", ondelete="RESTRICT"))
    dataset: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32))
    source_key: Mapped[str] = mapped_column(String(255))
    season: Mapped[int] = mapped_column(Integer)
    as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)


class HistoricalLine(Timestamps, Base):
    __tablename__ = "historical_lines"
    __table_args__ = (
        UniqueConstraint("game_id", "provider", "book", "line_kind", "content_hash",
                         name="uq_historical_line_content"),
        CheckConstraint("line_kind IN ('opening', 'reported', 'closing')", name="ck_historical_line_kind"),
        CheckConstraint("home_price > 1 AND away_price > 1", name="ck_historical_line_prices"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(32))
    book: Mapped[str] = mapped_column(String(128))
    line_kind: Mapped[str] = mapped_column(String(16))
    home_spread: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    home_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    away_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    known_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)


class HistoricalSyncRun(Timestamps, Base):
    __tablename__ = "historical_sync_runs"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_historical_sync_runs_league"),
        UniqueConstraint("league", "request_id", name="uq_historical_sync_request"),
        Index("ix_historical_sync_active_league", "league", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        CheckConstraint("status IN ('queued', 'running', 'complete', 'partial', 'quota_paused', 'failed', 'canceled')",
                        name="ck_historical_sync_run_status"),
        CheckConstraint("generation >= 0", name="ck_historical_sync_run_generation"),
        CheckConstraint("(status = 'running' AND generation > 0 AND owner_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
                        "(status <> 'running' AND owner_token IS NULL AND lease_expires_at IS NULL)",
                        name="ck_historical_sync_run_lease"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(20), server_default="queued")
    generation: Mapped[int] = mapped_column(BigInteger, server_default="0")
    owner_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    counts: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class HistoricalSyncPartition(Timestamps, Base):
    __tablename__ = "historical_sync_partitions"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_historical_sync_partitions_league"),
        UniqueConstraint("league", "source", "dataset", "season", "slice_key", name="uq_historical_sync_partition"),
        CheckConstraint("status IN ('pending', 'running', 'complete', 'partial', 'quota_paused', 'failed', 'canceled')",
                        name="ck_historical_sync_partition_status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    dataset: Mapped[str] = mapped_column(String(64))
    season: Mapped[int] = mapped_column(Integer)
    slice_key: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    asset_hash: Mapped[str | None] = mapped_column(String(64))
    etag: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(Text)
    counts: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    gaps: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("historical_sync_runs.id", ondelete="RESTRICT"), index=True)


class HistoricalSyncRequest(Base):
    __tablename__ = "historical_sync_requests"
    league: Mapped[str] = mapped_column(String(16), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("historical_sync_runs.id", ondelete="CASCADE"))


class HistoricalSyncWork(Timestamps, Base):
    __tablename__ = "historical_sync_work"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("historical_sync_runs.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    dataset: Mapped[str] = mapped_column(String(64))
    season: Mapped[int | None] = mapped_column(Integer)
    slice_key: Mapped[str] = mapped_column(String(255))
    spec: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    counts: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class HistoricalConflict(Timestamps, Base):
    __tablename__ = "historical_conflicts"
    __table_args__ = (
        CheckConstraint("league IN ('ncaaf', 'ncaab')", name="ck_historical_conflicts_league"),
        UniqueConstraint("league", "provider", "external_id", "reason", "content_hash",
                         name="uq_historical_conflict_evidence"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    league: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(128))
    game_id: Mapped[UUID | None] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    sync_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("historical_sync_runs.id", ondelete="RESTRICT"), index=True)
    refresh_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("refresh_runs.id", ondelete="RESTRICT"), index=True)
    reason: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(Text)
