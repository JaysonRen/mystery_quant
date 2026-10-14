# adaptive-short V1 权益输入开发补充

日期：2026-10-14。本补充在[原开发合同](adaptive-short-v1-development.md)之上冻结小样本数据接入；[配套审计](equity-input-audit-20261014.md)规定证据边界。原策略、费用、年份、退出政策不变。

## 起点与本轮交付

上轮完整工程验收 960 项通过并核验。`adaptive-short-20261013-v1-r2` 真实预检正常完成，停止为 `input_limited`：现存 7 条公司行为仅为部分事件登记，显式无权益义务记录为零。四年 probe 未启动，经济价值未评价，旧 ID 与原件继续保留。

本轮实际实现 `research adaptive-short equity-sample`、原始响应保存、规范化事件及固定登记匹配审计、清单校验，以及 `probe --equity-input` 消费入口。采集证据仅供事后执行审计；公告日期与本次响应时间分别保存，不能进入历史资格、排序或开盘筛选。现金、股份、分红税、登记资格、零碎股及到账结算仍未实现；连续账户及全市场覆盖仍为计划能力。

## 冻结来源与接口

首个来源为 Tushare `dividend`，固定顺序：`000625.SZ`、`002117.SZ`、`603078.SH`、`603348.SH`。它们对应旧主板事件登记；不根据响应换样本。官方说明单次返回至多 2,000 行，并列出登记、除权、派息和送转字段；本接口不证明所有公司行为覆盖。[官方说明](https://tushare.pro/document/2?doc_id=103)

```text
uv run --no-sync mystery-quant research adaptive-short equity-sample --evidence-id adaptive-short-equity-20261014-v1
uv run --no-sync mystery-quant research adaptive-short equity-sample --evidence-id adaptive-short-equity-20261014-v1 --resume
```

支持 `--log-file` 和 `--progress/--no-progress`，日志限制在该证据 ID 的 `logs/` 内；不开股票、年份、门槛或参数搜索选项。请求只传 `ts_code` 与注册字段 `fields`，不传日期区间、offset、limit，不探索分页。

`data.schemas.DIVIDEND_EVIDENCE_SCHEMA` 是独立文件证据 schema，不加入活动库建表与同步注册。物理证据主键为响应 ID 与行号，保留同方案多个版本和重复行。供应商调用经 `data.fetcher` / `provider_client`；研究层经 `data.equity_evidence.read_equity_evidence` 读取完整清单，不接触 DuckDB 或直接调用 SDK。

原始 JSON 保存列、逐行值及接收时间；日期对象序列化为 ISO，供应商字符串原样保留。规范化层按注册日期、数字类型转换，登记缺字段、无效日期与阶段。只有已实施、代码和日期明确、无行错误且存在正现金或送转比例的非冲突事件加入已知登记。不同实施方案的结算条款冲突保留各行，不选一个版本覆盖另一个；旧登记也保留来源。

## 预算、恢复与停止

累计预算为 900 秒、12 次调用、每只最多 3 次尝试、100 MiB 目录产物。请求超时固定 30 秒，沿用 SDK 初始化。仅暂时网络/超时与限流重试，等待 1、2 秒；明确权限或积分不足立即停止后续请求；不付费、换来源或追加查询。返回达到 2,000 行标记可能截断，仍停止在固定样本。

调用前持久化额度，人工中断或进程退出中的调用仍计一次；恢复核对补充合同、源码、原登记、完成响应哈希和累计资源。完成目录拒绝覆盖；预算耗尽保存停止报告，不能重启重新计时。中断尚未登记的原始响应保留为 interrupted-responses，剩余额度内重试，不偷偷消费未校验结果。

产物只写 `outputs/adaptive_short_equity/<evidence_id>/`，工作目录为 `.work/sample`，完整发布为 `sample/`。其中包含：`request.json`、逐股票 `responses/`、`normalized_events.json`、`observations.json`、`query-attempts.json`、`coverage.json`、`audit.json`、`checkpoint.json`、`resources.json`、`decision.json`、完整 SHA-256/大小 `manifest.json`。预算停止只发布工作目录及 `.work/sample-stop.json`，不能当作可消费完整包。

退出码 0 表示停止报告完成，研究结论仍可为 `input_limited`；工程失败 1、身份冲突 2、人工中断 130。成功、空响应与未知不产生 `clear`。供应商初始化不可用也发布输入受限报告。查询观测分开记录有行、空、字段/日期不足、可能截断；权限/网络/供应商失败见逐次调用表，未查询样本保留未知。

## probe 接入

完整样本核验后，使用新 ID：

```text
uv run --no-sync mystery-quant research adaptive-short probe --research-id adaptive-short-20261014-v1-e1 --preflight-only --equity-input outputs/adaptive_short_equity/adaptive-short-equity-20261014-v1/sample/manifest.json
```

必须验证完整文件集合、大小、哈希、冻结请求身份及覆盖声明，并从原始响应复算派生证据语义。合并旧部分登记时保留两个来源及冲突，不增加 clear。预检保存输入清单 SHA、源码与四份合同文档身份，分别列出权益覆盖与日历预热不足；不能用新源码恢复旧研究 ID。本轮接入通常仍 `input_limited`，不得据此启动四年计算。

## 作业交接

本轮定向离线验收 **120 项通过，204.80 秒**；Ruff、格式检查和 Mypy 通过。测试覆盖 fake SDK、合成数据、临时库及 PowerShell fake 命令；本地日志、源码摘要与待验收状态见[离线记录](../../../../outputs/verification/adaptive-short-equity-20261014/development/local-verification.json)。这不是完整工程或真实供应商验收。

先完成离线反例和短检查，再由用户执行一次四项完整工程验收：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-equity-checks.ps1
```

脚本依次运行 Ruff、格式检查、Mypy、完整 pytest；保存源码前后、日志、退出码、哈希与摘要到 `outputs/verification/adaptive-short-equity-20261014/<UTC时间>/`。完整 pytest 预计超过 30 分钟，协作者不代运行。用户返回报告后核验全部通过且源码一致，协作者才冻结本轮请求并运行上述最多 15 分钟的真实样本任务，随后从保存清单独立核对响应、事件匹配及缺口。当前本轮完整工程验收、真实供应商样本与新 ID 预检均待执行；离线通过不等于真实供应商验收。

下一阶段只根据报告中确认的权限、字段、事件匹配和覆盖缺口规划；不自动扩大开发、购买数据、回补数据库或执行四年 probe。

返回 [V1 索引](README.md)与[项目索引](../README.md)。
