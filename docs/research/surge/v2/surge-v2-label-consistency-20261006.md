# surge V2 标签口径一致性修订（2026-10-06）

本轮为工程口径修订，不启动新策略研究，不解算任何未知权益。修订依据是合成复现确认的共享账户、独立事件和控制标签已知性差异。采用既有共享账户的保守条件作为统一口径，不新增数据、调整门槛、忽略微小因子变化或恢复旧研究。

## 本轮明确的标签规则

- 信号日因子与D1入场日因子均存在且相等，才建立可观察的固定价格标签基准。基准不明时，D1触价、D2—D4触价和D2收盘涨停及各自可知日均保持未知；开盘买入事实保留。
- D2—D4逐日还要求价格有效、执行状态clear、当日因子等于入场基准。已知触价可确定true；只有三个观察日全有效且未触价才为false；未知不填false。
- D2收盘涨停要求有效收盘/涨停价，且当日因子等于入场基准；与已有共享账户条件一致。
- 净收益、股份和现金权益继续使用既有保守状态机，不通过触价标签结清。信号日前后因子不同的新仓仍为未知，登记资格与完整权益执行留给独立新合同。

这统一当前标签计算，未把旧合同追认成新口径。原发布build/study/review/freeze及历史诊断不回写，旧no_candidate和推荐false保留。

## 实现范围

dataset.surge_v2_labels补入信号/入场基准，供独立事件和匹配控制重放消费；research.surge_v2_review的控制复核使用原control_adj_factor，去掉旧控制标签特殊覆盖。final复核复用同一控制复核入口，无新增生产API。共享账户、执行费用、配方、日期、门槛、模型和raw未改。

新增合成回归矩阵覆盖4种因子路径×2触价结果×2成本×2触价顺序，共32项；实际调用共享账户标签、独立事件及匹配控制，比较触价/收盘涨停的数值和known_date，并验证保留买入及未知净收益。既有计算测试覆盖退出后继续观察、窗口成熟、费用、T+1和卖出后权益义务。

标准检查的Ruff、format、mypy已通过；tests/test_surge_v2_computation.py共86项通过（其中新增32项），用时95.31秒。全套标准检查已由用户执行并经助手核验：Ruff、format、mypy及pytest退出码均为0；pytest为789 passed，耗时2555.80秒，总覆盖率83%。运行目录run-20261006-174924-b39614a0的7个登记文件大小/SHA-256匹配，229个输入文件前后身份相同并与当前文件一致。本轮工程验收通过。

仓库根目录PowerShell执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File 'outputs/verification/surge-v2-label-consistency-20261006/run-checks.ps1'
Write-Host ('exit_code=' + $LASTEXITCODE)
```

脚本按ruff、format、mypy、pytest顺序执行，失败停止后续检查；输出为独占run-时间-随机值目录。保存四阶段日志、verification.json、前后源码/测试/依赖/配置/脚本哈希和文件manifest，缺退出码或输入身份改变判失败。用户完成后提供output路径和退出码，助手核验文件哈希、输入前后身份与四个退出码。脚本语法及模拟命令成功/失败路径已离线验证；fake-runner目录仅为模拟证据，不能当作真实全套检查结果。

## 身份与下一任务

本次改变build/study/review关联源码哈希；旧ID不得以新代码resume或重新发布复核/freeze。旧产物只作为保存事实与历史验收证据使用，旧全套通过也不能替代本次检查。

本轮工程修订已具备完整离线验收证据，详见[正式验收记录](../../../../outputs/verification/surge-v2-label-consistency-20261006/acceptance-20261006/report.md)；真实长任务仍需6组因子变化解释及独立权益输入/执行合同、新研究ID和合法父链，不直接启动旧final。

背景见[路径复现](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/reports/equity-path-reproduction-20261006/report.md)和[完整权益执行草案](../precision/surge-equity-execution-draft-20261006.md)。
