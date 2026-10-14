# adaptive-short V1 首轮开发交付与作业交接

日期：2026-10-13。当前状态：最小 probe 已实现，修复版本完整工程验收 **960 项通过并核验**；新 ID 真实输入预检正常完成，因权益覆盖证据不足停止为 **`input_limited`**，四年诊断未启动。此前工程失败原件保留。没有新版盈利结论，也没有训练或交易。

规则以[开发合同](adaptive-short-v1-development.md)为准，验收方法见[审计合同](adaptive-short-v1-audit.md)，历史失败归因见[全面复盘](retrospective-20261013.md)。用户授权的作业分界为 30 分钟：短任务由协作者执行，长任务由用户执行后核验原件。

## 1. 已实现范围

| 层 | 实现与职责 |
| --- | --- |
| 输入 | [dataset.adaptive_short](../../../../src/mystery_quant/dataset/adaptive_short.py) 经 repository 分月读取六类 raw、观测、61 日前缀与退出后缀；登记实际消费 SHA |
| 特征 | [factors.adaptive_short](../../../../src/mystery_quant/factors/adaptive_short.py) 计算相对收益、简单 ATR20、资格窗口及主板代理；保留历史缺口与未知 |
| 候选 | [selection.adaptive_short](../../../../src/mystery_quant/selection/adaptive_short.py) 固定 Top10、代码并列排序和流动性基线 |
| 合同 | [机器合同](../../../../src/mystery_quant/selection/adaptive_short_contract.py) 固定四年、两成本、统计、税费、资源及文档/权益登记身份 |
| 意图 | [strategies.adaptive_short](../../../../src/mystery_quant/strategies/adaptive_short.py) 在 T 收盘冻结最多两笔限价和整数手；计划止损包含费用 |
| 执行 | [backtest.adaptive_short_events](../../../../src/mystery_quant/backtest/adaptive_short_events.py) 新开盘执行器；T+1、D4 收盘到 D5 开盘、跳空、受阻重试与互斥终态 |
| 研究 | [probe 编排](../../../../src/mystery_quant/research/adaptive_short_probe.py)、[固定统计](../../../../src/mystery_quant/research/adaptive_short_statistics.py) 与[资源监测](../../../../src/mystery_quant/research/adaptive_short_runtime.py) 负责原子阶段、月块检查点、现金归因、配对日期块区间及停止报告 |
| CLI | [显式入口](../../../../src/mystery_quant/cli/adaptive_short_workflows.py) 提供预检、恢复、独立日志与进度；没有年份或阈值选项，不接入 `run` |

连续账户、四只在途持仓限制、NAV 降险、账户最大回撤、年化与实际换手尚未实现。独立日期批次允许重叠，不能把事件累计收益解释成账户复利。压力成本同时比较意图、成交日期与数量，差额不一概叫手续费贡献。

## 2. 已完成的离线核验

定向测试使用合成 repository、显式合成权益证据、临时 DuckDB 和临时输出，未接触供应商或活动库。四年合成作业已完整经过 48 个月块与两成本场景，核对现金归因、固定对照、停止报告及完成目录拒绝覆盖。

定向检查 **110 项通过**（新版反例及所复用费用、权益政策和 CLI 的回归检查），耗时约 2 分 7 秒；`ruff check .`、`ruff format --check .`、`mypy src` 和命令帮助页均通过。[本地检查摘要](../../../../outputs/verification/adaptive-short-v1-20261013/development/20261013T0632443503947Z/summary.json)保存日志 SHA 与退出码。随后补齐执行表的收盘事实/时点、标签成熟日期，并核对 T 日停牌资格与下一日开盘时段判断的区分，重新运行三项静态检查与相关 **25 项反例，全部通过**；[补充核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/execution-audit-supplement.json)登记最终源码身份。T 日有 S 记录不进入候选，R 复牌记录不被当作停牌；竞价执行继续按对应开盘时段判断。[本次文档核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/documentation-validation.json)记录 11 份相关文档的 UTF-8、相对链接及源码身份。格式检查发现旧归档搬迁后的排除路径失效，`pyproject.toml` 仅修正该路径，历史原件保留；没有新增依赖。

反例覆盖未来价格/因子泄漏、历史股票集合、61 市场日缺口、状态观测缺失、千元单位、确定性排序、冻结数量与限价、T+1/D5、跳空、最低佣金、税率生效日期、涨跌停、停牌、权益未知、未知不能补零、恢复工时累计、来源/代码冲突、资源触限与 CLI 独立退出码。测试结果和短静态检查保存到本地 `outputs/verification/adaptive-short-v1-20261013/development/`，以日志与摘要为准。

