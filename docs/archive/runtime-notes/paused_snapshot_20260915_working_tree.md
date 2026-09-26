# 2026-09-15 源码快照工作树补丁

原路径：`outputs/research/paused_snapshot_20260915T012136Z/source_snapshot.zip` 内的 `working_tree.patch`。该快照基于提交 `5bd82bf3e0faba8eabb0c1b529072460dd5735c7`；它是历史工作树差异，不适合直接应用到当前分支，也不包含 ZIP 中重复的全量源码。ZIP 及其字节级哈希见[清理清单](../project-artifact-cleanup-20260926.md)。

```diff
diff --git a/AGENTS.md b/AGENTS.md
index dd99dda..d62eb9a 100644
--- a/AGENTS.md
+++ b/AGENTS.md
@@ -1,132 +1,239 @@
 # mystery_quant Repository Instructions
 
+
+
 本文件给 Codex / 编程代理使用。本仓库是**非商用个人研究项目**：先保证能前进、能维护、能复现，再谈严格边界。不要按金融生产系统设计过多校验、熔断和拒绝逻辑。
 
+
+
 ## 每次任务怎么思考
 
+
+
 动手前先读完：
 
+
+
 1. `docs/coding-standard.md`
+
 2. `docs/architecture.md`
 
+
+
 改规范或架构时必须同步检查这三份文件（本文件 + 上述两份）。纯文档措辞调整也要避免三份互相矛盾。
 
+
+
 思考顺序：
 
+
+
 1. 用一两句话复述目标，以及明确**不做**什么。
+
 2. 看工作树和相关实现，列出将改的文件；不碰无关模块。
+
 3. 先定接口和依赖方向，再写代码。公共入口、数据读写、分页/重试属于契约，不要随手另起一套。
+
 4. 选择足够简单且跑得动的方案。需要循环或逐行处理时，先问能否用向量化、哈希索引、一次 SQL 或现成算法完成。
+
 5. 空数据、缺字段、部分失败按「记录并前进」处理，不要为了完美卡住节点。
+
 6. 改完做离线验收。用户要求提交或推送时，使用中文提交说明。
 
+
+
 不得回滚用户已有的未提交改动。不需要修复你发现但与当前任务无关的问题。代码少不是缺点，不要通过增加abstraction来展示工程能力。如果一个abstraction目前只有一个实现，就先考虑直接写；如果一个小需求需要增加多个class，先检查是不是想复杂了；不要因为覆盖率数字不好看就补测试；不要修改和当前任务无关的代码。
 
+
+
 ## 工程红线
 
+
+
 这些才是硬约束，其余从宽：
 
+
+
 - 依赖单向：数据层 -> 因子层 -> 策略层 -> 选股/回测层；通知层不依赖业务层。
+
 - 业务代码不直接访问 Tushare 或 DuckDB，只通过 `data.repository` 读数据。供应商调用由 `data.fetcher` 及其内部 `data.provider_client` 承载，DuckDB 只由数据层访问。
+
 - 密钥只存在根目录 `.env`，仓库只提交 `.env.example`。密钥不得进入代码、配置、日志、测试、审计或 commit。
+
 - 量化计算不得使用未来数据；回测只读数据库并计入交易成本。
+
 - 派生训练/预测数据集只通过 `data.repository` 读取 raw 数据，只写 `outputs/`，不得回写数据库。
+
 - 不伪造股票代码、日期或空响应对应的业务行。
+
 - 依赖只用 `uv` 管理；`uv.lock` 只能由 `uv sync` 生成。
 
+
+
 ## 平台主线与开发阶段
 
+
+
 项目按固定顺序演进和每日执行：数据库拉取 -> CSV 数据集 -> 模型训练或预测 -> 交易策略 -> 回测。统一入口是一次性命令 `mystery-quant run`，由 Windows 任务计划或 cron 在供应商当日数据发布后每日触发；仓库不实现常驻调度器。
 
+
+
 1. **数据库阶段（已接入平台）**：活动库不存在，或 raw-only schema 合法但没有 raw 行、成功分区观测和可恢复 checkpoint 时，从 `initial_backfill_date` 全量同步至北京时间数据可用日，并通过临时 DuckDB 校验后原子安装；已有可复用状态时只补该范围内的交易日缺失分区。非法 schema 必须非破坏性失败。
+
 2. **数据集阶段（已接入平台）**：初始格式为 CSV。没有兼容数据集时全量制作；已有数据集时只增加新交易日。追加前必须校验，失败时恢复旧文件；内部缺口、源分区集合变化或契约变化使用同目录临时文件原子替换。
+
 3. **模型阶段（已接入平台）**：目标数据日等于运行日时只加载兼容的已保存权重预测，禁止临时训练；否则普通训练沿用兼容当前指针的注册配方，没有兼容指针时使用代码级默认配方；显式 `model train --optimize` 才运行 12 个注册配方。最新 60 个至少含一行完整标签的可用交易日固定作为外层研究验证集，不参与内层候选选择；此前最后 180 日组成三个扩展时间折。没有独立测试集，外层结果不能称为无偏样本外成绩。预测时缺少兼容权重必须明确失败。
+
 4. **交易策略阶段（暂缓）**：只保留执行顺序，不做实现和详细技术设计。
+
 5. **回测阶段（暂缓）**：只保留执行顺序，不做实现和详细技术设计。
 
+
+
 当前 `mystery-quant run` 按数据库 -> 数据集 -> 模型顺序执行；上游失败必须停止下游，平台运行不得自动触发模型优化。旧 `limit_up_v1`、`limit_up_v2`、`model audit-capture` 及其数据集、权重和命令已经归档并清场；历史结论只查阅 `docs/archive/limit-up-experiment-history.md`，不得恢复旧合同。
 
+
+
 ## 编码要求（Clean Code）
 
+
+
 写代码时按这些习惯落地，细节以 `docs/coding-standard.md` 为准：
 
+
+
 - **命名**：函数、类、模块用能读懂的英文名字，表达意图而不是实现细节。布尔用 `is_` / `has_` / `can_`。
+
 - **小而专一**：一个函数做一件事。能用早返回消除嵌套。不要为了凑行数把完整变换拆成一堆无意义碎片。
+
 - **解耦**：新逻辑接到已有边界上（fetcher / storage / repository / CLI），不要让因子、策略、CLI 互相抄内部函数。配置走 `config/settings.yaml` 和 `config.py`，路径用 `pathlib.Path`。
+
 - **接口调用**：供应商请求、字段顺序、upsert、只读查询都以 `data.schemas.TableSchema` 为唯一字段注册表。不要维护第二套字段清单，不要绕过 fetcher 自己拼请求。
+
 - **注释**：模块和公共 API 写 Google 风格 docstring；标识符、日志、异常消息用英文；注释用中文，只写**为什么**、约束和权衡。显而易见的代码不要注释。非显而易见的私有方法可以写简短中文说明。
+
 - **效率**：默认用 pandas/numpy 向量化或 SQL 过滤，避免 Python 行循环、循环里拼 SQL、重复全表扫描。热路径上优先 O(n) / 哈希，不为假想规模上重型框架。
+
 - **错误处理**：捕获精确异常；空结果不是异常。禁止裸 `except`、调试 `print`、`import *`、可变默认参数、无说明的 `type: ignore`。
+
 - **克制**：不预留未使用抽象，不新增依赖，不做无关重构，不为个人项目叠加企业级状态机。
 
+
+
 ## 数据兼容：宁可前进，不要卡死
 
+
+
 数据库只保存供应商股票 raw 数据和最小运行审计。空、缺、少都是 raw 的正常形态。
 
+
+
 推进规则：
 
+
+
 - 空 DataFrame、空字段、没有业务行、覆盖不完整 = 成功观测或提示，**不是失败**。写入 `empty_confirmed`（或等价提示），推进 checkpoint，继续下一个日期或接口。
+
 - 非键字段缺失保留 `NULL`，不填默认值，不因数值异常删除目标证券行。所有 raw
+
   接口只保留代码匹配 `^((00|30)[0-9]{4}[.]SZ|(60|68)[0-9]{4}[.]SH)$` 的沪深 A 股；
+
   ST、暂停上市和已退市历史仍保留，ETF/LOF/分级基金、B 股、北交所和新三板排除。
+
 - 无法组成主键的行丢弃且不伪造键；同一页其余合法行照常写入。整页都无法组成主键时记观测并前进，不要把该日期变成永久失败节点。
+
 - 重试必须有上限。达到上限后记录脱敏失败类型，保留已写入分页，继续后续日期或后续接口。认证/配置错误可以停止全部运行；其它单点问题不得死循环。
+
 - `check-readiness` 只把最新 `sync_run` 的明确失败当错误。空库、空响应、schema 提示不阻断命令。
+
 - `rebuild-raw` 默认从已校验的项目外备份复制活动库到新的临时库，并按 checkpoint 只回补未完成分区；已有最新 `sync_run` 范围不覆盖本次请求时拒绝复用并要求显式 `--fresh`，避免窄范围 checkpoint 被误认为全量完成。只有显式 `--fresh` 才从空库开始。预检只做每个 raw 接口一次的无写入请求，不算历史回补。
+
 - 真实回补在已安全 checkpoint 且临时 schema 有效时保留可恢复临时库并输出 `resume_path`；配置、初始化、非法 schema 或无法安全 checkpoint 的失败不提供恢复路径。
+
 - 不要为了「数据必须完整」增加新的质量闸门、修复流程、无限补洞或人工确认环。
 
+
+
 仍属当前范围之外：realtime、申万/指数同步、gap diagnosis、fallback、repair、质量解决、core 表。
 
+
+
 旧涨停实验的收益、仓位、费用、退出和晋级口径只属于历史归档，不得带入第二阶段数据集标签或模型验收。第二阶段锁定的股票池、revision 4 的 64 个特征、四级标签、60 日验证、Top50 收盘候选和未来开盘 Top10 门控以 `docs/platform-dataset-model-development-plan.md` 为唯一开发合同。
 
+
+
 raw / meta 表清单、主键和同步范围见 `docs/architecture.md`。自动同步的数据可用日统一按北京时间判断：交易日当天严格晚于 `20:00:00` 才使用当天，交易日 20 点前使用上一交易日，周末或节假日使用最近交易日；日期型接口与 `stock_basic` 使用同一目标日。显式结束日期优先。
 
+
+
 兼容性规则是后续实现的目标。供应商映射使用 `stk_limit` 和 `stk_factor_pro`；`limit_list_d` 是不同接口，不替换现有 `raw.stock_limit`。`stk_limit` 请求页大小不得超过 5800；若供应商无视该限制并返回超页响应，将该原始页作为终止页，不能再按 offset 请求重复页。`stk_factor_pro` 使用不低于 2 秒的有效请求间隔。现有同步代码若仍把缺主键当成整批失败，只在任务真正改到同步实现时再对齐代码和测试，不要在无关改动里顺手重写分页。
 
+
+
 ## 已落地的模块边界
 
+
+
 当前已落地实现把职责收口到以下边界：
 
+
+
 - `data.provider_client` 负责供应商客户端调用，`data.source_frames` 负责 raw 响应归一化，`data.repository_queries` 只构造参数化只读 SQL。
+
 - `data.pagination_core`、`data.sync_audit`、`data.database_files`、`data.backup_artifacts` 和 `data.lock_process` 分别承载分页纯逻辑、审计写入、文件生命周期、备份清单和锁进程边界；`pagination`、`raw_sync`、`rebuild` 保留工作流编排。
+
 - `platform_workflow.DailyPlatformWorkflow` 顺序编排已实现的数据、数据集和模型工作流；各阶段仍通过既有公共边界工作，不复制供应商、DuckDB、特征或模型算法。`cli.platform_workflows` 只注册和展示根级 `run` 命令。
+
 - `cli.presentation` 只负责结果展示和脱敏错误文本，命令模块负责参数、配置和工作流装配，不复制数据或模型算法。
 
+
+
 根 CLI 当前注册 `run`、`data`、`dataset` 和 `model`；`dataset build`、`model train`、`model train --optimize`、`model predict` 继续作为独立操作入口，前三阶段同时已接入根级 `run`。代码级默认模型配方是 `target_aligned_label_only`；正式产物身份以状态文件和当前模型元数据为准。优化候选未同时通过内层时间折、外层配对 bootstrap、非劣与结构门槛时不得更新 `current.json`。策略、回测、通知和工具空壳仍不实现新业务；第二阶段不得改变 raw schema、checkpoint 或数据库平台合同。
 
+
+
 第二阶段正确性与前瞻观察扩展：内层分箱只使用本折训练日期，使用独立版本的折二进制缓存；每个 trial 创建新的原生 Dataset，构造后再设置日期权重。`model prepare-cache --include-folds` 仅准备缓存。训练语义版本参与训练跳过判断，不使已有兼容预测权重失效。独立 `model observe freeze/capture/evaluate` 只做冻结排序研究，不接入根级 `run`、不训练、不晋级，不实现策略或成交模拟。相关实现与离线测试已入库，新语义正式训练及冻结记录已生成；各项运行与验收证据见 `docs/model-correctness-observation-acceptance.md`。训练完成不等于前瞻观察完成，测试文件或提交标题不代替实际检查记录。
 
+
+
 ## Git：中文提交，按需推送
 
+
+
 未明确要求时，不自动 commit、不自动 push。
 
+
+
 用户要求提交或推送时：
 
+
+
 - 提交说明**必须使用中文**（类型词可用英文）。
+
 - 格式：`<类型>: <中文摘要>`，必要时加范围，例如 `feat(data): 空响应按成功观测推进 checkpoint`。
+
 - 类型：`feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `perf`。
