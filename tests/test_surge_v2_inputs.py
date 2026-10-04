"""Offline counterexamples for surge v2 source identity and monthly quality."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, dataclass, field
from datetime import date

import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.config import Settings
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, transaction
from mystery_quant.dataset import surge_v2_workflow as workflow
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_quality import monthly_quality
from mystery_quant.selection.surge_v2_contract import (
    SOURCE_FIELDS,
    SurgeV2Contract,
    SurgeV2IdentityError,
)
from mystery_quant.utils.progress import ProgressUpdate


@dataclass
class FakeRepository:
    dates: tuple[date, ...]
    frames: dict[str, pd.DataFrame]
    observations: dict[str, pd.DataFrame]
    calls: list[tuple[str, date, date]] = field(default_factory=list)

    def get_trading_dates(self, start_date=None, end_date=None):
        return tuple(
            day
            for day in self.dates
            if (start_date is None or day >= start_date) and (end_date is None or day <= end_date)
        )

    def get_raw(self, dataset, start_date, end_date, ts_code=None):
        self.calls.append((dataset, start_date, end_date))
        frame = self.frames[dataset]
        column = get_table_schema(dataset).date_index_column
        return frame.loc[frame[column].between(start_date, end_date)].copy()

    def get_partition_observations(self, dataset, start_date, end_date):
        frame = self.observations[dataset]
        return frame.loc[frame["partition_date"].between(start_date, end_date)].copy()


def raw_frame(dataset, rows):
    schema = get_table_schema(dataset)
    frame = pd.DataFrame(rows, columns=schema.column_names)
    for column in schema.numeric_columns:
        frame[column] = pd.to_numeric(frame[column]).astype(float)
    return frame


_REAL_MONTH_BOUNDS = workflow._month_bounds


@pytest.fixture
def repository(monkeypatch):
    # 恢复反例只需四个完整月块；单独的全历史测试覆盖生产月份枚举。
    monkeypatch.setattr(
        workflow, "_month_bounds", lambda start, end: _REAL_MONTH_BOUNDS(start, date(2016, 4, 15))
    )
    days = tuple(pd.bdate_range("2016-01-04", "2016-04-15").date)
    frames = {dataset: raw_frame(dataset, []) for dataset, _ in SOURCE_FIELDS}
    keys = [
        {"ts_code": code, "trade_date": day} for day in days for code in ("000001.SZ", "600001.SH")
    ]
    for dataset, values in (
        (
            "raw.stock_daily",
            {
                "open": 10,
                "high": 11,
                "low": 9,
                "close": 10,
                "pre_close": 10,
                "pct_chg": 2,
                "amount": 50000,
                "vol": 100,
            },
        ),
        ("raw.stock_adj_factor", {"adj_factor": 1}),
        ("raw.stock_daily_basic", {"turnover_rate": 3, "circ_mv": 100000}),
        ("raw.stock_limit", {"pre_close": 10, "up_limit": 11, "down_limit": 9}),
    ):
        frames[dataset] = raw_frame(dataset, [{**key, **values} for key in keys])
    frames["raw.stock_basic"] = raw_frame(
        "raw.stock_basic",
        [
            {"ts_code": "000001.SZ", "snapshot_date": days[-1], "name": "exact name"},
            {"ts_code": "600001.SH", "snapshot_date": date(2026, 9, 10), "name": "current name"},
        ],
    )
    observations = {}
    for dataset, _ in SOURCE_FIELDS:
        observations[dataset] = pd.DataFrame(
            [
                {
                    "dataset": dataset,
                    "partition_date": day,
                    "run_id": "fake-run",
                    "rows_received": 0,
                    "rows_written": 0,
                    "observation_status": "empty_confirmed"
                    if dataset in ("raw.stock_st", "raw.stock_suspend")
                    else "rows_observed",
                    "observed_at": pd.Timestamp("2016-04-16T00:00:00Z"),
                }
                for day in days
            ],
            columns=get_table_schema("meta.dataset_partition_observation").column_names,
        )
    return FakeRepository(days, frames, observations)


def quality(repository):
    raw, observations, _ = workflow._read_month(
        repository, date(2016, 4, 1), date(2016, 4, 15), repository.dates
    )
    return monthly_quality(raw, observations, repository.dates, date(2016, 4, 1), date(2016, 4, 15))


def test_contract_is_independent_immutable_and_contains_complete_frozen_spec():
    contract = SurgeV2Contract()
    with pytest.raises(FrozenInstanceError):
        contract.seed = 1
    values = contract.to_dict()
    assert values["cutoff"] == "2026-09-10"
    assert values["research_cutoff"] == "2026-03-10"
    assert values["recommendation_ready"] is False
    for text in ("learning_rate=0.03", "2,000", "ROUND_HALF_UP", "no_candidate", "2.5%"):
        assert text in values["research_specification"]
    assert values["parameters"]["rules"]["recipe_count"] == 24
    assert len(values["parameters"]["model"]["feature_columns"]) == 24
    values["source_fields"]["raw.stock_daily"].append("future")
    assert "future" not in contract.to_dict()["source_fields"]["raw.stock_daily"]


def test_quality_uses_market_window_and_exact_names_without_auxiliary_exclusion(repository):
    target = repository.dates[-1]
    repository.frames["raw.stock_daily_basic"] = repository.frames["raw.stock_daily_basic"].iloc[:0]
    result, _ = quality(repository)
    last = result.loc[result.trade_date.eq(target)].set_index("ts_code")
    assert last.loc["000001.SZ", "name"] == "exact name"
    assert pd.isna(last.loc["600001.SH", "name"])
    assert last.feature_status.eq("ready").all()
    assert last.input_status.eq("valid").all()
    assert last.auxiliary_status.eq("missing_or_invalid").all()
    assert last.amount_yuan.eq(50000000).all()
    assert last.pct_chg_fraction.eq(0.02).all()
    assert last.vol_hands.eq(100).all()


def test_units_observation_absence_and_disappeared_historical_stock(repository):
    st = repository.observations["raw.stock_st"]
    repository.observations["raw.stock_st"] = st.loc[st.partition_date.ne(repository.dates[-1])]
    suspend = repository.observations["raw.stock_suspend"]
    suspend.loc[suspend.partition_date.eq(repository.dates[-1]), "observation_status"] = "failed"
    result, coverage = quality(repository)
    assert result.iloc[-1].st_status == "unknown"
    assert result.iloc[-1].suspend_status == "unknown"
    assert result.iloc[0].st_status == "clear"
    assert result.iloc[0].turnover_fraction == 0.03
    assert result.iloc[0].circ_mv_yuan == 1000000000
    rows = repository.frames["raw.stock_daily"]
    repository.frames["raw.stock_daily"] = rows.loc[
        ~(rows.ts_code.eq("600001.SH") & rows.trade_date.eq(repository.dates[-1]))
    ]
    result, _ = quality(repository)
    assert (result.ts_code.eq("600001.SH") & result.trade_date.lt(repository.dates[-1])).any()
    assert not (result.ts_code.eq("600001.SH") & result.trade_date.eq(repository.dates[-1])).any()
    unknown = coverage.loc[
        coverage.trade_date.eq(repository.dates[-1]) & coverage.dataset.eq("raw.stock_st")
    ]
    assert unknown.absence_basis.eq("unknown").all()


def test_gap_and_future_perturbation_do_not_compress_market_window(repository):
    target = repository.dates[-1]
    daily = repository.frames["raw.stock_daily"]
    repository.frames["raw.stock_daily"] = daily.loc[
        ~(daily.ts_code.eq("600001.SH") & daily.trade_date.eq(repository.dates[30]))
    ]
    result, _ = quality(repository)
    last = result.loc[result.trade_date.eq(target)].set_index("ts_code")
    assert last.loc["000001.SZ", "feature_status"] == "ready"
    assert last.loc["600001.SH", "feature_status"] == "unknown"
    expected = result.copy()
    future = {"ts_code": "000001.SZ", "trade_date": date(2026, 9, 10), "open": 99999}
    repository.frames["raw.stock_daily"] = pd.concat(
        [repository.frames["raw.stock_daily"], raw_frame("raw.stock_daily", [future])]
    )
    pd.testing.assert_frame_equal(quality(repository)[0], expected)


def test_hashes_are_order_independent_and_only_consume_frozen_fields(repository):
    frame = repository.frames["raw.stock_daily"].copy()
    fields = dict(SOURCE_FIELDS)["raw.stock_daily"]
    keys = get_table_schema("raw.stock_daily").key_columns
    original = workflow.source_frame_hash(frame, fields, keys)
    frame["unused_column"] = "unused"
    assert workflow.source_frame_hash(frame.iloc[::-1], fields, keys) == original
    frame.loc[0, "close"] = 10.5
    assert workflow.source_frame_hash(frame, fields, keys) != original
    frame.loc[0, "close"] = np.inf
    infinite_hash = workflow.source_frame_hash(frame, fields, keys)
    frame.loc[0, "close"] = np.nan
    assert workflow.source_frame_hash(frame, fields, keys) == infinite_hash


@pytest.mark.parametrize("failure", ["missing_key", "duplicate", "schema"])
def test_input_contract_errors_stop_before_publication(repository, tmp_path, failure):
    frame = repository.frames["raw.stock_daily"]
    if failure == "missing_key":
        frame.loc[0, "ts_code"] = None
    elif failure == "duplicate":
        repository.frames["raw.stock_daily"] = pd.concat([frame, frame.iloc[:1]])
    else:
        repository.frames["raw.stock_daily"] = frame.drop(columns="vol")
    with pytest.raises(ValueError):
        workflow.audit_surge_v2_inputs(repository, "bad", project_root=tmp_path)
    assert not (tmp_path / "outputs/surge_peer_v2/bad/audit/manifest.json").exists()


def test_nonkey_invalid_values_continue_with_quality_reasons(repository):
    frame = repository.frames["raw.stock_daily"]
    frame.loc[frame.trade_date.eq(repository.dates[-1]), "amount"] = np.inf
    frame.loc[frame.trade_date.eq(repository.dates[-2]), "low"] = 12
    result, coverage = quality(repository)
    assert (
        result.loc[result.trade_date.eq(repository.dates[-1]), "input_status"].eq("invalid").all()
    )
    assert (
        result.loc[result.trade_date.eq(repository.dates[-2]), "input_status"].eq("invalid").all()
    )
    assert result.loc[result.trade_date.eq(repository.dates[-1]), "amount_yuan"].isna().all()
    assert coverage.invalid_values.sum() > 0


def test_full_audit_manifests_bound_reads_and_record_gaps(repository, tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, "_month_bounds", _REAL_MONTH_BOUNDS)
    updates = []
    result = workflow.audit_surge_v2_inputs(
        repository, "full", project_root=tmp_path, progress=updates.append
    )
    assert result.coverage_status == "gaps_recorded"
    manifest = json.loads((result.output_dir / "manifest.json").read_text())
    assert manifest["research_verdict"] == "pending"
    assert "manifest.json" not in manifest["outputs"]
    for name, expected in manifest["outputs"].items():
        assert file_fingerprint(result.output_dir / name) == expected
    assert all(end <= date(2026, 9, 10) for _, _, end in repository.calls)
    assert all(
        len([day for day in repository.dates if start <= day < end.replace(day=1)]) <= 61
        for _, start, end in repository.calls
    )
    assert updates[-1].stage == "publication" and updates[-1].completed == 1
    assert (result.output_dir / "months/2016-01/quality.csv").is_file()
    early = pd.read_csv(result.output_dir / "months/2016-01/quality.csv")
    assert early.feature_status.eq("unknown").all()
    assert not any(".tmp-" in str(path) for path in result.output_dir.rglob("*"))
    with pytest.raises(SurgeV2IdentityError):
        workflow.audit_surge_v2_inputs(repository, "full", project_root=tmp_path, resume=True)


def interrupted_run(repository, tmp_path, research_id="resume"):
    def interrupt(update: ProgressUpdate):
        if update.stage == "months" and update.completed == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        workflow.audit_surge_v2_inputs(
            repository, research_id, project_root=tmp_path, progress=interrupt
        )
    return tmp_path / "outputs/surge_peer_v2" / research_id / ".work/audit"


def test_resume_matches_uninterrupted_content_and_verifies_complete_blocks(repository, tmp_path):
    work = interrupted_run(repository, tmp_path)
    assert not (work / "manifest.json").exists()
    updates = []
    resumed = workflow.audit_surge_v2_inputs(
        repository, "resume", project_root=tmp_path, resume=True, progress=updates.append
    )
    continuous = workflow.audit_surge_v2_inputs(repository, "continuous", project_root=tmp_path)
    assert resumed.source_root_sha256 == continuous.source_root_sha256
    for name in (
        "calendar.csv",
        "coverage.csv",
        "source_hashes.csv",
        "source_summary.csv",
        "months/2016-02/quality.csv",
        "contract.json",
        "disclosures.json",
    ):
        assert (resumed.output_dir / name).read_bytes() == (
            continuous.output_dir / name
        ).read_bytes()
    assert updates[0].completed == 0
    assert updates[1].completed == 1


@pytest.mark.parametrize("change", ["source", "observation", "code", "contract", "block"])
def test_resume_rejects_changed_frozen_identity(repository, tmp_path, monkeypatch, change):
    work = interrupted_run(repository, tmp_path)
    if change == "source":
        repository.frames["raw.stock_daily"].loc[0, "amount"] += 1
    elif change == "observation":
        repository.observations["raw.stock_st"].loc[0, "run_id"] = "changed"
    elif change == "code":
        monkeypatch.setattr(workflow, "_code_identity", lambda: {"changed": "code"})
    elif change == "contract":
        checkpoint = json.loads((work / "checkpoint.json").read_text())
        checkpoint["identity"]["contract"]["seed"] = 1
        (work / "checkpoint.json").write_text(json.dumps(checkpoint))
    else:
        with (work / "months/2016-01/quality.csv").open("a") as stream:
            stream.write("changed")
    with pytest.raises(SurgeV2IdentityError):
        workflow.audit_surge_v2_inputs(repository, "resume", project_root=tmp_path, resume=True)
    assert not (work.parent.parent.parent / "audit").exists()


def test_half_block_is_not_checkpointed_and_can_be_recomputed(repository, tmp_path, monkeypatch):
    real_write = workflow._write_csv

    def fail_write(path, frame):
        real_write(path, frame)
        if path.name == "quality.csv":
            raise OSError("synthetic interruption")

    monkeypatch.setattr(workflow, "_write_csv", fail_write)
    with pytest.raises(OSError):
        workflow.audit_surge_v2_inputs(repository, "partial", project_root=tmp_path)
    work = tmp_path / "outputs/surge_peer_v2/partial/.work/audit"
    assert json.loads((work / "checkpoint.json").read_text())["blocks"] == {}
    monkeypatch.setattr(workflow, "_write_csv", real_write)
    result = workflow.audit_surge_v2_inputs(
        repository, "partial", project_root=tmp_path, resume=True
    )
    assert not any(".tmp-" in str(path) for path in result.output_dir.rglob("*"))


def test_source_changes_during_audit_are_rejected(repository, tmp_path):
    def change_source(update):
        if update.stage == "months" and update.completed == 4:
            repository.frames["raw.stock_daily"].loc[0, "amount"] += 1

    with pytest.raises(SurgeV2IdentityError, match="source changed"):
        workflow.audit_surge_v2_inputs(
            repository, "changing", project_root=tmp_path, progress=change_source
        )
    assert not (tmp_path / "outputs/surge_peer_v2/changing/audit").exists()


def test_source_metadata_change_during_publication_rechecks_content(
    repository, tmp_path, monkeypatch
):
    revision = [0]
    monkeypatch.setattr(
        repository,
        "get_source_identity",
        lambda: {"kind": "synthetic", "revision": revision[0]},
        raising=False,
    )

    def change_source(update):
        if update.stage == "publication" and update.completed == 0:
            revision[0] += 1
            repository.frames["raw.stock_daily"].loc[0, "amount"] += 1

    with pytest.raises(SurgeV2IdentityError, match="during publication"):
        workflow.audit_surge_v2_inputs(
            repository, "publishing", project_root=tmp_path, progress=change_source
        )
    assert not (tmp_path / "outputs/surge_peer_v2/publishing/audit").exists()


def test_orphan_complete_block_is_verified_before_checkpoint_adoption(repository, tmp_path):
    work = interrupted_run(repository, tmp_path)
    path = work / "checkpoint.json"
    checkpoint = json.loads(path.read_text())
    del checkpoint["blocks"]["2016-02"]
    path.write_text(json.dumps(checkpoint))
    result = workflow.audit_surge_v2_inputs(
        repository, "resume", project_root=tmp_path, resume=True
    )
    assert result.execution_status == "completed"


def test_temporary_duckdb_reads_are_schema_ordered_and_do_not_change_database(repository, tmp_path):
    storage = DuckDBStorage.from_settings(
        Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    )
    storage.initialize()
    with storage.connect() as connection, transaction(connection):
        for dataset, frame in repository.frames.items():
            if not frame.empty:
                storage.upsert_frame(connection, dataset, frame)
    real = DuckDBRepository(storage)
    before = real.get_source_identity()
    raw, obs, hashes = workflow._read_month(
        real, date(2016, 4, 1), date(2016, 4, 15), repository.dates
    )
    result, _ = monthly_quality(raw, obs, repository.dates, date(2016, 4, 1), date(2016, 4, 15))
    assert result.st_status.eq("unknown").all()
    assert before == real.get_source_identity()
    assert len(hashes) == 7


@pytest.mark.parametrize(
    "research_id,cutoff", [("../escape", date(2026, 9, 10)), ("valid", date(2026, 9, 9))]
)
def test_invalid_parameters_never_query_inputs(repository, tmp_path, research_id, cutoff):
    with pytest.raises(SurgeV2IdentityError):
        workflow.audit_surge_v2_inputs(repository, research_id, cutoff, project_root=tmp_path)
    assert not repository.calls


@pytest.fixture
def cli_environment(tmp_path, monkeypatch):
    import mystery_quant.cli.surge_v2_workflows as cli

    monkeypatch.setattr(
        cli, "resolve_project_path", lambda path: path if path.is_absolute() else tmp_path / path
    )
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None))
    return cli


def cli_args(tmp_path, *extra):
    return [
        "research",
        "surge-v2",
        "audit",
        "--research-id",
        "cli",
        "--cutoff",
        "2026-09-10",
        "--log-file",
        str(tmp_path / "outputs/surge_peer_v2/cli/logs/audit.log"),
        *extra,
    ]


@pytest.mark.parametrize(
    "error,code",
    [
        (ValueError("secret-token"), 1),
        (SurgeV2IdentityError("secret-token"), 2),
        (KeyboardInterrupt(), 130),
    ],
)
def test_cli_exit_codes_cleanup_and_redaction(cli_environment, tmp_path, monkeypatch, error, code):
    from loguru import logger

    messages = []
    held = logger.add(lambda message: messages.append(str(message)))

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli_environment, "audit_surge_v2_inputs", fail)
    try:
        result = CliRunner().invoke(app, cli_args(tmp_path))
        assert result.exit_code == code
        log = tmp_path / "outputs/surge_peer_v2/cli/logs/audit.log"
        assert "secret-token" not in result.output + log.read_text()
        log.rename(log.with_suffix(".closed"))
        logger.info("caller sink remains active")
        assert "caller sink remains active" in messages[-1]
    finally:
        logger.remove(held)


def test_cli_exposes_implemented_stages_and_rejects_log_escape_and_reuse(
    cli_environment, tmp_path, monkeypatch
):
    def unexpected(*args, **kwargs):
        pytest.fail("audit must not be invoked for conflicting paths")

    monkeypatch.setattr(cli_environment, "audit_surge_v2_inputs", unexpected)
    args = cli_args(tmp_path)
    args[-1] = str(tmp_path / "elsewhere.log")
    assert CliRunner().invoke(app, args).exit_code == 2
    log = tmp_path / "outputs/surge_peer_v2/cli/logs/audit.log"
    log.parent.mkdir(parents=True)
    log.write_text("keep")
    assert CliRunner().invoke(app, cli_args(tmp_path)).exit_code == 2
    assert log.read_text() == "keep"
    help_result = CliRunner().invoke(app, ["research", "surge-v2", "--help"])
    assert help_result.exit_code == 0
    assert all(
        stage in help_result.output for stage in ("audit", "build", "study", "review", "freeze")
    )
    assert "final" in help_result.output


def test_cli_success_progress_switch_does_not_change_business_outputs(
    cli_environment, repository, tmp_path, monkeypatch
):
    monkeypatch.setattr(cli_environment, "DuckDBRepository", lambda storage: repository)
    runner = CliRunner()
    enabled = runner.invoke(app, cli_args(tmp_path))
    assert enabled.exit_code == 0, enabled.output
    args = cli_args(tmp_path, "--no-progress")
    args[args.index("--research-id") + 1] = "cli-off"
    args[args.index("--log-file") + 1] = str(
        tmp_path / "outputs/surge_peer_v2/cli-off/logs/audit.log"
    )
    disabled = runner.invoke(app, args)
    assert disabled.exit_code == 0, disabled.output
    base = tmp_path / "outputs/surge_peer_v2"
    for name in (
        "calendar.csv",
        "contract.json",
        "source_hashes.csv",
        "coverage.csv",
        "months/2016-04/quality.csv",
    ):
        assert (base / "cli/audit" / name).read_bytes() == (
            base / "cli-off/audit" / name
        ).read_bytes()
    assert "research_verdict=pending" in disabled.output
