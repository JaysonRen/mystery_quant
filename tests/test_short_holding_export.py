"""Repository-to-research acceptance using isolated raw databases."""

import json
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, transaction, write_partition_observation
from mystery_quant.research.artifacts import file_identity
from mystery_quant.research.export import export_short_holding_inputs
from mystery_quant.research.run import evaluate_export


@pytest.fixture
def source(tmp_path):
    storage = DuckDBStorage.from_settings(
        Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    )
    storage.initialize()
    dates = pd.bdate_range("2024-01-02", periods=18)
    codes = ["000001.SZ", "300001.SZ", "600001.SH", "830001.BJ"]
    rows = pd.MultiIndex.from_product([dates, codes], names=["trade_date", "ts_code"]).to_frame(
        index=False
    )
    daily = rows.assign(open=10.0, close=10.0)
    daily.loc[(daily.ts_code == "000001.SZ") & (daily.trade_date == dates[3]), "close"] = 11
    daily = daily.loc[~((daily.ts_code == "300001.SZ") & (daily.trade_date == dates[11]))]
    tables = {
        "raw.stock_daily": daily,
        "raw.stock_daily_basic": rows.assign(turnover_rate_f=2.0),
        "raw.stock_limit": rows.assign(up_limit=11.0, down_limit=9.0),
        "raw.stock_adj_factor": rows.assign(adj_factor=1.0),
        "raw.stock_st": pd.DataFrame(
            {"trade_date": [dates[10]], "ts_code": ["600001.SH"], "type": ["ST"]}
        ),
        "raw.stock_suspend": pd.DataFrame(
            {
                "trade_date": [dates[11], dates[12]],
                "ts_code": ["300001.SZ", "000001.SZ"],
                "suspend_type": ["S", "S"],
                "suspend_timing": [None, "10:00-10:30"],
            }
        ),
    }
    with storage.connect() as connection, transaction(connection):
        for name, frame in tables.items():
            storage.upsert_frame(
                connection, name, frame.reindex(columns=get_table_schema(name).column_names)
            )
        for dataset in ("raw.stock_st", "raw.stock_suspend"):
            for day in dates:
                write_partition_observation(
                    connection,
                    (
                        dataset,
                        day.date(),
                        "ok",
                        0,
                        0,
                        "rows_observed"
                        if day in (dates[10], dates[11], dates[12])
                        else "empty_confirmed",
                        datetime(2024, 2, 1, tzinfo=UTC),
                    ),
                )
        write_partition_observation(
            connection,
            (
                "raw.stock_st",
                dates[13].date(),
                "failed-later",
                0,
                0,
                "failed",
                datetime(2024, 2, 2, tzinfo=UTC),
            ),
        )
        for run_id in ("tie-1", "tie-2"):
            write_partition_observation(
                connection,
                (
                    "raw.stock_st",
                    dates[14].date(),
                    run_id,
                    1,
                    1,
                    "rows_observed",
                    datetime(2024, 2, 3, tzinfo=UTC),
                ),
            )
    return DuckDBRepository(storage), dates


def test_latest_observation_does_not_reuse_older_success(source):
    repository, dates = source
    evidence = repository.get_partition_observations(
        "raw.stock_st", dates[13].date(), dates[13].date()
    )
    assert evidence.observation_status.tolist() == ["failed"]
    assert repository.get_partition_observations(
        "raw.stock_st", date(2020, 1, 1), date(2020, 1, 2)
    ).empty


def test_partition_observations_are_range_bounded_and_tie_break_by_run_id(source):
    repository, dates = source

    evidence = repository.get_partition_observations(
        "raw.stock_st", dates[10].date(), dates[14].date()
    )

    assert tuple(pd.to_datetime(evidence.partition_date).dt.date) == tuple(
        day.date() for day in dates[10:15]
    )
    partition_dates = pd.to_datetime(evidence.partition_date).dt.date
    assert evidence.loc[partition_dates == dates[13].date(), "observation_status"].item() == (
        "failed"
    )
    assert evidence.loc[partition_dates == dates[14].date(), "run_id"].item() == "tie-2"
    with pytest.raises(ValueError):
        repository.get_partition_observations("raw.stock_st", dates[14].date(), dates[10].date())
    with pytest.raises(DataError):
        repository.get_partition_observations("meta.sync_run", dates[10].date(), dates[14].date())