用户执行的首次完整检查中，三项静态检查通过，pytest 为 **955 项通过、3 项失败**，耗时 3056.29 秒。三项失败均为旧 surge 审计文档搬迁后仍读取 `docs/surge-peer-v1-algorithm-audit.md` 所致；日期默认值扫描本身已通过，失败发生在随后读取历史原件。源码与两份测试现改用 `docs/archive/surge-v1/surge-peer-v1-algorithm-audit.md`，历史原件和内嵌脚本哈希不变。首次完整验收[报告](../../../../outputs/verification/adaptive-short-v1-20261013/20261013T0908219467468Z/summary.json)保留，不能将失败报告改写为通过。

归档路径修复后三项静态检查通过，两个受影响测试模块 **28 项通过**，耗时 58.95 秒；结果登记在[修复核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/archive-path-fix.json)。用户随后完成[第二次完整验收](../../../../outputs/verification/adaptive-short-v1-20261013/20261013T1107045302686Z/summary.json)：四项退出码均为 0，**958 项通过，2742.31 秒**。[独立核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/full-engineering-acceptance-verified.json)确认四份日志哈希和大小、源码前后身份、当前文件及冻结交接一致。

首次真实预检使用旧 ID `adaptive-short-20261013-v1`，耗时约 99.41 秒、峰值进程树 RSS 约 637.64 MiB，未触限；退出码为 2，尚未发布完成的预检报告。四个年份均有 61 日预热，市场交易日分别为 243、243、242、242 日，六类 raw 截止均为 2026-09-10。失败原因是登记前将日期从 DuckDB 时间戳转换为日历日期，复核时却摘要原始时间戳，导致同一份数据的哈希不同。对首年六类 raw 和观测的[只读诊断](../../../../outputs/verification/adaptive-short-v1-20261013/development/preflight-identity-diagnosis.json)确认数据库元数据、源码及合同身份未变，统一日期表示后原摘要一致。现改为在日期转换前登记来源摘要，使登记与复核均消费 repository 原始表示；没有更改旧 surge 摘要函数或研究参数。

修复使用临时 DuckDB，覆盖日期类型、非空分区观测、来源重复读取，以及真实 raw/观测变化仍必须被拒绝。三项静态检查通过，新版相关 **60 项测试全部通过，170.25 秒**，结果见[日期摘要修复核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/source-date-fix.json)。旧 ID、原日志、合同、未完成工作目录和累计预算全部保留，不能用新源码恢复它。新 ID `adaptive-short-20261013-v1-r2` 使用相同研究合同；用户随后完成[修复版本完整验收](../../../../outputs/verification/adaptive-short-v1-20261013/20261013T1429358585931Z/summary.json)，**960 项通过，2809.36 秒**。四项退出码均为 0，[独立核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/full-engineering-acceptance-r2-verified.json)确认日志、254 项检查文件、冻结源码与合同身份一致。

## 3. 完整工程验收：由用户执行

