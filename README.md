# mystery_quant

2026-10-30：[收益驱动小账户 V1](docs/research/capital-growth/README.md)真实compare因2 GiB内存上限暂停，已保存647/970个交易日（66.70%）、391个模型包，最后完整日为2022-08-31。本轮修复退出码误报，预算改为进程树6 GiB、数值缓存1 GiB，增加缓存、公共计算复用及显式运行时升级；验证与恢复命令见[暂停修复说明](docs/research/capital-growth/v1/runtime-upgrade-20261030.md)。2026-10-29[软件验收](docs/research/capital-growth/v1/acceptance-20261029.md)保留为历史记录，本轮功能变更需新全量pytest。真实compare尚未完成，经济决定、翻倍挑战和夜间实机运行未验收。

2026-10-28：[项目复盘与低波动 V1 小账户归因](docs/research/low-vol/v1/retrospective-20261028.md)已交付，含中文报告、机器汇总、明细和可重复脚本。真实约束为 5万—10万元、3—5只股票；成本敏感性与名单持续性尚不足以支持持续持仓候选，建议换方向，V1 保持结束，不启动连续组合。未新增产品命令或真实运行任务。

2026-10-23：[A 股低波动中期选股 V1](docs/research/low-vol/v1/development.md)已完成工程及真实保存产物验收：1038 项测试通过，48 月、3840 条事件核对通过。10bp 主方案费后事件均值 −0.12909%，月批次配对增益 +0.30745 个百分点；自身费后均值非正，V1 研究结束，不启动连续组合。详见[验收与停止决定](docs/research/low-vol/v1/acceptance-20261023.md)。以下命令保留用法，本轮无需重跑：

```powershell
.\scripts\low-vol-v1-probe.ps1 -PreflightOnly
.\scripts\low-vol-v1-probe.ps1
# 暂停或中断后使用同一 ResearchId
.\scripts\low-vol-v1-probe.ps1 -Resume
```

2026-10-22：[adaptive-short V2 开发书](docs/research/adaptive-short/v2/adaptive-short-v2-development.md)第一、二批已验收：公告链路删除，1016 项 pytest 通过，真实动态研究 48 月完成。10bp 主策略费后事件均值 −1.89654%，日期配对增益 −0.08891%，可评价范围不支持继续；当前版本研究结束，不启动连续组合。结果、范围与脚本见[代码交付与运行验收](docs/research/adaptive-short/v2/implementation-20261022.md)。以下带日期的 V1 记录保留历史语境，旧命令与终态不升级为 V2。


2026-10-21 内存接续验收：1261 项工程通过，310 份输入身份一致；38 月兼容通过，48/48 月已保存。新进程峰值约 826 MiB，来源内容复验完成 116/377 后时间触限；停止记录独立复核通过，累计约 119 分 7 秒。研究仍为 `budget_exceeded`，尚无完整经济结论；严格 probe 保持 `input_limited`。本任务不再恢复，无需重跑完整工程脚本。见[验收与下一步](docs/research/adaptive-short/v1/mechanism-memory-acceptance-20261021.md)。

2026-10-19 正文补证验收：1179 项完整工程验收通过，292 份输入身份匹配。固定八份 PDF 与文本均取得，目标条款及每份原件页图已审阅；新增 9 次 HTTP，累计 20 次，保存产物独立复核通过。仍缺其余 136 份正文、边界前事项及全类型完整性证据，研究保持 `input_limited`，四年 probe 未启动。详见[正文补证验收与可行性决定](docs/research/adaptive-short/v1/equity-body-acceptance-20261019.md)，本轮无需重复完整工程检查。

2026-10-18 审阅验收：1129 项完整工程验收通过，285 份输入与工作区一致；正式保存证据审阅及独立复核已完成。146 条索引全部可追溯，两份已知实施条款可核对，其余 144 条正文仍缺证。新增 HTTP/PDF 为零，研究保持 `input_limited`，四年 probe 未启动。结果与逐公告补证清单见[审阅验收](docs/research/adaptive-short/v1/equity-coverage-review-acceptance-20261018.md)，无需重复本轮完整检查。

2026-10-18 后续：[网络核查与窗口采集恢复](docs/research/adaptive-short/v1/equity-public-coverage-recovery-20261018.md)已完成。新 ID 取回长安 80 条、江化微 66 条，共 6 页 146 条索引，两份目标均匹配；含旧失败与诊断累计 11 次调用，未改源码，无需重复完整测试。仍缺全类型权益覆盖，四年 probe 未启动；下一步见[有限窗口证据审阅任务书](docs/research/adaptive-short/v1/equity-coverage-review-development-20261018.md)。

2026-10-18：[公开公告覆盖验收与停止记录](docs/research/adaptive-short/v1/equity-public-coverage-acceptance-20261018.md)。1092 项完整工程验收及 278 份输入身份已核验；正式窗口采集在长安第一页两次网络传输失败后停止，江化微未请求。累计 4 次调用、有效窗口页为 0，保持 `input_limited`，四年 probe 未启动；本轮无需再跑验收命令。

文档按主题分类，统一入口见[文档导航](docs/README.md)。

2026-10-15 后续：[公开公告覆盖交接](docs/research/adaptive-short/v1/equity-public-coverage-implementation-20261015.md)已交付 HTTP 错误识别修复、固定两股公开索引采集及 probe 覆盖包读取。当前凭据 anns_d 为 HTTP 403，取消其必需依赖；巨潮两份目标公告已真实匹配，正式窗口采集及完整工程验收待执行，四年 probe 未启动。

2026-10-15 早先：[有限窗口权益来源核查](docs/research/adaptive-short/v1/equity-coverage-feasibility-20261015.md)保存首次零行零列响应并停止当时开发。后续复测识别出 HTTP 403，现已由上述公开公告任务替代；旧原件保留，四年 probe 未启动。

2026-10-13：[adaptive-short V1](docs/research/adaptive-short/v1/README.md)首轮最小 probe 已实现：输入预检、冻结信号、独立开盘事件、历史费用、固定对照、月块恢复和停止报告。完整工程验收 960 项通过并核验；新 ID 真实预检正常完成，因权益覆盖证据不足停止为 `input_limited`，四年 probe 未启动。实际证据见[开发交付与作业交接](docs/research/adaptive-short/v1/adaptive-short-v1-implementation-20261013.md)，暂无新版历史收益结论；连续账户在取得继续证据后开发。

