# 平台数据集与模型 CPU / 低内存优化开发方案

**状态**：待实施

**日期**：2026-09-09

**目标执行者**：GPT-5.6 Luna Max 或后续编程代理

## 1. 目标与执行边界

本方案优化现有 revision 4 数据集、revision 2 LightGBM LambdaRank 模型在低配 CPU
机器上的缓存开销、重复分箱和优化阶段峰值内存。优化不得改变模型研究问题、数据合同或晋级标准。

执行者开始前必须完整读取：

1. `AGENTS.md`
2. `docs/coding-standard.md`
3. `docs/architecture.md`
4. `docs/platform-dataset-model-development-plan.md`
5. `docs/archive/limit-up-experiment-history.md`

本轮开发授权仅包括代码修改和小型合成数据冒烟测试。执行者不得代替用户运行完整测试、正式缓存
迁移、数据集构建、模型训练或 36 次优化；这些长时间任务只能提供命令，由用户手动执行后再做
只读验收。

明确不做：

- 不修改 64 个特征、四级标签、`label_gain=[0,1,3,15]` 或时间安全边界。
- 不修改 Top50 收盘候选、未来开盘门控 Top10、60 日外层验证或三个 60 日内层时间折。
- 不修改 12 个注册配方、默认 `target_aligned_label_only`、bootstrap 或结构门槛。
- 不增加 GPU 模式、自动硬件探测、自动降配、内存监控依赖或第二套模型 backend。
- 不修改 raw schema、DuckDB、CSV 列合同、平台执行顺序、交易策略或回测。
- 不自动清理旧缓存、临时目录、模型运行、报告或当前指针。
- 不访问供应商，不执行正式重建、训练、优化、晋级、commit 或 push。

## 2. 现状与证据

2026-09-09 的只读检查结果：

| 项目 | 当前观测 |
| --- | ---: |
| 运行机器 | Intel i7-6500U，2 核 4 线程，8 GiB 内存 |
| `history.csv` | 10,444,874 行，10,776,680,798 bytes，约 10.04 GiB |
| `daily.csv` | 5,007 行，约 4.8 MiB |
| `state.json` | 659,813 bytes，约 0.63 MiB |
| 当前 revision 4 训练文本缓存 | `train.csv` 约 8.60 GiB |
| 当前模型 | revision 2，`target_aligned_label_only`，best iteration 331 |

正式基线的外层研究验证为：开盘门控 P@10 13.33%（80/600）、原始 P@10 12.17%、Top50
Recall 8.27%、NDCG@50 12.19%。这些数值不是独立样本外成绩或收益结论，只用于确认当前合同和
后续性能改造没有改变模型语义。

评审时仍有一个用户启动的 `model train --optimize --progress` 进程在运行。实施代码前必须再次
只读检查进程、最新优化报告和 `current.json`；进程未结束时不得改动其正在使用的源代码或缓存，
更不得终止进程。该次优化的结果只决定现有 12 配方是否晋级，不用于临时增加 CPU 配方。

## 3. 顾问建议评审

| 建议 | 结论 | 决策依据与替代方案 |
| --- | --- | --- |
| 保持 `force_col_wise=True` | 有效但已实现 | 继续保留；当前配方已经启用，无需新增模式 |
| 强制 `num_threads=1` | 证据不足 | 当前按 2 个物理核使用 2 线程；单线程通常增加训练时间，且未发现两线程不稳定证据 |
| 16 leaves、`min_data_in_leaf=1000` | 模型实验而非 CPU 开关 | 不加入正式配方；现有候选已有 24 leaves/1000 样本，先看已授权优化结果 |
| 0.025 学习率、2000 轮、150 轮早停 | 可能更慢且内容重复 | 现有 `slow_learning` 已使用 0.02、2500、150，不新增近重复候选 |
| 新增 CPU backend 和 `--cpu` | 不采纳 | LightGBM 当前默认即为 CPU；单实现子类和重复开关没有职责收益 |
| CPU 配方改为默认 | 不采纳 | 继续使用 `target_aligned_label_only`；参数变化必须走时间折和晋级门槛 |
| Top50 改为 Top30 | 不采纳 | 只少写 20 行，不能减少约 5,000 行全市场预测成本，并破坏开盘门控合同 |
| 预测只加载 40 个重要特征 | 不采纳 | 权重要求固定 64 列；单次 importance 不能证明稳定消融收益，也不会减少数据集构建成本 |
| 新增增量数据集开关 | 已实现 | 普通 `dataset build` 已只处理新增日期，不增加重复配置 |
| `state.json` 仅保留 30 日 | 不采纳 | 0.63 MiB 不是瓶颈；完整逐日指纹用于前缀兼容、内部缺口和源分区变化检测 |
| 二进制缓存和 Dataset 复用 | 采纳 | 直接作用于 8.60 GiB 文本缓存、重复解析、重复分箱和验证帧常驻内存 |

