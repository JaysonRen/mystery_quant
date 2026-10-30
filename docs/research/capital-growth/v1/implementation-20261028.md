# 收益驱动小账户 V1：实现与运行交接

日期：2026-10-28。依据[算法合同](algorithm.md)与[开发合同](development.md)增量实现三批能力。经济参数不开放 CLI 覆盖；未增加依赖，不接入根 `run`。返回[项目导航](../README.md)。

## 当前交付状态

三批软件主体及2026-10-29[软件验收](acceptance-20261029.md)已完成，原全量1079项通过及唯一文档失败定向复验记录保留。用户随后启动真实compare，已保存647/970个交易日（66.70%）和391个模型包，最后完整日2022-08-31；因2 GiB内存上限暂停。当前修复、缓存优化、新全量检查及显式恢复方法以2026-10-30[运行时升级说明](runtime-upgrade-20261030.md)为准，原验收不能替代新功能验收。没有正式经济决定、翻倍挑战结论或真实配方登记；观察模式仅由合成数据验证，实际账户与夜间实机尚未验收。

| 能力 | 实现与验证边界 |
| --- | --- |
| 输入与特征 | repository 投影/范围读取、来源内容摘要、分区与股票分母、48 列固定顺序、三期限独立标签；临时 DuckDB 与合成数据验证 |
| 执行与权益 | 冻结排名、费用、整数股、两个窗口、T+1、Decimal 复权单位、分币现金、未知执行/净值与风险暂停 |
| 模型 | trend、Ridge、LightGBM 两头；月度切分、两处 21 日隔离、成熟标签、日期等权、126 日校准、模型包完整性；离线实际拟合三条路线 |
| 研究与复核 | compare 的 48 个账户、固定 evaluate 矩阵、唯一选择、六情景、保存账本/预测/校准复核、完整日恢复；合成研究覆盖不等同真实 48 个月验收 |
| 人工账户 | 四 CSV 捕获与去重、费用补录、委托冻结、现金/持仓对账、外部流与阶段风险；只认可实际成交，不假定建议成交 |
| 每日与夜间 | 5+5 名单、真实持仓建议、观察降级、模型时效、独立 watchdog；注入时钟和受控进程身份测试不等同整夜实机验收 |

现有未提交改动作为开发起点保留。旧实验的拒绝及结束结论继续有效。

## 模块与接口

`selection.capital_growth_contract` 保存合同和公共类型；`dataset.capital_growth` 只经 repository 读取 raw；`factors.capital_growth` 计算特征、市场统计与资格分母；`model.capital_growth` 拟合及校准；`strategies.capital_growth` 冻结政策；`backtest.capital_growth` 运行研究代理账户。人工 CSV、每日发布和时钟分别位于 `selection.capital_growth_account/daily/nightly`；研究与独立复核位于 `research.capital_growth`，资源和统计单独维护。

仅增加独立命令：

```powershell
uv run --no-sync mystery-quant research capital-growth study --research-id ID --stage compare
uv run --no-sync mystery-quant research capital-growth review --research-id ID --stage compare
uv run --no-sync mystery-quant capital-growth train --recipe PATH --as-of YYYY-MM-DD
uv run --no-sync mystery-quant capital-growth daily --as-of YYYY-MM-DD --account PATH --recipe PATH --model PATH
```

`daily` 的账户、配方及模型参数可省略，省略或校验失败时降级观察模式。模型原始规则分数不能冒充校准收益。无合格候选仍能完成报告和软件验收。

`config/settings.yaml` 的 `capital_growth` 只配置输出目录、人工账户、显式配方、资源与夜间时间。默认输出 `outputs/capital_growth_v1/`；不切换平台模型指针，不按目录修改时间寻找模型。默认账户与配方为空，首次日常使用需要明确配置。

## 先完成全量软件检查

2026-10-29的检查已按失败修复规则验收，见[验收记录](acceptance-20261029.md)。2026-10-30运行时功能修改需要新的检查目录及全量pytest；下面保留检查方法，不再次接续已完成的旧目录。

