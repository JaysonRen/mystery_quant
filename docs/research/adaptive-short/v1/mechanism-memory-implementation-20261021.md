# adaptive-short V1 内存优化与接续交接

日期：2026-10-21。完整工程验收、真实接续及独立停止复核均已完成；研究仍为 `budget_exceeded`。详细数字、证据位置和后续边界见[本轮验收](mechanism-memory-acceptance-20261021.md)。冻结的[开发补充](mechanism-memory-development-20261021.md)、[审计](mechanism-memory-audit-20261021.md)、[机器合同](mechanism-memory-contract-20261021.json)保留。

## 已完成验收

开发期三项静态检查、92 项机制/内存/PowerShell 定向测试，以及 1 项导入前停止审计补充测试通过。短检查原件位于 `outputs/verification/adaptive-short-mechanism-memory-development-20261021/`，仅代表离线结果。

用户完整工程报告位于 `outputs/verification/adaptive-short-mechanism-memory-20261021/20261021T0313290031340Z/`。四项标准检查通过，1261 项测试通过；310 份输入、日志和前后身份已核验，215 份执行代码与冻结清单匹配。无需重复本次完整检查脚本。

## 已执行的真实接续

任务 ID 为 `adaptive-short-mechanism-20261021-v1-m1`，产物位于 `outputs/adaptive_short_mechanism/adaptive-short-mechanism-20261021-v1-m1/`。原 38 个完整月块的候选和两成本意图逐项一致；已补算 2024 年 3—12 月，总计 48/48 月。父目录保持只读，新进程峰值约 826 MiB。

下面是本次已执行命令的历史记录，当前任务已为终态，不再次运行或追加 `--resume`：

```powershell
uv run --no-sync mystery-quant research adaptive-short mechanism-diagnostic --research-id adaptive-short-mechanism-20261021-v1-m1 --continuation-input outputs/adaptive_short_mechanism/adaptive-short-mechanism-20261021-v1-m1/handoff/continuation-input.json
```

全部月份保存后，raw 内容复验进行至 116/377 份时触及主计算时间上限，正常发布 `reason=elapsed` 的预算停止报告。没有最终 `diagnostic/` 发布，也没有完整经济结论。

独立复核使用预留 60 秒中的约 7.41 秒，确认父包未变、48 个月块文件完整和停止记录有效，结果为 `budget_stop_record_verified`。这次复核没有对未发布研究执行完整收益和统计验收。按最终资源快照保守累计约 119 分 7.46 秒，未扩大原两小时总预算。

## 当前交接状态

当前没有需要用户重复执行的命令。旧任务和本次接续均保留预算停止终态，严格 probe 仍为 `input_limited`。

下一步建议仅优化来源复验的读取和摘要开销，复用 48 月保存块，另行冻结有限的最终核验与发布合同；不能通过降低内容复验标准、重跑四年信号或恢复本终态绕过预算。未完成来源仍为 261 份，全量收益代理、费用、配对统计和最终决定的独立验收尚待完成。

本轮零 HTTP、零回补，不修改活动数据库、模型或研究参数，不提交或推送。结果文档更新仅核对 UTF-8、相对链接与当前实现，不重复全套测试。
