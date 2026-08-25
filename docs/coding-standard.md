# mystery_quant 开发规范

本文件是项目代码、配置、文档和测试的强制规范。规范目标是保持数据层可替换、同步行为可审计、raw 数据不被业务规则改写。

## 1. 工作流程

每次任务必须先读取本文件和 `mystery_quant-项目结构规划.md`，再检查工作树和相关实现。修改前列出文件清单；修改后运行离线测试和工具验收。不得回滚用户已有的未提交改动。

依赖必须使用 `uv` 管理。标准验收命令为：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

## 2. 分层和安全

- 数据层 -> 因子层 -> 策略层 -> 选股/回测层单向依赖。
- 业务层不得直接 import Tushare 或 DuckDB；数据源只能由 `data.fetcher` 访问，存储只能由 `data.storage` 访问，上层只能调用 `data.repository`。
- 配置从 `config/settings.yaml` 和 `config.py` 读取；路径使用 `pathlib.Path`，不得硬编码。
- token、webhook 和密钥只存在根目录 `.env`，`.env.example` 只能放占位符。日志、异常、测试快照和审计不能包含密钥、请求头或供应商地址。
- 禁止裸 `except`、调试 `print`、`import *`、可变默认参数、循环中拼 SQL、无说明的 `type: ignore` 和无关重构。
- SQL 必须参数化；连接、事务、锁和文件必须使用上下文管理。
- 公共 API 必须有完整类型标注和 Google 风格 docstring；标识符、日志和错误消息使用英文，注释使用中文。

## 3. Raw 数据契约

数据库只保存以下股票 raw 表：

`raw.stock_basic`、`raw.stock_daily`、`raw.stock_daily_basic`、`raw.stock_adj_factor`、
`raw.stock_st`、`raw.stock_suspend`、`raw.stock_limit`、`raw.stock_factor_pro`。

最小审计层只包含 `meta.sync_run`、`meta.sync_checkpoint` 和
`meta.dataset_partition_observation`。core 表、申万/指数表、字段来源修复、coverage、质量问题、过滤证据和 repair manifest 不再属于当前数据层。

raw 表字段规则：

- 只保留接口显式请求的供应商源字段和必要主键字段。
- 不在 raw 表写入 `retrieved_at`、`source_api`、`schema_version`、`available_date`、过滤标记或其他派生字段。
- 每张股票 raw 表的主键必须包含 `ts_code` 和 `trade_date`，`stock_basic` 使用 `ts_code + snapshot_date`；`stock_suspend` 额外包含 `suspend_type`。
- 除主键外的源字段全部可空。源字段缺失、空值、负数和供应商返回的异常值不由质量层阻断或修复。
- BSE、ST、退市及其他供应商行全部保留，不执行证券过滤。
- 无法组成主键的行不能入库；该批次失败且不得伪造键。空 DataFrame 是成功的空响应观测。
- `data.schemas.TableSchema` 是请求字段、标准化顺序、建表、upsert 和 repository 查询的唯一字段注册表；不得维护第二套字段清单。

日期型接口的默认回补范围是 `20160101` 至 `20260821`。按自然日请求，空响应写入 `empty_confirmed` 观测并推进 checkpoint；首个非空日期作为有效数据起点。`stock_basic` 没有历史日期参数，只拉取 `snapshot_date=20260821` 的一份快照。

## 4. 同步和错误处理

只有供应商明确失败、网络/超时重试耗尽、响应不是 DataFrame、分页协议无法继续或主键缺失时阻断运行。成功分页先写入；后续分页失败时保留已经写入的数据，并记录失败运行。

分页必须继续请求完整页；只有明确允许短页终止的端点才能把短页视为完成。供应商忽略游标导致的重复页记录为 `pagination_failure`。按供应商调用次数执行请求间隔，空响应、异常和重试也必须暂停；HTTP 请求期间不得持有 DuckDB 连接或写锁。

checkpoint 按 `(dataset, scope='all')` 读取：完成日期从下一自然日继续，中途失败从最后成功页的游标继续，已完成日期不得重复请求。readiness 只按每个数据集最新的 `sync_run` 判断；最新失败才阻断，无运行、空库和 schema 不匹配只给 warning。

重建和恢复必须在临时库完成同步、`CHECKPOINT`、关闭连接、schema/WAL 校验后，再在活动库单写锁下替换主文件并同步处理 `.wal`。没有活动库时直接安装临时库；任何失败（包括显式 `--resume-path`）都清理临时主文件、WAL 和锁文件，并恢复旧活动库 sidecar。

同步运行必须记录运行状态、请求范围、接收行数、写入行数和脱敏错误类型。分区观测必须区分 `rows_observed`、`empty_confirmed` 和 `failed`，不能用伪造业务行表达空响应。

raw upsert 允许新响应中的 NULL 覆盖旧值，不得使用“保留旧非空值”的修复逻辑。重复自然键按数据库主键执行幂等更新，不能增加未经规划的隐式字段。

## 5. Python 风格

- 4 空格缩进，行宽 100，双引号，顶级定义间空两行。
- 使用 `X | None` 和内置泛型；公共函数、类和方法完整标注。
- 函数尽量不超过 40 行，类不超过 200 行，模块不超过 500 行，嵌套不超过 3 层。
- 异常必须精确匹配；确需捕获 `Exception` 时记录脱敏日志并说明边界原因。
- 使用早返回和参数化查询；不得在循环中拼接 SQL 或字符串。

## 6. 测试

测试使用 fake SDK、临时 DuckDB 和合成数据，不访问真实账户、真实数据库或网络。必须覆盖空响应成功、字段缺失、NULL 写入、主键缺失失败、分页失败保留已写数据、供应商截断页、BSE/ST 保留、日期范围、游标恢复、最新运行 readiness、WAL 替换、失败临时库清理、请求间隔和锁释放。

回测只读数据库，结果只能写 `outputs/`；量化逻辑必须避免未来函数、按交易日做截面统计并计入交易成本。
