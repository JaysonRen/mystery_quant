# adaptive-short V1 权益结算开发交接

日期：2026-10-14。本轮开发遵守[开发补充](equity-settlement-development-20261014.md)、[审计说明](equity-settlement-audit-20261014.md)和[机器合同](equity-settlement-contract-20261014.json)。

## 当前状态

上一阶段 997 项完整工程验收与保存样本核查已完成，成果提交 bf19e02 已推送至 research-correctness-surge-precision-20261010，远端 SHA 已核对。此次源码新增独立权益结算入口、固定来源校验、现金/股份纯计算、税负与欠款、覆盖缺口和可恢复原子发布；不使用旧验收认定新源码通过。

本轮完整工程验收及保存真实来源样本诊断均已完成核验：1048 项 pytest 通过，270 份验收输入身份一致；两例 24 行模拟账本独立复核通过，税款扣收缺证仍为 input_limited。当前四年 probe 未启动，没有策略收益结论。完整证据见[本轮验收](equity-settlement-acceptance-20261014.md)。已有源权益包、旧预检、冻结合同和公告原件保留，新源码不恢复旧 ID。

本轮定向离线回归 **148 项通过，162.00 秒**，覆盖新结算模块及既有权益接入、probe、事件执行和 PowerShell fake 交接；Ruff、格式检查与 Mypy 均通过。新 CLI 帮助入口通过，16 份文档 UTF-8 和相对链接已核对，机器合同与唯一代码模板一致。[离线记录](../../../../outputs/verification/adaptive-short-equity-settlement-20261014/development/local-verification.json)保存当前输入身份及工具报告摘要；它不替代完整 pytest 或保存真实来源诊断。

## 完整工程验收命令

以下命令已由用户执行并核验，无需重复运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-equity-settlement-checks.ps1
```

依次执行 Ruff、格式检查、Mypy、完整 pytest，保存源文件前后身份、退出码、日志大小及 SHA-256、summary 到 outputs/verification/adaptive-short-equity-settlement-20261014/<UTC时间>/。源码清单包括本阶段两份合同与机器 JSON。失败立即停止后续阶段；源码前后改变不得沿用通过记录。完整 pytest 预计约 46 分钟，由用户运行后返回 Engineering report 路径，协作者核验。

## 保存来源诊断交接

以下保存来源诊断已由协作者执行并核验，无需用户重复运行：

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-settlement-sample --audit-id adaptive-short-equity-settlement-20261014-v1 --equity-input outputs/adaptive_short_equity/adaptive-short-equity-20261014-v1/sample/manifest.json --no-progress --log-file outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/logs/saved-sample-20261014.log
```

输入为已保存供应商包和发行人原件，持仓为合成数据；不调用供应商、不读写活动库。累计预算 15 分钟、2 GiB RSS、100 MiB 产物。完成目录不能覆盖；真实中断在身份一致时增加 --resume 并换用新的日志文件名。触限停止，不延长预算。

预期两个事件条款匹配、模拟现金与股份守恒，税款扣收缺证持续保留负债，research_conclusion=input_limited、clear=0、实际已结清账户=0。协作者需从保存逐日 ledger 独立复核 18 元/3.60 元及 100 元/20 元/300 股、派息日开盘现金、上市前可卖数量、完整清单和累计资源；不能将 fake 核查描述成真实结算验收。

下一阶段只按 data-gaps 的已确认缺口规划覆盖来源、登记/到账代理或税款扣收证据，不自动扩大采集、改策略或启动四年研究。

返回 [V1 索引](README.md)、[项目索引](../README.md)或[文档导航](../../../README.md)。
