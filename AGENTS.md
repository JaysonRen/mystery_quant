# mystery_quant Repository Instructions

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

不得回滚用户已有的未提交改动。

## 工程红线

这些才是硬约束，其余从宽：

- 依赖单向：数据层 -> 因子层 -> 策略层 -> 选股/回测层；通知层不依赖业务层。
- 业务代码不直接访问 Tushare 或 DuckDB，只通过 `data.repository` 读数据。Tushare 只出现在 `data.fetcher`，DuckDB 只由数据层访问。
- 密钥只存在根目录 `.env`，仓库只提交 `.env.example`。密钥不得进入代码、配置、日志、测试、审计或 commit。
- 量化计算不得使用未来数据；回测只读数据库并计入交易成本。
- 派生训练/预测数据集只通过 `data.repository` 读取 raw 数据，只写 `outputs/`，不得回写数据库。
- 不伪造股票代码、日期或空响应对应的业务行。
- 依赖只用 `uv` 管理；`uv.lock` 只能由 `uv sync` 生成。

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

当前支持 `limit_up_v1` 全市场派生 CSV 和 LightGBM Top10 概率复查名单：每个信号日保留有日线的主板、创业板和科创板非 ST 股票。主训练标签为 `t+1` 开盘买入、`t+4` 开盘卖出后的严格可成交费后净收益至少 5%；买卖限价开盘、停牌或标签源缺失保留未知。`target_next_close_limit_up` 保留为辅助诊断。历史和每日模式必须共用特征契约；每日标签留空。数据集入口固定为 `dataset build`，输出 `history_dataset.csv` 和 `daily.csv`。模型入口为 `model train` / `model predict`，只读这些 CSV，权重、Top10 及交易指标表只写 `outputs/`，不得回写数据库。训练按本机 RAM/CPU 自适应；默认内存不足时只对训练集按日保留正类并下采样负类。`model train --full` 用 LightGBM Sequence 分批读取 memmap，不下采样，早停、校准和最终 Test 必须全市场。模型在校准期确定概率阈值；预测仅对阈值以上且账户最多同时持有 3 支的 0-3 支给出整手金额估算，实际成交与延长持有始终由人工决定。详细口径见 `docs/limit-up-dataset-development-plan.md`、`docs/limit-up-model.md` 和 `docs/limit-up-full-train.md`。

`limit_up_v2` 是独立的纯选股契约：标签只表示 `t+1` 开盘按整数分计算不高于 3% 且收盘等于供应商 `up_limit`，收益和交易策略不得进入训练。v2 只读复用 v1 的 202 列基础特征 memmap，以独立标签、30 列扩展特征和 tail block 补齐历史，不生成第二份历史大 CSV。模型按日排序并输出恰好 Top10，排名分数不是概率；2019-2022 只做内层选择，2023-2026 只做冻结外层确认。历史门槛失败不得生成候选；通过后还需至少 40 个标签完整的前瞻日不弱于强基线，并由 `model promote-v2` 显式晋级。详细契约见 `docs/limit-up-v2.md`。

raw / meta 表清单、主键和默认同步范围见 `docs/architecture.md`。默认历史范围为 `20160101` 到 `20260821`；`stock_basic` 只保存 `snapshot_date=20260821` 的快照，并按 `list_status=L/D/P` 分段拉取。

兼容性规则是后续实现的目标。供应商映射使用 `stk_limit` 和 `stk_factor_pro`；`limit_list_d` 是不同接口，不替换现有 `raw.stock_limit`。`stk_limit` 请求页大小不得超过 5800；若供应商无视该限制并返回超页响应，将该原始页作为终止页，不能再按 offset 请求重复页。`stk_factor_pro` 使用不低于 2 秒的有效请求间隔。现有同步代码若仍把缺主键当成整批失败，只在任务真正改到同步实现时再对齐代码和测试，不要在无关改动里顺手重写分页。

## 已落地的模块边界

重构后的实现保持旧 CLI 和公共 facade 兼容，同时把职责收口到以下边界：

- `data.provider_client` 负责供应商客户端调用，`data.source_frames` 负责 raw 响应归一化，`data.repository_queries` 只构造参数化只读 SQL。
- `data.pagination_core`、`data.sync_audit`、`data.database_files`、`data.backup_artifacts` 和 `data.lock_process` 分别承载分页纯逻辑、审计写入、文件生命周期、备份清单和锁进程边界；`pagination`、`raw_sync`、`rebuild` 保留工作流编排。
- `factors.panel_math` 只提供按证券/日期分组的向量化滚动原语；v1 基础特征和上下文特征负责特征编排，不直接访问供应商或数据库。
- v1 选股使用 `limit_up_dataset_contract`、`limit_up_dataset_io`、`limit_up_labels`、`limit_up_universe`、`limit_up_split_types`、`limit_up_model_types`、`limit_up_scoring`、`limit_up_model_evaluation`、`limit_up_model_parameters` 和 `limit_up_model_artifacts`；`limit_up_dataset`、`limit_up_model` 继续提供兼容入口和工作流编排。
- v2 使用独立的 `limit_up_v2_contract`、`limit_up_v2_labels`、`limit_up_v2_artifacts` 和 `limit_up_v2_ranking`，并由既有 store/runtime/training/workflow 组合；v2 不共享 v1 收益标签或交易逻辑。
- `cli.presentation` 只负责结果展示和脱敏错误文本，命令模块负责参数、配置和工作流装配，不复制数据或模型算法。

这些模块只改变实现依赖方向，不改变 raw schema、checkpoint、v1/v2 数据集列和版本、模型输出、memmap 或公开 CLI 合同。策略、回测、通知和工具空壳仍不实现新业务。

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
数据集测试只使用合成 DataFrame 和临时 DuckDB；活动库仅允许只读生成验收，CSV 写入已忽略的 `outputs/`。历史 CSV 正常新增日期采用校验后可回滚追加；内部缺口和契约变化使用同目录临时文件原子归并，失败不得破坏旧文件。模型测试只用合成 DataFrame 和临时 CSV，不读取活动 `history_dataset.csv` 或真实权重。

完成代码后依次运行：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

真实回补前先做离线 gates，并备份现有 `data/market.duckdb`。数据库结构变化必须走临时 DuckDB，成功后才原子替换；失败不得覆盖旧活动库。
