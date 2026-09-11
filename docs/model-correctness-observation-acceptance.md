# 阶段 B/C：GPT Luna Max 测试与验收交接

> 状态：业务代码已交付，尚未测试验收。本轮没有运行测试、静态检查、验证脚本、正式缓存构建、训练、优化或真实观察。
> 分工：GPT Luna Max 编写/调整测试并负责验收；所有长时间运行步骤提供命令，由用户手动执行。历史通过记录不能计入本轮验收。

## 1. 交付内容与验收范围

业务开发包含：严格训练折分箱、每 trial 原生 Dataset 隔离、构造后权重设置、训练语义版本、研究证据，以及独立前瞻观察入口。保持 64 特征、四级标签、12 配方/36 trials、NDCG@50 早停和现有正式晋级门槛。

| 子系统 | 主要入口 | 本轮状态 |
| --- | --- | --- |
| 严格折缓存 | `LightGBMBackend.prepare_folds`、`TemporalFold.prepared` | 已编码，未执行 |
| 训练隔离 | `LightGBMTuningSession`、`_set_date_weights`、`_train_model` | 已编码，未测试 |
| 语义与证据 | `TRAINING_SEMANTICS_REVISION=1`、`RankingTrainingResult.evidence`、`model.evidence` | 已编码，未测试 |
| 冻结观察 | `ModelObservationWorkflow.freeze/capture/evaluate` | 已编码，未运行观察 |
| 固定排名/统计 | `evaluate_saved_rankings`、`paired_moving_block_lower_bound` | 已编码，未验证数学结果 |
| CLI | `model prepare-cache --include-folds`、`model observe` | 已注册，未运行帮助或烟测 |

建议沿用 `tests/test_model_cpu_optimization.py`、`tests/test_model_workflows.py`、`tests/test_cli_contracts.py` 并新增 `tests/test_model_observation.py`。本轮未新增或修改测试文件，已有未提交测试属于此前工作，不能假设已经适配新接口。

公共接口变化须由 Luna 调整 fake：backend `prepare_cache` 新增 `retain_datasets`；backend 新增 `prepare_folds`；trainer `prepare_cache` 新增 `include_folds`；`TemporalFold.prepared` 保存严格折描述；`RankingTrainingResult.evidence` 有默认空映射。旧直接从全量 Dataset 调用 `train_fold` 的测试须显式准备严格折，不能通过恢复旧路径让测试通过。

## 2. 验收原则和执行顺序

1. 先阅读 AGENTS、编码规范、架构、唯一数据集模型合同及本文件；检查工作树，不回滚既有修改。
2. 只用合成 DataFrame、临时 CSV、fake backend 和小型真实 LightGBM Dataset 做离线测试，不读取真实历史 CSV、正式权重或活动 DuckDB。
3. 先补最小原生故障回归，再测缓存、训练隔离、观察流程和 CLI；不要用 fake 调用次数代替原生权重验收。
4. 测试失败应记录实际命令、退出码、失败定位和修复范围。修改代码后重跑相关测试，不能仅把预期改成错误行为。
5. 四项完整检查按项目顺序执行；预计长时间的命令交用户手动运行，等待真实结束再验收。
6. 离线通过后才进入手动正式缓存/模型操作，最后才开始新的冻结观察。观察不能补写成过去已经发生的样本外试验。

不要求本轮全部指标都改善。正确性验收必须证明训练按登记语义运行，而不是寻找更好的结果。任何真实优化仍需新的研究理由，本交接不安排重复 12 配方搜索。

## 3. 阶段 B 详细测试矩阵

### 3.1 原生日期权重

构造至少八个不同交易日、每日数量可变的合成排序组。直接检查 `get_field("weight")`，不只检查 `get_weight()` 的 Python 属性。

- 复现原故障形状：未构造 subset 设置权重后再构造。不要把依赖某版 LightGBM 原故障仍存在作为产品必须失败的断言；真正回归断言放在修正后的共同入口。
- 对 126/252/504 半衰期逐行比较 `0.5 ** (age / half_life)`；同日权重相同，最新日期为 1，日期年龄按组而非股票行数计算。
- 配方从加权切换无权重，原生字段应为空；切回加权正确重设。
- 覆盖普通训练、严格内层、外层及训练窗口 subset；确保外层验证没有被赋训练日期权重。
- `weight_count/min/max/sha256` 与原生数组一致；无权重报告使用空值，不伪造全一数组摘要。

