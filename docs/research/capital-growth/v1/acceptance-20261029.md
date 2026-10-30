# 收益驱动小账户 V1：软件验收与真实比较交接

日期：2026-10-29。依据[开发合同](development.md)、[算法合同](algorithm.md)及用户确认的失败修复计划，完成本轮软件验收。返回[研究导航](../README.md)，操作细节见[实现与运行交接](implementation-20261028.md)。

## 验收依据

原检查目录：`outputs/verification/capital-growth-v1/20261028-155109-a0abc0ee/`。

| 检查 | 原始结果 | 本次处理 |
| --- | --- | --- |
| Ruff | 退出码0 | 原日志哈希核对通过 |
| 格式 | 退出码0，391文件 | 原日志哈希核对通过 |
| Mypy | 退出码0，209源文件 | 原日志哈希核对通过 |
| 全量pytest | 1079通过、1失败；3445.40秒，退出码1 | 唯一失败修复后定向复验；不重跑全套 |
| 小账户专项 | 42/42通过，已包含在全量中 | 不重复计为额外测试 |
| 源码与配置 | 299份文件 | 当前内容与原source.json全部一致 |

唯一失败为 `tests/test_dynamic_date_boundaries.py::test_documented_default_date_has_no_obsolete_literal`。算法文档第3.1节的stock_basic历史快照起点被误识别为过期默认日期。本次仅将该历史范围写成“2026年8月21日至2026年9月10日”，事实与范围不变；没有改动经济规则、产品代码、配置或测试判定。

定向复验命令：

```powershell
uv run --no-sync pytest tests/test_dynamic_date_boundaries.py::test_documented_default_date_has_no_obsolete_literal --no-cov -q
```

结果：**1 passed，8.51秒，退出码0**。补充目录为 `outputs/verification/capital-growth-v1/20261029-date-recheck-83a77e70/`，保存 `pytest-targeted.log` 和 `summary.json`；记录原汇总与日志哈希、源码身份及复验命令/退出码。随后同步文档导航和状态，并核对UTF-8、相对链接及当前源码一致性。

软件验收依据明确为**原全量1079项通过＋唯一失败定向复验通过**；原始失败报告的 `all_passed=false` 和pytest退出码1保持原样，不改写成某次全量1080项一次通过。按仓库规则，只有新增功能、失败或具体疑点才扩大复验，本次文档修复不触发重复全套。

## 进度与证据边界

| 项目 | 进度 | 含义 |
| --- | ---: | --- |
| 三批软件主体 | 100% | 输入/特征/执行、模型/研究/复核、每日/夜间代码已交付 |
| 四项标准检查验收 | 100% | 三项静态检查通过，pytest唯一失败已定向复验关闭 |
| 1080项测试覆盖的验收闭环 | 100% | 原1079通过加1项修复复验；不是重跑全套 |
| 小账户专项 | 100% | 全量中42/42通过 |
| 真实研究与实际运行验证 | 0% | compare/evaluate、实际账户及整夜运行尚未验收 |

软件验收不代表真实数据覆盖完整或策略通过。当前经济决定与翻倍挑战目标尚未评价；观察模式已通过离线合成测试，真实账户和夜间实机可用性尚未验证。旧研究拒绝/结束结论保持不变。

## 下一步：用户手动启动真实compare

唯一预留研究ID：`cg-v1-20261029-real-01`，交接时对应研究目录尚不存在。本次不创建真实研究目录或启动研究。

在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/capital-growth-study.ps1 -ResearchId cg-v1-20261029-real-01 -Stage compare
```

正式输出为 `outputs/capital_growth_v1/research/cg-v1-20261029-real-01/compare/`；暂停/中断产物位于同ID的 `.work/compare/`。退出码75为可恢复暂停，130为人工中断。解决原因后使用相同命令追加 `-Resume`；已经完成的正式阶段不能覆盖。

完成后交回研究目录，由开发者检查退出码、日志、来源覆盖分母、48个账户矩阵、模型/校准身份、完整性和资源记录；保存产物review不重读raw、不重新训练或回放。预计超过10分钟的review仍由用户手动启动。只有compare复核成功并有唯一候选时才交接固定evaluate；无候选则结束本轮研究，日常能力继续以观察模式交付。

compare历史评价范围固定为2020—2023，输入截止不超过2023-12-31；研究总截止仍为2026-09-10。真实研究与同步写入互斥，不同时运行八表日更。未执行回补、模型登记、计划任务部署、提交或推送。