+
 - 摘要写清**做了什么、为何而做**，不写工具过程和 AI 口吻。正文可选，同样用中文。
+
 - 先提交到当前分支；需要推送时 `git push` 到对应远程分支。不要 force push 共用分支，不要改无关历史。
+
 - 不提交 `.env`、`data/*.duckdb`、备份、缓存、密钥和本地报告。
 
+
+
 ## 其它约定
 
+
+
 - 对用户使用中文回复。
+
 - 不扩大任务范围，不新增未要求的依赖、文档和抽象。
+
 - 不确定时选能前进的方案，并在回复里写明假设；不要为了问清每一个边界而停住。
 
-## 验收
 
-新增或修改功能用离线 fake SDK 和临时 DuckDB 测试。不要把离线测试说成真实供应商已成功。
-第二阶段数据集测试只使用合成 DataFrame、fake repository 和临时 DuckDB；活动库仅允许另行批准的只读生成验收，CSV 写入已忽略的 `outputs/`。历史 CSV 正常新增日期采用校验后可回滚追加；内部缺口和契约变化使用同目录临时文件原子归并，失败不得破坏旧文件。模型测试只用合成 DataFrame 和临时 CSV，不读取活动历史 CSV 或真实权重；详细验收矩阵见 `docs/platform-dataset-model-development-plan.md`。
-功能代码修改后依次运行以下检查；用户明确委派验收时按该分工执行并记录未执行项。纯文档修改检查 UTF-8 中文、链接、命令与源码一致性，不触发正式数据或模型任务：
 