已知仓库全量 pytest 历史耗时超过 10 分钟，应由用户启动。开发者先执行以下三项短检查并保存源码身份、日志和退出码：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-checks.ps1 -SkipPytest
```

脚本输出本次 `outputs/verification/capital-growth-v1/<检查ID>/`。用户随后复制开发者给出的**本次实际目录**执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-checks.ps1 -ResumeFrom 'outputs/verification/capital-growth-v1/<检查ID>'
```

只有前面三项成功、日志未改、源码身份未变时才接续 pytest。检查期间保持源码固定；完成后把该目录交回，由开发者核对 `summary.json`、`pytest.log` 和退出码。修复只复验受影响检查。不要接续更早开发阶段的检查目录。

## 真实研究：逐阶段人工启动

本次已有运行ID为 `cg-v1-20261029-real-01`，必须恢复原进度。预计超过10分钟的study、review、train均由用户启动，开发者读取输出后继续复核；不预先承诺全历史耗时。

本轮新全量软件检查通过后，用户在项目根目录显式升级恢复：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage compare -Resume -UpgradeRuntime
```

正式输出 `outputs/capital_growth_v1/research/cg-v1-20261029-real-01/compare/`；未完成产物在同ID的`.work/compare/`。退出码75为资源/时限暂停，130为人工中断。`runtime-upgrade.json`已成功发布后，可普通恢复；否则继续使用上面的显式升级命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage compare -Resume
```

恢复绑定合同、相关计算AST、依赖、消费数据和日历；完整交易日前缀及模型包校验后复用。仅登记旧身份可以显式升级，保留原identity与完整日，新增升级记录供review验证两段身份；不得泛化忽略身份。半写模型原件保留到诊断目录再重算，正式结果拒绝覆盖。源码或已消费来源冲突需要处理原因，不能删掉冲突后冒充原运行。

compare 完成后交回输出目录。review 仅消费保存产物，不调用供应商、不重新训练、不回放账户；预计较长时由用户启动：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage compare -Review
```

核对 `reviews/compare/<复核ID>/verification.json` 与当前复核指针。**仅复核成功且有唯一候选时**执行固定评价；无候选则结束该研究，不改用第二名、不调参数：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage evaluate
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage evaluate -Review
```

两条命令分阶段执行并交回复核。evaluate 只有其经济决定和独立复核均支持时才生成 `registered-recipe.json`。该文件是日常数量建议的前提，不代表实际成交或收益。固定历史截止 2026-09-10；compare 读取不超过 2023-12-31，未满足评价前提不读取 2024 年后的评价行情。

研究占用 repository 只读保护，与八表同步写入互斥；不要同时启动真实研究和日更。空响应及有限覆盖保留分母，不能以缺标签删除历史合法候选。日期分母来自 raw 已观测市场日，并披露此限制；不完整的阶段首尾范围不报告完整 CAGR。

## 人工账户与每日操作

用户确认启用日常模式后，生成四张空白模板；此操作不填造现金和股票，不覆盖已有输入：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-account-template.ps1 -AccountId manual -AsOf 2026-10-28
```

模板输出 `outputs/capital_growth_v1/accounts/manual/input/`。填写字段见[开发合同第 4 节](development.md#4-人工账户输入与核对)。`account.csv` 须填收盘日、带时区捕获时间、实际现金/可用现金、reported NAV、相邻已接受快照之间净外部流；空仓时另外三表仍保留表头。不要放券商账户号或密钥。

部分成交按真实分笔记录；同一 fill_id 同内容幂等，实际成交事实冲突拒绝。费用未知可空，后续补录；费用尚不完整时不报告已核对实际净收益。撤单未确认保留 `pending_cancel`，不推测取消。可用现金已扣冻结，不重复扣 `reserved_cash`；存在未确认买单时，新买入最大数量保持 0，先核对成交/撤单与剩余预算。

同日更正保留外部流口径并重算单位净值与风险，不虚构连续两天排名变化；公司行为或人工调整使用真实新快照和 `reconcile_note`，复权因子不能代替真实到账。15% 暂停后只有明确填写 `resume_after_review` 和复核说明才建立新阶段，旧累计高水位保留。首次快照以前历史未知。

无合格配方时可手动查看观察日报：

```powershell
uv run --no-sync mystery-quant capital-growth daily --as-of 2026-10-28 --account outputs/capital_growth_v1/accounts/manual/input
```

有合格配方并完成显式固定训练后，再传入其返回的模型目录。保存产物位于 `daily/<信号日>/<运行ID>/`，包含报告、5+5 CSV、持仓处理、条件单、状态、账户验证与 manifest。名单不足 10 只如实报告，不补占位股票。缺行情保留失败页和最近有效报告链接；弱市/风险暂停保留观察名单，新增买入量为 0。

早盘 9:30—10:30 为主，下午 14:00—15:00 备用。下午先人工核对早盘成交/撤单、余额和名额；条件单是顺序替代机会，不能把各行最大数量相加当组合，冻结上限执行时只能下调。两窗口合计最多新买 2 只，持仓最多 5 只。模拟复权数量不进入真实下单股数。

## 夜间入口与时限

完成实际账户、现有八表同步和日常输入验证后，再手动启动：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-nightly.ps1
```

