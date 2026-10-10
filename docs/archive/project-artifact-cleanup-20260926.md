# 项目运行产物清理记录（2026-09-26）

> **执行状态：`outputs/` 已由用户手动删除。** 2026-09-26 推送前核对该目录不存在，`data/market.duckdb` 仍存在；删除前的完整清单保留在本归档中。归档阶段曾尝试使用 PowerShell `Remove-Item -Recurse` 删除，但被自动审批策略以 `blocked by policy` 拒绝，代理没有绕过拦截。用户手动删除的逐文件过程没有代理侧日志，不能以本清单证明每个文件的删除过程；虚拟环境或缓存未纳入本次删除核验。

## 目标与保留范围

按用户要求缩减本机项目，保留 Git 源码、测试、配置、Markdown 文档与 `data/market.duckdb`。根目录 `.env` 含凭据，**只保留本机文件，不复制其内容到 Markdown/Git**；`.env.example` 和 `uv.lock` 是重建依赖所需的源配置。`.git` 保留版本历史。本记录不是数据库备份或模型权重备份。

删除前，`outputs/` 中有 **380 个非 Markdown 文件，69,811,121,415 字节**（约 65.017 GiB），逐文件原路径、字节数、UTC 修改时间和删除前计算的 SHA-256 见 [完整清单](project-artifact-cleanup-20260926-manifest.md)。此清单能验证曾经存在的文件身份，不能从哈希还原 CSV、gzip 侧表、模型权重、逐笔交易或 ZIP。资料只保留研究结论和已存的 Markdown；要复算历史结论必须重新构建当时的输入和代码环境。

| 已手动删除的目录 | 删除前文件数 | 大小（GiB，清理前） | 作用 |
| --- | ---: | ---: | --- |
| `outputs/datasets` | 10 | 19.5212 | 正式与历史 revision 的派生 CSV 和状态 |
| `outputs/models` | 71 | 19.6822 | 模型权重、指针、训练报告和折缓存 |
| `outputs/predictions` | 4 | <0.0001 | 历史预测 |
| `outputs/research` | 67 | 约 3.2187 | 观察、短持有研究及输入；原有 5 份 Markdown 已单独搬入归档 |
| `outputs/short_swing` | 228 | 约 22.5945 | 两代数据集、规则/模型实验、V3 计划/侧表/首折；原有 6 份 Markdown 已单独搬入归档 |

上述分目录计数之和为 380，以[清单](project-artifact-cleanup-20260926-manifest.md)为准；原始盘点包含随后搬迁的 12 份 Markdown，不能直接当成剩余文件数。

## 历史结论与指针

- 模型指针曾指向 `20260914T154412793957Z-4ef1af0de5c8`；`outputs/datasets/limit_up/state.json` 记录的合同修订为 5，完成信号日 `2026-09-10`。这些是清理前本机状态，早期 [模型验收记录](../platform/model-correctness-observation-acceptance.md) 属于其自身时间点，不能混用版本或称现在仍有可加载权重。
- `short_swing_v1` 数据集指针为 `20260920T075659463675Z`，研究指针为 `20260921T020953629949Z-research-c99d7849e5ea`，结论 `research_rejected`。[旧规则档案](short-swing-rule-research-rejection-20260921.md)保留交易、压力与不确定性摘要。
- Round2 数据集指针为 `20260922T114859477316Z`；[M2 规则档案](swing-round2-m2-rule-research-20260924.md)记录完整规则账户的拒绝结果；[汇总档案](experiment-consolidation-20260924.md)记录 M3 两个模型的校准拒绝。
- V3 首折计划 `d8fdf1e5930a4eb1` 的运行结论是 `insufficient_evidence`，`pilot_continue=false`；只完成首折校准，未执行评价段或后两折。[V3 首折档案](swing-v3-first-fold-insufficient-evidence-20260925.md)含小型原件哈希和现金归因边界。删去本地原件后，那里记录的哈希无法在本机重新验证。
- 短持有全历史研究的三条规则未满足预注册继续门槛，[实验汇总](experiment-consolidation-20260924.md)保留不确定性下界；不能把完成事件胜率或正收益片段当成策略通过。较早的 [价值审查](runtime-notes/value_review_20260915.md)同样决定暂停增量模型研究。

## 文字原件与源码快照

`outputs/` 原有 **12 份 Markdown** 按字节原样搬入 [runtime-notes](runtime-notes/)，移动前后逐个核对 SHA-256；对应关系见该目录的[索引](runtime-notes/README.md)。另将 2026-09-15 `source_snapshot.zip` 中历史的 `working_tree.patch` 转为[补丁归档](runtime-notes/paused_snapshot_20260915_working_tree.md)。快照还含当时的 117 个条目；当前源码和 Git 历史是继续开发的基线，补丁只是历史差异，不应应用到当前分支。

## 其它可重建项

| 项目 | 删除前盘点 | 重建方式/限制 |
| --- | --- | --- |
| `.venv/` | 9,897 文件，362,665,263 字节 | `uv sync --frozen --extra dev`；不改变 `uv.lock` |
| `.mypy_cache/` | 18 文件，27,185,381 字节 | 再次运行 mypy 时生成 |
| `.pytest_cache/` | 5 文件，61,928 字节 | 再次运行 pytest 时生成 |
| `.ruff_cache/` | 13 文件，45,906 字节 | 再次运行 ruff 时生成 |
| `.coverage` | 测试覆盖率缓存，非源码 | 再次运行带覆盖率测试时生成 |
| `src/` 和 `tests/` 下 `__pycache__/` | 14 目录、268 文件、4,962,509 字节 | Python 导入/测试时生成，不删除 `.py` |

数据库只有 `data/market.duckdb`（盘点大小 4,374,409,216 字节）；不删除、复制、转换或打开写入。清理后 `model predict` 无已保存权重可加载；`dataset`、`swing`、V3 的旧产物身份也无法从 Markdown 恢复。重新开始时先核对数据库、冻结新的研究合同，再显式构建所需产物；不要以 `run` 自动触发大规模回补或训练来“验证清理成功”。