### 3.2 配方状态与一字板开关

小型原生 LightGBM，固定种子和两线程，验证 A 单独运行、B→A、C→A、跨折→A 的 A 结果：best iteration 一致、预测 `rtol=1e-6, atol=1e-7` 内一致、确定性排名和逐日指标一致。

至少包含改变日期半衰期、bagging、feature contribution 和树复杂度的前置候选。确认每 trial 创建新的原生对象，结束后没有 session 持有其训练和验证对象；允许复用文件，不允许复用可变候选状态。

构造只有一字板列具备明显预测信号的合成数据，降低测试配方最小叶样本以适配小样本；禁用时该列分裂为零，启用时存在分裂并影响预测。该测试配方仅在测试内使用，不注册到生产候选。检查报告包含 gain/split 和实际 `feature_contri`。

### 3.3 严格分箱与缓存

构造训练期特征在小范围、验证期有明显极端值的两个版本。固定训练行不变，仅修改验证/其后特征：

- 本折训练 Dataset 的分箱只受本折训练行影响；验证使用训练 reference。
- 使用固定训练轮数比较训练模型，关闭早停或采用相同训练轮数的测试配置，避免将验证驱动的迭代数差异误判为分箱泄漏。
- 训练/验证的分组、行数、标签和特征顺序准确；严禁通过全量 bin subset 保持旧指标。
- 同分箱语义的文本与二进制预测满足容差，保存重载不丢失分组。
- 缓存身份变化覆盖输入/schema/特征指纹、训练/验证日期及组、LightGBM 版本、分箱参数、训练语义版本。
- 旧 `optimization/` 缓存不能伪装为 `strict_folds_v1`。破坏二进制或摘要后只重建对应折。
- 首次准备按折顺序，不同时保留多折原生 Dataset；两个搜索阶段共用相同折文件；外层原生数据不在内层 session 构造时加载。
- 写文本、转换、保存二进制、重载、原子安装各处注入失败；旧目录、旧报告和 current 指针保留，本次临时目录清理。
- `prepare-cache` 默认只准备正式外层，`--include-folds` 才额外准备严格折；二者都不创建模型运行或更新指针。

正式外层 v2 的首次生成仍需转换源数据；“延迟外层加载”指内层运行期间不驻留外层原生对象，不是承诺首次外层缓存构建无需解析。

### 3.4 训练语义、报告和兼容性

- 同数据/配方但缺少语义版本的旧模型：允许兼容预测；显式普通训练不能走 `skipped_unchanged`。
- 新语义且全部指纹相同：普通训练跳过；仅启动程序或准备缓存不会触发训练。
- 平台仍按现有日期规则决定训练/预测，不自动优化；版本变化仅影响已进入训练流程后的跳过判定。
- 新报告包含源码指纹、可用 Git HEAD、仅 src 的状态摘要；无 Git 时仍正常记录源码指纹。禁止输出环境变量、token、供应商 URL 或 `.env` 内容。
- trial 记录有效参数、权重、gain/split、加载准备/训练/预测/评估耗时。各时间边界分别解释，不将其相加误写成完整命令墙钟时间。
- 合成候选未通过任一原门槛时 current 不变；只一个候选进入外层；不因严格分箱或权重修复放宽统计门槛。

## 4. 阶段 C 详细测试矩阵

### 4.1 冻结和路径

使用临时 Settings 路径、fake backend 和可注入 aware clock。

- freeze 复制兼容 current 模型/元数据，manifest 文件 SHA-256 正确；创建失败不留下正式观察目录。
- 正式 current 后续变为另一模型时，capture 仍加载副本；副本内容被修改明确失败，不回退到 current。
- 观察 ID 拒绝路径穿越，所有产物位于 research 路径；冻结/捕获/评估都不写模型或数据集目录。
- 验证统计参数、规则排序、features 和观察 revision 固定。future evaluator 若更改研究语义，应提升 observation revision，不静默解释旧 manifest。

