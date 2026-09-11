# mystery_quant

非商用个人 A 股研究平台，使用 Tushare、DuckDB、CSV 和 LightGBM。数据库同步、数据集构建、模型训练与预测，以及独立冻结排序观察已经实现；交易策略、成交模拟、回测和通知业务暂缓。

## 当前能力

| 项目 | 当前实现 |
| --- | --- |
| 数据库 | 8 张股票 raw 表、3 张最小审计表；空响应记录后继续 |
| 数据集 | revision 4；64 特征；四级标签；历史与每日 CSV |
| 模型 | model contract revision 2、training semantics revision 1；LambdaRank |
| 普通训练 | 沿用兼容当前模型的注册配方，无兼容模型时使用 `target_aligned_label_only` |
| 受控优化 | 显式启动两阶段 12 配方、3 折、36 trials；严格训练折分箱 |
| 输出 | 收盘 Top50 相对排序候选；历史开盘门控 Top10 用于离线评价 |
| 前瞻观察 | 冻结模型与两条固定规则，捕获当日排名，后续匹配标签；不自动晋级 |

截至 2026-09-11 文档核对，当前模型为 `20260911T053240446671Z-1203733a8c44`，已完成新训练语义的普通训练。数据集已增量更新；预测通过合同与历史前缀检查接受合法追加，不要求数据指纹永远与训练时相同。快照和指标集中记录在[模型验收与运行记录](docs/model-correctness-observation-acceptance.md)，后续以实际状态文件和运行元数据为准。

score 是当日截面排序分数，不是涨停概率。命中率、历史开盘过滤不等于成交或盈利证据；外层 60 日参与早停与研究观察，不是独立测试集。

## 安装与配置

需要 Python 3.11+ 和 uv。在项目根目录执行：

```powershell
uv sync --extra dev
```

参考 `.env.example` 创建根目录 `.env` 并填写凭据。密钥不进入 YAML、日志、测试、报告或 Git。非敏感默认值见 [settings.yaml](config/settings.yaml)，配置实现见 [config.py](src/mystery_quant/config.py)。优先级为构造参数、`MQ_` 环境变量、根目录 `.env`、YAML、secret-file 配置、字段默认值；相对路径按项目根目录解析。

| 配置 | 默认值或作用 |
| --- | --- |
| `db_path` | `data/market.duckdb` |
| `backup_dir` | 用户目录下 `mystery_quant_backups`；可用 `MQ_BACKUP_DIR` 指定项目外目录 |
| `dataset_output_dir` / `dataset_batch_size` | `outputs/datasets` / 20 个信号日 |
| `model_output_dir` | `outputs/models` |
| `prediction_output_dir` | `outputs/predictions` |
| `research_output_dir` | `outputs/research` |
| `initial_backfill_date` / `final_backfill_date` | 2016-01-01 / 空值时自动解析目标日 |
| `request_interval_seconds` | 0.5 秒；`stk_factor_pro` 实际不低于 2 秒 |
| `request_timeout_seconds` / `max_retries` | 30 秒 / 3 |

## 每日平台入口

```powershell
uv run --no-sync mystery-quant run
```

由 Windows 任务计划或 cron 在供应商数据发布后调用一次；仓库没有常驻调度器。支持 `--request-interval` 和 `--preflight/--no-preflight`，默认预检。

流程为数据库 → CSV → 模型，上游失败停止下游：

- 无活动库，或合法空库且无可复用状态：临时库全量同步、校验后原子安装；非法 schema 非破坏性失败。
- 已有可复用状态：通过交易日历和成功分区观测补缺，不反复请求已确认空分区。
- 模型阶段：目标数据日等于北京时间运行日时只预测；否则普通训练或按相同训练身份跳过。没有兼容权重时预测明确失败，平台不自动优化。

自动数据可用日按北京时间与 SSE 日历解析：交易日严格晚于 `20:00:00` 才使用当天，恰好 20 点或之前用上一交易日；周末、节假日用最近交易日。显式结束日/配置结束日优先。因此交易日 20 点前执行根命令也可能进入训练分支。独立 `model train` 是显式训练操作。

## 独立命令

以下是操作参考，不要求顺序执行所有命令。正式同步、首次缓存构建和训练可能耗时很长，由用户手动运行。