def test_batched_export_pool_warmup_suspension_and_identity(source, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repository, dates = source
    before = file_identity(repository.storage.db_path)
    destination = export_short_holding_inputs(
        repository, tmp_path / "outputs", dates[9].date(), dates[-1].date(), batch_days=3
    )
    features = pd.read_csv(destination / "features.csv")
    assert not features.ts_code.str.endswith("BJ").any()
    first = features.loc[
        (features.ts_code == "000001.SZ") & (features.signal_date == str(dates[9].date()))
    ]
    assert first.limit_up_count_10d.iloc[0] == 1
    assert not features.signal_date.eq(str(dates[13].date())).any()
    universe = pd.read_csv(destination / "universe.csv")
    assert "excluded_st" in universe.pool_status.tolist()
    assert "unknown_st" in universe.pool_status.tolist()
    prices = pd.read_csv(destination / "prices.csv")
    event = prices.loc[
        (prices.ts_code == "300001.SZ") & (prices.trade_date == str(dates[11].date()))
    ].iloc[0]
    assert event.is_full_day_suspended
    assert pd.isna(event.open)
    intraday = prices.loc[
        (prices.ts_code == "000001.SZ") & (prices.trade_date == str(dates[12].date()))
    ].iloc[0]
    assert not intraday.is_full_day_suspended
    assert file_identity(repository.storage.db_path) == before
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["status"] == "succeeded"
    assert len(manifest["files"]) == 8
    second = export_short_holding_inputs(
        repository, tmp_path / "outputs", dates[9].date(), dates[-1].date(), batch_days=20
    )
    for name in ("features.csv", "prices.csv", "universe.csv"):
        pd.testing.assert_frame_equal(pd.read_csv(destination / name), pd.read_csv(second / name))
    assert second != destination


def test_export_evaluation_and_modified_input_detection(source, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repository, dates = source
    destination = export_short_holding_inputs(
        repository, tmp_path / "outputs", dates[9].date(), dates[-1].date(), batch_days=20
    )
    run = evaluate_export(destination, tmp_path / "outputs")
    assert json.loads((run / "run.json").read_text())["status"] == "succeeded"
    trades = pd.read_csv(run / "trades_2d.csv")
    assert set(trades.method) == {
        "turnover_rate_free",
        "limit_up_count_10d",
        "equal_rank",
        "random",
    }
    auxiliary = pd.read_csv(run / "trades_1d.csv")
    assert "exit_blocked" in auxiliary.status.tolist()
    assert "not_bought" in trades.status.tolist()
    assert (run / "contract.json").read_bytes() == (destination / "contract.json").read_bytes()
    with (destination / "features.csv").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="identity mismatch"):
        evaluate_export(destination, tmp_path / "outputs")


def test_empty_repository_exports_headers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repository = DuckDBRepository(DuckDBStorage(tmp_path / "absent.duckdb"))
    destination = export_short_holding_inputs(repository, tmp_path / "outputs")
    assert pd.read_csv(destination / "features.csv").empty
    assert json.loads((destination / "manifest.json").read_text())["market_dates"] == 0
    assert not repository.storage.exists


def test_features_do_not_depend_on_future_bars(source, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repository, dates = source
    before = export_short_holding_inputs(
        repository, tmp_path / "outputs", dates[9].date(), dates[12].date()
    )
    with repository.storage.connect() as connection, transaction(connection):
        connection.execute(
            "UPDATE raw.stock_daily SET close = 999 WHERE trade_date > ?", [dates[10].date()]
        )
    after = export_short_holding_inputs(
        repository, tmp_path / "outputs", dates[9].date(), dates[12].date()
    )
    left, right = pd.read_csv(before / "features.csv"), pd.read_csv(after / "features.csv")
    pd.testing.assert_frame_equal(
        left.loc[left.signal_date <= str(dates[10].date())],
        right.loc[right.signal_date <= str(dates[10].date())],
    )


def test_explicit_calendar_preserves_missing_market_date():
    from mystery_quant.research.execution import evaluate_short_holding

    dates = pd.bdate_range("2024-01-05", periods=5)
    candidates = pd.DataFrame({"signal_date": [dates[0]], "ts_code": ["000001.SZ"], "rank": [1]})
    prices = pd.DataFrame(
        {
            "trade_date": dates.delete(1),
            "ts_code": ["000001.SZ"] * 4,
            "open": [10] * 4,
            "close": [10] * 4,
        }
    )
    result = evaluate_short_holding(candidates, prices, trading_dates=dates)
    assert result.buy_date.iloc[0] == dates[1]
    assert result.exit_date.iloc[0] == dates[3]
    assert result.status.iloc[0] == "unknown_entry"
