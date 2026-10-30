# adaptive-short V1 公开公告交接

2026-10-18 后续：[网络核查与窗口恢复](equity-public-coverage-recovery-20261018.md)已在新 ID 取回 146 条索引并完成独立核验，生产代码未改，无需重跑完整测试。原停止 ID 保留，当前进入有限窗口证据审阅，仍未获得全类型覆盖或研究放行。

2026-10-18 更新：[本轮验收与停止记录](equity-public-coverage-acceptance-20261018.md)已核验 1092 项完整测试和 278 份输入；正式采集首股第一页两次 transport 失败后停止，第二股未请求，仍为 input_limited。下文命令和待执行文字保留交付时语境，当前完成目录不得覆盖或恢复重取；本轮不需再次执行完整验收或采集命令。

日期：2026-10-15。参见[开发补充](equity-public-coverage-development-20261015.md)和[审计](equity-public-coverage-audit-20261015.md)。新入口及 HTTP 修复已实现，完整工程验收待用户执行；正式窗口采集尚未启动，研究 input_limited。

## 已实现与真实边界

provider_client 实例校验 HTTP/JSON/表结构，避免 403 被 SDK 变成空表；既有 fetcher 的脱敏和有限重试保持入口。公开公告请求只走数据层、固定两股、不使用密钥或 DuckDB。独立证据 schema、原始页、分页审计、覆盖矩阵、恢复及累计预算已实现；probe --equity-coverage 读取身份及缺口，不用于历史信号，局部证据不能放行。

公开来源门槛已用 2 次真实请求匹配长安 1206465137 与江化微 1207620809，来源原件在 [source-check](../../../../outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261015-v1/source-check/manifest.json)。它只证明两份目标可取得，不代表窗口采集完成。anns_d 三种复测 HTTP 403、dividend 对照 HTTP 200，不再列为开发所需接口。

离线检查：既有 probe/分红/结算相关回归 144 项通过；HTTP/公开请求/覆盖链路联合 45 项通过，随后补齐非法分页原件保留反例，覆盖模块最终 20 项通过。交接与日期相关联合检查 73 项通过。上述测试集有重叠，不累加为完整测试数。最终 Ruff、格式检查及 Mypy 均通过；完整 pytest 未执行。来源原件的逐文件哈希、目标日期/发行人/公告 ID、旧 PDF 与结算包身份另行保存复核，未重复请求。

## 用户完整工程验收

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/adaptive-short-public-coverage-checks.ps1
```

脚本按 Ruff、格式、Mypy、pytest 顺序运行，保存身份/日志/摘要。预计完整 pytest 超过 30 分钟，交给用户运行一次。协作者核验通过后执行下面的短任务，当前不要求用户启动它。

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-coverage-sample --coverage-id adaptive-short-equity-public-coverage-20261015-v1 --equity-input outputs/adaptive_short_equity/adaptive-short-equity-20261014-v1/sample/manifest.json --settlement-input outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/sample/manifest.json --no-progress
```

新 probe 接入预检 ID 固定 adaptive-short-20261015-v1-p1，在正式采集和保存复核完成后使用 --equity-coverage outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261015-v1/sample/manifest.json；旧 ID 不恢复。局部包预期保持 input_limited，不启动四年 probe。

完整验收与正式采集结果分别补入本交接，当前不能写已验收。旧研究、失败原件和未提交成果保留，本轮不 commit/push。