2026-10-14：[权益小样本验收](docs/research/adaptive-short/v1/equity-input-acceptance-20261014.md)完成：997 项完整工程验收通过并核验；四股 Tushare 分红查询均成功，共 236 行、67 个已知事件，四个旧事件全部匹配。合并后 70 个已知事件、clear=0，新 ID 接入预检正常完成，仍为 `input_limited`，四年 probe 未启动。证据仅写 outputs；覆盖与现金/股份结算缺口仍需后续工作。

2026-10-14 后续：[两例权益结算验收](docs/research/adaptive-short/v1/equity-settlement-acceptance-20261014.md)完成：1048 项完整工程验收通过并核验；保存来源与合成持仓共 24 行账本通过独立复核，现金/股份及日程一致。税款扣收缺证保留负债，研究仍为 input_limited；本阶段没有实际结算或策略收益结论。

2026-10-06：surge V2标签口径一致性修订已实现，86项计算测试通过；标准全套检查已完成并验收，789项测试通过。规则、脚本命令及旧研究身份边界见[标签一致性修订](docs/research/surge/v2/surge-v2-label-consistency-20261006.md)。

2026-10-06后续：登记资格纯诊断已实现，24项反例及212条保存记录核验通过；本轮标准全套检查已于2026-10-07验收：854项测试通过、四阶段退出码0。当前状态、结果和交接入口见[诊断合同](docs/research/surge/precision/surge-equity-eligibility-contract-20261006.md)。

2026-10-07：用户确认的微小因子精度政策已作为显式执行接口实现；真实V2入口继续采用严格默认。固定容差、事件优先、累计漂移与长任务交接见[新执行合同](docs/research/surge/precision/surge-factor-precision-contract-20261007.md)。本轮标准全套检查已验收：889项pytest通过，四阶段退出码0；当时新政策真实回测尚未运行。 新研究合同及各阶段继承已接入，新编排900项全套检查已通过，2026-10-08真实audit保存产物验收通过（523个文件，覆盖gaps_recorded），2026-10-09真实build保存产物验收通过，2026-10-10真实study保存产物验收通过，无候选；正式study复核于10月10日通过，freeze于10月12日发布no_candidate / insufficient_evidence，本轮已停止，见[独立研究合同](docs/research/surge/precision/surge-precision-research-contract-20261007.md)。

独立 V3 研究目前提供 `mystery-quant swing v3 plan --generation ID --cutoff YYYY-MM-DD`、`mystery-quant swing v3 diagnose --plan PLAN.json --research-run PATH`、`mystery-quant swing v3 prepare --plan PLAN.json` 和 `mystery-quant swing v3 pilot --plan PLAN.json`。计划绑定已有 generation 的观测市场日历；诊断核对规则账户现金及费用，未取得匹配的价格路径证据时标记缺失；prepare 按市场日制作gzip窄月度侧表；pilot 只执行首折拟合、两段校准和账户预算检查，不自动执行后两折。首折真实运行在校准B因入场不足停止，评价段及后两折未执行，详见[首折证据归档](docs/archive/swing-v3-first-fold-insufficient-evidence-20260925.md)与[V3 历史开发合同](docs/archive/mystery_quant_v3_development.md)。

非商用个人 A 股研究平台，使用 Tushare、DuckDB、CSV 和 LightGBM。数据库同步、数据集构建、模型训练与预测，以及独立冻结排序观察已经实现；`short_swing_v1` 的 P0/P1 基础和 P2 独立规则 build/research/predict 入口已实现。后续 Round2 独立模型研究已有固定配方训练和校准记录，均未通过研究门槛；日常 profile 和自动交易仍暂缓。`reso` 研究模块提供显式钉钉通知，但不属于日常自动策略。结果与证据边界见[实验归档](docs/archive/experiment-consolidation-20260924.md)。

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
| adaptive-short V2 | 保存产物复核、复权代理动态事件、两成本与可恢复暂停已验收；动态结果不支持继续，结束此版本研究 |
| `short_swing_v1` P2 | 规则数据集、规则选择、固定随机对照、独立研究和规则预测；不接入 `run` |

截至 2026-09-11 文档核对，当前模型为 `20260911T053240446671Z-1203733a8c44`，已完成新训练语义的普通训练。数据集已增量更新；预测通过合同与历史前缀检查接受合法追加，不要求数据指纹永远与训练时相同。快照和指标集中记录在[模型验收与运行记录](docs/platform/model-correctness-observation-acceptance.md)，后续以实际状态文件和运行元数据为准。

score 是当日截面排序分数，不是涨停概率。命中率、历史开盘过滤不等于成交或盈利证据；外层 60 日参与早停与研究观察，不是独立测试集。

## 安装与配置

更换电脑前请先按[迁移清单](docs/guides/portable-setup.md)处理未提交改动、活动库、凭据和被 Git 忽略的模型/研究产物；此前实验的失败结论及本机清理范围见[实验归档](docs/archive/experiment-consolidation-20260924.md)。

需要 Python 3.11+ 和 uv。在项目根目录执行：

```powershell
uv sync --extra dev
```

参考 `.env.example` 创建根目录 `.env` 并填写凭据。密钥不进入 YAML、日志、测试、报告或 Git。非敏感默认值见 [settings.yaml](config/settings.yaml)，配置实现见 [config.py](src/mystery_quant/config.py)。优先级为构造参数、`MQ_` 环境变量、根目录 `.env`、YAML、secret-file 配置、字段默认值；相对路径按项目根目录解析。

| 配置 | 默认值或作用 |
| --- | --- |
| `platform_modules.database/dataset/model` | 根命令 `run` 的三个阶段；每项用中文 `name` 标识、`enabled: true/false` 控制执行，默认全开 |
| `db_path` | `data/market.duckdb` |
| `backup_dir` | 用户目录下 `mystery_quant_backups`；可用 `MQ_BACKUP_DIR` 指定项目外目录 |
| `dataset_output_dir` / `dataset_batch_size` | `outputs/datasets` / 20 个信号日 |
| `model_output_dir` | `outputs/models` |
| `prediction_output_dir` | `outputs/predictions` |
| `research_output_dir` | `outputs/research` |
| `adaptive_short.*` | 两小时/1 GiB 告警，当前 RSS 2 GiB/磁盘余量 2 GiB 暂停；仅资源控制 |
| `swing.*` | `short_swing_v1` 的严格嵌套配置；默认关闭，仅供独立 P2 规则命令使用 |
| `initial_backfill_date` / `final_backfill_date` | 2016-01-01 / 空值时自动解析目标日 |
| `request_interval_seconds` | 0.5 秒；`stk_factor_pro` 实际不低于 2 秒 |
| `request_timeout_seconds` / `max_retries` | 30 秒 / 3 |