本轮已执行并核验通过，当前源码无需重复验收。以后发生功能修改时，在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-v1-checks.ps1
```

[检查脚本](../../../../scripts/adaptive-short-v1-checks.ps1) 按顺序执行 `ruff check .`、`ruff format --check .`、`mypy src`、完整 `pytest`；第一项失败停止后续。完整 pytest 历史约 49 分钟。每次保存源码前后 SHA、四阶段日志、耗时、退出码和日志摘要；文件位于 `outputs/verification/adaptive-short-v1-20261013/<UTC时间>/`。全部通过且源码未变才写 `engineering-checks-passed.json`。执行后交回该目录，由协作者核验。

## 4. 真实输入预检：完整工程结果核验后由协作者执行

新 ID 的真实预检已完成并核验，退出码 0，结论为 `input_limited`、`can_start_probe=false`。[正式停止决定](../../../../outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/preflight/decision.json)、[输入记录](../../../../outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/preflight/inputs.json)及[独立产物核验](../../../../outputs/verification/adaptive-short-v1-20261013/development/real-preflight-r2-verified.json)分别保存结论、范围和文件哈希。24 组消费来源经过程序复读核验，产物清单中的全部文件 SHA 与大小一致；合同、源码和登记证据身份一致。最终资源记录为 187.81 秒、峰值进程树 RSS 632.23 MiB、目录峰值 104,266 字节，均未触限。

四个年份均有 61 日预热，市场日分别为 243、243、242、242 日；六类 raw 截止均为 2026-09-10。该预检只抽查各年份首个信号日及其前缀，不能据此声明全部股票、单位或全历史执行字段均合格。唯一已确认的启动阻塞是权益覆盖：7 条部分已知事件、0 条逐日逐股无权益义务的明确证据。不能据此结清独立事件损益，策略经济价值尚未评价。

当前冻结 ID 为 `adaptive-short-20261013-v1-r2`，交接文件为 `outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/handoff/frozen-request.json`，绑定文档、源码、依赖与现有权益登记；真实消费来源身份由预检登记。旧 ID 的失败原件不移动、不覆写。

以下为此次已执行命令，完成阶段拒绝覆盖，当前不要重复运行：

```powershell
uv run --no-sync mystery-quant research adaptive-short probe --research-id adaptive-short-20261013-v1-r2 --preflight-only --log-file outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/logs/preflight-01.log --progress
```

预检预算 30 分钟，抽查四年首个信号日及其 61 日前缀并登记六类来源与分区观测。它不等于全历史验收。现有 7 条公司行为只登记部分已知事件，**没有任何逐日逐股无权益义务的明确记录**；本次真实预检已据此停止为 `input_limited`。清单之外不能假设权益结清，不能通过扩大精度容差放行。

若停止，发布 `preflight/decision.json`，不启动四年构建。此次实现不新增付费数据或供应商回补入口；下一步只能在独立确认可取得必要权益证据后另行确定范围，不能冒用合成测试里的明确无事件证据。

## 5. 四年 probe：预检允许启动后由用户执行

本轮不满足启动条件，**当前无需执行以下长任务命令**。完整停止报告允许本轮结束为输入受限；不能描述为策略盈利或经济失败。下一阶段需先确定可独立核验的权益事件覆盖、无事件证据及其输入接入，再冻结新的输入身份；当前 CLI 仅消费部分历史登记，不能把新增数据放入任意文件后声称已被研究消费。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-v1-probe.ps1
```

[作业脚本](../../../../scripts/adaptive-short-v1-probe.ps1) 核对工程结果和源码，要求已有真实预检。预检不允许启动时正常返回并显示停止结论；不会把四年计算启动起来。底层固定命令为：

```powershell
uv run --no-sync mystery-quant research adaptive-short probe --research-id adaptive-short-20261013-v1-r2 --progress
```

仅身份一致的人工中断可恢复，日志名每次唯一：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-v1-probe.ps1 -Resume
```

不能修改合同或源码再恢复旧 ID。完成 probe 拒绝覆盖；经济失败、缺证、输入受限与预算超限均为正式停止结果，不通过重新计时继续。两小时计时包含读取、摘要、计算、写出和复核；进程树 RSS 2 GiB、研究目录总量 1 GiB。采样与原生调用响应边界见开发合同，资源监测不承诺操作系统硬实时封顶。

## 6. 产物和返回码

根目录为 `outputs/adaptive_short_v1/<id>/`；`preflight/` 与 `probe/` 分别原子发布。`probe/blocks/YYYY-MM/` 保存特征、市场状态、候选、意图、执行、事件、费用和未来标签；`market-cache.csv.gz` 保持市场累计，`checkpoint.json` 登记月块，`date-batches.csv.gz` 保存现金为零与未知为空的配对槽位。`consumed-sources.json`、`manifest.json`、`metrics.json`、`decision.json` 与 `report.md` 提供审计入口。受阻退出需要的后缀可以延伸，后缀不增加研究信号。

| 返回码 | 含义 |
| --- | --- |
| 0 | 停止报告完整；必须继续读取研究结论，不能据此称策略通过 |
| 1 | 工程错误，保留工作目录与日志 |
| 2 | ID、合同、代码、消费来源或完成原件冲突 |
| 130 | 人工中断，保留完整月块与已消耗预算 |

触限发布小型停止报告，部分大产物明确未核验。正常完成 probe 后才核对事件现金归因；独立审计还须从原件核对意图/成交、终态总数、统计和停止决定。旧 ID 的首次预检属于工程失败，新 ID 的本次预检为完整发布的 `input_limited`；两者分别保留。真实预检运行正常不等于输入条件通过，也不等于策略评价通过。冻结开发/审计合同的页首状态属于交付基线，实际进展以本交接及上述原件为准。