| 命令（统一前缀 `uv run --no-sync mystery-quant`） | 用途和副作用 |
| --- | --- |
| `data sync-daily-all` | 按配置范围补齐缺失交易日分区，访问供应商并写 raw/meta |
| `data rebuild-raw` | 默认复制已校验备份到临时库续传；`--fresh` 从空库重建；`--validate-only` 不安装 |
| `data govern-stock-universe` | 在备份派生临时库中清除非目标证券；`--validate-only` 只保留候选库 |
| `data check-readiness` | 只读检查每个数据集最新运行的明确失败；空库、schema 提示、空数据不构成失败 |
| `data backup --kind daily` | 创建校验备份，保留 7 份 daily、3 份 monthly |
| `data restore --backup-path <PATH>` | 校验指定备份后恢复活动库 |
| `dataset build --progress` | 全量、增量或必要的原子归并；`--fresh` 显式重建 |
| `model prepare-cache --progress` | 准备正式外层 v2 缓存，不训练、不更新指针 |
| `model prepare-cache --include-folds --progress` | 额外准备 3 个严格内层折缓存 |
| `model train --progress` | 普通训练，成功更新指针；身份未变化时跳过 |
| `model train --optimize --progress` | 36 次内层试验及必要外层比较；全部晋级门槛通过才更新指针 |
| `model predict` | 加载兼容权重，原子写收盘 Top50 名单 |

缓存格式升级不要求 `dataset build --fresh`。研究拒绝是正常结果，不是要求立即重跑或放宽门槛。数据库操作的参数与恢复边界见[架构](docs/architecture.md)和[数据层验收](docs/data-layer-acceptance.md)。

## 冻结排序观察

```powershell
uv run --no-sync mystery-quant model observe freeze
uv run --no-sync mystery-quant model observe capture --observation-id <ID>
uv run --no-sync mystery-quant model observe evaluate --observation-id <ID>
```

`<ID>` 替换为真实观察 ID。选定模型后冻结一次；已有观察时继续使用其 ID。捕获须在冻结日之后、北京时间当天 15:00 至自然日结束前完成，且 daily 属于当天；命令不会同步数据。重复调用不覆盖，错过日期不能回填。评估只匹配后来标签与已保存排名，不重新预测历史。

窗口固定为冻结日后首 60 个数据集可用标签信号日，缺失捕获不延长窗口。完整 60 日配对观察才给最终研究判断。当前已有冻结记录，但尚无捕获样本，不能把训练完成当成观察完成。操作与验收见[交接文档](docs/model-correctness-observation-acceptance.md)。观察不接入根级 `run`。

## 输出布局

```text
outputs/
├── datasets/limit_up/                 # history.csv、daily.csv、state.json
├── models/limit_up/
│   ├── current.json                   # 当前模型指针
│   ├── runs/<run_id>/                 # 不可变模型、元数据、验证与训练历史
│   ├── optimizations/<id>/report.json
│   └── cache/<dataset_fingerprint>/   # 外层 v2 与 strict_folds_v1
├── predictions/limit_up/              # YYYYMMDD_watchlist.csv
└── research/model_observations/<id>/  # 冻结副本、每日捕获、评估快照
```

这些是本地产物，不提交 Git。历史运行与当前模型可共存，不能从目录存在推断已晋级。

## 文档导航与检查

| 文档 | 职责 |
| --- | --- |
| [AGENTS.md](AGENTS.md) / [编码规范](docs/coding-standard.md) | 工作约定与开发规范 |
| [架构](docs/architecture.md) | 实际模块、依赖、CLI、数据库与文件生命周期 |
| [数据集与模型合同](docs/platform-dataset-model-development-plan.md) | 唯一第二阶段合同：股票池、64 特征、标签、指标与晋级 |
| [CPU 缓存实现](docs/platform-dataset-model-cpu-optimization-plan.md) | 当前缓存、旧方案替代关系、性能证据边界 |
| [模型验收与运行记录](docs/model-correctness-observation-acceptance.md) | 正确性矩阵、运行快照、人工长任务和观察 |
| [数据层验收](docs/data-layer-acceptance.md) | raw-only 回归与人工数据库验收 |
| [revision 4 优化背景](docs/lightgbm_limit_up_optimization.md) | 标签对齐背景，不另立开发合同 |
| [旧涨停实验](docs/archive/limit-up-experiment-history.md) / [共振策略失败](docs/archive/multi-factor-resonance-failure-lessons.md) | 历史归档，旧入口不恢复 |
| [9 月 9 日审计](docs/tmp-dataset-model-audit-20260909.md) / [9 月 11 日复盘](docs/tmp-optimization-review-20260911.md) | 临时研究快照，不替代当前状态 |
| [因子模块](src/mystery_quant/factors/README.md) | 技术特征实现与未来财务因子边界 |

功能修改的离线检查顺序：

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

测试使用合成数据、fake SDK 和临时文件，不代表真实供应商或盈利验证。纯文档修改检查 UTF-8 中文、链接、命令和源码一致性，不启动正式训练。未明确要求时不提交或推送 Git。
