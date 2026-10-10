# Raw-only 数据层验收规范

本文定义现有 raw-only 数据层的回归和人工操作验收，不表示当前活动库尚未建立，也不要求因文档更新重新回补。schema 以 `data.schemas.TableSchema` 为注册来源，工作流见 [架构](../architecture.md)。本次文档任务未打开活动 DuckDB 或调用供应商，不追加当前 readiness、行数或真实回补通过结论。

## 1. 目标范围

新活动库只允许存在以下表：

| 层 | 表 |
| --- | --- |
| raw | `raw.stock_basic` |
| raw | `raw.stock_daily` |
| raw | `raw.stock_daily_basic` |
| raw | `raw.stock_adj_factor` |
| raw | `raw.stock_st` |
| raw | `raw.stock_suspend` |
| raw | `raw.stock_limit` |
| raw | `raw.stock_factor_pro` |
| meta | `meta.sync_run` |
| meta | `meta.sync_checkpoint` |
| meta | `meta.dataset_partition_observation` |

`core` 表、申万分类/成分、指数权重、过滤证据、字段 provenance、coverage、quality issue、repair 和供应商差异修复表均不属于新库。旧活动库不会被原地清理，必须在备份校验后通过临时库构建和原子替换完成切换。

## 2. Schema 合同

- raw 表只保存接口显式请求的源字段和组成主键所需的键。
- raw 业务主键至少包含 `ts_code` 和日期字段；`stock_basic` 使用 `snapshot_date`，`stock_suspend` 另包含 `suspend_type`。
- 除主键外的源字段全部允许 `NULL`，不做数值范围、有限性、复权因子存在性、字段完整性或交易日密度校验。
- 不写 `retrieved_at`、`source_api`、`schema_version`、`available_date`、过滤字段、派生字段或本地 provenance 字段。
- 未登记的供应商扩展字段不自动改变 schema；显式请求字段清单是每个接口的 schema 权威来源。
- `raw.stock_limit` 对应官方 `stk_limit`，不使用语义不同的 `limit_list_d`；`raw.stock_factor_pro` 对应官方专业版 `stk_factor_pro`，只请求当前 schema 登记的官方字段子集。`stk_limit` 请求页大小不得超过 5800；供应商返回超页响应时按完整单页终止，避免 offset 重复页。`stk_factor_pro` 的有效请求间隔不得低于 2 秒。

## 3. 同步合同

默认历史范围为 `20160101` 至北京时间数据可用日。`data rebuild-raw` 支持 `--start-date` 和 `--end-date`；`data sync-daily-all` 使用配置范围，没有这两个 CLI 参数。未指定结束日时按 SSE 日历解析：交易日严格晚于 `20:00:00` 使用当天，恰好 20 点及之前用上一交易日，周末或节假日用最近交易日。完整历史回补按自然日遍历；`sync_latest` 依据交易日历和成功分区观测补缺。实际开始有数据的日期取决于供应商响应，不生成伪造行。

同步会读取 `meta.sync_checkpoint`：完整日期从下一日继续，分页中断从已提交页的 `last_success_cursor` 继续。每次供应商调用（包括空响应、异常和重试）均执行请求间隔；写入只持有短事务。`rebuild-raw` 默认从已校验备份复制活动库到临时库，按 checkpoint 跳过已完成历史分区；若最新 `sync_run` 范围不覆盖本次请求则拒绝复用并要求 `--fresh`，只有显式 `--fresh` 才从空库开始。CLI 可用 `--request-interval` 覆盖运行时节流，但 `stk_factor_pro` 的有效间隔不得低于 2 秒；`--preflight` 默认对 8 个接口各做一次无写入预检，`--no-preflight` 仅用于明确的离线或恢复场景。`rebuild-raw --validate-only` 仍可能请求供应商并写临时库，只是不安装替换活动库，不是只读命令。

完整页继续请求；只有端点明确允许时短页才终止。供应商忽略游标造成重复页时记录 `pagination_failure`，不会把截断页误判为完成。checkpoint 的恢复范围固定为 `(dataset, scope='all')`，已完成日期不重复请求。

空响应、空字段和覆盖不完整属于正常 raw 观测，必须让同步继续前进：

