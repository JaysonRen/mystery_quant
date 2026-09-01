# 费后盈利 Top10 模型说明

本文说明 `limit_up_v1` 的 LightGBM 训练、验证、预测和硬件自适应。数据集契约见
`docs/limit-up-dataset-development-plan.md`。实现不得访问 Tushare 或 DuckDB，只读
`outputs/` 中的 CSV，权重和预测也只写 `outputs/`。

## 实现边界

模型流程由时间切分值对象、稳定评分入口、评估函数、参数装配、模型值对象和 artifact I/O
组成；`limit_up_model.py` 保留训练/预测编排和旧兼容入口。`limit_up_dataset_contract.py`
与 `limit_up_dataset_io.py` 共同维护 v1 CSV 合同，避免模型侧复制字段清单。上述拆分只改变
依赖方向，不改变标签、切分、Top10、阈值、费用或模型文件名。

## 审计与提升

`model audit` 默认审计正式权重，`model audit --candidate` 审计候选权重；两者在最终
时间外窗口并排计算固定三槽、阈值三槽、全现金、全市场随机三槽，以及按信号日置换
模型分数的阈值随机基线。所有策略共用严格可成交的开盘价格、100 股整手、最低佣金、
费用和资金冻结账本。审计会拒绝数据集 revision 或特征指纹不一致的旧权重，并分别写入
`outputs/models/limit_up_v1/audits/formal/` 与 `audits/candidate/`，不会覆盖权重。

训练始终写入 `model.candidate.txt`，不自动覆盖正式权重。首次建立正式基线必须由
`model promote-candidate` 显式确认候选审计通过；替换已有正式模型还必须提供相同数据
契约、相同测试窗口和相同执行口径下的正式模型审计，且候选阈值策略终值更高。候选文件
不表示存在交易优势。
阈值只从校准集的有限分位网格中选择，并要求足够交易数、受限空仓率和尾部亏损；没有
满足约束的阈值时预测仍只提供 Top10 人工复查名单。

## 1. 任务

信号日 `t` 收盘后，用当天 202 个特征预测 `t+1` 买入、`t+4` 卖出后费后收益至少 5% 的概率。
训练使用 `target_t4_open_profit_5pct`；`target_next_close_limit_up` 仅保留为辅助诊断。信号日 `t` 收盘后于 `t+1` 开盘买入、`t+4` 开盘卖出；两端不可成交、停牌或字段缺失时标签保持未知。主标签为费后净收益至少 5%，可成交性采用保守日线代理：
买入开盘不得涨停、卖出开盘不得跌停，两个时点不得停牌。

```text
open <= pre_close * 1.03  且  close == up_limit
```

模型输出 `ranking_score`，仅用于每个信号日的相对排序；分数相同则 `ts_code` 升序。
不把 `ts_code`、`signal_date` 当特征。预测只用 `daily.csv`，忽略其中的标签列。

## 三槽执行

账户只有一份配置本金，不把三个错峰信号当成三份独立满仓收益。默认
`model_execution_mode: staggered_slots`：每个信号日最多选概率最高的 1 支，在下一交易日
开盘尝试开仓；最多同时持有 3 支。信号日 `t`、`t+1`、`t+2` 因而分别在 `t+1`、`t+2`、
`t+3` 开盘占用三个资金槽；`t+4` 开盘卖出最早一笔后，卖出资金可同日投入下一槽。

每次新仓的目标金额为当前账户权益的三分之一，并受实际可用现金、100 股整手和最低佣金
约束。满槽或买不起一整手的信号不成交、不计入虚构收益。训练校准、最终测试、审计随机
基线、walk-forward 与每日建议使用同一执行器。每日预测最多标记 1 支可买标的，建议金额
不超过配置本金的一个资金槽及 `--available-cash`。

## 2. 切分

按 `signal_date` 切，禁止随机打散。

| 模式       | Train | Early stop | Calibration | Test |
| -------- | ----- | ---------- | ----------- | ---- |
| research | 至 `model_train_end` | `train_end` 后至 `valid_end` 前半段 | 该区间后半段 | `valid_end` 后，只报告 |
| weekly / quick | 最近 80 日之前 | 倒数第 80 至 61 日 | 倒数第 60 至 21 日，前后各 20 日分别校准概率和阈值 | 最近 20 日；quick 不覆盖正式权重 |

Early stop 只用于早停，Calibration 只用于选择概率阈值，Test 不参与训练、阈值或参数选择。空窗口记录后前进，不是失败。

## 3. 硬件自适应

同一条命令在 8GB 笔记本和 32GB 以上机器上都能跑。默认
`model_hardware_profile: auto`，探测 RAM/CPU 后选择档位；也可写成 `low` / `medium` / `high`。

探测不用额外依赖：Windows 用 `GlobalMemoryStatusEx`，Linux 读 `/proc/meminfo`，失败按 8GiB 处理。

| 档位     | auto 判定                       | 线程              | max_bin | num_leaves | 训练集                     | research 二次重拟合 |
| ------ | ----------------------------- | --------------- | ------- | ---------- | ----------------------- | -------------- |
| low    | 可用 &lt; 10GiB 或总内存 &lt; 16GiB | `min(cpu-1, 4)` | 63      | 31         | 按日保留全部正类，负类约 20 倍，必要时再降 | 否              |
| medium | 可用 ≥ 10GiB 且总内存 ≥ 16GiB       | `min(cpu-1, 6)` | 127     | 48         | 估算超预算才下采样               | 否              |
| high   | 可用 ≥ 24GiB 或总内存 ≥ 32GiB       | `min(cpu-1, 8)` | 255     | 64         | 全量（超预算仍会下采样）            | 是              |

