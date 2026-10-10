# 因子层与时点安全

当前已实现的第二阶段技术特征集中在 [platform_features.py](platform_features.py)，由数据集批次流程传入 repository 读取的 raw 帧，计算价格、成交、滚动技术指标及市场/板块截面特征。因子计算不直接访问 Tushare 或 DuckDB，不写数据库。

64 列名称、顺序及标签注册在 [selection/dataset_contract.py](../selection/dataset_contract.py)；完整公式以[数据集与模型合同](../../../docs/platform/platform-dataset-model-development-plan.md)为准。不要在模型模块重算特征，也不要从旧策略归档恢复另一套指标合同。

## 已实现的时间边界

- T 日特征只依赖 T 及此前数据；T+1 字段由独立标签计算处理，不进入模型特征。
- 滚动计算按股票及交易日排序，市场/板块截面统计只使用同日合格池。
- 复权收益与未复权价格形态分别计算，涨停价比较按人民币分执行。
- 非法分母、缺失输入与非有限值保留未知，不隐式填充或全量删除缺失行。
- 对应回归在 `tests/test_platform_features.py` 与数据集合同/标签测试中。

## 尚未实现的财务因子

`base.py`、`value.py`、`quality.py`、`momentum.py`、`neutral.py` 保留模块说明，不代表已有财务查询、估值、质量、中性化或轮动业务。未来实现必须先登记 repository 数据来源和时点合同。

未来公告/财务因子应优先使用供应商 `f_ann_date`，缺失时才按已登记规则使用 `ann_date`；如有修订标记，应只选择截至信号时点可见的版本。这些是未来实现约束，当前 raw schema 不包含财务接口，不能据此推断已经采集公告历史。
