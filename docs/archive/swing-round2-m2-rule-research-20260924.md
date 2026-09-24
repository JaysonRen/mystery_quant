# swing_round2 M2 固定规则复核归档

> 状态：研究命令 `completed`，合同决策 `research_rejected`。这是完整运行后的研究拒绝，不是程序异常、模型发布或交易授权。
> 研究类型：`round2_m2_fixed_rule_replay`，`is_out_of_sample=false`。历史回放不构成独立前瞻或无偏样本外证据。

## 1. 结论摘要

`swing_round2_20260921` 的 M2 固定规则复核按合同完成。规则账户有足够的交易和会话样本，但基本成本总收益、最大回撤、25 bp 成本压力以及规则相对现金的不确定性下界均未通过。合同结论为 `research_rejected`，不应根据这条失败曲线反向调整形态、费用、仓位、持有期或随机种子。

本次 201 个 trial 是 1 个固定规则加 200 个随机控制，不是 201 种候选规则。规则击败 199/200 个随机控制只能说明相对位置；随机账户自身也全部亏损，不能替代绝对收益、回撤、压力或现金比较门槛。

此结果属于新的 Round2 合同，与旧 `short_swing_v1` 研究是两份独立证据。不得用本次交易数和新语义改写旧实验，也不得把旧实验的不同拒绝原因复制成本次原因。旧档案仍保留在[short_swing_v1 首次规则研究拒绝归档](short-swing-rule-research-rejection-20260921.md)。

## 2. 实验身份

| 字段 | 值 |
| --- | --- |
| CLI 命令 | `uv run --no-sync mystery-quant swing research --start-date 2017-01-03 --end-date 2026-09-04 --suite round2-rule --progress` |
| 实验 ID | `20260923T175153102793Z-round2-rule-8872082ae354` |
| 命令状态 | `completed` |
| 决策 | `research_rejected` |
| 决策原因 | `rule_not_net_profitable`; `drawdown_budget_exceeded`; `rule_vs_cash_uncertainty_lower_bound_non_positive`; `stress_25bp_not_net_profitable` |
| 合同 ID | `swing_round2_20260921` |
| 合同哈希 | `8872082ae3548fdcd0f0cac68423dea3cf2049770adc79c8183ea45e123c74fd` |
| Suite / 固定规则 | `round2-rule` / `rule_trend_pullback_v1` |
| 数据 generation | `20260922T114859477316Z` |
| generation 源快照 | `9afbf4928357d37f92b256e288d6a46ec60a3a23546e3dbb8ca7cec8c81cffe1` |
| 信号区间 | `2017-01-03` 至 `2026-09-04` |
| 账户及日历区间 | `2017-01-03` 至 `2026-09-10` |
| 日历质量 | `observed_calendar_only` |
| Trial 构成 | 1 个固定规则 + 200 个随机控制，seed `0..199` |
| 生成时间 | `2026-09-23T15:41:53.908177+00:00` |
| `round2_current.json` 发布时间 | `2026-09-23T17:51:53.194017+00:00` |

运行产物保留在本机忽略目录：

```text
outputs/short_swing/research/20260923T175153102793Z-round2-rule-8872082ae354/
```

研究指针 `outputs/short_swing/research/round2_current.json` 当前指向本实验，状态仍为 `completed`，研究决策为 `research_rejected`。这是最新研究指针，不是模型 `current.json`，也不代表模型晋级。

## 3. 冻结研究口径

本次采用 Round2 合同规定的固定参数。M2 只复核原规则，不根据结果搜寻新阈值。

| 类别 | 冻结值 |
| --- | --- |
| 信号与规则 | `rule_trend_pullback_v1`；沿用 `score_trend_pullback/select_trend_pullback` 及原形态边界 |
| 市场门控 | 市场广度至少 `0.35`；市场单日收益至少 `-0.02` |
| 入场 | 开盘 gap `[-0.02, 0.02]`；每手 `100` 股；候选池 `5`；每日最多新开 `2` 个仓位；不循环使用当日开盘卖出所得 |
| 账户 | 初始资金 `5,000,000` 分（`50,000` 元）；最多 `4` 个持仓；单仓上限 `1,000,000` 分（`10,000` 元）；单仓 NAV 比例 `20%`；最大入场敞口 `80%`；现金储备 `20%` |
| 基本费用 | 佣金 `300 ppm`；最低佣金 `500` 分；过户费 `10 ppm`；卖出印花税 `500 ppm`；冲击成本 `10 bp` |
| 成本压力 | 独立重放 `25 bp` 与 `50 bp` 冲击成本账户，不以基本收益简单减固定百分比 |
| 随机对照 | `random_control_v1`，固定 200 个 seed；按同日候选和既有流动性/波动分层生成 |