## 每日平台入口

```powershell
uv run --no-sync mystery-quant run
```

由 Windows 任务计划或 cron 在供应商数据发布后调用一次；仓库没有常驻调度器。支持 `--request-interval` 和 `--preflight/--no-preflight`，默认预检。

流程为数据库 → CSV → 模型，上游失败停止下游：

在 `config/settings.yaml` 修改 `platform_modules` 下对应模块的 `enabled` 即可跳过该阶段；`name` 仅用于辨认，不影响执行。关闭数据库后，模型目标日优先采用本次生成的数据集最新行情日；若未生成数据集，则采用 `final_backfill_date` 或运行日。关闭数据集仍运行模型时，模型读取已有 CSV，缺少所需数据或权重会按现有规则报错。`swing`、`swing v3`、`research`、`reso` 等独立研究命令不受这些开关控制，也不会被 `run` 自动触发。

- 无活动库，或合法空库且无可复用状态：临时库全量同步、校验后原子安装；非法 schema 非破坏性失败。
- 已有可复用状态：通过交易日历和成功分区观测补缺，不反复请求已确认空分区。
- 模型阶段：目标数据日等于北京时间运行日时只预测；否则普通训练或按相同训练身份跳过。没有兼容权重时预测明确失败，平台不自动优化。

自动数据可用日按北京时间与 SSE 日历解析：交易日严格晚于 `20:00:00` 才使用当天，恰好 20 点或之前用上一交易日；周末、节假日用最近交易日。显式结束日/配置结束日优先。因此交易日 20 点前执行根命令也可能进入训练分支。独立 `model train` 是显式训练操作。

## 独立命令

adaptive-short 当前使用 V2。先按[交付页](docs/research/adaptive-short/v2/implementation-20261022.md)接续已有工程检查，再由用户手动运行四年动态研究：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-v2-probe.ps1
# 暂停或人工中断后才接续；已完成目录拒绝覆盖
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-v2-probe.ps1 -Resume
```

可选预检追加 `-PreflightOnly`；无公告输入可运行，收益为负也正常输出报告。`research adaptive-short review-saved --source-run <旧任务目录> --research-id <新ID>` 仅复核保存文件，不连接数据库或供应商。旧公告命令和 `--equity-*` 参数已删除，V1 手动任务已退休；历史原件见[研究索引](docs/research/adaptive-short/README.md)。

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
| `swing build --start-date <DATE> --end-date <DATE> [--fresh]` | 只读 raw，生成独立规则特征/标签 generation，失败保留旧指针 |
| `swing research --start-date <DATE> --end-date <DATE> --suite core` | 运行规则和 200 个固定随机控制账户研究，不训练、不晋级 |
| `swing predict --asof <DATE> --selector rule --mode research` | 从兼容 generation 生成历史规则候选；输出仅供人工复核 |

缓存格式升级不要求 `dataset build --fresh`。研究拒绝是正常结果，不是要求立即重跑或放宽门槛。数据库操作的参数与恢复边界见[架构](docs/architecture.md)和[数据层验收](docs/platform/data-layer-acceptance.md)。

## 冻结排序观察

```powershell
uv run --no-sync mystery-quant model observe freeze
uv run --no-sync mystery-quant model observe capture --observation-id <ID>
uv run --no-sync mystery-quant model observe evaluate --observation-id <ID>
```

`<ID>` 替换为真实观察 ID。选定模型后冻结一次；已有观察时继续使用其 ID。捕获须在冻结日之后、北京时间当天 15:00 至自然日结束前完成，且 daily 属于当天；命令不会同步数据。重复调用不覆盖，错过日期不能回填。评估只匹配后来标签与已保存排名，不重新预测历史。

窗口固定为冻结日后首 60 个数据集可用标签信号日，缺失捕获不延长窗口。完整 60 日配对观察才给最终研究判断。当前已有冻结记录，但尚无捕获样本，不能把训练完成当成观察完成。操作与验收见[交接文档](docs/platform/model-correctness-observation-acceptance.md)。观察不接入根级 `run`。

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
├── research/model_observations/<id>/  # 冻结副本、每日捕获、评估快照
└── short_swing/                       # P2 generation、research 和 prediction 产物
```

这些是本地产物，不提交 Git。P1 账户只返回内存结果，不新增输出目录；历史运行与当前模型可共存，不能从目录存在推断已晋级。

## 文档导航与检查

| 文档 | 职责 |
| --- | --- |
| [AGENTS.md](AGENTS.md) / [编码规范](docs/coding-standard.md) | 工作约定与开发规范 |
| [架构](docs/architecture.md) | 实际模块、依赖、CLI、数据库与文件生命周期 |
| [数据集与模型合同](docs/platform/platform-dataset-model-development-plan.md) | 唯一第二阶段合同：股票池、64 特征、标签、指标与晋级 |
| [CPU 缓存实现](docs/platform/platform-dataset-model-cpu-optimization-plan.md) | 当前缓存、旧方案替代关系、性能证据边界 |
| [模型验收与运行记录](docs/platform/model-correctness-observation-acceptance.md) | 正确性矩阵、运行快照、人工长任务和观察 |
| [数据层验收](docs/platform/data-layer-acceptance.md) | raw-only 回归与人工数据库验收 |
| [short_swing_v1 历史合同](docs/archive/mystery_quant_02_development_contract.md) | P0/P1 基础、P2 规则入口的历史政策；不是新研究授权 |
| [revision 4 优化背景](docs/archive/lightgbm_limit_up_optimization.md) | 历史标签对齐背景，不另立开发合同 |
| [实验知识索引](docs/archive/README.md) | 失败证据、停止点与各代历史方案；不恢复旧入口 |
| [因子模块](src/mystery_quant/factors/README.md) | 技术特征实现与未来财务因子边界 |

功能修改的离线检查顺序：

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