入口在任何数据库/网络工作前建立本次目录与独立 watchdog。20:05 调用现有 `data sync-daily-all`；同步完成后冻结信号及人工账户输入，再串行执行必要月度训练，最后发布日报。不会在此启动九候选研究。缺库不自动重建。

07:30 发协作暂停并停止新增重任务；07:40 核对本次登记 PID、启动时间和运行目录后才终止受控重任务进程树；07:55 无正式日报时独立发布失败状态。失败页不访问数据库；同步中断时保留已提交 checkpoint，不继续读取正在写入的库。旧模型必须同配方、身份有效且未超过 40 个已观测交易日，否则观察降级。

本次状态位于 `runtime/night-<唯一ID>/`，含 `plan.json`、各阶段 stdout/stderr/退出码、子进程登记、`published.json` 或 `worker-failed.json` 及 watchdog 结果。监控同时查看退出码和 `deadline_status`；迟发报告仍标 `missed_deadline`，不能以成功写文件掩盖超时。Windows 计划任务注册属于后续明确部署，本批不执行。

## 验证记录与结论口径

2026-10-30本轮功能修改与验证单独记录在[暂停修复说明](runtime-upgrade-20261030.md)，下面两段保留原软件验收事实，不代表当前源码已经通过新全量pytest。

2026-10-28 固定源码检查目录为 `outputs/verification/capital-growth-v1/20261028-155109-a0abc0ee/`：Ruff、格式检查（391 文件）和 Mypy（209 源文件）通过。此前64项新增及相关短测试通过（120.80秒），19项现有CLI/数据集接口回归通过（3.19秒）；四个PowerShell入口通过语法检查。

2026-10-29 验收用户完成的全量pytest：1079项通过、1项文档日期检查失败，耗时3445.40秒；小账户专项42项全部通过。历史快照日期仅改为中文年月日写法后，唯一失败定向复验通过（1项，8.51秒）。四份原日志哈希和299份源码/配置身份核对一致，产品代码、配置、测试及经济参数未改；原失败报告保留。补充记录位于 `outputs/verification/capital-growth-v1/20261029-date-recheck-83a77e70/`，验收依据为原全量通过项加唯一失败定向复验，没有重新执行整套测试。软件验收完成，真实研究及夜间运行尚未验证。

短测试覆盖 48 列时点/复权不变性、标签隔离、整数数量与费用、窗口现金、未知执行/净值、人工快照去重/补录/流入/更正、三路线模型包、48 账户合成比较与保存复核、完整日暂停恢复、日报降级、注入时钟及受控进程身份。检查日志保存于 `outputs/`，最终结果以实际日志和退出码为准。

每次真实交接分别报告：软件验收状态、真实数据覆盖、经济决定、挑战目标、日常模式可用性。短离线测试不能称真实供应商验收；研究权益为历史复权代理，未证明实际到账、税费结清或人工可复制收益。