账户按同一连续资金路径回放。成本压力会改变整数手、后续资金和后续可入场数量，因此各情景的成交数不同。

## 4. 规则账户与门槛

本报告中 `minimum_oof_sessions`、`minimum_oof_trades` 是决策字段名；该实验的 `is_out_of_sample=false`，所以此处会话数是固定历史回放会话数，不应称为独立 OOS 样本。

| 门槛 | 合同要求 | 观测结果 | 结果 |
| --- | ---: | ---: | --- |
| 最少会话数 | `>=252` | `2,354` | 通过数量门槛 |
| 最少完成交易 | `>=200` | `2,460` | 通过数量门槛 |
| 基本成本总收益 | `>0` | `-75.245280%` | 未通过 |
| 最大回撤 | 绝对值 `<=12%` | `75.540211%` | 未通过 |
| 25 bp 压力总收益 | `>0` | `-96.683820%` | 未通过；完成交易 `1,907` |
| 规则相对现金下界 | `>0` | 20 日区块单侧 95% 与 99% 下界均小于 0 | 未通过 |

基本成本账户明细：

| 指标 | 观测值 |
| --- | ---: |
| 起始 NAV | `5,000,000` 分（`50,000.00` 元） |
| 最终 NAV | `1,237,736` 分（`12,377.36` 元） |
| 总收益 | `-75.245280%` |
| CAGR | `-13.882784%` |
| 最大回撤 | `-75.540211%` |
| 回放会话 | `2,354` |
| 成交订单 | `4,920` |
| 完成持仓/交易 | `2,460` |
| 阻塞 / 未知 / 拒绝订单 | `79 / 3 / 5,333` |
| 延迟退出 | `3` |
| 期末开放 / stale / 未估值持仓 | `0 / 0 / 0` |

成本压力账户均按完整路径重放：

| 情景 | 最终 NAV | 总收益 | CAGR | 最大回撤 | 完成交易 | 成交订单 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 25 bp | `165,809` 分（`1,658.09` 元） | `-96.683820%` | `-30.556499%` | `-96.709630%` | `1,907` | `3,814` |
| 50 bp | `152,278` 分（`1,522.78` 元） | `-96.954440%` | `-31.186476%` | `-96.972412%` | `1,246` | `2,492` |

## 5. 对照与区块 Bootstrap

现金为正式绝对比较对象。20 日主区块对现金的平均日收益差为 `-0.000575217469`；其单侧 95% 下界为 `-0.000789279007`，单侧 99% 下界为 `-0.000877209128`。两者都小于零。10 日和 40 日敏感性检查方向一致。

| 对照 | 区块长度 | Bootstrap 次数 | 平均日收益差 | 单侧 95% 下界 | 单侧 99% 下界 | 双侧 90% 上界 | Seed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 规则 - 现金 | 10 | 5,000 | `-0.000575217469` | `-0.000799826071` | `-0.000894966323` | `-0.000345373251` | `20260931` |
| 规则 - 现金 | 20 | 5,000 | `-0.000575217469` | `-0.000789279007` | `-0.000877209128` | `-0.000347387216` | `20260941` |
| 规则 - 现金 | 40 | 5,000 | `-0.000575217469` | `-0.000767986305` | `-0.000850787731` | `-0.000366271643` | `20260961` |
| 规则 - 随机均值 | 10 | 5,000 | `0.000591017181` | `0.000408799737` | `0.000330650056` | `0.000778170712` | `20260931` |
| 规则 - 随机均值 | 20 | 5,000 | `0.000591017181` | `0.000404534323` | `0.000325210215` | `0.000792230412` | `20260941` |
| 规则 - 随机均值 | 40 | 5,000 | `0.000591017181` | `0.000418863579` | `0.000336652177` | `0.000788449881` | `20260961` |

随机账户的总收益分布：均值 `-92.962740%`、中位数 `-95.095250%`、Q10 `-96.409370%`、Q90 `-86.694370%`、最小 `-96.774560%`、最大 `-59.527040%`。200 个随机账户全部为负收益。规则跑赢 `199/200` 个随机控制（`99.5%`），规则相对随机均值的 bootstrap 下界为正；这只是一项相对诊断，不能把对照组普遍亏损转换成策略通过。