- 空响应写入 `empty_confirmed` 分区观测，并推进该日期的 checkpoint。
- 有数据响应写入 raw 表和 `rows_observed` 分区观测，并推进 checkpoint。
- 缺少非键源字段时写入 `NULL`。
- 只保留 `00/30*.SZ` 与 `60/68*.SH`；ST、暂停上市和已退市沪深 A 股保留，ETF/LOF/分级基金、B 股、北交所和新三板排除。
- 无法组成主键的行丢弃且不伪造键；同一页合法行照常写入。整页都无法组成主键时记录观测并前进，不在该日期上无限重试。
- 分页成功页立即入库；后续分页失败时保留已写入页，记录失败，达到重试上限后继续后续日期或后续接口。

以下情况才把当前请求记为失败：

- 接口明确返回失败或重试耗尽；
- 响应不是约定的表格类型；
- 分页游标、页码或响应协议失败，且无法在不伪造数据的前提下继续。

认证或本地配置错误可以中止整次运行。空数据、缺字段、部分行缺主键和覆盖不完整都不能让 `sync-daily-all` 卡死在一个节点上。readiness 也不因这些情况失败。

## 4. `stock_basic` 快照

`stock_basic` 不支持历史状态回溯。全量回补只保存与日期型接口相同的数据可用日快照，并按 `list_status=L/D/P` 分段请求后执行统一证券过滤。该快照能补充退市和暂停上市证券的静态清单，但不能被解释为 2016 年以来逐日变化的股票池。

## 5. 审计与 readiness

`meta.sync_run` 记录每个接口运行的状态、请求范围、计数和脱敏失败分类；`meta.sync_checkpoint` 记录接口和日期范围断点；`meta.dataset_partition_observation` 记录每个接口日期分区的行数和观测状态。

readiness 按每个数据集最新的 `sync_run` 检查明确失败状态。最新失败运行为错误；空响应、空字段、无业务行、未执行或覆盖不完整只作为提示，退出状态保持成功；空库和 schema 不匹配也只给 warning。readiness 不检查旧 quality issue、coverage、过滤、因子完整性、交易日历或 realtime。

## 6. 重建与回补验收顺序

1. 对现有 `data/market.duckdb` 在项目外创建独立备份，独立校验文件大小和 SHA-256；通过 `.env` 的 `MQ_BACKUP_DIR` 指定目录，项目 `data/` 只保留活动库。
2. 选择当前操作路径：默认从已校验备份复制临时库并复用成功状态；`--fresh` 才创建空 raw-only 库。非法 schema 不得当成可复用库。离线合成测试覆盖新建与复用两条路径。
3. 使用 fake SDK 和临时库验证空响应成功并推进 checkpoint、非键字段缺失、NULL 覆盖、目标证券过滤、ST/D/P 沪深 A 股保留、缺主键行丢弃且合法行仍写入、分页部分成功、接口异常在重试耗尽后记录失败、日期范围和末日快照。
4. 校验新库的表清单、字段清单、可空性和主键定义。
5. 需要新的真实回补验收时，离线检查通过后由用户手动在临时库执行短区间同步，显式设置起止日并使用 `--validate-only`。验证空库初次构建时额外使用 `--fresh`，避免把 checkpoint 复用当成真实请求。
6. 短区间验收后，只有确需重建历史且用户决定执行时才手动全量回补；现有可用活动库日常走增量补缺，不默认再次全量。
7. 全量完成后核对表清单、字段清单、主键、最新运行状态、分区观测、checkpoint 和 WAL；任何失败均不替换旧活动库。
8. 全部接口成功且验收证据完整后，执行 `CHECKPOINT`、关闭连接并校验 WAL，在活动库写锁下原子替换主文件和 sidecar；没有活动库时直接安装临时库。
9. 配置、初始化、非法 schema 或无法安全 checkpoint 的重建失败清理临时数据库、WAL 和锁文件；历史分页或接口失败若临时库可安全 checkpoint，则保留主文件并输出 `resume_path`，旧活动库及其 sidecar 必须保持可恢复。显式 `--resume-path` 失败时不删除用户指定的临时主文件。

备份成功后自动应用 7 份 daily、3 份 monthly 的保留策略。数据库备份和相关归档不属于活动库目录；模型与观察报告按配置保存在 `outputs/`，不受数据库目录约束。

## 7. 验收命令（真实数据库操作由用户手动执行）

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
uv run --no-sync mystery-quant data check-readiness
uv run --no-sync mystery-quant data rebuild-raw --start-date <previous-trading-date> --end-date <data-available-date> --validate-only
```

真实回补前的离线测试通过不等于供应商数据已成功；文档、日志和命令输出不得用 fake 结果替代真实运行证据。
