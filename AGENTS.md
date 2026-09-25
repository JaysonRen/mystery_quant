# mystery_quant Repository Instructions

第三版 `swing_economic_v3` 的独立计划、历史规则现金归因与窄侧表见 `docs/mystery_quant_v3_development.md`。当前 `swing v3 plan/diagnose/prepare/pilot` 冻结日历窗口、核对已有规则成交、构建gzip月度侧表和执行首折预算；首折真实运行在校准B因样本不足停止，未进入评价段，诊断与首折的计划身份也不同。证据与停止决定见 `docs/archive/swing-v3-first-fold-insufficient-evidence-20260925.md`；不得据此启动后两折、改门槛或称 V3-1 研究通过。旧 `run` 和 `swing` 入口保持原合同。

本文件给 Codex / 编程代理使用。本仓库是**非商用个人研究项目**：先保证能前进、能维护、能复现，再谈严格边界。不要按金融生产系统设计过多校验、熔断和拒绝逻辑。

## 每次任务怎么思考

动手前先读完：

1. `docs/coding-standard.md`
2. `docs/architecture.md`

改规范或架构时必须同步检查这三份文件（本文件 + 上述两份）。纯文档措辞调整也要避免三份互相矛盾。

思考顺序：

1. 用一两句话复述目标，以及明确**不做**什么。
2. 看工作树和相关实现，列出将改的文件；不碰无关模块。
3. 先定接口和依赖方向，再写代码。公共入口、数据读写、分页/重试属于契约，不要随手另起一套。
4. 选择足够简单且跑得动的方案。需要循环或逐行处理时，先问能否用向量化、哈希索引、一次 SQL 或现成算法完成。
5. 空数据、缺字段、部分失败按「记录并前进」处理，不要为了完美卡住节点。
6. 改完做离线验收。用户要求提交或推送时，使用中文提交说明。

不得回滚用户已有的未提交改动。不需要修复你发现但与当前任务无关的问题。代码少不是缺点，不要通过增加abstraction来展示工程能力。如果一个abstraction目前只有一个实现，就先考虑直接写；如果一个小需求需要增加多个class，先检查是不是想复杂了；不要因为覆盖率数字不好看就补测试；不要修改和当前任务无关的代码。

## 工程红线

这些才是硬约束，其余从宽：

- 依赖单向：数据层 -> 因子层 -> 策略层 -> 选股/回测层；通知层不依赖业务层。
- 业务代码不直接访问 Tushare 或 DuckDB，只通过 `data.repository` 读数据。供应商调用由 `data.fetcher` 及其内部 `data.provider_client` 承载，DuckDB 只由数据层访问。
- 密钥只存在根目录 `.env`，仓库只提交 `.env.example`。密钥不得进入代码、配置、日志、测试、审计或 commit。
- 量化计算不得使用未来数据；回测只读数据库并计入交易成本。
- 派生训练/预测数据集只通过 `data.repository` 读取 raw 数据，只写 `outputs/`，不得回写数据库。
- 不伪造股票代码、日期或空响应对应的业务行。
- 依赖只用 `uv` 管理；`uv.lock` 只能由 `uv sync` 生成。

## 平台主线与开发阶段

项目按固定顺序演进和每日执行：数据库拉取 -> CSV 数据集 -> 模型训练或预测 -> 交易策略 -> 回测。统一入口是一次性命令 `mystery-quant run`，由 Windows 任务计划或 cron 在供应商当日数据发布后每日触发；仓库不实现常驻调度器。