## 6. 输入、代码与运行环境审计

关联输入审计为 `20260923T053248166175Z`，针对 generation `20260922T114859477316Z`：

- `source_identity_comparison.status=matched_generation_inputs`，`source_identity_mismatch=false`。
- generation 的源快照为 `9afbf4928357d37f92b256e288d6a46ec60a3a23546e3dbb8ca7cec8c81cffe1`，与本次研究 manifest 的 `source_snapshot_id` 一致。
- 审计时当前 raw 全局快照为 `9684bdaa776acb910cc9f10cdacaf3ac12215e55a9df1f2d088c7cf3c12921d4`。它与 generation 快照 ID 不同；逐 generation 输入分区的比对均为 matched，没有 changed/missing 分区。`raw.stock_daily_basic` 有 `124` 个 current-only 分区，未改变 generation 已消费分区。
- `raw.stock_daily`、`raw.stock_adj_factor`、`raw.stock_limit`、`raw.stock_suspend` 各自 `2598/2598` 匹配；`raw.stock_st` 为 `2426/2426`；`raw.stock_daily_basic` 为 `2474/2474` 匹配，另有上述 current-only 分区。
- generation 原始数据范围为 `2016-01-04` 至 `2026-09-10`，特征和标签各 `10,161,507` 行，`completed_signal_date=2026-09-10`。generation 记录 `2,350` 个成熟信号日，最新成熟日为 `2026-09-04`。
- 输入审计记录的四类语义哈希：data `fa710f7e11886a68f453a1cd221927d1d89f8a6bf262f4e0b6fd58fe4fc89ed8`；feature `88420845c2ffac22739cae8c2d9e8d894b092fd92830c94bb4a39ad8179ab378`；execution `f937cccc936d2ce11ae2529e15a2a0fb92af8fac6c7585d7a2fa1730759e9556`；model `d024c2ed7e33b85dd7a5e0313e871b87bb4850522a69b3b71bf8e7b17068a0b3`。
- M0 审计记录的 Git HEAD 为 `cdfe53853a01aa38647afa9bd4265dc874142a9e`；当时工作树非干净，`worktree_diff_sha256=1b6860b32cc555662a64b494b20664e393d34a50b1215a45e1ad4f3b434939f5`，`worktree_status_sha256=0901c2f707e2dba3a662c3e2d9eb97fdb89c1ad7f3a36abe7e6f7b4f56a9590d`。这些身份来自关联输入审计；M2 experiment manifest 本身没有独立 source-code 字段。
- 运行环境：Windows 10 build `19045`，Python `3.13.15`，NumPy `2.2.6`，pandas `3.0.5`，LightGBM `4.7.0`，Pydantic `2.13.4`。
- 对旧 `short_swing_v1` 归档的校验无 errata：旧 manifest、metrics、audit 三个已登记 SHA-256 均匹配，旧 generation 仍存在。该校验确认旧档案未被本轮覆盖，不会把两份合同合并。

### 批次等价性证据边界

本次输入审计的 `batch_equivalence.json` 状态为 `not_run`，原因是命令没有提供 `--compare-generation`；对应 `generation_diff.csv` 只有表头。因此本归档不声称本次 full-history generation 与另一同快照 generation 做过产物级比对。

2026-09-24 定向离线测试覆盖了跨块标签、市场事件分块、不同 batch budget 的数据集语义以及 adaptive memory，共 **5 passed in 55.63s**。这属于合成/临时数据的代码测试，和缺失的同快照 full-generation 比较是两种证据，不相互冒充。本轮归档未运行完整 lint、mypy 或全量 pytest。

测试命令：

```text
uv run --no-sync pytest tests/test_swing_round2.py::test_streaming_labels_match_one_shot_across_batches tests/test_swing_workflows.py::test_round2_market_event_store_is_chunked_and_equivalent tests/test_swing_workflows.py::test_swing_dataset_semantics_match_across_batch_budgets tests/test_adaptive_memory.py -q
```

## 7. 产物与完整性清单

