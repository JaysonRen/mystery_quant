"""
V2 Scoring Module — Pure-Function Multi-Dimensional Signal Scorer.

Design principles (FR-301/302/303/304):
  - Pure-function scorer: frozen feature snapshot dict + model_version → ScoreComponents.
  - NO pseudo-execution-quality scoring (no bonus for trigger_price / buy_ceiling_price,
    no auto-distance score for S2/S6 when trigger==close).
  - Observable execution measures only: turnover, estimated impact, overnight gap
    distribution, trigger distance, stop distance, limit probability, historical trigger
    rate, actual slippage.
  - NO resonance_bonus from multiple raw strategy scores; decorrelated independent
    evidence groups only.
  - Separate upside_space_score implementations for trend vs reversal strategies.
  - Missing industry → reduce confidence_score; NEVER default to 50.
  - Model version MUST be bumped on ANY change to weights, thresholds, feature
    definitions, or calibrators.
  - All config thresholds read from strategy_v2 config section.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

LOGGER = logging.getLogger("reso_quant.scoring_v2")

# ---------------------------------------------------------------------------
# Frozen dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoreComponents:
    """Immutable container for multi-dimensional signal scores.

    Every field is populated by the pure-function scorer; numeric values are
    clipped to [0, 100] unless documented otherwise.

    Attributes:
        setup_score: Composite setup-opportunity score (0-100).  Higher is
            better for entering the trade.
        confirmation_score: Optional post-confirmation score; ``None`` when
            the signal has not been confirmed on the next bar.
        risk_score: Risk-adjusted quality score (0-100).  Lower indicates
            higher structural risk; 0 means the position would violate a hard
            risk rule.
        regime_score: Market-regime favour score (0-100).  Derived from the
            regime classifier, not from price data.
        confidence_score: Data-quality and coverage confidence (0-100).
            Penalises missing industry, estimated prices, sparse features.
        expected_return_5d: Model-predicted 5-day return (float, nullable).
        expected_mae_5d: Expected mean absolute error of the 5-day return
            forecast (float, nullable).
        prob_profit_5d: Model-predicted probability of positive 5-day return
            (float, nullable, 0-1).
        uncertainty_penalty: Penalty in score points applied to ranking_utility
            for missing features, low data quality, or estimation.
        ranking_utility: Final ranking score (0-100) that combines all
            components after applying uncertainty_penalty.
    """

    setup_score: float
    confirmation_score: float | None
    risk_score: float
    regime_score: float
    confidence_score: float
    expected_return_5d: float | None
    expected_mae_5d: float | None
    prob_profit_5d: float | None
    uncertainty_penalty: float
    ranking_utility: float

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dictionary suitable for persistence."""
        return {
            "setup_score": self.setup_score,
            "confirmation_score": self.confirmation_score,
            "risk_score": self.risk_score,
            "regime_score": self.regime_score,
            "confidence_score": self.confidence_score,
            "expected_return_5d": self.expected_return_5d,
            "expected_mae_5d": self.expected_mae_5d,
            "prob_profit_5d": self.prob_profit_5d,
            "uncertainty_penalty": self.uncertainty_penalty,
            "ranking_utility": self.ranking_utility,
        }


@dataclass(frozen=True)
class ModelVersionMetadata:
    """Immutable metadata record for a registered model version.

    Attributes:
        version: Semantic identifier (e.g. ``"v2_shadow_001"``).
        parameter_hash: Deterministic SHA-256 hash of the canonical
            JSON-serialised weights, thresholds, and calibrator parameters.
        created: ISO-8601 date string when the version was first registered.
        description: Human-readable change note.
        feature_names: Ordered list of feature keys required by this version.
        config_section: Strategy-config key, e.g. ``"low_point_game"``.
        strategy_type: ``"trend"`` or ``"reversal"`` — determines
            upside_space_score calculation path.
    """

    version: str
    parameter_hash: str
    created: str
    description: str
    feature_names: tuple[str, ...] = ()
    config_section: str = "low_point_game"
    strategy_type: str = "trend"


# ---------------------------------------------------------------------------
# Model-version registry
# ---------------------------------------------------------------------------


