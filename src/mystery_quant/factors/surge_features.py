"""Frozen monthly peer graph and point-in-time surge features."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal, cast

import numpy as np
import pandas as pd

from mystery_quant.selection.surge_contract import GRAPH_LOOKBACK_SESSIONS

Revision = Literal["literal", "calculation_revision"]
MODEL_COLUMNS = (
    "r1",
    "r3",
    "r5",
    "r20",
    "overnight_gap",
    "intraday_return",
    "close_location",
    "distance_high20",
    "distance_ma20",
    "range_ratio",
    "amount_ratio",
    "turnover_rate",
    "log_circ_mv",
    "volatility20",
    "board",
    "board_r1",
    "board_breadth",
    "peer_r3",
    "peer_r20",
    "peer_acceleration",
    "peer_breadth",
    "peer_amount_ratio",
    "peer_minus_self",
    "peer_dispersion",
    "peer_weight_mean",
)
EDGE_COLUMNS = (
    "graph_asof",
    "ts_code",
    "peer_code",
    "peer_rank",
    "correlation",
    "window_start",
    "window_end",
    "calculation_revision",
)
QUALITY_COLUMNS = ("signal_date", "ts_code", "feature_name", "valid_peer_count", "missing_reason")
_PEER_INPUTS = ("r3", "r20", "breadth", "amount_ratio", "dispersion")


@dataclass(frozen=True)
class SurgeFeatureContract:
    """Observed calendar, requested signal sessions and calculation identity."""

    calendar: tuple[date, ...]
    signal_dates: tuple[date, ...] = ()
    revision: Revision = "calculation_revision"

    def __post_init__(self) -> None:
        if tuple(sorted(set(self.calendar))) != self.calendar:
            raise ValueError("calendar must be strictly increasing and unique")
        if self.revision not in ("literal", "calculation_revision"):
            raise ValueError("unsupported surge feature revision")
        if not set(self.signal_dates).issubset(self.calendar):
            raise ValueError("signal dates must belong to the observed calendar")


@dataclass(frozen=True)
class SurgeFeatureResult:
    """Feature values and separate missing-evidence rows."""

    features: pd.DataFrame
    feature_quality: pd.DataFrame
    revision: Revision


def _board(code: str) -> int | None:
    if (code.startswith("00") and code.endswith(".SZ")) or (
        code.startswith("60") and code.endswith(".SH")
    ):
        return 0
    if code.startswith("30") and code.endswith(".SZ"):
        return 1
    if code.startswith("68") and code.endswith(".SH"):
        return 2
    return None


def _month_window(day: date, calendar: tuple[date, ...]) -> tuple[date, date, tuple[date, ...]]:
    first = next(
        (item for item in calendar if (item.year, item.month) == (day.year, day.month)), None
    )
    if first is None:
        raise ValueError("requested month is absent from observed calendar")
    position = calendar.index(first)
    if position < GRAPH_LOOKBACK_SESSIONS:
        raise ValueError("insufficient market sessions before true month start")
    window = calendar[position - GRAPH_LOOKBACK_SESSIONS : position]
    return first, window[-1], window


def _validate_keys(frame: pd.DataFrame, columns: tuple[str, ...], name: str) -> None:
    if not set(columns).issubset(frame.columns):
        raise ValueError(f"{name} columns are incomplete")
    if frame.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError(f"duplicate {name} natural key")


def _wide(
    frame: pd.DataFrame, field: str, dates: tuple[date, ...], codes: list[str]
) -> pd.DataFrame:
    values = pd.to_numeric(frame[field], errors="coerce")
    values = values.where(np.isfinite(values))
    indexed = pd.Series(
        values.to_numpy(dtype=float),
        index=pd.MultiIndex.from_frame(frame[["trade_date", "ts_code"]]),
    )
    return indexed.unstack("ts_code").reindex(index=dates, columns=codes)


def build_peer_graph(
    history_frame: pd.DataFrame,
    board_map: Mapping[str, int],
    graph_asof: date,
    contract: SurgeFeatureContract,
) -> pd.DataFrame:
    """Freeze positive-correlation Top20 neighbors before the true month start.

    Args:
        history_frame: Daily raw prices, returns, amount and observed ST status.
        board_map: Board number for each historical raw stock code.
        graph_asof: Any market day in the target month.
        contract: Observed market calendar and revision identity.

    Returns:
        Directed edges in deterministic target and peer-rank order.
    """
    needed = ("trade_date", "ts_code", "pct_chg", "close", "amount", "st_status")
    _validate_keys(history_frame, needed, "graph history")
    _, cutoff, window = _month_window(graph_asof, contract.calendar)
    frame = history_frame.loc[history_frame["trade_date"].isin(window)].copy()
    if frame.empty:
        return pd.DataFrame(columns=list(EDGE_COLUMNS))
    frame["board"] = frame["ts_code"].map(board_map)
    frame["r1"] = pd.to_numeric(frame["pct_chg"], errors="coerce") / 100
    frame.loc[~np.isfinite(frame["r1"]), "r1"] = np.nan
    medians = frame.groupby(["trade_date", "board"], dropna=True)["r1"].transform("median")
    frame["residual"] = frame["r1"] - medians
    codes = sorted(str(code) for code in frame.loc[frame["board"].notna(), "ts_code"].unique())
    if not codes:
        return pd.DataFrame(columns=list(EDGE_COLUMNS))
    residual = _wide(frame, "residual", window, codes)
    closes = _wide(frame, "close", (cutoff,), codes).iloc[0]
    amounts = _wide(frame, "amount", window[-20:], codes) * 1000
    st = frame.loc[frame["trade_date"].eq(cutoff)].set_index("ts_code")["st_status"].reindex(codes)
    valid = (
        residual.notna().all(axis=0)
        & residual.std(axis=0, ddof=0).gt(1e-6)
        & closes.ge(3)
        & amounts.notna().all(axis=0)
        & amounts.median(axis=0).ge(50_000_000)
        & st.eq("not_marked")
    )
    nodes = valid.index[valid].tolist()
    if len(nodes) < 2:
        return pd.DataFrame(columns=list(EDGE_COLUMNS))
    matrix = residual.loc[:, nodes].to_numpy(dtype=np.float64, copy=True).T
    if contract.revision == "literal":
        matrix = matrix.astype(np.float32)
    matrix -= matrix.mean(axis=1, keepdims=True)
    matrix /= np.sqrt(np.sum(matrix * matrix, axis=1, keepdims=True))
    rows: list[tuple[object, ...]] = []
    for start in range(0, len(nodes), 256):
        correlations = matrix[start : start + 256] @ matrix.T
        for offset, values in enumerate(correlations):
            own = start + offset
            values[own] = -np.inf
            if contract.revision == "literal":
                candidate_count = min(20, len(nodes) - 1)
                selected = np.argpartition(-values, candidate_count - 1)[:candidate_count]
                peers = sorted(
                    (int(index) for index in selected if values[index] > 0),
                    key=lambda index: -float(values[index]),
                )
            else:
                peers = sorted(
                    (index for index in range(len(nodes)) if values[index] > 0),
                    key=lambda index: (-float(values[index]), nodes[index]),
                )[:20]
            rows.extend(
                (
                    cutoff,
                    nodes[own],
                    nodes[index],
                    rank,
                    float(values[index]),
                    window[0],
                    cutoff,
                    contract.revision,
                )
                for rank, index in enumerate(peers, start=1)
            )
    return pd.DataFrame(rows, columns=list(EDGE_COLUMNS))


def _safe_ratio(numerator: pd.DataFrame, denominator: pd.DataFrame) -> pd.DataFrame:
    return numerator.div(denominator.where(denominator.gt(0))).replace([np.inf, -np.inf], np.nan)


def _status_matrix(
    status: pd.DataFrame, field: str, dates: tuple[date, ...], codes: list[str]
) -> pd.DataFrame:
    indexed = status.set_index(["trade_date", "ts_code"])[field]
    return indexed.unstack("ts_code").reindex(index=dates, columns=codes)


def _peer_metrics(
    edges: pd.DataFrame,
    day_values: dict[str, pd.Series],
    eligible: pd.Series,
    market_median: float,
    revision: str,
) -> pd.DataFrame:
    if edges.empty:
        return pd.DataFrame()
    target = edges["ts_code"]
    weights = pd.to_numeric(edges["correlation"], errors="coerce")
    allowed = edges["peer_code"].map(eligible).fillna(False).astype(bool)
    inputs = {
        "r3": day_values["r3"],
        "r20": day_values["r20"],
        "breadth": day_values["r1"].gt(0).where(day_values["r1"].notna()),
        "amount_ratio": day_values["amount_ratio"],
        "dispersion": (day_values["r1"] - market_median) ** 2,
    }
    result = pd.DataFrame(index=sorted(target.unique()))
    result["peer_weight_mean"] = weights.groupby(target).sum().div(20)
    r3_values = pd.to_numeric(edges["peer_code"].map(inputs["r3"]), errors="coerce")
    r3_valid = allowed & np.isfinite(r3_values)
    for name, source in inputs.items():
        values = pd.to_numeric(edges["peer_code"].map(source), errors="coerce")
        valid = allowed & np.isfinite(values)
        denominator_valid = r3_valid if revision == "literal" else valid
        numerator = weights.mul(values.where(valid, 0)).groupby(target).sum()
        denominator = weights.where(denominator_valid, 0).groupby(target).sum()
        count = valid.astype(int).groupby(target).sum()
        denominator_count = denominator_valid.astype(int).groupby(target).sum()
        enough = denominator_count.ge(10)
        if revision != "literal":
            enough &= count.ge(10)
        aggregate = numerator.div(denominator.where(denominator.gt(0))).where(enough)
        result[f"peer_{name}"] = aggregate.pow(0.5) if name == "dispersion" else aggregate
        result[f"count_{name}"] = count
    result["peer_acceleration"] = result["peer_r3"] - result["peer_r20"] * 3 / 20
    return result


def build_surge_features(
    raw_frames: Mapping[str, pd.DataFrame],
    calendar: tuple[date, ...],
    graph: pd.DataFrame,
    contract: SurgeFeatureContract,
    input_status: pd.DataFrame | None = None,
) -> SurgeFeatureResult:
    """Compute fixed T-known columns and per-feature peer evidence.

    Args:
        raw_frames: ``daily``, ``adj_factor``, ``daily_basic``, ``stock_limit``
            and ``status`` frames; status contains dated ST/suspension evidence.
        calendar: Ordered observed market sessions, including rolling history.
        graph: Frozen monthly directed edges from :func:`build_peer_graph`.
        contract: Requested signal dates and calculation identity.
        input_status: Validated task-one status for signal-date stock keys.

    Returns:
        Fixed-column features and separate feature-quality rows.
    """
    if calendar != contract.calendar:
        raise ValueError("feature calendar differs from frozen contract")
    if not contract.signal_dates:
        raise ValueError("signal dates are required for feature calculation")
    if not set(EDGE_COLUMNS).issubset(graph.columns):
        raise ValueError("graph edge columns are incomplete")
    if not graph.empty and set(graph["calculation_revision"]) != {contract.revision}:
        raise ValueError("graph and feature calculation revisions differ")
    required = {
        "daily": (
            "trade_date",
            "ts_code",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "pct_chg",
            "amount",
        ),
        "adj_factor": ("trade_date", "ts_code", "adj_factor"),
        "daily_basic": ("trade_date", "ts_code", "turnover_rate", "circ_mv"),
        "stock_limit": ("trade_date", "ts_code", "up_limit", "down_limit"),
        "status": ("trade_date", "ts_code", "st_status", "suspend_status"),
    }
    for name, columns in required.items():
        if name not in raw_frames:
            raise ValueError(f"missing surge source frame: {name}")
        _validate_keys(raw_frames[name], columns, name)
    status_by_key: pd.DataFrame | None = None
    if input_status is not None:
        status_columns = {"signal_date", "ts_code", "input_status", "missing_reason"}
        if not status_columns.issubset(input_status.columns):
            raise ValueError("surge input status columns are incomplete")
        if input_status[["signal_date", "ts_code"]].isna().any().any():
            raise ValueError("surge input status key is missing")
        if input_status.duplicated(["signal_date", "ts_code"]).any():
            raise ValueError("duplicate surge input status key")
        if not input_status["input_status"].isin(("valid", "unknown", "invalid")).all():
            raise ValueError("unknown surge input status value")
        status_by_key = input_status.set_index(["signal_date", "ts_code"])
    latest = max(contract.signal_dates)
    dates = tuple(day for day in calendar if day <= latest)
    codes = sorted(
        str(code)
        for code in raw_frames["daily"]["ts_code"].unique()
        if _board(str(code)) is not None
    )
    if not codes:
        return SurgeFeatureResult(
            pd.DataFrame(
                columns=[
                    "signal_date",
                    "ts_code",
                    "graph_asof",
                    "eligibility_status",
                    "eligibility_reason",
                    "source_quality_flags",
                    *MODEL_COLUMNS,
                ]
            ),
            pd.DataFrame(columns=list(QUALITY_COLUMNS)),
            contract.revision,
        )
    daily = raw_frames["daily"]
    first_seen = daily.groupby("ts_code")["trade_date"].min()
    open_ = _wide(daily, "open", dates, codes)
    high = _wide(daily, "high", dates, codes)
    low = _wide(daily, "low", dates, codes)
    close = _wide(daily, "close", dates, codes)
    pc = _wide(daily, "pre_close", dates, codes)
    pct = _wide(daily, "pct_chg", dates, codes)
    amount = _wide(daily, "amount", dates, codes) * 1000
    factor = _wide(raw_frames["adj_factor"], "adj_factor", dates, codes)
    factor = factor.where(factor.gt(0))
    turnover = _wide(raw_frames["daily_basic"], "turnover_rate", dates, codes)
    circ_mv = _wide(raw_frames["daily_basic"], "circ_mv", dates, codes)
    up_limit = _wide(raw_frames["stock_limit"], "up_limit", dates, codes)
    down_limit = _wide(raw_frames["stock_limit"], "down_limit", dates, codes)
    st = _status_matrix(raw_frames["status"], "st_status", dates, codes)
    suspend = _status_matrix(raw_frames["status"], "suspend_status", dates, codes)
    a = close.where(close.gt(0)) * factor
    ah = high.where(high.gt(0)) * factor
    r1 = pct / 100
    r1 = r1.where(np.isfinite(r1))
    raw_r1 = r1.copy()
    measures: dict[str, pd.DataFrame] = {
        "r1": r1,
        "r3": _safe_ratio(a, a.shift(3)) - 1,
        "r5": _safe_ratio(a, a.shift(5)) - 1,
        "r20": _safe_ratio(a, a.shift(20)) - 1,
        "overnight_gap": _safe_ratio(open_, pc) - 1,
        "intraday_return": _safe_ratio(close, open_) - 1,
        "close_location": (close - low).div((high - low).where(high.gt(low))),
        "distance_high20": _safe_ratio(a, ah.shift(1).rolling(20, min_periods=20).max()) - 1,
        "distance_ma20": _safe_ratio(a, a.rolling(20, min_periods=20).mean()) - 1,
        "range_ratio": _safe_ratio(
            _safe_ratio(high - low, pc).shift(1).rolling(5, min_periods=5).mean(),
            _safe_ratio(high - low, pc).shift(1).rolling(20, min_periods=20).mean(),
        ),
        "amount_ratio": _safe_ratio(
            amount.rolling(5, min_periods=5).mean(),
            amount.rolling(20, min_periods=20).mean(),
        ),
        "turnover_rate": turnover,
        "log_circ_mv": pd.DataFrame(
            np.log(circ_mv.where(circ_mv.gt(0)).to_numpy()), index=dates, columns=codes
        ),
        "volatility20": r1.rolling(20, min_periods=20).std(ddof=1),
    }
    boards = pd.Series({code: _board(code) for code in codes})
    measures["board"] = pd.DataFrame(
        np.broadcast_to(boards.to_numpy(dtype=float), (len(dates), len(codes))),
        index=dates,
        columns=codes,
    )
    board_mean = pd.DataFrame(index=dates, columns=codes, dtype=float)
    board_breadth = board_mean.copy()
    market_median = raw_r1.median(axis=1, skipna=True)
    for board in (0, 1, 2):
        members = boards.index[boards.eq(board)].tolist()
        values = raw_r1[members]
        valid_count = values.notna().sum(axis=1).replace(0, np.nan)
        board_mean[members] = np.broadcast_to(
            values.mean(axis=1).to_numpy()[:, None], (len(dates), len(members))
        )
        board_breadth[members] = np.broadcast_to(
            values.gt(0).sum(axis=1).div(valid_count).to_numpy()[:, None],
            (len(dates), len(members)),
        )
    measures["board_r1"] = board_mean
    measures["board_breadth"] = board_breadth

    rows: list[dict[str, object]] = []
    quality: list[tuple[object, ...]] = []
    edges = graph.sort_values(["ts_code", "peer_rank"]).copy()
    for day in contract.signal_dates:
        if day not in dates:
            raise ValueError("signal date is absent from feature calendar")
        # 图截止日可能是上月最后一个交易日，使用月首前最后一个市场日核对。
        _, cutoff, _ = _month_window(day, calendar)
        month_edges = edges.loc[edges["graph_asof"] == cutoff]
        day_values = {name: cast(pd.Series, matrix.loc[day]) for name, matrix in measures.items()}
        eligible_peers = cast(pd.Series, st.loc[day]).eq("not_marked") & cast(
            pd.Series, suspend.loc[day]
        ).eq("not_marked")
        metrics = _peer_metrics(
            month_edges,
            day_values,
            eligible_peers,
            float(market_median.loc[day]),
            contract.revision,
        )
        amount20 = amount.loc[:day].tail(20)
        for code in codes:
            source_status = "valid"
            source_reason = ""
            if status_by_key is not None:
                key = (day, code)
                if key not in status_by_key.index:
                    if day >= first_seen[code]:
                        raise ValueError("surge input status does not cover feature keys")
                    source_status = "unknown"
                    source_reason = "before_first_seen"
                else:
                    source_status = str(status_by_key.at[key, "input_status"])
                    reason_value = status_by_key.at[key, "missing_reason"]
                    source_reason = "" if pd.isna(reason_value) else str(reason_value)
            record: dict[str, object] = {
                "signal_date": day,
                "ts_code": code,
                "graph_asof": cutoff,
                "eligibility_status": "unknown",
                "eligibility_reason": "",
                "source_quality_flags": (
                    "" if source_status == "valid" else f"{source_status}:{source_reason}"
                ),
            }
            for name, day_series in day_values.items():
                record[name] = float(str(day_series.get(code, np.nan)))
            has_graph_node = code in metrics.index
            record["peer_weight_mean"] = (
                float(str(metrics.at[code, "peer_weight_mean"])) if has_graph_node else np.nan
            )
            for peer_name in _PEER_INPUTS:
                count = int(str(metrics.at[code, f"count_{peer_name}"])) if has_graph_node else 0
                record[f"peer_{peer_name}"] = (
                    float(str(metrics.at[code, f"peer_{peer_name}"])) if has_graph_node else np.nan
                )
                quality.append(
                    (
                        day,
                        code,
                        f"peer_{peer_name}",
                        count,
                        ""
                        if np.isfinite(float(str(record[f"peer_{peer_name}"])))
                        else "insufficient_valid_peers",
                    )
                )
            record["peer_acceleration"] = (
                float(str(metrics.at[code, "peer_acceleration"])) if has_graph_node else np.nan
            )
            record["peer_minus_self"] = float(str(record["peer_r3"])) - float(str(record["r3"]))
            close_value = float(str(close.at[day, code]))
            median_amount = amount20[code]
            daily_amount = float(str(amount.at[day, code]))
            st_status = st.at[day, code]
            suspend_status = suspend.at[day, code]
            if source_status != "valid":
                reason = f"input_{source_status}"
            elif not has_graph_node:
                reason = "graph_node_missing"
            elif not np.isfinite(close_value):
                reason = "daily_price_unknown"
            elif close_value < 3:
                reason = "daily_price_below_floor"
            elif median_amount.notna().sum() < 20:
                reason = "amount20_unknown"
            elif median_amount.median() < 50_000_000:
                reason = "amount20_below_floor"
            elif not np.isfinite(daily_amount):
                reason = "daily_amount_unknown"
            elif daily_amount < 20_000_000:
                reason = "daily_amount_below_floor"
            elif (
                pd.isna(st_status)
                or pd.isna(suspend_status)
                or (st_status == "unknown" or suspend_status == "unknown")
            ):
                reason = "risk_or_suspension_unknown"
            elif st_status != "not_marked" or suspend_status != "not_marked":
                reason = "risk_or_suspension_marked"
            elif not np.isfinite(float(str(up_limit.at[day, code]))):
                reason = "up_limit_unknown"
            elif not np.isfinite(float(str(down_limit.at[day, code]))):
                reason = "down_limit_unknown"
            elif close_value >= float(str(up_limit.at[day, code])) - (
                0.005 if contract.revision == "literal" else 0.01
            ):
                reason = "at_up_limit"
            elif int(str(metrics.at[code, "count_r3"])) < 10 or (
                contract.revision != "literal"
                and any(
                    not np.isfinite(float(str(record[f"peer_{name}"]))) for name in _PEER_INPUTS
                )
            ):
                reason = "peer_evidence_insufficient"
            else:
                bound = 0.04 if boards[code] == 0 else 0.06
                hot = 0.08 if boards[code] == 0 else 0.12
                if not np.isfinite(float(str(record["r1"]))):
                    reason = "r1_unknown"
                elif not (-bound <= float(str(record["r1"])) <= bound):
                    reason = "r1_outside_learning_range"
                elif not (float(str(record["r5"])) <= hot):
                    reason = "r5_unknown_or_hot"
                elif not (float(str(record["distance_ma20"])) <= hot):
                    reason = "ma20_unknown_or_hot"
                else:
                    reason = ""
            record["eligibility_status"] = (
                "unknown"
                if source_status != "valid"
                else "eligible"
                if not reason
                else "unknown"
                if reason == "graph_node_missing" or "unknown" in reason or "insufficient" in reason
                else "ineligible"
            )
            record["eligibility_reason"] = reason
            for name in MODEL_COLUMNS:
                if name.startswith("peer_"):
                    continue
                if not np.isfinite(float(str(record[name]))):
                    quality.append((day, code, name, None, "missing_or_invalid_input"))
            rows.append(record)
    features = pd.DataFrame(
        rows,
        columns=[
            "signal_date",
            "ts_code",
            "graph_asof",
            "eligibility_status",
            "eligibility_reason",
            "source_quality_flags",
            *MODEL_COLUMNS,
        ],
    )
    return SurgeFeatureResult(
        features, pd.DataFrame(quality, columns=list(QUALITY_COLUMNS)), contract.revision
    )
