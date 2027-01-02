"""Read contracts: Decimal values serialize as exact strings, timestamps as UTC."""

from datetime import date, datetime, timezone
from decimal import Decimal
from math import isfinite
from uuid import UUID
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_serializer, model_validator
from pydantic import AliasPath, AwareDatetime, Field, FiniteFloat, field_validator

from .agent_profiles import PROFILES
from .elo import Calibration, EloParameters


MAX_SEARCHES_PER_GAME = 10


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    league: Literal["ncaaf", "ncaab"] = "ncaaf"


class RefreshResponse(BaseModel):
    league: Literal["ncaaf", "ncaab"] = "ncaaf"
    stage_outcomes: dict = Field(default_factory=dict)
    success: bool
    reason: Literal["refreshed", "no_games", "partial_failure", "provider_failure",
                    "weekly_limit", "sunday_reserve", "cooldown", "provider_budget",
                    "provider_rate_limit", "refresh_in_progress", "configuration_error",
                    "database_unavailable"]
    message: str
    remaining_refreshes: int | None
    reserved_for_sunday: int
    retry_at: datetime | None
    data_changed: bool
    run_id: UUID | None


class TimestampResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at", check_fields=False)
    def serialize_timestamp(self, value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat()


class QuoteProvenance(BaseModel):
    model_config = ConfigDict(frozen=True)
    observation_id: UUID
    bookmaker: str
    source_timestamp: datetime | None
    fetched_at: datetime


class SelectionResponse(TimestampResponse):
    quote_provenance: QuoteProvenance | None = None
    id: UUID
    market_id: UUID
    side: str
    line: Decimal | None
    price: Decimal
    is_active: bool
    notes: str | None


class MarketResponse(TimestampResponse):
    id: UUID
    game_id: UUID
    type: str
    status: str
    description: str | None
    selections: list[SelectionResponse]


class GameResponse(TimestampResponse):
    id: UUID
    home_team_id: UUID | None = None
    away_team_id: UUID | None = None
    league: Literal["ncaaf", "ncaab"]
    result_available: bool = False
    season: int
    week: int | None
    home_team: str
    away_team: str
    start_time: datetime | None
    game_date: date | None
    date_precision: Literal["exact", "day"]
    status: str
    home_score: int | None
    away_score: int | None
    venue: str | None
    notes: str | None
    markets: list[MarketResponse]

    @field_serializer("start_time")
    def serialize_start_time(self, value: datetime | None) -> str | None:
        return value.astimezone(timezone.utc).isoformat() if value is not None else None


class StrategyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    type: Literal["random", "agent"] = "random"
    description: str | None = None
    is_active: bool = True
    config: dict | None = None

    @model_validator(mode="after")
    def validate_config(self):
        if self.type == "random" and self.config not in (None, {}):
            raise ValueError("Random Strategy accepts only null or empty configuration")
        if self.type == "agent" and not any(self.config == {"profile": profile} for profile in PROFILES):
            raise ValueError("Agent Strategy requires exactly one registered profile")
        return self


class StrategyResponse(TimestampResponse):
    id: UUID
    name: str
    type: Literal["random", "agent", "elo", "xgboost"]
    description: str | None
    is_active: bool
    config: dict | None


EloTrainingStatus = Literal["queued", "running", "completed", "failed", "cancelled"]


class XGBoostTrainingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    league: Literal["ncaab"]
    request_id: UUID


class EloTrainingCreate(XGBoostTrainingCreate):
    start_season: int = Field(ge=1, le=9999)
    k: float = Field(default=20, gt=0)
    home_advantage: float = Field(default=60, ge=0)
    carry: float = Field(default=0.75, ge=0, le=1)


class EloTrainingResponse(TimestampResponse):
    job_id: UUID = Field(validation_alias="id")
    strategy_id: UUID
    league: Literal["ncaab"]
    status: EloTrainingStatus
    settings: dict
    started_at: datetime | None
    finished_at: datetime | None
    version_id: UUID | None
    error: str | None
    message: str | None = None


class StrategyDetailResponse(StrategyResponse):
    latest_training_job_id: UUID | None = None
    latest_training_status: EloTrainingStatus | None = None
    latest_artifact: dict | None = None


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    game_ids: list[UUID] = Field(min_length=1)

    @field_validator("game_ids")
    @classmethod
    def unique_games(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("game_ids must be distinct")
        return value


class BetDecision(BaseModel):
    model_config = ConfigDict(frozen=True)
    game_id: UUID
    market_id: UUID
    selection_id: UUID
    side: str
    line: Decimal
    price: Decimal
    quote_provenance: QuoteProvenance | None = None
    reasoning: str | None = Field(default=None, min_length=1, max_length=1000)
    confidence: int | None = Field(default=None, ge=0, le=100, strict=True)

    @field_validator("reasoning")
    @classmethod
    def trimmed_reasoning(cls, value):
        if value is not None and (not value.strip() or value != value.strip()):
            raise ValueError("Reasoning must be trimmed and nonblank")
        return value


ExecutionStatus = Literal["queued", "running", "completed", "failed"]
GameExecutionState = Literal["queued", "analysing", "retrying", "predicted", "bet_created", "abstained", "skipped"]
SkipReason = Literal["game_not_scheduled", "kickoff_reached", "spread_unavailable",
                     "agent_unavailable", "research_failed", "invalid_agent_decision", "quote_changed",
                     "elo_missing_rating", "xgboost_missing_inputs", "xgboost_missing_artifact",
                     "xgboost_invalid_artifact", "xgboost_exact_tie", "xgboost_insufficient_calibration"]


class SkippedGame(BaseModel):
    game_id: UUID
    reason: SkipReason


class GameExecutionResponse(BaseModel):
    home_team: str | None = None
    away_team: str | None = None
    game_id: UUID
    state: GameExecutionState
    attempts: int = Field(ge=0, le=2)
    skip_reason: SkipReason | None


class ExecutionResponse(BaseModel):
    run_id: UUID
    status: ExecutionStatus
    total_games: int
    completed_games: int
    predicted_games: int
    accepted_games: int = 0
    abstained_games: int = 0
    skipped_games: int
    retrying_games: int
    queued_games: int
    games: list[GameExecutionResponse]
    message: str | None


class DecisionResponse(BaseModel):
    strategy_id: UUID
    generated_at: datetime
    requested_game_ids: list[UUID]
    decisions: list[BetDecision]
    skipped_games: list[SkippedGame]


class PromptSections(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    role: str = Field(min_length=1, max_length=10000)
    research: str = Field(min_length=1, max_length=10000)
    evidence: str = Field(min_length=1, max_length=10000)
    prediction: str = Field(min_length=1, max_length=10000)
    confidence: str = Field(min_length=1, max_length=10000)
    reasoning: str = Field(min_length=1, max_length=10000)


class AgentVersionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=200)
    temperature: float = Field(ge=0, le=2, allow_inf_nan=False, strict=True)
    max_searches_per_game: int = Field(ge=0, le=MAX_SEARCHES_PER_GAME, strict=True)
    max_searches_per_run: int | None = Field(ge=0, le=900, strict=True)
    min_confidence: int = Field(ge=0, le=100, strict=True)
    max_iterations: int = Field(ge=1, le=10, strict=True)
    system_prompt: PromptSections
    prompt_assembly_revision: Literal["sections-v1"]
    probability_contract_revision: Literal["decisive-spread-v1"]
    reflection_model: str = Field(min_length=1, max_length=200)
    reflection_temperature: float = Field(ge=0, le=2, allow_inf_nan=False, strict=True)
    reflection_prompt: str = Field(min_length=1, max_length=10000)


class EloExecutionConfig(BaseModel):
    """Execution fields of the published artifact; reporting fields stay in the version read."""
    model_config = ConfigDict(allow_inf_nan=False)
    league: Literal["ncaab"]
    code_version: Literal["elo-v1"]
    rating_adjustment: Literal["margin_of_victory"]
    cutoff: AwareDatetime
    parameters: EloParameters
    calibration: Calibration
    ratings: dict[UUID, FiniteFloat] = Field(min_length=2)
    rating_season: int = Field(validation_alias=AliasPath("splits", "test", "end_season"), ge=1, le=9999)

    @model_validator(mode="after")
    def validate_calibration(self):
        if not all(isfinite(v) for v in (self.calibration.intercept, self.calibration.slope,
                                         self.calibration.residual_sd)):
            raise ValueError("Elo calibration requires finite values")
        if self.calibration.residual_sd <= 0:
            raise ValueError("Elo calibration requires a positive residual scale")
        return self


class StrategyVersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    description: str = Field(min_length=1, max_length=250)
    config: dict
    expected_latest_id: UUID
    parent_version_id: UUID | None = None


class StrategyVersionResponse(TimestampResponse):
    id: UUID
    strategy_id: UUID
    version_number: int
    description: str
    config: dict
    parent_version_id: UUID | None
    reflection_id: UUID | None


class StrategyVersionRead(StrategyVersionResponse):
    stale: bool | None = None


class StrategyVersionSummaryResponse(StrategyVersionRead):
    evaluation: dict


class RunCreate(DecisionRequest):
    strategy_id: UUID
    strategy_version_id: UUID | None = None
    starting_bankroll: str
    stake_per_bet: str
    name: str | None = Field(default=None, max_length=255)
    notes: str | None = None

    @field_validator("starting_bankroll", "stake_per_bet")
    @classmethod
    def money(cls, value):
        import re
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
            raise ValueError("Use a positive exact decimal string with at most two decimal places")
        amount = Decimal(value)
        if not 0 < amount <= Decimal("9999999999.99"):
            raise ValueError("Amount exceeds Numeric(12,2) limits")
        return format(amount, ".2f")

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("Name must not be blank")
        return value


class RunResponse(TimestampResponse):
    id: UUID
    league: Literal["ncaaf", "ncaab"]
    user_id: UUID
    strategy_id: UUID
    strategy_version_id: UUID | None
    strategy_version: StrategyVersionResponse | None = None
    name: str | None
    notes: str | None
    status: str
    execution_status: ExecutionStatus
    execution_started_at: datetime | None
    execution_finished_at: datetime | None
    starting_bankroll: Decimal
    stake_per_bet: Decimal
    start_time: datetime
    end_time: datetime | None
    final_bankroll: Decimal | None
    total_profit: Decimal | None
    roi: Decimal | None
    game_ids: list[UUID]
    bet_count: int
    committed_stake: Decimal
    available_bankroll: Decimal
    current_bankroll: Decimal
    settled_stake: Decimal
    open_bet_count: int
    settled_bet_count: int
    win_count: int
    loss_count: int
    push_count: int
    void_count: int
    skipped_games: list[SkippedGame]

    @field_serializer("start_time", "end_time", "execution_started_at", "execution_finished_at")
    def utc_times(self, value):
        return value.astimezone(timezone.utc).isoformat() if value is not None else None


class BetResponse(TimestampResponse):
    prediction_id: UUID | None = None
    confidence: int | None
    id: UUID
    run_id: UUID
    selection_id: UUID
    game_id: UUID
    market_id: UUID
    side: str
    reasoning: str | None
    line: Decimal
    home_team: str
    away_team: str
    kickoff_at_placement: datetime
    stake: Decimal
    price: Decimal
    status: str
    result: str | None
    profit: Decimal | None
    placed_at: datetime
    settled_at: datetime | None
    settlement_home_score: int | None
    settlement_away_score: int | None
    settlement_game_status: str | None
    quote_provenance: QuoteProvenance | None

    @field_serializer("kickoff_at_placement", "placed_at", "settled_at")
    def utc_times(self, value):
        return value.astimezone(timezone.utc).isoformat() if value is not None else None


class RunCreationResponse(BaseModel):
    run: RunResponse
    bets: list[BetResponse]
    skipped_games: list[SkippedGame]


class PendingGame(BaseModel):
    game_id: UUID
    reason: Literal["game_not_final", "final_scores_missing"]


class SettlementResponse(BaseModel):
    run: RunResponse
    bets: list[BetResponse]
    settled_bet_ids: list[UUID]
    pending_games: list[PendingGame]


class PerformancePoint(BaseModel):
    date: date
    profit: Decimal
    cumulative_profit: Decimal


class DashboardResponse(BaseModel):
    evaluation: dict = Field(default_factory=dict)
    win_percentage: Decimal | None
    run_count: int
    active_run_count: int
    completed_run_count: int
    starting_bankroll_total: Decimal
    current_bankroll_total: Decimal
    available_bankroll_total: Decimal
    committed_stake_total: Decimal
    realized_profit: Decimal
    roi: Decimal | None
    bet_count: int
    open_bet_count: int
    win_count: int
    loss_count: int
    push_count: int
    void_count: int
    recent_results: list[BetResponse]
    performance: list[PerformancePoint]