峰值估算：`train_rows × 202 × 4 × 2.8 + 开销`，超过可用内存的 55% 就加大负类下采样。
**Valid 和 Test 始终全市场**，P@10 口径不变。下采样种子 42。

历史 CSV（约 20GB）按 chunk 直接写入 `outputs/models/limit_up_v1/cache/*.npy` memmap，
不在内存里拼接整表。缓存按 `schema_fingerprint` + 行数 + 文件大小失效。

## 4. 指标与覆盖

训练目标是 LightGBM 二元概率分类。Calibration 按候选概率枚举阈值，用配置本金、三槽
轮动、三日资金冻结和严格费用模拟选择终值最高且至少 3 笔交易的阈值；样本不足时不产生
可买标记。最终 Test 报告终值、交易数、胜率、平均费后收益、5% 分位亏损、空仓率、资金
利用率，以及候选信号日、实际开仓日、满槽跳过日和资金不足跳过日。Top3/Top10 命中率只作诊断。
业务指标在训练结束后对全市场截面计算：

- Precision@10：每日 Top10 中正类个数 / 10，再对交易日平均
- HitRate@10：Top10 至少 1 个正类的天数占比
- 日均命中数

随机基线大约 P@10 ≈ 0.08。有用模型大致 0.15–0.30。

正式权重只由 `model promote-candidate` 写入。候选必须通过自身置换随机基线，且首次提升
由人工显式确认；已有正式权重时还必须在完全可比审计中超过正式模型。被替换的正式权重
保留为 `model.prev.*`。`--quick` 只写 `model.quick.txt`。

## 5. 命令

先准备环境（scipy 较大，网络慢时加长超时）：

```text
set UV_HTTP_TIMEOUT=300
uv sync --extra dev
```

建议顺序：

```text
uv run --no-sync mystery-quant model train --quick
uv run --no-sync mystery-quant model train
uv run --no-sync mystery-quant model train --full
uv run --no-sync mystery-quant model audit --candidate --random-samples 200
uv run --no-sync mystery-quant model walk-forward --full --random-samples 200
```

年度 walk-forward 从 2021 至 2026 逐年扩展训练；每年首 20 个交易日早停、后 20 日
校准概率、再后 20 日选择阈值，年内其余日期独立验收。它只生成隔离候选和审计产物，
不会提升权重。汇总至少要求 4 个年度窗口相对置换基线的中位超额收益为正、累计 120 笔
可执行交易、汇总配对超额收益 5% 分位大于零且累计终值高于空仓。

首次建立正式基线：

```text
uv run --no-sync mystery-quant model promote-candidate --candidate-audit-summary <候选审计目录>/audit_summary.json
```

替换已有正式模型前，先在相同最终窗口分别完成候选和正式审计，再执行：

```text
uv run --no-sync mystery-quant model promote-candidate --candidate-audit-summary <候选审计目录>/audit_summary.json --formal-audit-summary <正式审计目录>/audit_summary.json
```

命名配方的树复杂度优先于硬件档位：例如 `rank_balanced` 固定使用
`num_leaves=40`、`min_child_samples=500`。`--full` 只将线程数限制为 2、
设置 `max_bin=255` 和 `histogram_pool_size=256`，不会把配方改回默认的
`48/400`。

8GB 机器过夜全量训练见 `docs/limit-up-full-train.md`。

日常（数据集更新后周更并出 Top10）：

```text
uv run --no-sync mystery-quant dataset build
uv run --no-sync mystery-quant model train --weekly
uv run --no-sync mystery-quant model predict
```

路径：

- 历史 / 每日：`outputs/datasets/limit_up_v1/history_dataset.csv`、`daily.csv`
- 当前权重：`outputs/models/limit_up_v1/model.txt`
- 元数据：`model.meta.json`（切分、档位、是否下采样、指标）
- 上一份：`model.prev.txt`
- 被拒候选：`model.candidate.txt`
- 预测：`outputs/predictions/limit_up_v1/<signal_date>_top10.csv`

配置在 `config/settings.yaml`：切分日期、TopK、周更 Valid 天数、`model_hardware_profile`。

## 6. 日志怎么读

训练会打印类似：

```text
hardware profile=low ram_total_gb=15.80 ram_avail_gb=7.21 cpu=8 threads=4 max_bin=63 ...
split mode=research train_rows=... valid_rows=... test_rows=...
train downsample ratio=20 rows=... positives=... full_rows=...
model-train status=succeeded ... valid_precision_at_k=... test_precision_at_k=...
```

关注：`hardware`、`downsample`、`best_iteration`、Valid/Test 的 P@10 与 HitRate、
`valid_ndcg_at_10`、`precision_delta_lower_bound`、`overwrite` / `reason`、
`feature_importance_top20`。把这些发回后再决定是否改叶子数或学习率。

## 7. 后续计划（尚未实现）

按优先级，不在本次范围：

1. **全量候选确认**
   `model tune` 只筛选最近时间窗；选出配方后用 `model train --recipe <name> --full` 做一次
   2016-2024 Train/Valid 确认，Test 只报告不参与选择。
2. **特征消融**
   用 gain 重要性去掉长期为零或损害 Valid P@10 的列，保持 202 列契约的超集兼容或升契约修订号。
3. **带成本的 Top10 回测**
   用次日开盘买入、涨停卖出或收盘处理，计入交易成本；只读数据库或历史 CSV，结果写 `outputs/`。
4. **每日流程固化**
   `dataset build` → `model predict`；周更 `model train --weekly`。通知推送仍不在范围。
5. **分数解释**
   概率用于排序即可；若以后要阈值交易，再做校准，不改变 Top10 规则。

回测、通知、实时行情、神经网络和网格搜索仍然不在当前实现范围。