测试使用合成数据、fake SDK 和临时文件，不代表真实供应商或盈利验证。纯文档修改检查 UTF-8 中文、链接、命令和源码一致性，不启动正式训练。未明确要求时不提交或推送 Git。

## short_swing_v1 P2 规则入口

P2 在 P0/P1 基础上增加 `swing build`、`swing research` 和 `swing predict`。数据集工作流通过 repository 读取 raw，按固定合同生成特征、标签、日历和状态；规则研究通过公共 typed-event 账户执行规则及 200 个固定随机控制；规则预测只生成历史研究候选和人工复核文件。

P2 仍不实现模型训练/预测、模型晋级、日常 profile、通知、自动交易或根级 `run` 接入，也不代表策略有效、真实成交或稳定盈利。公司行动只记录经济等价单位代理，不伪造分红、税费或实际可卖股数；末端未平仓保留陈旧估值和减值压力状态。现有 `research short-holding` 是另一条 CSV 事件研究合同，不与本入口混用。

## 短持有事件研究

流程1—5已实现并完成小样本验收：新增 `research short-holding-export` 从 repository 分批导出冻结研究输入，`research short-holding-evaluate` 验证输入身份后写入独立运行目录。冻结股票池、阶段、门槛、验收证据和全历史长任务命令见 [短持有历史开发记录](docs/archive/short-holding-research-development.md)；全历史拒绝结果见[实验知识索引](docs/archive/README.md)。下述直接CSV命令仍保留用于自备输入。

`research short-holding` 已实现独立 CSV 研究：T日收盘固定 Top10，前5为买入候选、后5为观察候选，分别统计且不替补。主期限为 T+1 开盘至 T+3 收盘，辅助期限为 T+2/T+4 收盘。三个期限独立报告，不事后选最佳期限。

```powershell
# 使用给定的时点有效评分
uv run --no-sync mystery-quant research short-holding scores.csv prices.csv --score score
# 使用三条固定规则与随机参考；periods.csv 必须是事先明确的研究区间
uv run --no-sync mystery-quant research short-holding factors.csv prices.csv --rules --periods-csv periods.csv
```

输入合同：

- 评分 CSV：`signal_date,ts_code,score`。`--rules` 改用 `turnover_rate_free,limit_up_count_10d`，分别降序排序及按当日平均秩百分位等权组合，另报告固定种子的随机参考；缺失因子排最后。同分按股票代码升序，不足十只保留实际数量。评分/因子必须在信号日收盘时已知。
- 行情 CSV：`trade_date,ts_code,open,close,adj_factor,up_limit,down_limit,is_full_day_suspended`。日期支持 `YYYY-MM-DD` 与 `YYYYMMDD`，日期/股票键须唯一。价格和复权因子使用供应商同一口径；不自行把缺失复权因子填为1。
- `is_full_day_suspended` 为 `true/false` 或 `1/0`，未知留空。只有确认事件源覆盖后才可填 false；没有停牌行不能直接当作无停牌，盘中停牌也不能等同全天停牌。缺少这些非键字段仍可运行，但相应收益保留未知。
- 行情日期的全市场并集用作市场交易日轴，须覆盖信号日至最晚退出日。个股缺行情不顺延日期；整个市场缺一天无法从 CSV 自动识别。不要只提供入选股票自身的稀疏行情。
- 可选区间 CSV：`period,start_date,end_date`，命名唯一、日期范围不重叠且首尾包含。三个期限共同按 T+4 退出日隔离跨界或出口未知事件，单独输出 `excluded.csv`。不提供时只作未划分样本的描述统计，不声称独立历史核验。repository 导出入口已采用冻结历史池、阶段和继续门槛；本机另有 2026-09-15 历史事件评估，其最终段下界未达到继续条件，详见[实验归档](docs/archive/experiment-consolidation-20260924.md)。

执行与成本口径：

- 买入全天停牌或开盘不低于涨停价，记为未买入；缺开盘、涨停价或全天停牌覆盖，记为执行未知。退出全天停牌或收盘不高于跌停价，记为受阻；不延期、不删除。
- 可比价格比 `G = exit_close × exit_adj_factor / (buy_open × buy_adj_factor)`。`--cost-rate` 默认0.003，表示约30bp双边总摩擦；每边综合费用 `c=cost_rate/3`、滑点 `s=cost_rate/6`，收益为 `G×(1-s)×(1-c)/((1+s)×(1+c))-1`。
- 固定报告约10bp、30bp默认基准、50bp摩擦，并报告买价高于开盘0.25%及0.5%的压力情景；若显式覆盖基准成本，则用该值替代基准情景。这些是研究假设，不代表实际税费。
- 完成收益与受阻账面收益分开保存。胜率以完成事件为分母；同时报告将所有未完成推荐视为未命中的保守胜率、未完成数量、尾部损失和盈亏比。

默认输出位于配置 `research_output_dir/short_holding/`，可用 `--output outputs/research/example` 指定：`selected.csv`、三个 `trades_*d.csv`、`summary.json`、`groups.csv`、`uncertainty.json`、`parameters.json`、`excluded.csv`。分组包含前5、后5、Top10、板块、年度、信号日及显式阶段；规则模式为主期限前5对随机参考提供固定种子、5交易日移动区块的双侧95%区间，不将股票事件当独立样本。没有足够配对日期时明确标记不足，不自动给出继续/晋级结论。重复运行替换同名报告。

这是理想化单笔事件研究，非真实成交记录；人工买入/放弃及成交价应另行记录，不回写机械规则成绩。日线不能复原9:30—10:00路径，复权因子代理不等于现金分红账本；该 CSV 研究仍不输出组合净值、年化或组合回撤，组合账户基础由独立的 P1 typed-event 模块提供，二者不互换结果。现有 `evaluate_open_to_close` 仅保留为不含执行证据的基础价格函数，CLI 使用完整事件研究路径。

## surge_peer_v1 只读复现

任务 4–5 的长时间复现须显式运行，当前负诊断与 `recommendation_ready=false` 不变。在仓库根目录使用同一个新 `run_id` 分别执行原审计脚本和工程修订；活动库只读，输出位于 `outputs/surge_peer_v1/<run_id>/original/` 与 `revision/`，已有同名模式目录不会覆盖。详细合同见[开发书](docs/archive/surge-v1/surge-peer-v1-development.md)。

