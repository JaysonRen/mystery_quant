# LightGBM CPU 缓存与训练隔离实现说明

> 2026-09-11 按现行源码整理。原 2026-09-09 开发方案已经实施，并被后续严格折分箱修订；本文描述当前行为，不再是待执行计划。模型合同以[唯一开发合同](platform-dataset-model-development-plan.md)为准，运行证据见[验收记录](model-correctness-observation-acceptance.md)。

## 1. 当前设计

保持 CSV revision 4、64 特征、四级标签、模型 revision 2、两阶段 12 配方和原晋级条件。没有 GPU、自动硬件降档、新 backend 或新依赖。默认训练使用 2 线程，固定随机种子；性能改善必须以同训练语义、同轮数的测量证明。

| 边界 | 实现及职责 |
| --- | --- |
| `model.data` | 按日期分块准备 CSV、分组和缓存元数据，正式外层格式版本 2 |
| `model.backend` | 二进制准备/重载、严格折缓存、每 trial Dataset 生命周期、原生日期权重 |
| `model.optimization` | 两阶段折优先执行、候选比较、单折验证帧复用 |
| `model.workflow` | 普通训练/优化/缓存编排、报告与指针 |
| `model.evidence` | 源码与文件 SHA-256、可取得的 Git 身份；不采集密钥 |
| `cli.model_workflows` | `prepare-cache` 参数及工作流装配 |

## 2. 正式外层缓存 v2

缓存根为 `outputs/models/limit_up/cache/<dataset_fingerprint>/`。外层训练数据是最新 60 个可用标签日之前的数据；验证 Dataset 引用外层训练分箱。转换后保存 `train.bin`、`validation.bin`，保留验证明细与元数据。二进制身份和完整性通过当前缓存实现校验，版本或身份不兼容时不能直接复用。

首次准备需要扫描/转换历史文本，可能耗时较长；热缓存避免再次解析大型训练文本。转换与安装使用临时目录，成功后清理被替代的临时训练文本，失败不破坏旧可用缓存。不会自动删除其它数据指纹的历史缓存。

`model prepare-cache` 只准备缓存，不创建模型运行、优化报告或更新 `current.json`。训练语义版本和缓存格式是不同概念：缓存升级本身不要求重建 CSV；已进入普通训练流程后，训练语义不同则不能按旧训练身份跳过。

## 3. 严格内层缓存

当前内层禁止从全外层训练范围构造的 Dataset 中切分时间折，因为这种分箱会看到内层验证特征分布。

```text
cache/<dataset_fingerprint>/strict_folds_v1/<fold_id>/<identity>/
├── train.bin
├── validation.bin
├── validation_rows.csv
└── strict_metadata.json
```

每折按其训练/验证日期从历史 CSV 分块读取，训练 Dataset 独立构造分箱，验证只引用本折训练分箱。按折顺序准备，转换成功清理临时文本，同时不保留多个折的原生 Dataset。

身份包含数据、schema、特征指纹，训练/验证日期与组大小，LightGBM 版本、分箱参数和训练语义版本。当前分箱参数为 `max_bin=255`、`bin_construct_sample_cnt=200000`、`data_random_seed=1`、`feature_pre_filter=false`、`num_threads=2`、无表头且标签列为第 0 列。缓存还保存文件内容指纹。缺失或不匹配时构建本次临时目录，再安装有效产物；旧报告不覆盖。

两个优化阶段复用同一组严格折文件，但不复用候选的可变原生状态。优化入口自动准备或复用所需折缓存；`prepare-cache --include-folds` 可提前单独准备。

## 4. 训练与内存生命周期

阶段内按折运行：

```text
阶段一：fold 1 → 2 配方；fold 2 → 2 配方；fold 3 → 2 配方
选定阶段一父配方
阶段二：fold 1 → 10 配方；fold 2 → 10 配方；fold 3 → 10 配方
选定唯一内层候选；没有候选通过则结束优化
必要时加载外层 Dataset 并比较
```

总计 `2×3 + 10×3 = 36` trials。每个 trial 重新从二进制创建训练/验证 Dataset，用后释放；折验证 DataFrame 按阶段、折读取并复用，结果只保留指标、历史和证据。内层期间延迟加载外层原生 Dataset；首次外层缓存生成仍可能需要解析数据。

共同训练边界先 construct，再设置或清空日期权重。半衰期按可用日期组年龄计算 `0.5 ** (age / half_life)`，同日样本相同，最新日期为 1；无权重配方明确清空原生字段。一字板开关与候选有效参数完整传递，不依赖上一 trial。

原方案中的“全量分箱后 subset”“同折全部配方共享原生 Dataset”“每阶段只构造一次原生折对象”均已被替代，不再作为实现或验收要求。严格分箱与权重修复改变了训练语义，不能要求跨旧语义的 best iteration、预测或研究结论完全相同。

## 5. 证据与性能口径

新报告记录训练语义、有效参数、分箱来源、折缓存身份、原生权重数量/范围/摘要、特征 gain/split、源码内容指纹及可取得的 Git HEAD/源码状态。

准备、训练、预测、评估分别计时。trial 的 `elapsed_seconds` 与各步骤计时按源码边界解释，不把试验耗时之和称为完整命令墙钟时间。新旧结果只有固定数据、分箱、权重、配方、线程和训练轮数后才适合比较速度。缓存复用很快不等于整体训练已经提速。

不新增 psutil；Python tracemalloc 不代表 LightGBM 原生峰值内存。真实峰值由用户在操作系统记录。没有同口径旧测量时仅报告绝对耗时。

## 6. 验收与手动命令

离线使用小型合成 CSV 与原生 LightGBM，测试位置为 `tests/test_model_cpu_optimization.py`、`tests/test_model_workflows.py`；详细权重、分箱、顺序隔离、失败恢复矩阵见[模型验收文档](model-correctness-observation-acceptance.md)。测试文件存在不等于本轮已经执行通过。

正式首次构建及后续复用检查均由用户手动运行：

```powershell
uv run --no-sync mystery-quant model prepare-cache --include-folds --progress
```

不带 `--include-folds` 只准备正式外层。当前已有旧数据指纹的三个严格折缓存，但数据集随后追加；下次运行应按届时输入身份准备/复用，不能把旧折目录当成新数据已缓存的证据。

确需更新模型时：

```powershell
uv run --no-sync mystery-quant model train --progress
```

成功训练会写运行并更新指针，身份完全相同可跳过。本说明不安排重复完整优化，也不为缓存变化运行 `dataset build --fresh`。收益、策略和回测继续暂缓。
