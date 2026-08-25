"""只基于 sync_run 失败状态的 raw-only readiness。"""

from __future__ import annotations

from dataclasses import dataclass

from mystery_quant.constants import STATUS_FAILED, STATUS_SUCCEEDED, SYNC_RUN_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.storage import DuckDBStorage


@dataclass(frozen=True)
class ReadinessCheck:
    """单项 readiness 结果。"""

    name: str
    status: str
    detail: str


@dataclass(frozen=True)
class ReadinessReport:
    """readiness 汇总。"""

    status: str
    ready: bool
    checks: tuple[ReadinessCheck, ...]
    failed_runs: int


class ReadinessChecker:
    """明确失败才阻断；空数据和未执行只是提示。"""

    def __init__(self, storage: DuckDBStorage) -> None:
        self.storage = storage

    def check(self) -> ReadinessReport:
        if not self.storage.exists:
            return ReadinessReport(
                STATUS_SUCCEEDED,
                True,
                (ReadinessCheck("database", "warning", "database has not been created"),),
                0,
            )
        try:
            self.storage.validate_schema()
        except DataError:
            return ReadinessReport(
                STATUS_SUCCEEDED,
                True,
                (
                    ReadinessCheck(
                        "schema", "warning", "database is not a raw-only activity database"
                    ),
                ),
                0,
            )
        with self.storage.connect(read_only=True) as connection:
            latest = connection.execute(
                f"SELECT dataset, status FROM ("
                f"SELECT dataset, status, ROW_NUMBER() OVER ("
                f"PARTITION BY dataset ORDER BY started_at DESC, run_id DESC"
                f") AS row_number FROM {SYNC_RUN_DATASET}"
                f") WHERE row_number = 1"
            ).fetchall()
        failed_datasets = tuple(str(row[0]) for row in latest if row[1] == STATUS_FAILED)
        failed_runs = len(failed_datasets)
        total_runs = len(latest)

        if failed_runs:
            return ReadinessReport(
                STATUS_FAILED,
                False,
                (
                    ReadinessCheck(
                        "sync_runs",
                        "error",
                        f"latest runs failed for: {', '.join(failed_datasets)}",
                    ),
                ),
                failed_runs,
            )
        detail = "no interface failures"
        if total_runs == 0:
            detail = "no interface runs yet"
        return ReadinessReport(
            STATUS_SUCCEEDED,
            True,
            (ReadinessCheck("sync_runs", "ok" if total_runs else "warning", detail),),
            0,
        )
