"""Computation identity and bounded verification of consumed repository slices."""

from __future__ import annotations

import ast
import hashlib
import platform
from datetime import date
from importlib.metadata import version
from pathlib import Path
from typing import Any

from mystery_quant.data.repository import DataRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.artifacts import source_frame_hash
from mystery_quant.research.adaptive_short_runtime import StageBudget
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError, digest


def code_identity(
    root: Path, entry_module: str = "mystery_quant.research.adaptive_short_probe"
) -> dict[str, str]:
    """Hash the computation import closure, excluding CLI, docs and unrelated research."""
    pending = [entry_module]
    seen: set[str] = set()
    result = {}
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        path = root / "src" / Path(*module.split(".")).with_suffix(".py")
        if not path.is_file():
            continue
        content = path.read_bytes()
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                node.body.pop(0)
        # 报告措辞不改变事件计算；注释及 docstring 同样不使检查点失效。
        tree.body = [
            node
            for node in tree.body
            if not (
                isinstance(node, ast.FunctionDef)
                and node.name in {"report_text", "run_saved_review"}
            )
        ]
        result[path.relative_to(root).as_posix()] = hashlib.sha256(
            ast.dump(tree, include_attributes=False).encode("utf-8")
        ).hexdigest()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("mystery_quant.")
            ):
                pending.append(node.module)
            elif isinstance(node, ast.Import):
                pending.extend(
                    item.name for item in node.names if item.name.startswith("mystery_quant.")
                )
    result["python"] = platform.python_version()
    for package in ("pandas", "numpy", "duckdb", "pydantic"):
        result["dependency:" + package] = version(package)
    return result


def verify_sources(
    repository: DataRepository, sources: list[dict[str, Any]], budget: StageBudget
) -> None:
    # 只在元数据提示变化时复核已消费切片；mtime 本身不是内容证明。
    unique = {digest(source): source for source in sources}
    for source in unique.values():
        budget.check()
        begin, end = date.fromisoformat(source["start"]), date.fromisoformat(source["end"])
        raw = repository.get_raw(source["dataset"], begin, end, source.get("code"))
        schema = get_table_schema(source["dataset"])
        observations = repository.get_partition_observations(source["dataset"], begin, end)
        if (
            source_frame_hash(raw, tuple(source["fields"]), schema.key_columns) != source["sha256"]
            or source_frame_hash(
                observations, tuple(observations.columns), ("dataset", "partition_date")
            )
            != source["observation_sha256"]
        ):
            raise AdaptiveIdentityError("consumed input changed; use a fresh research id")
