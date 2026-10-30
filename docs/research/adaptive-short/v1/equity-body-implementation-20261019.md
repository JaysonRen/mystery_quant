# adaptive-short V1 优先正文补证交接

日期：2026-10-19。对应[开发补充](equity-body-development-20261019.md)、[审计说明](equity-body-audit-20261019.md)和[机器合同](equity-body-contract-20261019.json)。后续完整工程验收已通过（1179 项、292 份身份匹配），固定八份正文采集与目标条款审阅、独立复核均完成，详见[验收与可行性决定](equity-body-acceptance-20261019.md)。仍为 input_limited；以下命令和短检查记录保留交付顺序，不要求重复执行。

## 使用与作业顺序

用户已执行的完整工程验收命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/adaptive-short-equity-body-checks.ps1
```

脚本依次运行 Ruff、格式、Mypy、完整 pytest，并保存源码前后身份、逐项日志与退出码到 outputs/verification/adaptive-short-equity-body-20261019/<时间>/。完整 pytest 超过 30 分钟由用户执行，完成后提供 Engineering report 路径。

协作者核验通过后已执行的采集命令（完成 ID 拒绝重复）：

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-body-sample --evidence-id adaptive-short-equity-body-20261019-v1 --equity-review outputs/adaptive_short_equity_review/adaptive-short-equity-review-20261018-v1/sample/manifest.json --no-progress
```

固定输出 outputs/adaptive_short_equity_body/adaptive-short-equity-body-20261019-v1/sample。中断且身份未变可附加 --resume；完成目录或预算停止目录不覆盖。日志只能位于同 ID 的 logs 目录。HTTP 来源经数据层，无活动库迁移、供应商凭据或新依赖。

## 当前能力与剩余工作

交付前 Ruff 检查通过，格式检查通过（352 个文件），Mypy 通过（194 个源码文件）；定向回归共 120 项通过，耗时 182.99 秒。随后用户执行完整工程验收，1179 项通过，四项检查和 292 份身份均已核验；两类检查记录分别保留。

交付前已只读核验父审阅包、144 条完整补证清单与固定八条目标，当时新增真实 HTTP 为零。父链带入 11 次 HTTP、41.26379670004826 秒及 1,656,848 字节；正式作业新增 9 次、累计 20 次，八份 PDF/文本均取得。pdftotext 21.03.0 的执行文件身份及参数随冻结请求保存。冻结输入位于 outputs/adaptive_short_equity_body/adaptive-short-equity-body-20261019-v1/handoff/frozen-request.json；短检查记录位于 outputs/verification/adaptive-short-equity-body-20261019/development/short-checks.json。

实现固定八份下载、原始 PDF 与 UTF-8 文本、逐次安全观测、工具身份、累计预算、恢复与原子发布。不可变采集记录保留原始待审状态，协作者已在 verification 独立保存八份目标条款及原页核对结果；73 页预案未做逐页全面法律审查。全类型覆盖认证及 probe 放行仍未实现，缺完整性依据仍为 input_limited。

本轮不下载其余 136 份公告，不扩大窗口，不回补 raw，不改变模型或规则，不提交或推送。实际任务与人工审阅的完成状态须以后续验收记录为准。

返回 [V1 索引](README.md)。