### 4.2 捕获时间与幂等

- 冻结当日不入场；冻结日之后每日北京时间 15:00 可捕获，14:59:59 跳过；自然日跨日不得提交前日结果。
- 时钟必须带时区；UTC 与北京时间转换正确。捕获只接受日期等于北京时间今日的 daily，不提供回填参数。
- 同日重复调用返回已有记录；模拟两个并发调用时最多安装一个正式日期目录。
- 相同分数/规则值按 ts_code 升序；缺失规则值最后；原股票池每行都有三份唯一正整数排名。
- 保存模型 score 及三份排名；T+1 标签变化不影响保存文件。少于 50 行允许实际名额，空 daily 记录跳过/失败原因而不生成业务行。
- 每日截止后才完成预测或写入时，不能写成成功当天记录。事件只写脱敏错误类型，不记完整敏感异常。
- 窗口结束后不新增窗口外捕获；旧日期未捕获不能通过修改 daily 日期伪造成历史记录。

### 4.3 标签、固定排名和缺失

构造 60 个可用标签日并有部分未捕获日：窗口固定取首 60，不延长到第 61 日凑配对结果。

- evaluate 不加载模型预测，不重新运行规则；只匹配保存的 `(signal_date, ts_code)` 与后来标签。
- 任一方法原 Top50 的必需标签未知，日状态 `labels_pending`，不进入三方法配对。排名第 51 的已知正类不得替补进去。
- 未知只在 Top50 外：门控仍可计算；`known_label_candidates`、`label_coverage` 和 `known_labels_only` 明确揭示召回/NDCG 分母限制。
- history 出现未在当日捕获股票池里的证券，不得加入候选或正样本分母；未知不能转成负类。
- 原始精度、门控实际名额/零选择、Top50 命中/日均召回/总体召回与手算一致。标签比例在日期间不同，以验证宏平均与汇总分母确实不同。
- 每日板块候选数、已知正样本、命中和结构指标正确；检查汇总板块计数。
- 配对行只来自三个方法都可评估的相同日期。其他方法的可用单日结果仍保留，不伪造完整共同样本。
- 每次评估新建不可变目录，旧评估不覆盖；记录本次数据和源码身份以解释后续标签可用性变化。

### 4.4 bootstrap 和决策

用手算日差/确定性固定样本验证：全零、全部正、全部负、正负抵消、长度 0/1/4/5/6/60。

- 五日块只从合法连续五日片段抽样，不循环回起点；抽样后拼接并截取原长度。
- 10,000 次、种子 20260905、0.10 分位数；相同输入结果可复现。
- 不足五日返回空块下界；缺失日块按配对观测序列组成，报告不得声称真实交易日连续。
- 模型对两个规则的均值及两种下界都严格 > 0，且完整 60 配对日，才 `retain_model_complexity`。
- 反向两规则均胜且平均方向一致，才 `stop_complex_model_investment`。
- 零下界、只胜一规则、区间分歧、未满 60、缺失捕获均 `insufficient_evidence`；不能强制生成肯定结论。
- 研究结论不触发 `current.json` 更新、模型训练、策略或回测。

## 5. Luna 的检查命令与报告要求

补齐测试后，依项目顺序执行。预计长时间的命令交用户运行；用户返回输出后 Luna 再做结果验收。

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

CLI 帮助烟测也由 Luna 执行，不在开发回合运行：

```powershell
uv run --no-sync mystery-quant model prepare-cache --help
uv run --no-sync mystery-quant model observe --help
uv run --no-sync mystery-quant model observe freeze --help
uv run --no-sync mystery-quant model observe capture --help
uv run --no-sync mystery-quant model observe evaluate --help
```

所有新增/修改中文文件检查 UTF-8 回读、意外字面 `?` 连串、U+FFFD、链接和实际命令一致性。不要仅以“UTF-8 解码成功”判断中文正确。写中文用直接 UTF-8 文件工具，避免默认编码的 PowerShell 管道损坏字符。

Luna 的验收报告必须包含执行版本、未提交差异范围、每条命令与退出码、实际通过/失败数、失败修复和未执行项；不把 fake SDK 测试称为真实供应商成功，不把合成排序增量称为真实模型改善。

