# 低波动 V1 实现与运行交接

规则以[开发书](development.md)为准，返回[研究导航](../README.md)。2026-10-23 更新：[运行验收](acceptance-20261023.md)完成，1038 项 pytest 通过，真实 48 月保存产物核验通过；10bp 主方案费后事件均值 −0.12909%，V1 研究结束。adaptive-short V2 的负结果与归因报告保持原样。下方命令保留交付时用法，本轮不需要重跑。

## 已交付

2026-10-28 保存产物归因及小账户适配已完成，完整文件清单、复现命令和停止决定见[复盘与交付索引](retrospective-20261028.md)。没有新增产品接口或真实研究任务；当前不建议开发持续持仓候选，V1 结论仍为 `not_supported`。

- 月末历史股票池、相邻市场日 126 收益样本标准差、20 日流动性资格及两套排名。
- 每批 10 万元、每名额 5000 元的冻结整数手；10bp/25bp 原始开盘、历史费用和复权价格代理。
- T+1 买入、T+21 开盘退出，受阻逐日重试；不可负担、未买入、执行未知、标签未知、未成熟及未解决退出分别保存。
- 月块原子恢复、输入摘要、保存产物大小/哈希、费用与意图核对；中文报告、全部月份/状态分母、共同月份配对、年度与尾部风险及描述性区间。
- 独立 `research low-vol probe` 入口，配置 `low_vol` 只控制资源；没有新增依赖，不接入自动运行、模型或连续组合。

离线检查已通过：22 项低波动定向测试（最终运行 15.63 秒），以及 52 项共享能力回归（与早期 17 项低波动测试合并运行，69 项通过、35.24 秒）。覆盖 V2 来源校验、恢复、费用与执行。全部使用合成 repository 和临时输出，未读取活动数据库、调用供应商或启动真实研究。历史工程通过记录不冒充本次完整 pytest 已通过。

最终批次 [summary.json](../../../../outputs/verification/low-vol-v1/20261022-211016-4900bfae/summary.json)：Ruff、格式检查、mypy、pytest 退出码均为 0，源码身份未变；检查 368 个格式文件、195 个类型源码文件，1038 项测试通过。用户已完成续跑，现为 `pending_pytest=false`、`all_passed=true`；2026-10-23 已复核日志哈希和源码身份。

## 手动运行

以下是交付时的手动操作记录，用户已经完成，无需重复。在项目根目录 PowerShell 执行时，先续跑前三项静态检查的验收目录，仅执行剩余完整 pytest：

```powershell
.\scripts\low-vol-v1-checks.ps1 -ResumeFrom 'outputs/verification/low-vol-v1/20261022-211016-4900bfae'
```

如果源码、测试或脚本在交付后有变化，续跑会拒绝旧身份，改为执行一次新批次：

```powershell
.\scripts\low-vol-v1-checks.ps1
```

检查全部退出码为 0 后，依次运行预检和正式研究：

```powershell
.\scripts\low-vol-v1-probe.ps1 -ResearchId low-vol-v1-20261022 -PreflightOnly
.\scripts\low-vol-v1-probe.ps1 -ResearchId low-vol-v1-20261022
```

预检只读取四个一月末的资格输入；`input_limited` 不触发自动回补，也不禁止按已有范围运行正式报告。预检与正式研究保存在同一 ID 的不同目录。技术报错应先查日志，不能当成经济失败。

人工中断或资源暂停后，解决当前资源压力，以相同 ID 恢复对应阶段：

```powershell
.\scripts\low-vol-v1-probe.ps1 -ResearchId low-vol-v1-20261022 -Resume
# 若暂停的是预检，则同时带上 -PreflightOnly
```

退出码 75 表示暂停，130 表示人工中断，2 表示身份冲突，1 表示工程失败；正常完成可同时给出 `not_supported`，这不是程序失败。两小时和 1 GiB 输出只提醒，当前内存 2 GiB/磁盘不足 2 GiB 可暂停。不要删除检查点、修改原月块或覆盖已完成目录。

## 验收位置与下一步

工程证据在 `outputs/verification/low-vol-v1/<检查目录>/`：`summary.json`、`source.json`、各项日志与退出码；续跑校验已有日志哈希和源码身份。

研究产物在 `outputs/low_vol_v1/low-vol-v1-20261022/`：根 `contract.json`；`preflight/` 抽样输入；`probe/` 完成报告；`.work/` 检查点及资源历史；`logs/` 日志。`probe/` 验收文件：

- `decision.json`、`metrics.json`、`report.md`：完成状态、覆盖与经济结论相互一致。
- `checkpoint.json`、`blocks/<YYYY-MM>/`：48 个计划月份，文件哈希、资格/排名、意图、事件与执行记录可对应。
- `date-batches.csv.gz`：两成本各 48 行；共同已知月份、固定 10 万元分母和增益可重算，未知没有补零。
- `consumed-sources.json`、`manifest.json`：消费输入摘要、实际保存文件大小和内容身份。

运行完成后把状态和输出目录发回，协作者读取保存文件验收完成月份、成本、状态分母、配对范围、区间和停止决定。恢复一致性已有离线对照，不默认再跑一次四年研究。10bp 主指标任一非正即结束 V1；若支持继续，再结合覆盖和尾部风险冻结下一批验证。本轮历史已见，不能改称独立样本外。