历史实验进一步限制了可接受的方向：复杂 48-leaf 候选没有稳定优于强基线；232 列宽表的新增
特征组没有通过消融；P@10 点估计改善也曾因配对 bootstrap 下界非正而被拒绝。因此不得把树
复杂度、训练窗口或特征裁剪包装成纯硬件优化，也不得绕过现行研究门槛。

## 4. 保持不变的合同

实现后必须保持：

- 数据集 revision 4、模型 revision 2 和有序 64 特征指纹不变。
- 训练仍按 `signal_date` 分组，不随机打散，不把 `t+1` 字段放入特征。
- 普通训练仍沿用兼容当前指针的注册配方，没有兼容指针时才使用代码默认配方。
- 显式 `model train --optimize` 仍依次完成两阶段 12 配方、三个时间折，共 36 次内层训练。
- 外层 60 日不得参与候选选择；候选的 bootstrap、非劣和结构约束不变。
- 预测仍加载全部 64 特征，对全量 `daily.csv` 打分后稳定输出 Top50。
- `mystery-quant run` 不自动触发优化，也不新增缓存准备阶段。
- 模型权重、验证报告、不可变运行目录和 `current.json` 格式保持兼容。

## 5. 开发批次一：LightGBM 二进制缓存

### 5.1 新命令与返回值

新增唯一一个 CLI 入口：

```text
mystery-quant model prepare-cache --progress
```

该命令只校验正式数据集并准备当前数据指纹的模型缓存。它不得训练模型、写模型运行目录、生成
优化报告或修改 `current.json`。

增加 `ModelCacheResult`，至少包含：

- `mode`: `built`、`upgraded` 或 `reused`；
- `dataset_fingerprint` 和 `cache_format_revision`；
- 训练及验证行数；
- `train_path`、`validation_path`、`validation_rows_path`；
- 三个文件的字节数；
- 本次缓存准备总耗时。

CLI 展示以上摘要。错误沿用模型 CLI 的脱敏失败边界；空或不兼容数据继续使用既有
`ModelDataError` / `ModelWorkflowError`，不新建企业级状态机。

### 5.2 缓存 v2 合同

一个数据集指纹目录的正式文件为：

```text
cache/<dataset_fingerprint>/
├── train.bin
├── validation.bin
├── validation_rows.csv
├── metadata.json
└── optimization/
    ├── fold_1_validation_rows.csv
    ├── fold_2_validation_rows.csv
    ├── fold_3_validation_rows.csv
    └── metadata.json
```

`metadata.json` 增加并校验：

- `cache_format_revision=2`；
- 生成二进制的 LightGBM 版本；
- 数据集指纹、数据集 schema 指纹和 64 特征合同指纹；
- 训练/验证日期及完整 `train_groups`、`validation_groups`；
- 三个正式文件的相对文件名、行数和字节数；
- 特征数量和有序特征名。

二进制缓存只缓存 LightGBM 的离散 Dataset，不固化日期衰减权重。每个配方、每个 fold 仍在训练
前根据自己的半衰期设置权重。group 也必须在二进制加载后按元数据重新设置，不能假定文件中的
附属字段足够。

### 5.3 创建与升级流程

保留现有分块读取 `history.csv` 的逻辑。缓存不存在时，先在数据指纹目录旁的唯一临时目录写出
无表头数字 `train.csv`、`validation.csv` 和带审计列的 `validation_rows.csv`，不得一次把历史
CSV 读入内存。

LightGBM 转换按以下固定顺序执行：

