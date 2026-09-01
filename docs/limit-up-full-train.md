# 8GB 机器全量分批训练

本页只说明如何在当前低内存电脑上，用**全部训练样本**过夜训练，不抽负类。
通用模型口径见 `docs/limit-up-model.md`。

## 1. 和上一轮的区别

上一轮 `model train` 因 8GB 内存把训练集从 722 万行抽到约 69 万行，Test Precision@10 ≈ 0.141。
本轮用 LightGBM `Sequence` 从 memmap **分批读入**，C++ 侧只保留分箱后的 1 字节特征，因此可以吃下全部训练样本。默认概率分类超参数如下：

```text
objective=binary
metric=ndcg
eval_at=[10]
learning_rate=0.035
num_leaves=48
max_depth=7
max_bin=255
min_child_samples=400
lambda_l1=0.1
lambda_l2=5.0
histogram_pool_size=256
num_threads=2
num_boost_round=3000
early_stopping_rounds=150
```

通过 `--recipe <name>` 指定的配方保留自身的 `num_leaves` 和
`min_child_samples`；例如 `rank_balanced` 为 `40/500`。`--full` 只约束线程、
分箱和直方图内存，不覆盖这两个配方参数。

Valid（2024 全年，约 120 万行）和 Test 仍是全市场，不下采样。不做 Train+Valid 二次重拟合，避免再扫一遍把时间顶满 24 小时。

预计 **4–12 小时**，按不超过 24 小时准备。缓存已存在则不必再解析 20GB CSV。

## 2. 从零开始

只删模型权重和元数据，**保留** `cache/` 和数据集 CSV：

- 删除：`model.txt`、`model.meta.json`、`model.quick.txt`、`model.quick.meta.json`
- 保留：`outputs/models/limit_up_v1/cache/`、`outputs/datasets/limit_up_v1/`

若以后要再清权重（仍保留缓存）：

```text
uv run --no-sync python -c "from pathlib import Path; from mystery_quant.selection.limit_up_model import clear_model_weights; print(clear_model_weights(Path('outputs/models/limit_up_v1')))"
```

## 3. 运行命令

训练前尽量关掉浏览器和其他占内存程序，给进程留出约 4GB 可用内存。不要同时开 `--quick`。

```text
uv run --no-sync mystery-quant model train --full
```

周更也可以全量：

```text
uv run --no-sync mystery-quant model train --weekly --full
```

跑完后看：

```text
outputs/models/limit_up_v1/last_run.json
outputs/models/limit_up_v1/train_runs.jsonl
outputs/models/limit_up_v1/model.txt
outputs/models/limit_up_v1/model.meta.json
```

把**完整终端日志**和 `last_run.json` 发回，后续再调超参。重点字段：

- `elapsed_seconds`、`best_iteration`
- `train_rows` 应接近 `train_rows_full`（约 722 万），`negative_per_positive` 应为 `null`
- `valid_metrics.precision_at_k`、`hit_rate_at_k`
- `test_metrics.precision_at_k`、`hit_rate_at_k`
- `params`（确认配方的 `num_leaves`、`min_child_samples`，以及 `max_bin=255`、`histogram_pool_size=256`）
- `overwrite`

成功覆盖后：

```text
uv run --no-sync mystery-quant model predict
```

## 4. 训练记录

每次训练追加一行 `train_runs.jsonl`，并覆盖 `last_run.json`。包含开始/结束时间、耗时、硬件、全部超参、切分行数、早停轮次、Valid/Test 指标和覆盖结果。后续调参只追加新行，不改历史行。
