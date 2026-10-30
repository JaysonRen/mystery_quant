# adaptive-short V1 有限窗口审阅交接

日期：2026-10-18。依据[开发任务书](equity-coverage-review-development-20261018.md)、[审计](equity-coverage-review-audit-20261018.md)和[机器合同](equity-coverage-review-contract-20261018.json)。1129 项完整工程验收与 285 份文件身份已核对通过；正式保存证据任务及独立复核完成，仍为 input_limited。两份已知条款与其余 144 条正文缺口分别保存，四年 probe 未启动；详见[本轮验收](equity-coverage-review-acceptance-20261018.md)。以下命令和“尚未执行”为开发交付时记录，现已执行，无需重复完整测试或覆盖完成目录。

## 实现范围

新增 equity-review-sample，只读取已保存 146 条全量索引、原待审队列、分红、结算和两份 PDF。数据层核验全部来源并形成审阅记录、条款/范围对照、未结义务及逐公告缺口；研究层负责冻结身份、两股块恢复、累计预算和原子发布。没有新网络、PDF 解析、数据库迁移或通用认证框架。

两份已核验实施条款附正文页码范围、原件哈希、供应商行及公告日期与生效日期；其他 144 条保留未审阅，不能从标题推定无义务。范围接口按股票、窗口和七类权益返回已知事项及未知，局部证据不产生 full-scope clear 或实际结清。probe --equity-review 记录身份、覆盖和缺口，并在恢复/完成前重新核验来源；不消费到历史信号。

新 ID 固定 `adaptive-short-equity-review-20261018-v1`；输出为 outputs/adaptive_short_equity_review/<id>/sample，保存合同/request、两股块、全部审阅记录、条款、覆盖矩阵、未结义务、逐公告缺口、来源清单、资源、决定和 manifest。完成目录不覆盖，人工中断可在身份一致时 --resume；完整停止报告退出 0、工程失败 1、身份冲突 2、中断 130。

## 用户完整工程验收

本轮短检查已通过：Ruff 检查、345 个文件格式检查、192 个源码文件 Mypy；148 项定向离线测试全部通过，耗时 282.11 秒，包含新审阅、公开覆盖、结算、probe 和 PowerShell 交接脚本。测试只使用 fake 输入、合成数据及临时文件，未执行完整 pytest，不作为正式审阅验收。

保存真实来源的只读核对通过：146 条索引/队列、两例条款、父阶段 11 次调用及 36.679 秒累计用时可读取；父链当前产物占用为 1,060,786 字节。固定审阅 ID 下仅准备 handoff/frozen-request.json，绑定 203 份源码/脚本/依赖/配置身份及三份审阅合同文档，尚无 sample 正式产物。正式作业只在完整工程验收核验后执行，不因本次读取核对生成覆盖或已结清结论。

在项目根目录运行一次：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/adaptive-short-equity-review-checks.ps1
```

保存四阶段日志、哈希、退出码和源码前后清单到 outputs/verification/adaptive-short-equity-review-20261018/<时间>/。完整 pytest 预计超过 30 分钟，用户运行后提供 Engineering report 路径；协作者核验通过再执行下一节，不要求用户现在启动真实任务。

## 核验后由协作者执行的保存证据任务

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-review-sample --review-id adaptive-short-equity-review-20261018-v1 --equity-coverage outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261018-v2/sample/manifest.json --settlement-input outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/sample/manifest.json --no-progress
```

仅继承固定父链的 11 次 HTTP 调用、累计工时和产物占用，不重新获得完整资源额度；新阶段零 HTTP/新 PDF，累计最多 15 分钟、2 GiB RSS、100 MiB 产物。受约束的完整研究尚未运行，新输入预检 ID 留待正式审阅与独立核验后冻结，不恢复旧 ID。

后续 probe 使用 --equity-review outputs/adaptive_short_equity_review/adaptive-short-equity-review-20261018-v1/sample/manifest.json，可省略其已绑定的分红与覆盖参数；若另行传入，必须身份一致。当前仍无全市场全类型完整性依据，预计保持 input_limited，不启动四年 probe。

本轮保留旧合同、失败原件和已有未提交改动，不提交或推送。下一批正文需求以正式审阅报告的逐公告缺口为准，不自动扩大下载范围。

返回 [V1 索引](README.md)。