1. 从训练文本创建 Dataset，沿用 `label_column=0`、`feature_pre_filter=false` 和固定特征顺序，
   仅在文本加载阶段增加 `two_round=true`。
2. 设置训练 group，构造 Dataset，并将二进制写到同目录唯一临时文件。
3. 以训练 Dataset 为 reference 构造验证 Dataset，设置验证 group，再写验证二进制临时文件。
4. 从两个二进制临时文件重新加载，校验行数、64 个特征、特征顺序、group 行数总和及可构造性。
5. 只有两个二进制都通过校验，才原子安装 `train.bin`、`validation.bin` 和 v2 元数据。
6. 元数据已指向二进制后再删除同一缓存目录内被替代的 `train.csv`、`validation.csv`。删除失败只
   留下冗余文件，不得使已验证缓存失败。

任何转换、校验或元数据安装失败都必须保留原 v1 文本缓存及旧元数据；首次创建失败则删除本次
唯一临时目录，不影响其他数据指纹缓存。

旧缓存按以下规则兼容：

- 旧元数据、`train.csv` 和 `validation.csv` 完整时，`prepare-cache` 直接升级，不重新扫描
  `history.csv`。
- v2 元数据和二进制完整且 LightGBM 版本、数据及特征指纹一致时返回 `reused`。
- 二进制不兼容但原文本仍在时重新转换；没有文本时通过现有分块流程从正式历史 CSV 重建。
- 不扫描或删除其他数据指纹目录，不处理无明确归属的中断残留。

LightGBM 官方 Python API 支持 `Dataset.save_binary()` 和直接加载二进制 Dataset；`two_round` 仅用于
超大文本文件的低内存加载。实现以官方文档为准：