```powershell
$env:UV_PROJECT_ENVIRONMENT = (Resolve-Path .venv).Path
$env:PYTHONPATH = "src"
$runId = "review-contract-" + (Get-Date -Format "yyyyMMdd-HHmmss")
$runId
uv run --no-sync python -m mystery_quant.research.surge_replay --mode original --run-id $runId
if ($LASTEXITCODE -ne 0) { throw '原样复现失败' }
uv run --no-sync python -m mystery_quant.research.surge_replay --mode revision --run-id $runId
if ($LASTEXITCODE -ne 0) { throw '工程修订复现失败' }
$runId
```

原样模式保存冻结脚本哈希、数据库文件哈希和两份原始控制台日志；工程修订模式按月保存来源身份、特征、规则候选、双场景事件、校准及测试期预测。两者证据层级不同，不能仅凭同名收益字段直接覆盖原诊断。运行完成后检查各模式 `manifest.json` 的 `execution_status`，并保留全部输出供人工验收；不发布模型权重或候选推荐。

对已经完成且同时含 `original/`、`revision/` 的 run，可单独生成一次离线对账报告。沿用上面的项目环境与 `PYTHONPATH`，将 `$runId` 设为尚无 `report/` 的既有运行身份：

```powershell
uv run --no-sync python -m mystery_quant.research.surge_reporting --run-dir (Join-Path 'outputs/surge_peer_v1' $runId)
```

报告写入该 run 的 `report/metrics.json`、`report/audit.md` 和 `report/manifest.json`，会校验所消费文件的哈希及状态计数，不覆盖已有目录。原样脚本未保存逐笔原型行，所以报告只提供汇总层差异，不生成逐键 `correction_diff.csv.gz`；运行报告不会重新读取活动库、训练模型或改变停止决定。

已完成运行可另行生成 D1/D2 只读诊断；必须给出新的诊断 ID，已有目录不覆盖。下例读取已保存的修复后运行，正式诊断和 D3 决策见[诊断决策](docs/archive/surge-v1/surge-peer-v1-diagnostic-decision.md)：

```powershell
uv run --no-sync python -m mystery_quant.research.surge_reporting --run-dir outputs/surge_peer_v1/status-fix-20260928-194626 --diagnostic-run-id my-diagnostic-id
```

诊断只读保存的派生 CSV/JSON，并在 `outputs/surge_peer_v1/diagnostics/<diagnostic_run_id>/` 写入状态、成本、标签、校准和分层表及 `metrics.json`、`audit.md`、`manifest.json`。结果为探索性日线代理证据；`continue_full_build=false`、`recommendation_ready=false`，不启动账户或推荐。

报告和诊断入口使用 `tqdm` 显示来源校验、分月读取、模型对账、汇总和发布进度，Loguru 记录阶段耗时、完成路径及失败阶段/异常类型。可选 `--log-file` 仅接受仓库 `outputs/` 下的路径，独占创建，已有日志拒绝覆盖。报告与诊断均先在临时目录写完后发布；失败或 Ctrl+C 会关闭进度条和日志，分别返回退出码 1 或 130。进度按完成的阶段和月份更新，不代表单个文件内部的字节进度。

工程收尾的标准离线检查和可控小样本作业由开发代理执行；预计超过 10 分钟或无法可靠估计耗时的大规模产物处理由用户手动运行。以下命令用于手动重新诊断保存产物，使用唯一 ID 和独立日志文件，不启动真实构建、训练或复现：

```powershell
$diagnosticId = 'engineering-review-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
$diagnosticLog = Join-Path 'outputs/surge_peer_v1/logs' ($diagnosticId + '.log')
uv run --no-sync python -m mystery_quant.research.surge_reporting --run-dir outputs/surge_peer_v1/status-fix-20260928-194626 --diagnostic-run-id $diagnosticId --log-file $diagnosticLog
if ($LASTEXITCODE -ne 0) { throw "诊断失败，退出码 $LASTEXITCODE；请检查 $diagnosticLog" }
```

本轮工程收尾保留 D3 结束当前研究的决定；上述命令只生成新的探索性工程产物，不替换历史正式诊断。