## 6. 用户手动长任务命令

以下是离线验收通过后的操作说明，不是要求 Luna 自动执行。先确认没有其他同步、训练或缓存进程操作同一产物；使用项目工作目录 `D:\Project\mystery_quant`。

### 6.1 完整测试较慢时

```powershell
uv run --no-sync pytest
```

用户运行并等待真实进程结束，将输出交 Luna。不要仅凭出现部分通过点就认定完成。

### 6.2 首次严格折缓存构建（可能很长）

```powershell
uv run --no-sync mystery-quant model prepare-cache --include-folds --progress
```

此命令可能分三折扫描大型 history 并生成多个二进制缓存，临时文本还需要额外磁盘空间。旧外层 v2 和旧优化报告保留；严格缓存位于当前数据指纹目录的 `strict_folds_v1`。它不训练、不更新 current。

Luna 后续只读核对三个严格折的 identity、日期、分组、内容指纹与当前数据版本，确认临时目录清理和 current 未变。再次运行用于正式缓存复用验收也由用户手动执行，不由 Luna 自动启动。

### 6.3 必要时生成新语义基线（有正式写入）

仅在 Luna 完成正确性验收且用户决定生成新基线后运行：

```powershell
uv run --no-sync mystery-quant model train --progress
```

它会训练并写不可变模型运行，成功后更新 current；若数据、配方及训练语义版本相同则跳过。它不是优化命令，也不是保证收益改善的操作。Luna 核对元数据 `training_semantics_revision=1`、有效参数、权重证据、验证报告和指针身份。旧语义权重可预测，不因本次代码开发直接删除。

本交接不提供“下一步必跑 optimize”的流程。再次运行 36 trials 必须另有明确研究目的。

## 7. 验收后开启真实前瞻观察

### 7.1 冻结一次

先由用户确定已验收且希望观察的 current 模型，再运行：

```powershell
uv run --no-sync mystery-quant model observe freeze
```

记下输出 `observation_id`。下面的 `<ID>` 必须替换为这个真实值，不能保留尖括号直接执行。冻结日不计入观察；从其后新增可用信号日开始，期间不改规则，不用新 current 替换对照。

### 7.2 每个交易日收盘数据生成后捕获

```powershell
uv run --no-sync mystery-quant model observe capture --observation-id <ID>
```

运行前沿现有数据流程确保 daily 是北京时间当天，且在当天 15:00 后、自然日结束前完成捕获。此命令不会自动同步数据或运行根级 `run`。错过当天只记录缺失，不能次日补录成前瞻预测。非交易日或 daily 仍是旧日期时记录跳过。

### 7.3 后续标签可用后评估（历史扫描可能很长）

```powershell
uv run --no-sync mystery-quant model observe evaluate --observation-id <ID>
```

评估需要扫描 history，正式运行由用户手动执行，可在阶段节点运行而非每次捕获后全量扫描。产物写 `evaluations/<新ID>/report.json`，保留每次快照。窗口未满或配对不完整时 `insufficient_evidence` 是正常研究状态，不是要求无限补洞。

实际 60 日需要未来数据，不可能在当前开发回合宣称完成。本流程评估历史日线开盘门控代理，不验证实时成交或盈利。

## 8. 最终验收勾选项

- [ ] 小型原生权重、配方隔离和严格分箱通过。
- [ ] 文本/二进制等价、失败恢复和缓存身份通过。
- [ ] 一字板开关用合成有效信号验证。
- [ ] 冻结、时间边界、幂等、缺失标签与固定排名通过。
- [ ] 两种 bootstrap、双规则决策和计数分母通过。
- [ ] 原平台/训练/预测回归及四项检查完成，或准确注明待用户运行。
- [ ] 中文、链接和 CLI 文档一致性完成。
- [ ] 用户正式缓存/模型任务已另行记录真实结果，未运行则保持未勾选。
- [ ] 真正新增日期观察完成；此前始终保持未勾选。

出现问题时先定位并处理确定性故障，不放宽原模型晋级门槛，不重新搜索旧窗口来挽救研究结果。
