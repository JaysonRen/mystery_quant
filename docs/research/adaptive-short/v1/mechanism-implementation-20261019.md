# adaptive-short V1 机制诊断交接

日期：2026-10-19。开发与离线验收状态以本页后续记录为准。[开发](mechanism-development-20261019.md)、[审计](mechanism-audit-20261019.md)、[机器合同](mechanism-contract-20261019.json)。

## 当前状态

2026-10-21 更新：用户已执行正式诊断，约 91 分 42 秒触发 2 GiB 内存上限，正常停止为 budget_exceeded。38/48 月块及停止原件核验通过，最终统计未生成；不能直接用 -Resume 续跑，下一步先优化内存。见[停止核验与后续范围](mechanism-stop-20261021.md)。原 1233 项完整工程验收及真实预检验收保留，严格 probe 仍 input_limited，尚无完整机制经济结论。

## 本轮离线结果

开发阶段短检查依次通过 Ruff、全项目格式检查、Mypy（198 个源码文件）及 65 项机制/交接定向测试，测试耗时 129.31 秒；含四年合成完整流程、月块恢复、文件与摘要篡改、资源回退、空日历、原严格权益状态隔离及长任务脚本。另已运行原事件执行测试。短检查当时没有运行完整 pytest、真实预检或四年真实诊断，没有 HTTP 或活动库访问；后续完整验收与真实预检见本页当前状态。

保存报告：`outputs/verification/adaptive-short-mechanism-development-20261019/20261019T135635Z/`，四步日志、摘要与源码检查前后身份均已保存，检查期间身份一致。本页在短检查后补记交接结果，执行合同身份由开发补充、审计及机器合同绑定。命令帮助、UTF-8 与相对链接核对通过；实际合同可加载，原部分登记 7 条，clear=0。上述离线结果不代表完整工程验收或经济评价通过。

## 完整工程验收（已通过）

用户已完成并核验，无需重复运行；原执行命令保留供追溯：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-mechanism-checks.ps1
```

按 Ruff、格式、Mypy、完整 pytest 顺序运行，报告保存在 `outputs/verification/adaptive-short-mechanism-20261019/20261019T1427576336656Z/`，四项退出码均为 0。

## 验收核验后的短预检与长诊断

协作者已核验完整工程报告、冻结 `handoff/frozen-request.json` 并完成短预检；原命令如下，完成阶段拒绝覆盖：

```powershell
uv run --no-sync mystery-quant research adaptive-short mechanism-diagnostic --research-id adaptive-short-mechanism-20261019-v1 --preflight-only
```

真实预检已通过并复核，以下正式命令用户已执行并触发预算停止；保留供追溯，本轮不重复运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-mechanism-diagnostic.ps1
```

人工中断恢复在身份和累计预算一致时加 `-Resume`；预算停止为终态，不能恢复。正式诊断上限两小时，不启动原严格 probe；脚本缺完整工程验收、预检或冻结请求时拒绝启动。预检 input_limited 时正常停止。研究报告退出 0 不能解释为策略通过。

## 产物

`outputs/adaptive_short_mechanism/adaptive-short-mechanism-20261019-v1/` 已保存合同、完整预检、38 个诊断月块（特征、市场状态、候选、意图、标签、执行约束、成本代理及来源）、checkpoint 与资源停止记录。最终诊断 manifest、日期预算及汇总指标尚未生成。没有 NAV、年化、最大回撤、实际结清或原动态退出结果。独立停止核验保存在 `outputs/verification/adaptive-short-mechanism-stop-20261021/`。