- [LightGBM Dataset 二进制接口](https://lightgbm.readthedocs.io/en/latest/pythonapi/lightgbm.Dataset.html)
- [LightGBM IO 与内存参数](https://lightgbm.readthedocs.io/en/latest/Parameters.html)

### 5.4 训练工作流接入

`model train` 和 `model train --optimize` 在真正训练前调用同一缓存准备函数：

- compatible current 在普通训练中仍优先返回 `skipped_unchanged`，不得为了升级缓存强制重训；
- 用户需要单独升级未被训练路径访问的当前缓存时运行 `model prepare-cache`；
- 新缓存第一次被训练使用时，训练可直接复用本次已构造的 Dataset，避免为“先保存再加载”重复
  完整分箱；
- 后续进程只从二进制加载，不再解析大型训练文本。

可以扩展现有 `RankingBackend` 协议以暴露缓存准备能力，测试 fake 必须实现相同最小接口。不要
新增只有一个生产实现的 `LightGBMBackendCPU`。

## 6. 开发批次二：优化循环降低峰值

### 6.1 fold 优先执行

保持阶段一完成后才能确定阶段二 parent 的顺序。在每个阶段内部，将当前的 recipe 优先循环改为
fold 优先：

```text
stage one: fold 1 -> 2 recipes, fold 2 -> 2 recipes, fold 3 -> 2 recipes
select stage-one winner
stage two: fold 1 -> 10 recipes, fold 2 -> 10 recipes, fold 3 -> 10 recipes
select final inner candidate
```

训练次数仍为 `2 * 3 + 10 * 3 = 36`。报告中 trial 的逻辑键仍是
`(recipe_id, fold_id)`；持久化顺序可以改变，但候选评估和确定性 tie-break 不得改变。

### 6.2 Dataset 生命周期

`LightGBMTuningSession` 一次只保留一个 active fold：

- 进入新 fold 时，从共享训练二进制创建一次训练 subset 和一次验证 subset；
- 同一阶段同一 fold 的全部配方复用这两个 Dataset；
- 切换 fold 或阶段时释放上一 fold 的训练、验证和 Booster 引用；
- 不同时常驻三个大型 fold subset；
- 外层训练继续复用完整的预外层训练 Dataset。

每次配方训练前都必须覆盖训练权重。存在半衰期时重新计算并设置完整行权重；未来若注册配方的
半衰期为 `None`，必须显式 `set_weight(None)`，防止沿用前一配方权重。

### 6.3 验证帧生命周期

删除 `TemporalModelOptimizer` 持有三个 fold DataFrame 的字典缓存。每个 fold 只读取一个
`validation_rows.csv`，供该 fold 当前阶段的全部配方预测和评估，完成后立即释放。trial 结果只
保留逐日指标、best iteration、耗时和必要训练历史，不保留模型或完整验证行。

## 7. 开发批次三：进度和性能证据

沿用现有 `progress_callback`，增加低频阶段事件：

- `model-cache-scan`：累计扫描行数；
- `model-cache-convert`：训练/验证转换开始与完成；
- `model-cache-ready`：mode、格式、行数、文件大小和总耗时；
- `model-optimize-fold-prepare`：stage、fold、行数和构造耗时；
- 现有 `model-optimize` 与 `model-optimize-fold`：继续输出 recipe、fold、best iteration、训练耗时
  和验证指标。

优化报告增加一个 `cache` 对象，记录缓存 revision、是否命中、训练/验证二进制字节数和准备
耗时。每个 trial 的 `elapsed_seconds` 继续只代表该次训练加评估，不把一次性的缓存准备时间
重复算入 36 个 trial。

不增加 `psutil`。Python `tracemalloc` 不能准确覆盖 LightGBM 原生内存，也不作为峰值内存证据；
8 GiB 机器的峰值由用户在正式手动任务中从操作系统观察并记录。

不得预先写“训练从 30-60 分钟降到 8-15 分钟”“预测毫秒级提升”或“精度不变”等未经实测的
结论。报告只记录运行事实。

## 8. 数据集侧决策

本轮不修改数据集代码：

- 普通构建已经基于状态只处理待新增信号日，并为滚动特征读取必要的 60 日历史；无需新增
  `incremental_dataset`。
- `dataset_batch_size` 已由 `config/settings.yaml` 和环境变量配置。当前 20 日批次已经在 8 GiB
  机器完成 revision 4 全量构建；没有 profile 证据前不改变默认值。
- 降低 batch size 会增加重叠 60 日窗口的重复查询，未必节省总时间；增大 batch size 又可能提高
  pandas 峰值内存，因此不自动按硬件调整。
- `history.csv` 继续保留 CSV 合同和原数值精度。不引入 Parquet、float32 重写或新依赖。
- `state.json` 继续保留完整逐日统计、内容指纹和源分区指纹。

数据集性能只有在后续独立 profile 证明具体函数或 SQL 是热路径后才另立任务，不在本轮凭推测
重写特征计算。

## 9. 预计修改范围

实现应优先落在现有边界，预计涉及：

- `src/mystery_quant/model/data.py`：缓存 revision、元数据、原子升级和路径加载；
- `src/mystery_quant/model/backend.py`：二进制构造/加载、active fold Dataset 复用和权重重置；
- `src/mystery_quant/model/workflow.py`：缓存准备工作流、结果与优化报告证据；
- `src/mystery_quant/model/optimization.py`：阶段内 fold 优先循环和单验证帧生命周期；
- `src/mystery_quant/cli/model_workflows.py`、`cli/presentation.py`：注册并展示 `prepare-cache`；
- `tests/test_model_cpu_optimization.py`：本方案专用的小型离线测试。

不要修改 `selection.dataset_contract`、正式配方内容、数据集模块或配置文件。若实现过程中发现必须
改变这些边界，应停止扩大范围并单独报告，而不是自行修改合同。

## 10. 实施代理的冒烟测试

测试全部使用临时目录、小型 CSV、合成 DataFrame 和 fake backend；不得读取正式历史 CSV、正式
缓存或真实权重。新增测试至少覆盖：

1. v1 文本缓存成功升级为 v2 二进制，元数据和行/列/group 校验正确。
2. v2 热缓存直接命中，不重新读取历史 CSV 或改写二进制。
3. 转换、重载校验或元数据安装失败时，原 v1 文件和元数据保持可用。
4. LightGBM 版本、数据指纹或特征指纹不匹配时拒绝直接复用。
5. 相同小型数据、配方和种子从文本与二进制训练，best iteration、预测及排序指标在严格浮点容差
   内一致。
6. stage one 和 stage two 分别按 fold 优先执行，总 trial 数仍为 36，每个逻辑键唯一。
7. 同一 fold 的 Dataset 构造次数由 12 次降为每阶段 1 次，且任一时刻只保留一个 active fold。
8. 126/252/504 半衰期连续切换时权重正确覆盖；`None` 显式清空旧权重。
9. 每个 fold 的验证 CSV 按阶段单次读取，优化器不保留三个完整 DataFrame。
10. `model prepare-cache` 不创建模型 run、优化报告或修改既有 `current.json`。

实施代理只运行以下快速检查：

```text
uv run --no-sync ruff check <本次修改文件>
uv run --no-sync ruff format --check <本次修改文件>
uv run --no-sync mypy src
uv run --no-sync pytest tests/test_model_cpu_optimization.py
uv run --no-sync mystery-quant model prepare-cache --help
git diff --check
```

如果专用测试意外变成长时间真实训练，应缩小合成数据和 boost rounds，而不是继续占用正式机器。
冒烟测试通过只证明代码路径可工作，不得表述为完整回归、正式缓存迁移或模型效果验收。

## 11. 仅由用户手动运行的命令

实施代理完成代码和冒烟测试后，只向用户提供以下命令，不得自行启动。

### 11.1 完整离线门禁

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

### 11.2 正式缓存准备或升级

先确认没有训练或优化进程，再执行：

```text
uv run --no-sync mystery-quant model prepare-cache --progress
```

该命令应输出数据指纹、`built/upgraded/reused`、行数、二进制大小和耗时。用户记录操作系统观察到
的峰值内存。不得为了腾空间自动删除其他缓存；旧目录清理另行审计和授权。

### 11.3 普通训练验证

```text
uv run --no-sync mystery-quant model train --progress
```

若当前模型和数据指纹完全一致，正常结果可以是 `skipped_unchanged`；不得增加 `--force` 或篡改
指纹只为制造训练。需要真实训练证据时，等待后续合法数据集指纹变化。

### 11.4 完整受控优化

```text
uv run --no-sync mystery-quant model train --optimize --progress
```

这是 36 次内层训练加必要外层评估的长任务。用户完成后，由代理只读检查进程状态、报告、运行
目录、`current.json`、配方元数据、指纹和指标；不得因候选被拒绝而放宽门槛或立即重跑。

### 11.5 数据集命令边界

本优化不要求重建数据集。只有 raw 新增后，用户才按原合同运行：

```text
uv run --no-sync mystery-quant dataset build --progress
```

不得为缓存格式变化运行 `dataset build --fresh`，不得访问供应商或手工覆盖正式 CSV。

## 12. 正式人工验收

代码功能验收：

- 8 GiB 机器能够完成缓存准备，不因文本文件大于物理内存而 OOM。
- 热缓存启动直接加载二进制，不重新解析大型训练文本。
- v2 的 `train.bin + validation.bin` 总大小小于被替代的 `train.csv + validation.csv`；若不满足，
  保留测量证据并停止自动删除文本。
- 中断或失败不会破坏原可用缓存、模型运行和 `current.json`。
- 其他数据指纹缓存没有被自动删除或改写。

模型语义验收：

- 仍执行 12 配方、3 折、36 个唯一 trial，stage-one winner 决定 stage-two parent。
- 基线与候选的参数、日期、组大小、固定种子和配方指纹不变。
- 同一输入的预测、逐日指标、bootstrap 和晋级结论在规定浮点容差内无漂移。
- 接受时只原子晋级已验证不可变运行；拒绝时保持旧指针。

性能证据至少记录：冷缓存准备耗时、热缓存加载耗时、二进制文件大小、每个 fold 构造耗时、36
个 trial 总耗时和操作系统峰值内存。没有旧版同口径数据时，只报告绝对值，不编造改善百分比。

## 13. 后续研究边界

16-leaf、更大 `min_data_in_leaf`、单线程、`max_bin`、训练窗口缩短或特征子集都可能改变模型结果，
不属于本轮工程优化。只有当前 revision 4 的 12 配方优化完成并经过只读验收后，才能根据报告另
立研究提案。新候选仍必须经过相同内层时间折、外层比较、配对 bootstrap、非劣和结构门槛，不能
因为运行更快直接设为默认。