1. **数据库阶段（已接入平台）**：活动库不存在，或 raw-only schema 合法但没有 raw 行、成功分区观测和可恢复 checkpoint 时，从 `initial_backfill_date` 全量同步至北京时间数据可用日，并通过临时 DuckDB 校验后原子安装；已有可复用状态时只补该范围内的交易日缺失分区。非法 schema 必须非破坏性失败。
2. **数据集阶段（已接入平台）**：初始格式为 CSV。没有兼容数据集时全量制作；已有数据集时只增加新交易日。追加前必须校验，失败时恢复旧文件；内部缺口、源分区集合变化或契约变化使用同目录临时文件原子替换。
3. **模型阶段（已接入平台）**：目标数据日等于运行日时只加载兼容的已保存权重预测，禁止临时训练；否则普通训练沿用兼容当前指针的注册配方，没有兼容指针时使用代码级默认配方；显式 `model train --optimize` 才运行 12 个注册配方。最新 60 个至少含一行完整标签的可用交易日固定作为外层研究验证集，不参与内层候选选择；此前最后 180 日组成三个扩展时间折。没有独立测试集，外层结果不能称为无偏样本外成绩。预测时缺少兼容权重必须明确失败。
4. **交易策略阶段（P2 规则研究已授权）**：`short_swing_v1` 已提供公共成本、开盘资格、退出政策、规则数据集、规则选择和独立研究/预测入口；模型、晋级、日常 profile 和自动交易仍暂缓。
5. **回测阶段（P1 基础已实现）**：`backtest` 仅提供接收 typed events 的独立研究账户、成交代理和 NAV 记录；不接入根级 `run`，组合策略评估仍暂缓。

当前 `mystery-quant run` 按数据库 -> 数据集 -> 模型顺序执行；上游失败必须停止下游，平台运行不得自动触发模型优化。旧 `limit_up_v1`、`limit_up_v2`、`model audit-capture` 及其数据集、权重和命令已经归档并清场；历史结论只查阅 `docs/archive/limit-up-experiment-history.md`，不得恢复旧合同。

## 编码要求（Clean Code）

写代码时按这些习惯落地，细节以 `docs/coding-standard.md` 为准：

- **命名**：函数、类、模块用能读懂的英文名字，表达意图而不是实现细节。布尔用 `is_` / `has_` / `can_`。
- **小而专一**：一个函数做一件事。能用早返回消除嵌套。不要为了凑行数把完整变换拆成一堆无意义碎片。
- **解耦**：新逻辑接到已有边界上（fetcher / storage / repository / CLI），不要让因子、策略、CLI 互相抄内部函数。配置走 `config/settings.yaml` 和 `config.py`，路径用 `pathlib.Path`。
- **接口调用**：供应商请求、字段顺序、upsert、只读查询都以 `data.schemas.TableSchema` 为唯一字段注册表。不要维护第二套字段清单，不要绕过 fetcher 自己拼请求。
- **注释**：模块和公共 API 写 Google 风格 docstring；标识符、日志、异常消息用英文；注释用中文，只写**为什么**、约束和权衡。显而易见的代码不要注释。非显而易见的私有方法可以写简短中文说明。
- **效率**：默认用 pandas/numpy 向量化或 SQL 过滤，避免 Python 行循环、循环里拼 SQL、重复全表扫描。热路径上优先 O(n) / 哈希，不为假想规模上重型框架。
- **错误处理**：捕获精确异常；空结果不是异常。禁止裸 `except`、调试 `print`、`import *`、可变默认参数、无说明的 `type: ignore`。
- **克制**：不预留未使用抽象，不新增依赖，不做无关重构，不为个人项目叠加企业级状态机。

## 数据兼容：宁可前进，不要卡死

数据库只保存供应商股票 raw 数据和最小运行审计。空、缺、少都是 raw 的正常形态。

推进规则：

- 空 DataFrame、空字段、没有业务行、覆盖不完整 = 成功观测或提示，**不是失败**。写入 `empty_confirmed`（或等价提示），推进 checkpoint，继续下一个日期或接口。
- 非键字段缺失保留 `NULL`，不填默认值，不因数值异常删除目标证券行。所有 raw
  接口只保留代码匹配 `^((00|30)[0-9]{4}[.]SZ|(60|68)[0-9]{4}[.]SH)$` 的沪深 A 股；
  ST、暂停上市和已退市历史仍保留，ETF/LOF/分级基金、B 股、北交所和新三板排除。
