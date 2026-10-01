# mystery_quant 当前架构

本文只描述现有边界，不把历史实验计划写成新需求。具体使用方式见 [README](../README.md)，代码规则见 [编码规范](coding-standard.md)，实验状态见 [知识索引](archive/README.md)。

## 数据与依赖

```text
Tushare -> data.fetcher/provider_client -> data.raw_sync/pagination -> DuckDB raw/meta
                                                        |
                                                  data.repository
                                                        |
                         factors -> dataset/selection -> model/strategies -> backtest
```

供应商调用和 DuckDB 访问限于 `data` 层；`data.schemas.TableSchema` 统一字段与主键，`repository` 为上层提供只读查询。`dataset` 经 repository 制作 CSV；`model` 读取派生 CSV，权重与预测写 `outputs/`；`strategies` 负责规则与政策，`backtest` 消费 typed events、计算含费用的账户/NAV。`cli` 装配命令和展示结果，`notify` 不依赖业务层。`reso_strategies` 是独立研究与历史对照，不属于根级日常流程。

活动库 `data/market.duckdb` 只有八张股票 raw 表与三张最小 meta 表：

| raw 表 | 主键 | 对应接口 |
| --- | --- | --- |
| `stock_basic` | `ts_code, snapshot_date` | `stock_basic` |
| `stock_daily` | `ts_code, trade_date` | `daily` |
| `stock_daily_basic` | `ts_code, trade_date` | `daily_basic` |
| `stock_adj_factor` | `ts_code, trade_date` | `adj_factor` |
| `stock_st` | `ts_code, trade_date` | `stock_st` |
| `stock_suspend` | `ts_code, trade_date, suspend_type` | `suspend_d` |
| `stock_limit` | `ts_code, trade_date` | `stk_limit` |
| `stock_factor_pro` | `ts_code, trade_date` | `stk_factor_pro` |

`meta.sync_run` 记录运行和错误，`meta.sync_checkpoint` 保存进度，`meta.dataset_partition_observation` 保存每日分区观测。空响应不是伪造的 raw 行。数据库初始化、恢复和治理先在临时库完成，再校验并原子安装；备份在项目外。时点和供应商分页约束见 [编码规范](coding-standard.md)。

## 入口与产物

- `mystery-quant run` 是一次性日常入口，由 `platform_workflow.DailyPlatformWorkflow` 顺序编排数据库同步、CSV 数据集和模型训练或预测。`config/settings.yaml` 中 `platform_modules` 可独立关闭阶段；上游失败停止下游，自动运行不做模型优化、研究、交易或组合回测。
- `data`、`dataset`、`model` 提供独立操作命令。正式数据集和模型的固定技术合同见 [平台数据集与模型合同](platform-dataset-model-development-plan.md)，已发生的训练与观察证据见 [模型验收](model-correctness-observation-acceptance.md)。
- `research short-holding*` 是独立 CSV 事件研究；`swing` 的 P2/Round2 和 `swing v3` 是独立历史研究入口；`reso` 是另一组研究命令。它们不会自动加入 `run`。旧实验的合同与拒绝结果在 [归档](archive/README.md)，不能用历史 CLI 存在推断策略已通过。
- `research surge-v2 audit` 提供独立 V2-1 输入审计：selection 冻结合同，dataset 经 repository 分月读取 raw/最新分区观测，记录逐股质量与消费内容 SHA-256；CLI 装配日志和进度。检查点与发布文件只写 `outputs/surge_peer_v2/<research_id>/`，恢复须核验完整块和来源身份。工程完成、输入覆盖和研究结论分别保存；后续 build/study/freeze/final/review 尚未实现，不接入 `run`。冻结参数与手动长任务边界见 [开发合同](surge-peer-v2-development.md)。
- raw/meta 留在 DuckDB；派生数据、模型、预测、研究记录留在 `outputs/`，本地原件和指针不提交 Git。密钥仅在根 `.env`，非敏感默认配置在 `config/settings.yaml`。源码、参数化 SQL 和数据契约才是新修改的实时权威；归档只说明历史计划及结果。