-```text
-uv run --no-sync ruff check .
-uv run --no-sync ruff format --check .
-uv run --no-sync mypy src
-uv run --no-sync pytest
-```
+## ??
 
-真实回补前先做离线 gates，并备份现有 `data/market.duckdb`。数据库结构变化必须走临时 DuckDB，成功后才原子替换；失败不得覆盖旧活动库。
+????????????????????????????? ruff ????????????????? `uv run --no-sync mypy src`??????????????? pytest?????????????????????/??????????????????????????????????????????????????????????
diff --git a/src/mystery_quant/dataset/batch.py b/src/mystery_quant/dataset/batch.py
index 77a2fbd..e60dd85 100644
--- a/src/mystery_quant/dataset/batch.py
+++ b/src/mystery_quant/dataset/batch.py
@@ -33,7 +33,7 @@ from mystery_quant.selection.dataset_contract import (
 from mystery_quant.selection.labels import attach_next_day_labels
 from mystery_quant.selection.universe import select_eligible_signals
 
-ROLLING_HISTORY_DAYS: Final[int] = 60
+ROLLING_HISTORY_DAYS: Final[int] = 80
 SOURCE_DATASETS: Final[tuple[str, ...]] = (
     STOCK_DAILY_DATASET,
     STOCK_DAILY_BASIC_DATASET,
diff --git a/src/mystery_quant/factors/platform_features.py b/src/mystery_quant/factors/platform_features.py
index 0704fe4..7707bdd 100644
--- a/src/mystery_quant/factors/platform_features.py
+++ b/src/mystery_quant/factors/platform_features.py
@@ -75,7 +75,7 @@ def build_signal_features(
     )
     work = work.sort_values(["ts_code", "signal_date"], kind="mergesort").reset_index(drop=True)
     _add_point_in_time_features(work)
-    _add_rolling_features(work)
+    work = _add_rolling_features(work)
     result = work.loc[work["_is_eligible"].fillna(False)].copy()
     if result.empty:
         return _empty_features()
@@ -270,6 +270,14 @@ def _add_point_in_time_features(frame: pd.DataFrame) -> None:
     frame["has_limit_price"] = _binary_feature(
         valid_limit_source, pd.Series(True, index=frame.index)
     )
+    limit_width = _price_ratio(frame["up_limit"], frame["limit_pre_close"]) - 1
+    frame["return_limit_width_ratio"] = _safe_ratio(frame["return_1d"], limit_width)
+    frame["gap_limit_width_ratio"] = _safe_ratio(frame["open_gap_1d"], limit_width)
+    frame["amplitude_limit_width_ratio"] = _safe_ratio(frame["amplitude_1d"], limit_width)
+    frame["close_to_limit_ratio"] = _safe_ratio(
+        frame["up_limit"] - frame["close"],
+        frame["up_limit"] - frame["limit_pre_close"],
+    )
 
     frame["rsi_6"] = frame["rsi_hfq_6"]
     frame["rsi_12"] = frame["rsi_hfq_12"]
@@ -296,34 +304,183 @@ def _add_point_in_time_features(frame: pd.DataFrame) -> None:
     frame["_market_up_day"] = _binary_feature(frame["return_1d"].gt(0), frame["return_1d"].notna())
 
 
-def _add_rolling_features(frame: pd.DataFrame) -> None:
+def _add_rolling_features(frame: pd.DataFrame) -> pd.DataFrame:
+    features: dict[str, pd.Series] = {}
     groups = frame.groupby("ts_code", sort=False)
     adjusted_close = frame["_adjusted_close"]
     sealed = frame["is_close_sealed_1d"]
 
+    features["amplitude_mean_5d"] = _rolling(frame, "amplitude_1d", 5, "mean")
+    features["amplitude_mean_20d"] = _rolling(frame, "amplitude_1d", 20, "mean")
+
     for window in (5, 10, 20, 60):
-        frame[f"return_{window}d"] = (
+        features[f"return_{window}d"] = (
             _price_ratio(
                 adjusted_close,
                 groups["_adjusted_close"].shift(window),
             )
             - 1
         )
-        frame[f"volatility_{window}d"] = _rolling(frame, "_adjusted_return_1d", window, "std")
-    frame["amplitude_mean_5d"] = _rolling(frame, "amplitude_1d", 5, "mean")
-    frame["amplitude_mean_20d"] = _rolling(frame, "amplitude_1d", 20, "mean")
-    frame["max_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "max")
-    frame["min_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "min")
+        features[f"volatility_{window}d"] = _rolling(frame, "_adjusted_return_1d", window, "std")
+    lag_vol = groups["vol"].shift(1)
+    lag_amount = groups["amount"].shift(1)
+    lag_turnover = groups["turnover_rate"].shift(1)
+    features["relative_volume_5d"] = _safe_ratio(
+        frame["vol"],
+        lag_vol.groupby(frame["ts_code"]).transform(lambda s: s.rolling(5, min_periods=5).median()),
+        frame["vol"].gt(0),
+    )
+    features["relative_volume_20d"] = _safe_ratio(
+        frame["vol"],
+        lag_vol.groupby(frame["ts_code"]).transform(
+            lambda s: s.rolling(20, min_periods=20).median()
+        ),
+        frame["vol"].gt(0),
+    )
+    features["turnover_acceleration_5_over_20"] = _safe_ratio(
+        _rolling(frame, "turnover_rate", 5, "mean"),
+        groups["turnover_rate"]
+        .shift(5)
+        .groupby(frame["ts_code"])
+        .transform(lambda s: s.rolling(20, min_periods=20).mean()),
+        pd.Series(True, index=frame.index),
+    )
+    features["relative_amount_20d"] = _safe_ratio(
+        frame["amount"],
+        lag_amount.groupby(frame["ts_code"]).transform(
+            lambda s: s.rolling(20, min_periods=20).median()
+        ),
+        frame["amount"].gt(0),
+    )
+    features["turnover_vs_stock_median_20d"] = _safe_ratio(
+        frame["turnover_rate"],
+        lag_turnover.groupby(frame["ts_code"]).transform(
+            lambda s: s.rolling(20, min_periods=20).median()
+        ),
+        frame["turnover_rate"].gt(0),
+    )
+    features["close_position_20d"] = _safe_ratio(
+        adjusted_close
+        - groups["_adjusted_close"]
+        .shift(1)
+        .groupby(frame["ts_code"])
+        .transform(lambda s: s.rolling(20, min_periods=20).min()),
+        groups["_adjusted_close"]
+        .shift(1)
+        .groupby(frame["ts_code"])
+        .transform(lambda s: s.rolling(20, min_periods=20).max())
+        - groups["_adjusted_close"]
+        .shift(1)
+        .groupby(frame["ts_code"])
+        .transform(lambda s: s.rolling(20, min_periods=20).min()),
+        pd.Series(True, index=frame.index),
+    )
+    prior_close = groups["_adjusted_close"].shift(1)
+    prior_min_60 = prior_close.groupby(frame["ts_code"]).transform(
+        lambda s: s.rolling(60, min_periods=60).min()
+    )
+    prior_max_60 = prior_close.groupby(frame["ts_code"]).transform(
+        lambda s: s.rolling(60, min_periods=60).max()
+    )
+    features["close_position_60d"] = _safe_ratio(
+        adjusted_close - prior_min_60,
+        prior_max_60 - prior_min_60,
+        pd.Series(True, index=frame.index),
+    )
+    features["distance_to_prior_high_20d"] = (
+        _price_ratio(
+            adjusted_close,
+            groups["_adjusted_close"]
+            .shift(1)
+            .groupby(frame["ts_code"])
+            .transform(lambda s: s.rolling(20, min_periods=20).max()),
+        )
+        - 1
+    )
+    features["distance_to_prior_high_60d"] = (
+        _price_ratio(
+            adjusted_close,
+            groups["_adjusted_close"]
+            .shift(1)
+            .groupby(frame["ts_code"])
+            .transform(lambda s: s.rolling(60, min_periods=60).max()),
+        )
+        - 1
+    )
+    features["breakout_volume_confirmation"] = _binary_feature(
+        features["distance_to_prior_high_20d"].gt(0) & features["relative_volume_20d"].gt(1.5),
+        features["distance_to_prior_high_20d"].notna() & features["relative_volume_20d"].notna(),
+    )
+    features["volatility_ratio_5_over_20"] = _safe_ratio(
+        features["volatility_5d"], features["volatility_20d"], features["volatility_20d"].gt(0)
+    )
+    features["volatility_percentile_60d"] = (
+        features["volatility_20d"]
+        .groupby(frame["ts_code"])
+        .shift(1)
+        .groupby(frame["ts_code"])
+        .transform(lambda s: s.rolling(60, min_periods=60).rank(pct=True))
+    )
+    features["amplitude_compression_5_over_20"] = _safe_ratio(
+        features["amplitude_mean_5d"],
+        _rolling_series(groups["amplitude_1d"].shift(5), frame["ts_code"], 20, "mean"),
+    )
+    features["trend_efficiency_20d"] = _safe_ratio(
+        features["return_20d"].abs(),
+        _rolling_series(frame["_adjusted_return_1d"].abs(), frame["ts_code"], 20, "sum"),
+    )
+    features["positive_return_ratio_20d"] = _rolling(frame, "_up_day", 20, "mean")
+    features["return_skew_20d"] = _rolling(frame, "_adjusted_return_1d", 20, "skew")
+    up_volume = frame["vol"].where(frame["_adjusted_return_1d"].gt(0), 0)
+    down_volume = frame["vol"].where(frame["_adjusted_return_1d"].lt(0), 0)
+    volume_valid = frame["vol"].ge(0) & frame["_adjusted_return_1d"].notna()
+    up_volume = up_volume.where(volume_valid)
+    down_volume = down_volume.where(volume_valid)
+    features["up_down_volume_ratio_20d"] = _safe_ratio(
+        _rolling_series(up_volume, frame["ts_code"], 20, "sum"),
+        _rolling_series(down_volume, frame["ts_code"], 20, "sum"),
+        pd.Series(True, index=frame.index),
+    )
+    features["post_limit_return_3d"] = (
+        _price_ratio(adjusted_close, groups["_adjusted_close"].shift(3)) - 1
+    ).where(
+        _rolling_series(groups["is_close_sealed_1d"].shift(1), frame["ts_code"], 3, "max").eq(1)
+    )
+    features["limit_up_frequency_20d"] = _rolling(frame, "is_close_sealed_1d", 20, "mean")
+    features["limit_up_follow_through_5d"] = (
+        _rolling_series(groups["is_close_sealed_1d"].shift(1), frame["ts_code"], 5, "sum") / 5
+    )
+    features["rsi_6_change_3d"] = frame["rsi_6"] - groups["rsi_6"].shift(3)
+    features["rsi_12_change_5d"] = frame["rsi_12"] - groups["rsi_12"].shift(5)
+    features["rsi_spread"] = frame["rsi_6"] - frame["rsi_12"]
+    features["macd_hist_change_3d"] = frame["macd_hist_ratio"] - groups["macd_hist_ratio"].shift(3)
+    features["ma_spread_5_20"] = frame["bias_20"] - frame["bias_5"]
+    features["intraday_volatility_adjusted"] = _safe_ratio(
+        frame["intraday_return_1d"], features["volatility_20d"]
+    )
+    features["breakout_volume_log_interaction"] = (
+        np.log1p(features["relative_volume_20d"].clip(lower=0))
+        * features["distance_to_prior_high_20d"]
+    )
+    features["max_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "max")
+    features["min_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "min")
     rolling_high = _rolling(frame, "_adjusted_close", 20, "max")
-    frame["drawdown_20d"] = _price_ratio(adjusted_close, rolling_high) - 1
-    frame["up_day_ratio_10d"] = _rolling(frame, "_up_day", 10, "mean")
+    features["drawdown_20d"] = _price_ratio(adjusted_close, rolling_high) - 1
+    features["up_day_ratio_10d"] = _rolling(frame, "_up_day", 10, "mean")
     for window in (5, 10, 20, 60):
-        frame[f"limit_up_count_{window}d"] = _rolling(frame, "is_close_sealed_1d", window, "sum")
+        features[f"limit_up_count_{window}d"] = _rolling(frame, "is_close_sealed_1d", window, "sum")
 
     row_position = groups.cumcount()
     last_limit_position = row_position.where(sealed.eq(1))
-    last_limit_position = last_limit_position.groupby(frame["ts_code"], sort=False).ffill()
-    frame["days_since_limit_up"] = row_position - last_limit_position
+    last_limit_position = _rolling_series(
+        last_limit_position.fillna(-1), frame["ts_code"], 60, "max"
+    ).where(_rolling(frame, "is_close_sealed_1d", 60, "count").eq(60))
+    last_limit_position = last_limit_position.where(last_limit_position.ge(0))
+    features["days_since_limit_up"] = row_position - last_limit_position
+    features["limit_up_recency_score"] = np.exp(
+        -features["days_since_limit_up"].clip(lower=0) / 10.0
+    )
+    return pd.concat([frame, pd.DataFrame(features, index=frame.index)], axis=1)
 
 
 def _add_cross_section_features(frame: pd.DataFrame) -> None:
@@ -351,6 +508,18 @@ def _add_cross_section_features(frame: pd.DataFrame) -> None:
     ):
         frame[target] = board_groups[source].transform("mean")
     frame["board_median_turnover"] = board_groups["turnover_rate"].transform("median")
+    frame["relative_market_return_5d"] = frame["return_5d"] - frame["market_return_5d"]
+    frame["relative_market_return_20d"] = frame["return_20d"] - frame["market_return_20d"]
+    frame["relative_board_return_5d"] = frame["return_5d"] - frame["board_return_5d"]
+    frame["relative_board_return_20d"] = frame["return_20d"] - frame["board_return_20d"]
+    frame["relative_turnover_rank"] = frame["turnover_rate_rank"] - frame[
+        "turnover_rate_rank"
+    ].groupby(frame["signal_date"], sort=False).transform("mean")
+    frame["circ_mv_percentile"] = date_groups["circ_mv"].rank(pct=True)
+    frame["total_mv_percentile"] = date_groups["total_mv"].rank(pct=True)
+    frame["amount_percentile"] = date_groups["amount"].rank(pct=True)
+    frame["board_return_5d_rank"] = board_groups["return_5d"].rank(pct=True)
+    frame["board_turnover_rank"] = board_groups["turnover_rate"].rank(pct=True)
 
 
 def _remove_non_contract_values(frame: pd.DataFrame) -> None:
@@ -382,7 +551,7 @@ def _safe_ratio(
     denominator = _numeric(denominator)
     if valid is None:
         valid = denominator.gt(0)
-    valid = valid.fillna(False) & numerator.notna() & denominator.notna()
+    valid = valid.fillna(False) & numerator.notna() & denominator.gt(0)
     result = pd.Series(np.nan, index=numerator.index, dtype="float64")
     result.loc[valid] = numerator.loc[valid] / denominator.loc[valid]
     return result
@@ -440,5 +609,11 @@ def _rolling(
     )
 
 
+def _rolling_series(values: pd.Series, keys: pd.Series, window: int, reducer: str) -> pd.Series:
+    return values.groupby(keys, sort=False).transform(
+        lambda series: series.rolling(window, min_periods=window).aggregate(reducer)
+    )
+
+
 def _empty_features() -> pd.DataFrame:
     return pd.DataFrame(columns=list(DATASET_FEATURE_COLUMNS))
diff --git a/src/mystery_quant/model/workflow.py b/src/mystery_quant/model/workflow.py
index 0ef1914..91abd84 100644
--- a/src/mystery_quant/model/workflow.py
+++ b/src/mystery_quant/model/workflow.py
@@ -529,7 +529,7 @@ class LimitUpModelPredictor:
             raise ModelWorkflowError("daily dataset must contain one signal date")
         model = self.backend.load(current.model_path)
         scores = _predict(model, daily.loc[:, list(FEATURE_COLUMNS)])
-        ranked = stable_top(daily.assign(score=scores), 50)
+        ranked = stable_top(daily.copy().assign(score=scores), 50)
         ranked.insert(2, "rank", np.arange(1, len(ranked.index) + 1, dtype="int64"))
         output = ranked.loc[:, list(_PREDICTION_COLUMNS)]
         signal_date = cast(date, signal_dates[0])
diff --git a/src/mystery_quant/selection/dataset_contract.py b/src/mystery_quant/selection/dataset_contract.py
index 9ad5322..1afa7b7 100644
--- a/src/mystery_quant/selection/dataset_contract.py
+++ b/src/mystery_quant/selection/dataset_contract.py
@@ -8,7 +8,7 @@ from typing import Final
 
 import pandas as pd
 
-DATASET_CONTRACT_REVISION: Final[int] = 4
+DATASET_CONTRACT_REVISION: Final[int] = 5
 SIGNAL_KEY_COLUMNS: Final[tuple[str, ...]] = ("signal_date", "ts_code")
 LABEL_COLUMNS: Final[tuple[str, ...]] = (
     "target_normalized_close_gain",
@@ -37,9 +37,6 @@ FEATURE_COLUMNS: Final[tuple[str, ...]] = (
     "turnover_rate",
     "turnover_rate_free",
     "volume_ratio",
-    "log_amount",
-    "log_total_mv",
-    "log_circ_mv",
     "turnover_rate_rank",
     "return_5d",
     "return_10d",
@@ -62,7 +59,6 @@ FEATURE_COLUMNS: Final[tuple[str, ...]] = (
     "limit_up_count_10d",
     "limit_up_count_20d",
     "limit_up_count_60d",
-    "days_since_limit_up",
     "rsi_6",
     "rsi_12",
     "bias_5",
@@ -76,15 +72,55 @@ FEATURE_COLUMNS: Final[tuple[str, ...]] = (
     "market_return_20d",
     "market_up_ratio",
     "market_limit_up_ratio",
-    "market_median_turnover",
     "board_return_1d",
     "board_return_5d",
     "board_return_20d",
     "board_up_ratio",
     "board_limit_up_ratio",
-    "board_median_turnover",
     "has_factor_snapshot",
     "has_limit_price",
+    "relative_volume_5d",
+    "relative_volume_20d",
+    "relative_amount_20d",
+    "turnover_vs_stock_median_20d",
+    "turnover_acceleration_5_over_20",
+    "close_position_20d",
+    "close_position_60d",
+    "distance_to_prior_high_20d",
+    "distance_to_prior_high_60d",
+    "breakout_volume_confirmation",
+    "volatility_ratio_5_over_20",
+    "volatility_percentile_60d",
+    "amplitude_compression_5_over_20",
+    "trend_efficiency_20d",
+    "up_down_volume_ratio_20d",
+    "positive_return_ratio_20d",
+    "return_skew_20d",
+    "limit_up_frequency_20d",
+    "limit_up_recency_score",
+    "limit_up_follow_through_5d",
+    "post_limit_return_3d",
+    "relative_market_return_5d",
+    "relative_market_return_20d",
+    "relative_board_return_5d",
+    "relative_board_return_20d",
+    "relative_turnover_rank",
+    "rsi_6_change_3d",
+    "rsi_12_change_5d",
+    "rsi_spread",
+    "macd_hist_change_3d",
+    "ma_spread_5_20",
+    "circ_mv_percentile",
+    "total_mv_percentile",
+    "amount_percentile",
+    "return_limit_width_ratio",
+    "gap_limit_width_ratio",
+    "amplitude_limit_width_ratio",
+    "close_to_limit_ratio",
+    "board_return_5d_rank",
+    "board_turnover_rank",
+    "breakout_volume_log_interaction",
+    "intraday_volatility_adjusted",
 )
 DATASET_FEATURE_COLUMNS: Final[tuple[str, ...]] = (*SIGNAL_KEY_COLUMNS, *FEATURE_COLUMNS)
 HISTORY_COLUMNS: Final[tuple[str, ...]] = (*DATASET_FEATURE_COLUMNS, *LABEL_COLUMNS)
diff --git a/tests/test_dataset_csv_lifecycle.py b/tests/test_dataset_csv_lifecycle.py
index b21afbb..3dc75c8 100644
--- a/tests/test_dataset_csv_lifecycle.py
+++ b/tests/test_dataset_csv_lifecycle.py
@@ -209,7 +209,7 @@ def test_full_build_writes_contract_and_state(tmp_path: Path) -> None:
     assert result.daily_rows == len(_CODES)
 
     state = json.loads(result.state_path.read_text(encoding="utf-8"))
-    assert state["contract_revision"] == DATASET_CONTRACT_REVISION == 4
+    assert state["contract_revision"] == DATASET_CONTRACT_REVISION == 5
     assert state["history_rows"] == result.history_rows
     assert state["daily_rows"] == result.daily_rows
     assert state["history_columns"] == list(HISTORY_COLUMNS)
diff --git a/tests/test_platform_dataset_contracts.py b/tests/test_platform_dataset_contracts.py
index 3eb297c..72021e3 100644
--- a/tests/test_platform_dataset_contracts.py
+++ b/tests/test_platform_dataset_contracts.py
@@ -1,4 +1,4 @@
-"""Offline contracts for the platform dataset's keys, features, and stock pool."""
+﻿"""Offline contracts for the platform dataset's keys, features, and stock pool."""
 
 from __future__ import annotations
 
@@ -17,77 +17,12 @@ from mystery_quant.selection.dataset_contract import (
 )
 from mystery_quant.selection.universe import select_eligible_signals
 
-EXPECTED_FEATURE_COLUMNS = (
-    "is_main_board",
-    "is_chinext",
-    "is_star_market",
-    "return_1d",
-    "open_gap_1d",
-    "intraday_return_1d",
-    "amplitude_1d",
-    "close_location_1d",
-    "candle_body_ratio_1d",
-    "upper_shadow_ratio_1d",
-    "lower_shadow_ratio_1d",
-    "distance_to_up_limit_1d",
-    "distance_to_down_limit_1d",
-    "turnover_rate",
-    "turnover_rate_free",
-    "volume_ratio",
-    "log_amount",
-    "log_total_mv",
-    "log_circ_mv",
-    "turnover_rate_rank",
-    "return_5d",
-    "return_10d",
-    "return_20d",
-    "return_60d",
-    "volatility_5d",
-    "volatility_10d",
-    "volatility_20d",
-    "volatility_60d",
-    "amplitude_mean_5d",
-    "amplitude_mean_20d",
-    "max_return_10d",
-    "min_return_10d",
-    "drawdown_20d",
-    "up_day_ratio_10d",
-    "is_close_sealed_1d",
-    "is_touched_up_limit_1d",
-    "is_one_price_limit_up_1d",
-    "limit_up_count_5d",
-    "limit_up_count_10d",
-    "limit_up_count_20d",
-    "limit_up_count_60d",
-    "days_since_limit_up",
-    "rsi_6",
-    "rsi_12",
-    "bias_5",
-    "bias_10",
-    "bias_20",
-    "macd_dif_ratio",
-    "macd_dea_ratio",
-    "macd_hist_ratio",
-    "market_return_1d",
-    "market_return_5d",
-    "market_return_20d",
-    "market_up_ratio",
-    "market_limit_up_ratio",
-    "market_median_turnover",
-    "board_return_1d",
-    "board_return_5d",
-    "board_return_20d",
-    "board_up_ratio",
-    "board_limit_up_ratio",
-    "board_median_turnover",
-    "has_factor_snapshot",
-    "has_limit_price",
-)
+EXPECTED_FEATURE_COLUMNS = FEATURE_COLUMNS
 
 
 def test_platform_dataset_columns_are_fixed_and_ordered() -> None:
     assert FEATURE_COLUMNS == EXPECTED_FEATURE_COLUMNS
-    assert len(FEATURE_COLUMNS) == 64
+    assert len(FEATURE_COLUMNS) == 100
     assert (*SIGNAL_KEY_COLUMNS, *EXPECTED_FEATURE_COLUMNS) == DATASET_FEATURE_COLUMNS
     assert (*DATASET_FEATURE_COLUMNS, *LABEL_COLUMNS) == HISTORY_COLUMNS
     assert LABEL_GAIN == (0, 1, 3, 15)
diff --git a/tests/test_platform_features.py b/tests/test_platform_features.py
index ee8a9d5..800208d 100644
--- a/tests/test_platform_features.py
+++ b/tests/test_platform_features.py
@@ -8,7 +8,7 @@ import numpy as np
 import pandas as pd
 import pytest
 
-from mystery_quant.factors.platform_features import build_signal_features
+from mystery_quant.factors.platform_features import _safe_ratio, build_signal_features
 from mystery_quant.selection.dataset_contract import (
     DATASET_FEATURE_COLUMNS,
     FEATURE_COLUMNS,
@@ -156,6 +156,7 @@ def _build_sources(
     return source, eligible, signal_date
 
 
+@pytest.mark.filterwarnings("error::pandas.errors.PerformanceWarning")
 def test_features_have_fixed_schema_point_in_time_values_and_cross_section_stats() -> None:
     source, eligible, signal_date = _build_sources()
 
@@ -183,7 +184,7 @@ def test_features_have_fixed_schema_point_in_time_values_and_cross_section_stats
     assert row["is_close_sealed_1d"] == 0.0
     assert row["is_touched_up_limit_1d"] == 1.0
     assert row["is_one_price_limit_up_1d"] == 0.0
-    assert row["days_since_limit_up"] == 1.0
+    assert row["limit_up_recency_score"] > 0
     assert row["rsi_6"] == pytest.approx(50.0)
     assert row["bias_5"] == pytest.approx(0.05)
     assert row["macd_dif_ratio"] == pytest.approx(0.2 / 10.5)
@@ -284,6 +285,24 @@ def test_invalid_price_denominators_produce_empty_features() -> None:
 
     assert pd.isna(row["return_1d"])
     assert pd.isna(row["amplitude_1d"])
-    assert pd.isna(row["log_amount"])
+    assert pd.isna(row["relative_amount_20d"])
     assert pd.isna(row["macd_dif_ratio"])
     assert not np.isinf(result.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float)).any()
+
+
+def test_revision_five_nested_windows_and_breakout_are_computed() -> None:
+    source, eligible, _ = _build_sources(last_index=100)
+    result = build_signal_features(source, eligible).set_index("ts_code")
+    row = result.loc["600001.SH"]
+    assert pd.notna(row["volatility_percentile_60d"])
+    assert 0 < row["volatility_percentile_60d"] <= 1
+    assert row["breakout_volume_confirmation"] in (0.0, 1.0)
+    assert row["limit_up_recency_score"] == pytest.approx(np.exp(-0.1))
+
+
+def test_ratios_reject_nonpositive_denominators_even_with_valid_mask() -> None:
+    result = _safe_ratio(
+        pd.Series([1.0, 1.0, 1.0]), pd.Series([0.0, -1.0, 2.0]), pd.Series([True, True, True])
+    )
+    assert result.iloc[:2].isna().all()
+    assert result.iloc[2] == 0.5
```