- 无法组成主键的行丢弃且不伪造键；同一页其余合法行照常写入。整页都无法组成主键时记观测并前进，不要把该日期变成永久失败节点。
- 重试必须有上限。达到上限后记录脱敏失败类型，保留已写入分页，继续后续日期或后续接口。认证/配置错误可以停止全部运行；其它单点问题不得死循环。
- `check-readiness` 只把最新 `sync_run` 的明确失败当错误。空库、空响应、schema 提示不阻断命令。
- `rebuild-raw` 默认从已校验的项目外备份复制活动库到新的临时库，并按 checkpoint 只回补未完成分区；已有最新 `sync_run` 范围不覆盖本次请求时拒绝复用并要求显式 `--fresh`，避免窄范围 checkpoint 被误认为全量完成。只有显式 `--fresh` 才从空库开始。预检只做每个 raw 接口一次的无写入请求，不算历史回补。
- 真实回补在已安全 checkpoint 且临时 schema 有效时保留可恢复临时库并输出 `resume_path`；配置、初始化、非法 schema 或无法安全 checkpoint 的失败不提供恢复路径。
- 不要为了「数据必须完整」增加新的质量闸门、修复流程、无限补洞或人工确认环。

仍属当前范围之外：realtime、申万/指数同步、gap diagnosis、fallback、repair、质量解决、core 表。

旧涨停实验的收益、仓位、费用、退出和晋级口径只属于历史归档，不得带入第二阶段数据集标签或模型验收。第二阶段锁定的股票池、revision 4 的 64 个特征、四级标签、60 日验证、Top50 收盘候选和未来开盘 Top10 门控以 `docs/platform-dataset-model-development-plan.md` 为唯一开发合同。

raw / meta 表清单、主键和同步范围见 `docs/architecture.md`。自动同步的数据可用日统一按北京时间判断：交易日当天严格晚于 `20:00:00` 才使用当天，交易日 20 点前使用上一交易日，周末或节假日使用最近交易日；日期型接口与 `stock_basic` 使用同一目标日。显式结束日期优先。

兼容性规则是后续实现的目标。供应商映射使用 `stk_limit` 和 `stk_factor_pro`；`limit_list_d` 是不同接口，不替换现有 `raw.stock_limit`。`stk_limit` 请求页大小不得超过 5800；若供应商无视该限制并返回超页响应，将该原始页作为终止页，不能再按 offset 请求重复页。`stk_factor_pro` 使用不低于 2 秒的有效请求间隔。现有同步代码若仍把缺主键当成整批失败，只在任务真正改到同步实现时再对齐代码和测试，不要在无关改动里顺手重写分页。

## 已落地的模块边界

当前已落地实现把职责收口到以下边界：

- `data.provider_client` 负责供应商客户端调用，`data.source_frames` 负责 raw 响应归一化，`data.repository_queries` 只构造参数化只读 SQL。
- `data.pagination_core`、`data.sync_audit`、`data.database_files`、`data.backup_artifacts` 和 `data.lock_process` 分别承载分页纯逻辑、审计写入、文件生命周期、备份清单和锁进程边界；`pagination`、`raw_sync`、`rebuild` 保留工作流编排。
- `platform_workflow.DailyPlatformWorkflow` 顺序编排已实现的数据、数据集和模型工作流；各阶段仍通过既有公共边界工作，不复制供应商、DuckDB、特征或模型算法。`cli.platform_workflows` 只注册和展示根级 `run` 命令。
- `cli.presentation` 只负责结果展示和脱敏错误文本，命令模块负责参数、配置和工作流装配，不复制数据或模型算法。

根 CLI 当前注册 `run`、`data`、`dataset`、`model`、独立的 `research` 和独立的 `swing`；`dataset build`、`model train`、`model train --optimize`、`model predict` 继续作为独立操作入口，前三阶段同时已接入根级 `run`。代码级默认模型配方是 `target_aligned_label_only`；正式产物身份以状态文件和当前模型元数据为准。优化候选未同时通过内层时间折、外层配对 bootstrap、非劣与结构门槛时不得更新 `current.json`。`swing build`、`swing research --suite core` 和 `swing predict --selector rule --mode research` 属于独立的 `short_swing_v1` P2 规则链路，只写 `outputs/short_swing`，不改变旧 `run` 默认的数据库 -> 数据集 -> 模型顺序。P2 不新增模型训练/晋级、日常 profile、通知或自动交易；`run --profile short_swing` 仍暂缓。第二阶段不得改变 raw schema、checkpoint 或数据库平台合同。