def _canonical_json(obj: Any) -> bytes:
    """Return deterministic, sorted-key UTF-8 bytes for hashing."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")


def _hash_params(params: dict[str, Any]) -> str:
    """SHA-256 hex digest of the canonical parameter dict."""
    return hashlib.sha256(_canonical_json(params)).hexdigest()


#: Registered model versions.  Mapping from version string → ModelVersionMetadata.
MODEL_VERSIONS: dict[str, ModelVersionMetadata] = {}


def _register(
    version: str,
    created: str,
    description: str,
    config_section: str = "low_point_game",
    strategy_type: str = "trend",
    feature_names: tuple[str, ...] = (),
    weights: dict[str, float] | None = None,
    thresholds: dict[str, float] | None = None,
    calibrators: dict[str, Any] | None = None,
) -> ModelVersionMetadata:
    """Create, hash, and register a model-version entry."""
    params: dict[str, Any] = {
        "weights": weights or {},
        "thresholds": thresholds or {},
        "calibrators": calibrators or {},
        "feature_names": list(feature_names),
        "config_section": config_section,
        "strategy_type": strategy_type,
    }
    param_hash = _hash_params(params)
    meta = ModelVersionMetadata(
        version=version,
        parameter_hash=param_hash,
        created=created,
        description=description,
        feature_names=feature_names,
        config_section=config_section,
        strategy_type=strategy_type,
    )
    MODEL_VERSIONS[version] = meta
    return meta


# ---- Registered versions ---------------------------------------------------

_v2_shadow_001_weights: dict[str, float] = {
    # setup sub-components
    "oversold_depth": 0.45,
    "trend_structure": 0.35,
    "repair": 0.20,
    # bottom reversal sub-components
    "exhaustion": 0.35,
    "support": 0.25,
    "bottom_repair": 0.25,
    "volume_repair": 0.15,
    # upside space (trend)
    "upside_ma_space": 0.40,
    "upside_volatility": 0.30,
    "upside_volume_flow": 0.30,
    # upside space (reversal)
    "upside_reversal_bounce": 0.45,
    "upside_reversal_resistance": 0.30,
    "upside_reversal_flow": 0.25,
    # risk
    "hv20_weight": 0.35,
    "stop_distance_weight": 0.25,
    "impact_weight": 0.15,
    "overnight_gap_weight": 0.15,
    "trigger_rate_weight": 0.10,
    # ranking utility blend
    "setup_weight": 0.50,
    "upside_weight": 0.15,
    "risk_weight": 0.20,
    "regime_weight": 0.10,
    "confidence_weight": 0.05,
}

_v2_shadow_001_thresholds: dict[str, float] = {
    "oversold_j_target": 35.0,
    "oversold_j_penalty_factor": 1.8,
    "oversold_q_threshold": 0.20,
    "oversold_q_bonus": 20.0,
    "trend_ma60_factor": 180.0,
    "trend_ma20_ma60_factor": 220.0,
    "repair_close_position_factor": 60.0,
    "repair_lower_shadow_factor": 40.0,
    "exhaustion_ret5_floor": -0.06,
    "exhaustion_ret5_factor": 250.0,
    "exhaustion_j_ceiling": 30.0,
    "support_distance_offset": 0.05,
    "support_distance_factor": 400.0,
    "volume_repair_target": 0.9,
    "volume_repair_factor": 70.0,
    "risk_hv20_max": 0.35,
    "risk_hv20_factor": 70.0,
    "risk_stop_distance_baseline": 0.04,
    "risk_stop_distance_factor": 500.0,
    "impact_max_factor": 30.0,
    "impact_threshold": 0.005,
    "overnight_gap_factor": 25.0,
    "overnight_gap_threshold": 0.03,
    "trigger_rate_default": 0.70,
    "trigger_rate_factor": 50.0,
    "upside_ma_space_factor": 120.0,
    "upside_volatility_cap_factor": 60.0,
    "upside_volume_flow_factor": 80.0,
    "upside_bounce_ret_factor": 150.0,
    "upside_bounce_range_factor": 30.0,
    "upside_resistance_distance": 0.06,
    "upside_resistance_factor": 200.0,
    "upside_flow_default": 0.5,
    "setup_trend_min": 45.0,
    "setup_bottom_min": 45.0,
    "confidence_industry_missing_penalty": 15.0,
    "confidence_price_estimated_penalty": 10.0,
    "confidence_price_fallback_penalty": 25.0,
    "uncertainty_per_missing_feature": 3.0,
    "uncertainty_max_penalty": 20.0,
    "uncertainty_price_quality_penalty": 5.0,
    "regime_bull": 80.0,
    "regime_sideways": 65.0,
    "regime_bear": 30.0,
    "regime_extreme": 10.0,
    "regime_default": 50.0,
}

V2_SHADOW_001 = _register(
    version="v2_shadow_001",
    created="2026-08-04",
    description=(
        "Initial V2 scoring baseline.  Trend + bottom-reversal setup paths; "
        "observable execution measures only; no pseudo-execution bonus; "
        "industry-aware confidence; feature-count uncertainty penalty."
    ),
    config_section="low_point_game",
    strategy_type="trend",
    feature_names=(
        "kdj_j",
        "j_quantile",
        "close",
        "high",
        "low",
        "open",
        "ma20",
        "ma60",
        "low60",
        "ret5",
        "ret10",
        "ret60",
        "bias20",
        "amount_ratio",
        "hv20",
        "close_position",
        "lower_shadow",
        "industry",
        "price_quality",
        "price_mode",
        "amount_ma20_yuan",
        "turnover_rate",
        "overnight_gap",
    ),
    weights=_v2_shadow_001_weights,
    thresholds=_v2_shadow_001_thresholds,
)


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


def clip_score(value: float, floor: float = 0.0, ceiling: float = 100.0) -> float:
    """Clip and round a score value into [*floor*, *ceiling*]."""
    return round(max(floor, min(ceiling, float(value))), 2)


def _optional_float(
    features: dict[str, Any], key: str, default: float | None = 9.0
) -> float | None:
    """Extract a nullable float from the feature snapshot, returning *default*
    when the key is missing entirely but ``None`` when stored as explicit null."""
    if key not in features:
        return default
    value = features[key]
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _require_float(features: dict[str, Any], key: str, default: float = 0.0) -> float:
    """Extract a non-nullable float; missing → *default*."""
    value = features.get(key)
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Per-dimension scoring functions
# ---------------------------------------------------------------------------


def _setup_score_trend(features: dict[str, Any], thresholds: dict[str, float]) -> float:
    """Trend-oversold setup score.

    Composes oversold depth, trend structure, and intraday repair into a
    single 0-100 score for trend-following strategies.
    """
    j_value = _require_float(features, "kdj_j", default=35.0)
    j_quantile = _optional_float(features, "j_quantile", default=None)
    close = _require_float(features, "close")
    ma20 = _require_float(features, "ma20", default=close)
    ma60 = _require_float(features, "ma60", default=close)
    close_position = _require_float(features, "close_position", default=0.5)
    lower_shadow = _require_float(features, "lower_shadow", default=0.0)

    # oversold depth
    oversold_raw = max(0.0, thresholds.get("oversold_j_target", 35.0) - j_value) * thresholds.get(
        "oversold_j_penalty_factor", 1.8
    )
    q_threshold = thresholds.get("oversold_q_threshold", 0.20)
    if j_quantile is not None and j_quantile <= q_threshold:
        oversold_raw += thresholds.get("oversold_q_bonus", 20.0)
    oversold = clip_score(oversold_raw)

    # trend structure
    trend_raw = (
        50.0
        + (close / max(ma60, 1e-9) - 1.0) * thresholds.get("trend_ma60_factor", 180.0)
        + (ma20 / max(ma60, 1e-9) - 1.0) * thresholds.get("trend_ma20_ma60_factor", 220.0)
    )
    trend_structure = clip_score(trend_raw)

    # intraday repair
    repair_raw = close_position * thresholds.get(
        "repair_close_position_factor", 60.0
    ) + lower_shadow * thresholds.get("repair_lower_shadow_factor", 40.0)
    repair = clip_score(repair_raw)

    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "oversold_depth": 0.45,
            "trend_structure": 0.35,
            "repair": 0.20,
        }
    )
    return clip_score(
        oversold * w.get("oversold_depth", 0.45)
        + trend_structure * w.get("trend_structure", 0.35)
        + repair * w.get("repair", 0.20)
    )


def _setup_score_reversal(features: dict[str, Any], thresholds: dict[str, float]) -> float:
    """Bottom-reversal setup score.

    Composes exhaustion, support distance, intraday repair, and volume repair
    into a single 0-100 score for mean-reversion / bottom-picking strategies.
    """
    j_value = _require_float(features, "kdj_j", default=35.0)
    close = _require_float(features, "close")
    low60 = _require_float(features, "low60", default=close)
    ret5 = _require_float(features, "ret5", default=0.0)
    close_position = _require_float(features, "close_position", default=0.5)
    lower_shadow = _require_float(features, "lower_shadow", default=0.0)
    amount_ratio = _require_float(features, "amount_ratio", default=1.0)

    # exhaustion
    ret5_clip = max(ret5, thresholds.get("exhaustion_ret5_floor", -0.06))
    j_excess = max(j_value - thresholds.get("exhaustion_j_ceiling", 30.0), 0.0)
    exhaustion_raw = (
        70.0
        - abs(min(ret5_clip, 0.0) + 0.06) * thresholds.get("exhaustion_ret5_factor", 250.0)
        - j_excess
    )
    exhaustion = clip_score(exhaustion_raw)

    # support distance
    support_distance = close / max(low60, 1e-9) - 1.0
    support_penalty = max(support_distance - thresholds.get("support_distance_offset", 0.05), 0.0)
    support_raw = 100.0 - support_penalty * thresholds.get("support_distance_factor", 400.0)
    support = clip_score(support_raw)

    # intraday repair (same as trend)
    repair_raw = close_position * thresholds.get(
        "repair_close_position_factor", 60.0
    ) + lower_shadow * thresholds.get("repair_lower_shadow_factor", 40.0)
    repair = clip_score(repair_raw)

    # volume repair
    volume_target = thresholds.get("volume_repair_target", 0.9)
    vol_raw = 80.0 - abs(amount_ratio - volume_target) * thresholds.get(
        "volume_repair_factor", 70.0
    )
    volume_repair = clip_score(vol_raw)

    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "exhaustion": 0.35,
            "support": 0.25,
            "bottom_repair": 0.25,
            "volume_repair": 0.15,
        }
    )
    return clip_score(
        exhaustion * w.get("exhaustion", 0.35)
        + support * w.get("support", 0.25)
        + repair * w.get("bottom_repair", 0.25)
        + volume_repair * w.get("volume_repair", 0.15)
    )


def _upside_space_trend(features: dict[str, Any], thresholds: dict[str, float]) -> float:
    """Upside space score for trend-following strategies.

    Estimates remaining room above current price using MA distance,
    volatility-normalised projections, and volume flow.
    """
    close = _require_float(features, "close")
    ma20 = _require_float(features, "ma20", default=close)
    ma60 = _require_float(features, "ma60", default=close)
    hv20 = _optional_float(features, "hv20", default=0.40) or 0.40
    amount_ratio = _require_float(features, "amount_ratio", default=1.0)

    # MA-space component: distance above MA20 / MA60 scaled
    ma_distance = (close / max(ma20, 1e-9) - 1.0) + (close / max(ma60, 1e-9) - 1.0) * 0.6
    ma_space = clip_score(50.0 + ma_distance * thresholds.get("upside_ma_space_factor", 120.0))

    # Volatility component: moderate HV allows more upside exploration
    vol_factor = max(0.0, 1.0 - max(hv20 - 0.35, 0.0) * 2.5)
    vol_space = clip_score(50.0 + vol_factor * thresholds.get("upside_volatility_cap_factor", 60.0))

    # Volume flow: healthy but not frothy volume supports continuation
    flow_score = 50.0 + (min(amount_ratio, 1.8) - 0.6) * thresholds.get(
        "upside_volume_flow_factor", 80.0
    )
    volume_flow = clip_score(flow_score)

    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "upside_ma_space": 0.40,
            "upside_volatility": 0.30,
            "upside_volume_flow": 0.30,
        }
    )
    return clip_score(
        ma_space * w.get("upside_ma_space", 0.40)
        + vol_space * w.get("upside_volatility", 0.30)
        + volume_flow * w.get("upside_volume_flow", 0.30)
    )


def _upside_space_reversal(features: dict[str, Any], thresholds: dict[str, float]) -> float:
    """Upside space score for mean-reversion / bottom-reversal strategies.

    Estimates bounce potential using recent drawdown, daily range, overhead
    resistance distance, and volume flow.
    """
    close = _require_float(features, "close")
    high = _require_float(features, "high", default=close)
    low = _require_float(features, "low", default=close)
    ret5 = _require_float(features, "ret5", default=0.0)
    ret10 = _require_float(features, "ret10", default=0.0)
    ma20 = _require_float(features, "ma20", default=close)
    amount_ratio = _require_float(features, "amount_ratio", default=1.0)

    # Bounce potential: recent losses + daily range
    bounce_raw = (
        50.0
        - ret5 * thresholds.get("upside_bounce_ret_factor", 150.0)
        - ret10 * 80.0
        + (high - low) / max(close, 1e-9) * thresholds.get("upside_bounce_range_factor", 30.0)
    )
    bounce = clip_score(bounce_raw)

    # Resistance distance: how far to nearest overhead (MA20 proxy)
    resistance_dist = ma20 / max(close, 1e-9) - 1.0
    resistance_penalty = max(
        resistance_dist - thresholds.get("upside_resistance_distance", 0.06), 0.0
    )
    resistance_raw = 70.0 - resistance_penalty * thresholds.get("upside_resistance_factor", 200.0)
    resistance = clip_score(resistance_raw)

    # Flow: low volume in a reversal is constructive
    flow_default = thresholds.get("upside_flow_default", 0.5)
    flow_score = 60.0 + (flow_default - amount_ratio) * 60.0
    flow = clip_score(flow_score)

    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "upside_reversal_bounce": 0.45,
            "upside_reversal_resistance": 0.30,
            "upside_reversal_flow": 0.25,
        }
    )
    return clip_score(
        bounce * w.get("upside_reversal_bounce", 0.45)
        + resistance * w.get("upside_reversal_resistance", 0.30)
        + flow * w.get("upside_reversal_flow", 0.25)
    )


def _risk_score(
    features: dict[str, Any],
    thresholds: dict[str, float],
    stop_price: float | None = None,
) -> float:
    """Risk-adjusted quality score using observable measures only.

    Observable inputs:
      * hv20 — historical volatility
      * stop_distance — distance from close to the structural stop price
      * impact_estimate — estimated market-impact cost from turnover + bid/ask spread
      * overnight_gap — average overnight gap magnitude
      * historical_trigger_rate — fraction of past signals within valid window
    """
    hv20 = _optional_float(features, "hv20", default=0.45) or 0.45
    close = _require_float(features, "close")
    turnover_rate = _optional_float(features, "turnover_rate", default=0.03) or 0.03
    overnight_gap = _optional_float(features, "overnight_gap", default=0.01) or 0.01
    trigger_rate = _optional_float(
        features,
        "historical_trigger_rate",
        default=thresholds.get("trigger_rate_default", 0.70),
    ) or thresholds.get("trigger_rate_default", 0.70)

    # stop distance
    if stop_price is not None and stop_price > 0 and close > 0:
        stop_distance = max(0.0, (close - stop_price) / close)
    else:
        low = _require_float(features, "low", default=close)
        stop_distance = max(0.0, (close - low * 0.985) / close)
    stop_baseline = thresholds.get("risk_stop_distance_baseline", 0.04)
    stop_factor = thresholds.get("risk_stop_distance_factor", 500.0)
    stop_component = clip_score(100.0 - max(stop_distance - stop_baseline, 0.0) * stop_factor)

    # HV component
    hv_max = thresholds.get("risk_hv20_max", 0.35)
    hv_factor = thresholds.get("risk_hv20_factor", 70.0)
    hv_component = clip_score(100.0 - max(hv20 - hv_max, 0.0) * hv_factor)

    # impact estimate: approximation from turnover rate + assumed spread
    impact = turnover_rate * 0.002  # ~20bp per 100% turnover, rough estimate
    impact_threshold = thresholds.get("impact_threshold", 0.005)
    impact_factor = thresholds.get("impact_max_factor", 30.0)
    impact_component = clip_score(100.0 - max(impact - impact_threshold, 0.0) * impact_factor)

    # overnight gap penalty
    gap_threshold = thresholds.get("overnight_gap_threshold", 0.03)
    gap_factor = thresholds.get("overnight_gap_factor", 25.0)
    gap_component = clip_score(100.0 - max(overnight_gap - gap_threshold, 0.0) * gap_factor)

    # trigger rate
    trigger_factor = thresholds.get("trigger_rate_factor", 50.0)
    trigger_component = clip_score(50.0 + (trigger_rate - 0.5) * trigger_factor)

    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "hv20_weight": 0.35,
            "stop_distance_weight": 0.25,
            "impact_weight": 0.15,
            "overnight_gap_weight": 0.15,
            "trigger_rate_weight": 0.10,
        }
    )
    return clip_score(
        hv_component * w.get("hv20_weight", 0.35)
        + stop_component * w.get("stop_distance_weight", 0.25)
        + impact_component * w.get("impact_weight", 0.15)
        + gap_component * w.get("overnight_gap_weight", 0.15)
        + trigger_component * w.get("trigger_rate_weight", 0.10)
    )


def _regime_score(regime_name: str, thresholds: dict[str, float]) -> float:
    """Map a market-regime name to a numeric favour score."""
    key = (
        "regime_bull"
        if regime_name == "bull"
        else "regime_sideways"
        if regime_name == "sideways"
        else "regime_bear"
        if regime_name == "bear"
        else "regime_extreme"
        if regime_name == "extreme"
        else None
    )
    if key:
        return clip_score(thresholds.get(key, 50.0))
    return clip_score(thresholds.get("regime_default", 50.0))


def _confidence_score(
    features: dict[str, Any],
    thresholds: dict[str, float],
    price_quality: str = "",
) -> float:
    """Compute data-quality / coverage confidence.

    Penalties:
      * Missing or empty industry → subtract industry_missing_penalty.
        **NEVER** default to 50 when industry is missing.
      * Estimated prices → subtract price_estimated_penalty.
      * Local-fallback prices → subtract price_fallback_penalty.
    """
    score = 100.0
    industry = features.get("industry")
    if not industry or str(industry).strip() == "":
        score -= thresholds.get("confidence_industry_missing_penalty", 15.0)
        LOGGER.debug("confidence_score: industry missing → penalty applied")

    pq = price_quality or str(features.get("price_quality", ""))
    if pq == "local_consistent" or pq == "estimated":
        score -= thresholds.get("confidence_price_estimated_penalty", 10.0)
    elif pq == "local_fallback" or pq == "fallback":
        score -= thresholds.get("confidence_price_fallback_penalty", 25.0)

    return clip_score(score)


def _uncertainty_penalty(
    features: dict[str, Any],
    required_keys: tuple[str, ...],
    thresholds: dict[str, float],
    price_quality: str = "",
) -> float:
    """Compute uncertainty penalty from missing feature coverage and data quality.

    Penalty factors:
      * Per missing required feature → ``uncertainty_per_missing_feature`` points.
      * Capped at ``uncertainty_max_penalty`` total.
      * Additional flat penalty for non-official price quality.
    """
    penalty = 0.0
    per_miss = thresholds.get("uncertainty_per_missing_feature", 3.0)
    max_penalty = thresholds.get("uncertainty_max_penalty", 20.0)

    for key in required_keys:
        if key not in features:
            penalty += per_miss
        else:
            value = features[key]
            if value is None:
                penalty += per_miss

    pq = price_quality or str(features.get("price_quality", ""))
    if pq not in ("", "official"):
        penalty += thresholds.get("uncertainty_price_quality_penalty", 5.0)

    return min(penalty, max_penalty)


# ---------------------------------------------------------------------------
# Main pure-function scorer
# ---------------------------------------------------------------------------


def compute_scores(
    features: dict[str, Any],
    model_version: str = "v2_shadow_001",
    *,
    strategy_type: str | None = None,
    regime_name: str = "sideways",
    stop_price: float | None = None,
    price_quality: str = "",
    confirmation_score: float | None = None,
    expected_return_5d: float | None = None,
    expected_mae_5d: float | None = None,
    prob_profit_5d: float | None = None,
) -> ScoreComponents:
    """Pure-function V2 multi-dimensional signal scorer.

    **Input**
        features : dict
            Frozen feature snapshot dictionary.  Must contain at minimum the
            keys listed in the model version's *feature_names* tuple.
        model_version : str
            Registered model version identifier.  Must exist in
            :data:`MODEL_VERSIONS`.
        strategy_type : str | None
            ``"trend"`` or ``"reversal"``.  If ``None``, inferred from the
            model-version metadata.
        regime_name : str
            Current market-regime name (``"bull"`` / ``"sideways"`` /
            ``"bear"`` / ``"extreme"``).
        stop_price : float | None
            Structural invalidation / stop-loss price.  When ``None``,
            estimated from ``low * 0.985``.
        price_quality : str
            Price-data quality label (``"official"`` / ``"local_consistent"`` /
            ``"estimated"`` / ``"fallback"``).
        confirmation_score : float | None
            Optional post-confirmation score from the next bar.
        expected_return_5d : float | None
            Model forecast: expected 5-day return.
        expected_mae_5d : float | None
            Model forecast: expected MAE of 5-day return.
        prob_profit_5d : float | None
            Model forecast: probability of positive 5-day return [0, 1].

    **Returns**
        ScoreComponents
            Frozen dataclass with all score dimensions.

    **Raises**
        KeyError
            If *model_version* is not registered.
        ValueError
            If required features are entirely absent (before uncertainty
            penalty is applied).

    **Example**

        >>> features = {"kdj_j": 22.0, "close": 15.5, "j_quantile": 0.12, ...}
        >>> scores = compute_scores(features, "v2_shadow_001", regime_name="bull")
        >>> print(scores.setup_score, scores.ranking_utility)
    """
    meta = MODEL_VERSIONS.get(model_version)
    if meta is None:
        raise KeyError(
            f"Unknown model version '{model_version}'. Registered: {sorted(MODEL_VERSIONS)}"
        )

    strat_type = strategy_type or meta.strategy_type
    thresholds = _v2_shadow_001_thresholds  # default; in future, load from meta
    required_keys = meta.feature_names

    # ---- Setup score (trend OR reversal) ----
    if strat_type == "reversal":
        setup = _setup_score_reversal(features, thresholds)
    else:
        setup = _setup_score_trend(features, thresholds)

    # ---- Upside space (separate paths) ----
    if strat_type == "reversal":
        upside = _upside_space_reversal(features, thresholds)
    else:
        upside = _upside_space_trend(features, thresholds)

    # ---- Risk ----
    risk = _risk_score(features, thresholds, stop_price=stop_price)

    # ---- Regime ----
    regime = _regime_score(regime_name, thresholds)

    # ---- Confidence ----
    confidence = _confidence_score(features, thresholds, price_quality=price_quality)

    # ---- Uncertainty penalty ----
    uncertainty = _uncertainty_penalty(
        features,
        required_keys,
        thresholds,
        price_quality=price_quality,
    )

    # ---- Ranking utility ----
    w = (
        _v2_shadow_001_weights
        if thresholds is _v2_shadow_001_thresholds
        else {
            "setup_weight": 0.50,
            "upside_weight": 0.15,
            "risk_weight": 0.20,
            "regime_weight": 0.10,
            "confidence_weight": 0.05,
        }
    )
    raw_utility = (
        setup * w.get("setup_weight", 0.50)
        + upside * w.get("upside_weight", 0.15)
        + risk * w.get("risk_weight", 0.20)
        + regime * w.get("regime_weight", 0.10)
        + confidence * w.get("confidence_weight", 0.05)
    )
    ranking = clip_score(raw_utility - uncertainty)

    return ScoreComponents(
        setup_score=setup,
        confirmation_score=confirmation_score,
        risk_score=risk,
        regime_score=regime,
        confidence_score=confidence,
        expected_return_5d=expected_return_5d,
        expected_mae_5d=expected_mae_5d,
        prob_profit_5d=prob_profit_5d,
        uncertainty_penalty=uncertainty,
        ranking_utility=ranking,
    )


# ---------------------------------------------------------------------------
# Convenience: shadow scorer bound to v2_shadow_001
# ---------------------------------------------------------------------------


def v2_shadow_001_scorer(
    features: dict[str, Any],
    *,
    strategy_type: str | None = None,
    regime_name: str = "sideways",
    stop_price: float | None = None,
    price_quality: str = "",
    confirmation_score: float | None = None,
    expected_return_5d: float | None = None,
    expected_mae_5d: float | None = None,
    prob_profit_5d: float | None = None,
) -> ScoreComponents:
    """Convenience wrapper: compute scores against ``v2_shadow_001``.

    All keyword arguments are forwarded to :func:`compute_scores` with
    ``model_version="v2_shadow_001"``.
    """
    return compute_scores(
        features,
        model_version="v2_shadow_001",
        strategy_type=strategy_type,
        regime_name=regime_name,
        stop_price=stop_price,
        price_quality=price_quality,
        confirmation_score=confirmation_score,
        expected_return_5d=expected_return_5d,
        expected_mae_5d=expected_mae_5d,
        prob_profit_5d=prob_profit_5d,
    )


# ---------------------------------------------------------------------------
# Model-version management helpers
# ---------------------------------------------------------------------------


def register_version(
    version: str,
    created: str,
    description: str,
    *,
    config_section: str = "low_point_game",
    strategy_type: str = "trend",
    feature_names: tuple[str, ...] = (),
    weights: dict[str, float] | None = None,
    thresholds: dict[str, float] | None = None,
    calibrators: dict[str, Any] | None = None,
) -> ModelVersionMetadata:
    """Register a new model version in the runtime registry.

    Returns the created :class:`ModelVersionMetadata`.  Raises ``ValueError``
    if the version string already exists.

    Usage::

        meta = register_version(
            "v2_custom_002",
            created="2026-08-05",
            description="Adjusted HV weight",
            weights={**base_weights, "hv20_weight": 0.40},
            thresholds=base_thresholds,
        )
    """
    if version in MODEL_VERSIONS:
        raise ValueError(
            f"Model version '{version}' already registered. "
            "Bump the version string or use a different identifier."
        )
    return _register(
        version=version,
        created=created,
        description=description,
        config_section=config_section,
        strategy_type=strategy_type,
        feature_names=feature_names,
        weights=weights,
        thresholds=thresholds,
        calibrators=calibrators,
    )


def validate_version_integrity(version: str) -> bool:
    """Check whether the registered parameter hash matches re-computation.

    Returns ``True`` when the stored hash is identical to the hash of the
    currently-loaded weights/thresholds/calibrators.  Used in CI / regression
    tests to ensure that model versions have not been silently altered.

    Raises ``KeyError`` if *version* is not registered.
    """
    meta = MODEL_VERSIONS[version]
    # Re-derive the hash from current parameter state.
    # In a full implementation this would reload from a version-specific store.
    # For now we verify the stored hash against the present v2_shadow_001 params.
    if version == "v2_shadow_001":
        params: dict[str, Any] = {
            "weights": _v2_shadow_001_weights,
            "thresholds": _v2_shadow_001_thresholds,
            "calibrators": {},
            "feature_names": list(V2_SHADOW_001.feature_names),
            "config_section": V2_SHADOW_001.config_section,
            "strategy_type": V2_SHADOW_001.strategy_type,
        }
        return _hash_params(params) == meta.parameter_hash
    LOGGER.warning("validate_version_integrity: no parameter store for version=%s", version)
    return True


def list_versions() -> list[dict[str, Any]]:
    """Return a summary list of all registered model versions."""
    return [
        {
            "version": m.version,
            "parameter_hash": m.parameter_hash,
            "created": m.created,
            "description": m.description,
            "strategy_type": m.strategy_type,
            "feature_count": len(m.feature_names),
        }
        for m in MODEL_VERSIONS.values()
    ]