2026-09-30 用户手动诊断 `engineering-review-20260930-221555-2e51671b` 已完成，耗时 19.28 秒；工程复核通过，11 张诊断表与历史正式结果一致。开发、离线验收、手动诊断及复核均已完成，详细记录和本地验证原件索引见[路线图第 6 节](docs/archive/surge-v1/surge-peer-v1-next-development.md#6-2026-09-30-工程收尾)。账户与推荐继续冻结。


## surge_peer_v2 审计、研究、复核与冻结（V2-1 至 V2-6）

已实现独立 `research surge-v2 audit`、`build`、`study`、`review --scope study`、`freeze`、`final` 和 `review --scope final`。audit 保存历史逐股质量、精确快照名称、来源内容 SHA-256 与可恢复检查点；build 生成固定 24 列特征、24 组候选、独立事件标签及日期切分；study 编排 24 组规则账户与条件双输出模型，保存排序和建议候选身份。真实阶段逐一手动运行并复核。研究不加入日常 `run`；study 与 final 只读复核均已实现，工程完成不表示真实研究已通过。参数与停止边界见[开发合同](docs/research/surge/v2/surge-peer-v2-development.md)。

2026-10-05：研究 `surge-v2-20261003-095226-644c0491` 的真实 audit/build/study 已完成，864 个规则账户任务齐全；22 个配方缺证、2 个年度门槛失败，三个机制模型按合同跳过。正式 study 复核已通过，freeze 已发布 no_candidate / insufficient_evidence 停止结果，最终半年尚未运行。完整进度、归因及停止结果见[本轮验收](docs/research/surge/v2/surge-peer-v2-acceptance-20261005.md)。

2026-10-06：停止后的13组权益证据已完成首轮分级，定点因子复取命令已准备，由用户运行后另行验收。当前收益快照、证据缺口与运行边界见[权益后续诊断](docs/research/surge/v2/surge-peer-v2-equity-followup-20261006.md)。

全历史审计属于手动长任务。在仓库根目录 PowerShell 执行以下命令，保留输出的研究 ID 和日志路径供复核：

```powershell
$ErrorActionPreference = 'Stop'
$researchId = 'surge-v2-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$runDir = Join-Path 'outputs/surge_peer_v2' $researchId
$logDir = Join-Path $runDir 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logPath = Join-Path $logDir ('audit-' + [guid]::NewGuid().ToString('N') + '.log')
Write-Host ('research_id=' + $researchId + ' log=' + $logPath)
uv run --no-sync mystery-quant research surge-v2 audit --research-id $researchId --cutoff 2026-09-10 --log-file $logPath
$auditExitCode = $LASTEXITCODE
Write-Host ('audit exit_code=' + $auditExitCode + ' log=' + $logPath)
if ($auditExitCode -ne 0) { throw ('audit 失败或中断，exit_code=' + $auditExitCode) }
$auditManifest = Get-Content -LiteralPath (Join-Path $runDir 'audit/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('execution_status=' + $auditManifest.execution_status + ' coverage_status=' + $auditManifest.coverage_status + ' research_verdict=' + $auditManifest.research_verdict)
```

只有未完成 audit 才使用 `--resume`，沿用原 `$researchId`，生成新的 `$logPath`；已完成目录和已有日志拒绝覆盖。默认显示 tqdm，Loguru 记录源读取、月份完成、来源身份、耗时和脱敏错误；`--no-progress` 只关闭进度条。退出码为完成 0、工程错误 1、参数/身份冲突 2、中断 130。

产物位于 `outputs/surge_peer_v2/<research_id>/audit/`：contract、manifest、calendar、source_summary、source_hashes、coverage、disclosures 及 months 下 quality/coverage/funnel。`coverage_status=gaps_recorded` 表示缺口仍需复核；`research_verdict=pending` 和 `recommendation_ready=false`，不表示策略通过。来源根哈希仅覆盖消费字段和分区观测，不是活动库全文件哈希。中断半块留在 `.work/`，不会发布为完成结果。

V2-1 开发交付时的离线验收使用 fake/合成数据和临时库；当前真实 audit 已完成，覆盖状态为 `gaps_recorded`，来源与业务复核进度见[本轮验收](docs/research/surge/v2/surge-peer-v2-acceptance-20261005.md)。离线结果与真实结果分别记录。

audit 完成后先复核 manifest、coverage、disclosures 和来源身份，再手动执行 build。沿用上述研究 ID；如果重新打开 PowerShell，先恢复 `$researchId`、`$runDir` 和 `$logDir`。不要将以下命令自动接在 audit 后面：

```powershell
$auditManifest = Get-Content -LiteralPath (Join-Path $runDir 'audit/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($auditManifest.execution_status -cne 'completed' -or $auditManifest.research_id -cne $researchId) { throw 'audit 身份或完成状态不匹配' }
$buildLog = Join-Path $logDir ('build-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 build --research-id $researchId --log-file $buildLog
$buildExitCode = $LASTEXITCODE
Write-Host ('build exit_code=' + $buildExitCode + ' log=' + $buildLog)
if ($buildExitCode -ne 0) { throw ('build 失败或中断，exit_code=' + $buildExitCode) }
$buildManifest = Get-Content -LiteralPath (Join-Path $runDir 'build/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('execution_status=' + $buildManifest.execution_status + ' raw_read_cutoff=' + $buildManifest.raw_read_cutoff + ' research_verdict=' + $buildManifest.research_verdict)
```

build 只读取至 `2026-03-10`，最终段仅保存日历切分元数据。产物为 `build/manifest.json`、`splits.csv`，以及 `months/<月份>/features.csv.gz`、`quality.csv.gz`、`candidates.csv.gz`、`execution.csv.gz`、`events.csv.gz`。候选表保留空队列和排序未知原因，事件净收益未知为空。独立事件预算一万元，不能把事件均值当成共享账户收益。

纯计算账户入口 `backtest.surge_v2_account.run_surge_v2_account` 显式接受 v2 限制，返回订单、成交、现金、持仓与 NAV；匹配和区块统计入口在 `research.surge_v2_statistics`。study 分别启动八个年度与补充段账户，重放 10/25bp、止损优先/目标优先场景，保留未知路径和期末持仓；账户标签按实际成交门槛计算。

build 中断后沿用原 ID，另建独占日志，并加 `--resume`；恢复校验父 audit、合同、build 自身代码、日历、研究来源和完整块。账户状态保存现金、持仓、订单、峰值、暂停状态、日历索引、隔夜预算及内容校验值。新增 build 代码不会因为 audit 的旧代码身份不同而强制重做 audit；来源/父产物改变则停止。audit 保存三月研究前缀摘要，使 build 无须读取最终 raw 来验证来源。

build 完成后先复核 manifest、splits、候选、删失标签和来源身份，再手动 study。沿用原 ID，在复核完成前不要自动接续运行：

```powershell
$buildManifest = Get-Content -LiteralPath (Join-Path $runDir 'build/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($buildManifest.execution_status -cne 'completed' -or $buildManifest.research_id -cne $researchId -or $buildManifest.raw_read_cutoff -cne '2026-03-10') { throw 'build 身份或研究截止不匹配' }
$studyLog = Join-Path $logDir ('study-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 study --research-id $researchId --log-file $studyLog
$studyExitCode = $LASTEXITCODE
Write-Host ('study exit_code=' + $studyExitCode + ' log=' + $studyLog)
if ($studyExitCode -ne 0) { throw ('study 失败或中断，exit_code=' + $studyExitCode) }
$selection = Get-Content -LiteralPath (Join-Path $runDir 'study/selection.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('proposed_status=' + $selection.proposed_candidate.status + ' research_verdict=' + $selection.research_verdict)
```

study 输出试验账本、规则/模型汇总、selection.json 和各任务账户、控制、统计、权重及校准。模型仅在机制规则合格后训练，固定 120 轮和最低样本；全部合格候选参与拟合，辅助特征 NaN 原样保留。模型未满足替代条件则保留规则；建议身份尚未正式冻结，`research_verdict=pending`、`recommendation_ready=false`。

study 中断后新建独占日志，沿用 ID 并加 `--resume`。完整账户日和控制任务可恢复；未完成 fit 从第一轮重做，完整双权重经哈希验证后才跳过。新增 study 代码不要求重做历史父阶段；来源、父产物或 study 自身代码变化会停止。另开 PowerShell 可用 `Get-Content -LiteralPath $studyLog -Tail 30 -Wait` 监控日志；日志含阶段、任务、来源身份与耗时，Ctrl+C 只停止该监控窗口。退出码继续使用 0/1/2/130。

study 完成后手动执行只读复核；它核验父链、来源、任务完整性、账本、匹配统计、模型参数与选择，不训练或重放账户。工程复核通过仍不代表策略通过：

```powershell
$reviewLog = Join-Path $logDir ('review-study-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 review --research-id $researchId --scope study --log-file $reviewLog
$reviewExitCode = $LASTEXITCODE
Write-Host ('review exit_code=' + $reviewExitCode + ' log=' + $reviewLog)
if ($reviewExitCode -ne 0) { throw ('study 复核失败，exit_code=' + $reviewExitCode) }
$verification = Get-Content -LiteralPath (Join-Path $runDir 'review/study/verification.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $verification.verification_passed) { throw '工程复核未通过，停止冻结' }
```

复核通过后再手动 freeze。模型使用唯一 final_fit 切分重拟合双权重；仅消费研究派生表和截至 2026-03-10 已知的联合标签：

```powershell
$freezeLog = Join-Path $logDir ('freeze-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 freeze --research-id $researchId --log-file $freezeLog
$freezeExitCode = $LASTEXITCODE
Write-Host ('freeze exit_code=' + $freezeExitCode + ' log=' + $freezeLog)
if ($freezeExitCode -ne 0) { throw ('freeze 失败或中断，exit_code=' + $freezeExitCode) }
$freezeManifest = Get-Content -LiteralPath (Join-Path $runDir 'freeze/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('freeze_status=' + $freezeManifest.freeze_status + ' frozen_sha256=' + $freezeManifest.frozen_recipe_sha256)
if ($freezeManifest.freeze_status -eq 'no_candidate') { Write-Host '本轮停止，不调整参数或切换候选' }
```

review 输出 manifest、verification 和 audit.md；freeze 输出 manifest、decision、选择审计，成功时另有冻结配方及必要双权重。模型最终拟合不足登记 no_candidate，不退回规则。两阶段不支持 `--resume`；中断保留独立诊断临时目录，下次从头尝试并新建日志，已有完成目录拒绝覆盖。当前拒绝 `--scope final`。退出码 0 表示工程完成，包括有效 no_candidate；工程复核失败为 1，参数/身份冲突为 2，中断为 130。研究 pending，推荐 false。在另一窗口用 `Get-Content -LiteralPath $reviewLog -Tail 30 -Wait` 或 `$freezeLog` 监控。

真实前置阶段完成并复核且 freeze_status=frozen 后，手动运行唯一配方的最终半年回测。此命令首次生成和消费最终段特征、候选、模型预测及收益，不训练或更换候选：

```powershell
$freezeManifest = Get-Content -LiteralPath (Join-Path $runDir 'freeze/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($freezeManifest.freeze_status -cne 'frozen') { throw '没有唯一冻结配方，本轮停止' }
$frozenSha = (Get-FileHash -LiteralPath (Join-Path $runDir 'freeze/frozen_recipe.json') -Algorithm SHA256).Hash.ToLowerInvariant()
if ($frozenSha -cne $freezeManifest.frozen_recipe_sha256) { throw '冻结 SHA 不匹配' }
$finalLog = Join-Path $logDir ('final-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 final --research-id $researchId --frozen-sha256 $frozenSha --log-file $finalLog
$finalExitCode = $LASTEXITCODE
Write-Host ('final exit_code=' + $finalExitCode + ' log=' + $finalLog)
if ($finalExitCode -ne 0) { throw ('final 失败或中断，exit_code=' + $finalExitCode) }
$finalMetrics = Get-Content -LiteralPath (Join-Path $runDir 'final/metrics.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('research_verdict=' + $finalMetrics.research_verdict + ' recommendation_ready=' + $finalMetrics.recommendation_ready)
```

final 保存 03-11 至 09-10 的逐月派生表及四个独立账户场景（10/25bp × 两种触价顺序），metrics 中分别报告收益、回撤、已解决交易/日期/命中分母、匹配不利区间和联合结论。03-12 为首个买入机会，不承接研究持仓；09-04 之后不完整标签保持删失，期末不强制清仓。缺口可能影响结论时登记 insufficient_evidence，只有全部门槛满足且敏感性不反转才为 historical_proxy_passed；推荐始终 false。退出码 0 表示工程完成，也包括 research_rejected / insufficient_evidence，必须查看 metrics。

中断后保留原 ID、冻结 SHA，另建独占日志并加 `--resume`。来源、父链、权重、代码、日历或检查点变化会停止；完整账户日、控制任务和月块可恢复，半块不计完成。已完成 final 拒绝覆盖，不换配方重试。另开窗口使用 `Get-Content -LiteralPath $finalLog -Tail 30 -Wait` 监控。final 完成后执行下方只读复核，原 final 产物与冻结权重保持原件。

最后执行最终只读复核。它核验完整来源链、四场景账本、实际标签、匹配统计和联合结论，不训练、预测或重放账户。全文件哈希与来源核验耗时可能超过十分钟，真实作业由用户手动运行：

```powershell
$reviewFinalLog = Join-Path $logDir ('review-final-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 review --research-id $researchId --scope final --log-file $reviewFinalLog
$reviewFinalExitCode = $LASTEXITCODE
Write-Host ('review final exit_code=' + $reviewFinalExitCode + ' log=' + $reviewFinalLog)
if ($reviewFinalExitCode -ne 0) { throw ('最终复核失败或中断，exit_code=' + $reviewFinalExitCode) }
$finalVerification = Get-Content -LiteralPath (Join-Path $runDir 'review/final/verification.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('verification_passed=' + $finalVerification.verification_passed + ' research_verdict=' + $finalVerification.research_verdict)
if (-not $finalVerification.verification_passed) { throw '最终工程核验失败，不能认可研究结论' }
```

最终复核独立保存 manifest、verification、重算 metrics、cost_pairs.csv 和 audit.md。身份损坏停止且不发布；身份有效的业务矛盾保存 verification_passed=false，退出码 1；有效研究拒绝或缺证可通过工程核验，退出码 0。两成本先分别报告，再配对共同交易并保留独有状态；差值不能称为纯手续费贡献。复核无 `--resume`，中断后用新日志从头执行；已有完成目录拒绝覆盖。另开窗口运行 `Get-Content -LiteralPath $reviewFinalLog -Tail 30 -Wait` 监控。历史代理通过仅支持另立未来观察合同，推荐、模型晋级和清理均不自动执行。

V2-2 / V2-3 离线交付事实见开发合同第 14—15 节，V2-4 / V2-5 / V2-6 见第 16—18 节；真实运行状态见第 19 节及[本轮验收](docs/research/surge/v2/surge-peer-v2-acceptance-20261005.md)。final 只适用于存在合法唯一冻结配方的运行，无候选时按合同停止。检查点修复的历史离线检查结果见下方恢复说明，四项标准检查可用以下包装器手动执行。包装器按顺序执行检查，显示进程输出活动及耗时，Loguru 记录阶段退出码；失败停止后续检查，Ctrl+C 返回 130。日志独占创建，原始命令输出显示在控制台，文件日志只保存阶段状态。

```powershell
$checkLog = Join-Path 'outputs/surge_peer_v2/checks' ('checks-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.log')
uv run --no-sync python scripts/check_surge_v2.py --log-file $checkLog
$checkExitCode = $LASTEXITCODE
Write-Host ('checks exit_code=' + $checkExitCode + ' log=' + $checkLog)
if ($checkExitCode -ne 0) { throw ('标准检查失败或中断，exit_code=' + $checkExitCode) }
```

### study 检查点修复与恢复（2026-10-04）

2026-10-04 修复交付时已按顺序通过 Ruff 检查、格式检查、mypy 和完整 pytest：757 passed，耗时 2466.83 秒（约 41 分钟）。该次离线验收使用 fake/合成数据及临时输出，恢复 PowerShell 命令当时仅通过语法校验。之后已保留旧工作目录到 diagnostics，并以同一研究 ID 保留 audit/build 后重新开始 study；真实 study 于 2026-10-05 04:22 完成，当前不要对该已完成运行再次执行下面的归档与重启命令。

本次错误 5 发生在每日账户 `account.json` 的原子替换：正式检查点保存到索引 34，临时文件写到 35，但完整账户及模型任务均未登记完成。错误 5 不足以判断当时的占用进程或具体权限原因。修复后 Windows 错误 5、32、33 最多尝试 8 次（总等待 4.5 秒）；持续失败仍停止并保留正式文件与临时原件。日志会区分检查点替换与目录发布，并记录受控输出相对路径和重试次数；CSV 中四个条件字段以可空布尔类型读取，保留缺失值。

源码哈希变化后旧 study 不能直接 `--resume`。停止相关 study 进程后，在仓库根目录手动执行以下命令，将旧 study 工作目录移至唯一诊断目录，再重新开始 study。命令保留 audit/build、日志和全部旧 study 原件，不采用索引 35 的临时文件；未启动真实研究前，先完成上面的四项标准检查。归档或重启失败后立即停止，不反复归档新产生的工作目录。

```powershell
$ErrorActionPreference = 'Stop'
$researchId = 'surge-v2-20261003-095226-644c0491'
$runDir = (Resolve-Path -LiteralPath (Join-Path 'outputs/surge_peer_v2' $researchId)).Path
if (Test-Path -LiteralPath (Join-Path $runDir '.study.lock')) { throw 'study 锁仍存在，请先确认相关进程已停止' }
if (Test-Path -LiteralPath (Join-Path $runDir 'study')) { throw 'study 已发布完成，拒绝重启或覆盖' }
$archiveName = 'study-before-repair-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N')
$archiveDir = Join-Path (Join-Path $runDir 'diagnostics') $archiveName
$archiveDir = [System.IO.Path]::GetFullPath($archiveDir)
$runPrefix = $runDir.TrimEnd([char]'\') + '\'
if (-not $archiveDir.StartsWith($runPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { throw '归档目标越界' }
$studySources = @('.work/study', '.work/study-partials') | ForEach-Object {
    $candidate = Join-Path $runDir $_
    if (Test-Path -LiteralPath $candidate) {
        $resolved = (Resolve-Path -LiteralPath $candidate).Path
        if (-not $resolved.StartsWith($runPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { throw '归档来源越界' }
        $resolved
    }
}
if (-not $studySources) { throw '未找到旧 study 工作目录，停止归档' }
New-Item -ItemType Directory -Path $archiveDir | Out-Null
foreach ($sourceDir in $studySources) {
    Move-Item -LiteralPath $sourceDir -Destination $archiveDir
}
Write-Host ('旧 study 原件已保存：' + $archiveDir)
$studyLog = Join-Path (Join-Path $runDir 'logs') ('study-restart-' + [guid]::NewGuid().ToString('N') + '.log')
uv run --no-sync mystery-quant research surge-v2 study --research-id $researchId --log-file $studyLog
$studyExitCode = $LASTEXITCODE
Write-Host ('study exit_code=' + $studyExitCode + ' log=' + $studyLog)
if ($studyExitCode -ne 0) { throw ('study 未完成，请保留日志和检查点，exit_code=' + $studyExitCode) }
```

新代码运行后的普通中断，如果源码、父产物和来源身份均未变化，保留当前工作目录，以新日志文件和 `--resume` 继续；不要再次归档。可另开窗口使用 `Get-Content -LiteralPath $studyLog -Tail 30 -Wait` 监控。离线回归测试不代表真实 study 已完成或研究已通过。

### 全量审查后的产物兼容性（2026-10-06）

平台数据集来源指纹修订为 2，纳入最新分区观测及实际消费的上市日期；旧状态在下一次显式构建时需要完整重建。完整 CSV 校验会重算内容指纹，快速校验仍依赖已登记的历史指纹。人工直接修改 raw、却不更新观测记录的情况不属于增量来源校验的保证范围。

短波段标签修订为 2，Round2 标签修订为 3：分批计算保留待入场代码，政策退出后继续观察固定 H2/H3 标签。模型训练语义修订为 3，日期等权保留合同中的半衰期衰减；旧权重身份不兼容。预测与 Round2 选股不能早于模型登记的评价起点；无评价窗口时按训练截止日的次日限制。相关旧标签、权重及下游研究结果须另行重新生成，不能以新源码替旧产物补作验收。

未知 NAV 不再计作已知收益、回撤或现金优势置信区间；开盘成交判断不使用当日最终成交量。受影响的历史回测、复核及研究报告须保留原件，并在获得运行授权后单独重算。本轮只执行离线审查与测试；冻结研究参数、历史停止结论和未冻结的权益草案不变。逐文件审查、反例和检查记录保存在 `outputs/code_review/review-20261006T113744Z/`。