第二阶段正确性与前瞻观察扩展：内层分箱只使用本折训练日期，使用独立版本的折二进制缓存；每个 trial 创建新的原生 Dataset，构造后再设置日期权重。`model prepare-cache --include-folds` 仅准备缓存。训练语义版本参与训练跳过判断，不使已有兼容预测权重失效。独立 `model observe freeze/capture/evaluate` 只做冻结排序研究，不接入根级 `run`、不训练、不晋级，不实现策略或成交模拟。相关实现与离线测试已入库，新语义正式训练及冻结记录已生成；各项运行与验收证据见 `docs/model-correctness-observation-acceptance.md`。训练完成不等于前瞻观察完成，测试文件或提交标题不代替实际检查记录。

## Git：中文提交，按需推送

未明确要求时，不自动 commit、不自动 push。

用户要求提交或推送时：

- 提交说明**必须使用中文**（类型词可用英文）。
- 格式：`<类型>: <中文摘要>`，必要时加范围，例如 `feat(data): 空响应按成功观测推进 checkpoint`。
- 类型：`feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `perf`。
- 摘要写清**做了什么、为何而做**，不写工具过程和 AI 口吻。正文可选，同样用中文。
- 先提交到当前分支；需要推送时 `git push` 到对应远程分支。不要 force push 共用分支，不要改无关历史。
- 不提交 `.env`、`data/*.duckdb`、备份、缓存、密钥和本地报告。

## 其它约定

- 对用户使用中文回复。
- 不扩大任务范围，不新增未要求的依赖、文档和抽象。
- 不确定时选能前进的方案，并在回复里写明假设；不要为了问清每一个边界而停住。

## 验收

新增或修改功能用离线 fake SDK 和临时 DuckDB 测试。不要把离线测试说成真实供应商已成功。
第二阶段数据集测试只使用合成 DataFrame、fake repository 和临时 DuckDB；活动库仅允许另行批准的只读生成验收，CSV 写入已忽略的 `outputs/`。历史 CSV 正常新增日期采用校验后可回滚追加；内部缺口和契约变化使用同目录临时文件原子归并，失败不得破坏旧文件。模型测试只用合成 DataFrame 和临时 CSV，不读取活动历史 CSV 或真实权重；`short_swing_v1` P2 规则 build/research/predict 测试只使用合成输入、fake repository 和临时输出，覆盖零候选、过期数据、未知证据和失败恢复，不访问供应商、活动库、真实权重或网络；详细验收矩阵见 `docs/mystery_quant_02_development_contract.md`。
功能代码修改后依次运行以下检查；用户明确委派验收时按该分工执行并记录未执行项。纯文档修改检查 UTF-8 中文、链接、命令与源码一致性，不触发正式数据或模型任务：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

真实回补前先做离线 gates，并备份现有 `data/market.duckdb`。数据库结构变化必须走临时 DuckDB，成功后才原子替换；失败不得覆盖旧活动库。

独立短持有研究补充：`research short-holding` 消费时点有效评分或固定规则因子 CSV，以及包含复权、涨跌停和明确全天停牌覆盖的行情 CSV。固定每日 Top10，前5与后5分别统计；主期限为 T+1 开盘至 T+3 收盘，辅助 T+2/T+4 收盘。收益采用复权因子比及固定双边费用/滑点假设；未买入、执行未知、退出受阻和完成事件分开保留，不替补、不延期。该入口只作独立候选事件研究，不接入根级 `run`、不训练、不晋级、不实现组合回测。新增 `research short-holding-export` 仅经 repository 读取 raw 和最新分区观测，分批生成历史池、因子、价格、独立日历和审计；`short-holding-evaluate` 校验文件身份后写入独立运行目录。研究合同、冻结区间及流程1—5的小样本验收见 `docs/short-holding-research-development.md`；该 CSV 研究与 `short_swing_v1` P2 typed-event 账户相互独立，P2 基础不代表策略有效或真实成交。ST与停牌覆盖未知不得猜测为无事件，输出仅限 `outputs/`。