以下 SHA-256 针对本次研究目录中的原始产物。明细仍保存在被忽略的 `outputs/short_swing` 下；本归档不复制数百 MB 的 CSV，也不替代原始逐日、逐订单和逐交易路径。

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `audit.md` | 220 | `a7343a02bd21d042bd44c2a056f37b28e60b44b62b835540e54616f4e8867ffd` |
| `candidate_intents.csv` | 97,341,555 | `366565174760c9436b1a3300683eaf2afaabd712fec2242abdc8cc9116563411` |
| `censoring_report.csv` | 6,163 | `8b8263928353180c998af5d8f8ec4e1173e85e46533545e1d3ef5bbc4c5fb9d7` |
| `fills.csv` | 164,687,446 | `ee113bfc3b8c8277ec2412a93c3c49b09ec0c3cdbc0edf345f9c2ca996cca51d` |
| `funnel_daily.csv` | 14,937,414 | `e5e9eb7f448c73c5294858f47c44300064da7ed311367c04ab5dbe2a15f2f22f` |
| `manifest.json` | 995 | `3ed8c1cdbde949c2212201f89407c8bee15324fea5759987dd3e2567cd876574` |
| `metrics.json` | 554,300 | `29a8cf44101bc431b3ef416fd6511c2c26edcaae08ea58b1f8d6da69f34dfedd` |
| `nav.csv` | 35,710,552 | `12dfb469194b9004cf0f0dca81fa3272bb2bc0621188387993192eefc78573f3` |
| `orders.csv` | 283,002,506 | `e9365dafdea2e5c4da71969014ae58416ba6d6c34adcc1f594db6ee66dfeef22` |
| `trades.csv` | 56,576,264 | `291a764c146bbf55cd42be06e4a39f277756d7252817d92bfdd04321d7882438` |
| `trial_registry.csv` | 18,647 | `21055e8013b223c8a5e51e9a35dd1b06c4d1573407857a007fe5647af9f407ca` |

计数核对：`trial_registry.csv` 有 `201` 条数据行，状态全部为 `completed`；登记表候选计数之和及 `candidate_intents.csv` 数据行数均为 `1,582,875`。其余账户逐日/逐订单明细以文件校验值和上述原始输出为准。

关联输入审计文件 SHA-256：

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `audits/20260923T053248166175Z/input_manifest.json` | 5,079,662 | `c0239895405b89ac6d97a279be78ee5a40500b3017d5f699b431a33d17ce0f80` |
| `audits/20260923T053248166175Z/batch_equivalence.json` | 159 | `ae0c19187283edcd7951fe653a5db9aaed9cfb4b7619cd582e839d500273516d` |
| `audits/20260923T053248166175Z/generation_diff.csv` | 162 | `a52a6c23c939aa540c6b4fb3a032b22dee350173bc62889544562544c7741ffb` |
| `audits/20260923T053248166175Z/funnel_daily.csv` | 291,177 | `76cc87cabbefb7595bc9233f0655f88ab88bc1345e308b90476125342c26c467` |
| `audits/20260923T053248166175Z/archive_errata.json` | 4 | `a5338d955b09046ec0b16f3a9625b7955c763aae07dc722e474e6078745f932f` |
| `research/round2_current.json` | 439 | `735d5128629cb5c131b7033863d2c5bf8c1da6386223d9e8cf2ffaf9718983a3` |

## 8. 后续阶段状态

- M2 固定规则基线保留为 `research_rejected`；不调参、不补选随机 seed、不重新解释为通过。
- Round2 审计合同明确：M2 规则亏损本身不阻止已预注册的 M3；是否继续模型比较应依据固定配方自己的校准、完整账户和成本证据，而不是规则相对随机控制的优势。参见[Round2 审计与阶段门槛](../mystery_quant_round2_audit.md)。
- 当前 generation 的最新成熟信号日为 `2026-09-04`。后续模型训练必须显式声明 cutoff；建议本轮先用此最新成熟日作为固定比较截止点，并记录它来自 generation 的成熟日期，不是从收益结果挑选。以下长任务尚未执行：

```powershell
uv run --no-sync mystery-quant swing train --recipe linear_pair_v2 --cutoff 2026-09-04 --progress
uv run --no-sync mystery-quant swing train --recipe lgbm_pair_v2 --cutoff 2026-09-04 --progress
```

- 两个固定配方各自训练和校准完成后再进入 M4 模型/规则账户比较。M4 不通过时不进入 M5；只有冻结政策通过回顾性经济门槛后，才另行记录前瞻观察。开发完成、历史研究支持和未来实盘有效仍是三个不同状态。

合同依据：[Round2 开发合同](../mystery_quant_round2_development.md)、[Round2 审计与阶段门槛](../mystery_quant_round2_audit.md)。
