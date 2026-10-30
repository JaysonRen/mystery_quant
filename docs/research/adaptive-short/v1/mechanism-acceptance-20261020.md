# adaptive-short V1 工程与真实预检验收

验收记录日期：2026-10-20；开发合同基线为 2026-10-19。[开发合同](mechanism-development-20261019.md)、[审计](mechanism-audit-20261019.md)、[交接与命令](mechanism-implementation-20261019.md)。

## 已验收内容

工程报告：`outputs/verification/adaptive-short-mechanism-20261019/20261019T1427576336656Z/`。Ruff、格式、Mypy、完整 pytest 四项退出码均为 0；1233 项测试通过，pytest 耗时 3201.74 秒。逐项核对四份日志的大小与 SHA-256，302 份登记输入在检查前、检查后与当前工作区一致，完整源码/测试/脚本清单无遗漏；通过指针与原始报告一致。没有重新运行完整测试。

研究 ID：`adaptive-short-mechanism-20261019-v1`。请求已冻结为 `handoff/frozen-request.json`，摘要 `b328082814336e9f2eed742a5a1de3dbe551270c3257ddf98f55e05e9abf4e0a`。工程验收独立记录在该目录的 `handoff/engineering-acceptance.json`。

## 真实预检

通过显式命令只读现有 repository，正常退出并发布 `preflight_ready`、`can_start_diagnostic=true`。执行耗时 416.92 秒，峰值 RSS 746,115,072 字节（约 711.6 MiB），峰值研究目录产物 135,008 字节，未触限。零 HTTP、零回补、无活动库写入。

| 年份 | 市场日数 | 预热日数 | 后缀日数 | 首日基础资格 ready 数 |
| --- | ---: | ---: | ---: | ---: |
| 2018 | 243 | 61 | 5 | 908 |
| 2020 | 243 | 61 | 5 | 1298 |
| 2022 | 242 | 61 | 5 | 1989 |
| 2024 | 242 | 61 | 5 | 1812 |

ready 为首日基础资格计数，不是相对回撤候选数或成交数。个股历史缺口和基础资格不符仍保留；首日及预热范围的分区未知观测数均为 0。此预检只抽查每年首日及预热，不证明四年全历史完整，也未计算机制收益。

预检包 manifest 摘要 `d78cf5608e94b7c207150f152e13be811c9d9cb5fc7e818e008bf41e571e9d68`，996 字节；6 份登记产物与实际完整清单、哈希及大小一致。42 个消费来源切片已经在预检预算内重新读取核验，覆盖六类 raw。独立复核从保存输入重新判断停止条件，核对冻结请求、当前代码/部分权益登记以及数据库文件元数据身份；没有再次重建特征。复核计时及预检后保守墙钟累计保存于 `handoff/preflight-acceptance.json`，仍在 30 分钟预算内。

## 结论与下一步

工程与真实抽样预检均通过，可以启动固定四年机制诊断。正式诊断尚未运行，由用户执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\adaptive-short-mechanism-diagnostic.ps1
```

此脚本固定 ID、核对验收身份与预检、绑定请求，并保存作业退出码。正式诊断最多两小时、2 GiB RSS、研究目录 1 GiB，触限停止；中断恢复仅在身份一致时加 `-Resume`。完成后提供输出路径，协作者复算保存标签、费用代理、状态分母、日期统计与决定。

本次没有策略经济价值结论。原严格 probe 仍受权益限制：部分登记 7 条、clear=0，136 份正文及边界/完整性缺口继续保留。`can_start_strict_probe=false`、`settlement_verified=false`；价格代理不代表已结清账户收益，也不代表原动态退出已被评价。
