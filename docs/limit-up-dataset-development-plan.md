# 全市场费后盈利 Top10 数据集契约

本文档定义 `limit_up_v1` 契约修订 4 的开发与验收口径。数据集只通过
`data.repository` 读取 raw 数据，只写 `outputs/`，不访问供应商、不修改 DuckDB。

## 1. 目标与边界

- 历史数据用于学习信号日全市场股票与下一交易日有效涨停之间的规律。
- 每日数据使用相同特征，供 LightGBM 从全部股票中选择 Top10。
- 模型训练和预测由 `model train` / `model predict` 完成；数据集命令不训练模型。
- 不使用分钟行情、指数、申万分类、实时数据或 `raw.stock_basic` 当前快照补写历史特征。

## 2. 股票池与标签

主训练标签为 `target_t4_open_profit_5pct`，其连续结果为 `target_t4_open_net_return`。信号日
`t` 收盘后，按 `t+1` 开盘买入、`t+4` 开盘卖出，并以费后净收益至少 5% 为正类；默认买卖佣金各万三、卖出印花税千一、
双边过户费万分之一，均可通过配置覆盖，且不计最低佣金。买入开盘价必须严格低于涨停价、
卖出开盘价必须严格高于跌停价，两个交易日均不得有停牌记录；任一条件不满足时两列均为
未知，而不是负类。`target_next_close_limit_up` 保留为辅助诊断标签。

每行表示股票在信号交易日 `t` 收盘后的一个样本。股票池以 `raw.stock_daily` 当日实际行
为准，只保留 raw 证券规则覆盖的主板、创业板和科创板股票；没有日线的停牌股票不伪造行。

信号日 ST 排除规则为：

- 从 `raw.stock_st` 首个覆盖日起，按当日 ST 记录排除。
- 覆盖前以 `up_limit / pre_close - 1 < 0.06` 作为 ST 代理。
- 早期代理字段缺失时股票池资格未知，该行跳过，不伪装成非 ST。

标签列固定为 `target_next_close_limit_up`。下一交易日从全市场日线有序日期取得；下一日
`open`、`pre_close`、`close`、`up_limit` 均为有限正数时：

```text
target = 1  if open <= pre_close * 1.03 and close == up_limit
target = 0  otherwise
```

恰好上涨 3% 纳入正向开盘边界。标签源缺失时保留未知，历史 CSV 不输出该股票；每日
CSV 保留信号日股票并将标签留空。不按下一日 ST 或一字板增加额外标签过滤。下一日数据
仅参与标签，不得成为特征。

## 3. 特征契约

特征固定为 202 列，数据集总列数为 208：

```text
signal_date, ts_code, signal_close, target_next_close_limit_up, target_t1_open_entry_price, target_t4_open_exit_price, target_t4_open_exit_date, target_t4_open_net_return, target_t4_open_profit_5pct, <202 feature columns>
```

现有价格、每日基本指标、复权收益、趋势位置、流动性、历史涨停、专业技术、市场环境和
日历特征继续保留。契约修订 2 删除旧候选池内 5 个百分位，并增加：

- 10 个当日形态和涨跌停状态：区间收盘位置、上下影线、绝对实体、距上下限空间、
  收盘涨停、触板、炸板和收盘跌停。
- 25 个滚动特征：`5/10/20/60` 日平均收益与下行波动，`10/20/60` 日收益极值，
  `5/20/60` 日成交量变异系数、换手率 z-score、价量相关性和 20 日封顶涨跌连日数。
- 12 个全市场和同板块环境特征：收益标准差、平均振幅、涨停比例、跌停数、站上
  20/60 日均线比例。
- 10 个全市场和同板块百分位：开盘缺口、日收益、振幅、量比和 60 日价格位置。

市场和板块截面只使用当日合格非 ST 股票。滚动窗口按股票和交易日排序，`min_periods`
等于窗口长度，标准差使用 `ddof=0`。缺失特征保留为空，比例不填默认值，结果不允许
`inf/-inf`。任何 `t+1` 及以后数据都不能改变 `t` 的特征。

## 4. 统一入口与增量更新

唯一日常命令为：

```text
uv run --no-sync mystery-quant dataset build
```

固定输出为：

```text
outputs/datasets/limit_up_v1/history_dataset.csv
outputs/datasets/limit_up_v1/daily.csv
outputs/datasets/limit_up_v1/history_dataset.state.json
```

`stock_daily` 定义交易日。最新日期只生成 `daily.csv`；最新四日等待 `t+4` 标签，此前日期在后续四个交易日存在
`stock_limit` 分区时可写入 history。入口比较历史状态与数据库分区日期，并报告
`stock_limit`、`stock_adj_factor`、`stock_daily_basic`、`stock_factor_pro` 缺失的整日
分区；非关键缺日只提示并生成空特征。

状态文件保存契约指纹、已处理日期、各日行数、总行数、正类数、文件尺寸和最后键。状态
缺失或不匹配时流式扫描 CSV 恢复。首次构建或契约变化使用临时文件原子替换；正常新增
日期校验后追加，失败截断回原长度；内部缺口以排序分块流式归并，空间不足时保留旧文件。
零行日期也记入状态，避免永久重试。

CSV 使用 UTF-8、ISO 日期、空字符串缺失值和 8 位有效数字，按 `signal_date, ts_code`
稳定排序且键唯一。批次默认 20 个交易日，历史不会整体装入内存。旧日期命名文件不读取、
不覆盖、也不自动删除。

## 5. 验收

- 覆盖三类板块、普通非涨停股票、ST 和早期 5% 代理。
- 覆盖开盘恰好 3%、超过 3%、收盘非涨停和标签字段缺失。
- 历史与每日特征列及顺序一致，每日标签为空，历史标签仅为 `0/1`。
- 修改未来数据不得改变信号日特征；分批计算与连续计算一致。
- 非关键特征整日缺失只提示，空值保留且没有无穷值。
- 首次构建、正常追加、内部缺口归并、零行日期、状态恢复和失败回滚均保持键唯一。
- 运行 ruff、format check、mypy 和 pytest；活动库只读生成前后大小和修改时间不变，
  不产生 WAL 或写锁。
