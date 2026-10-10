# mystery_quant 协作规则

这是非商用个人研究仓库。优先保证可维护、可复现和能继续开发，不引入与实际风险不相称的质量闸门。

## 开工与范围

- 每次任务先阅读 [编码规范](docs/coding-standard.md) 和 [当前架构](docs/architecture.md)，查看工作树及相关实现；改这三份文件时交叉核对，不使其互相矛盾。
- 先明确目标、接口与影响文件，沿现有边界实现；不回滚已有未提交改动，不修无关问题，不为单一实现创建框架。回复用户使用中文。
- [README](README.md) 记录用法；旧实验的事实、原件索引、停止条件和可复用经验见 [实验知识索引](docs/archive/README.md)。历史合同只解释当时研究，不自动成为下一轮开发要求。
- 文档统一从 [文档导航](docs/README.md) 查找；平台说明放 `docs/platform/`，操作指南放 `docs/guides/`，研究按项目和版本放 `docs/research/`，历史材料放 `docs/archive/`。新增或移动文档时更新目录索引和相对链接。

## 不可破坏的边界

- 数据层 -> 因子层 -> 策略层 -> 选股/回测层单向依赖。供应商请求经 `data.fetcher` / `data.provider_client`；只有数据层接触 DuckDB；上层经 `data.repository` 读取 raw。供应商字段和主键以 `data.schemas.TableSchema` 为准。
- 密钥只放根目录 `.env`，仓库只提交 `.env.example`；日志、异常、测试和审计不得泄露密钥。依赖由 `uv` 管理，`uv.lock` 只由 `uv sync` 生成。
- 派生 CSV、权重和研究文件只写 `outputs/`，不回写 raw；计算必须遵守信号时点，未知执行、阻塞退出和未成熟标签不得伪造成已知盈亏。回测计入成本；研究结果不等于可交易结论。
- raw 的空响应、缺少非键字段和覆盖不全应记录并推进；缺主键行丢弃，其他合法行继续处理。重试有上限，成功分页和 checkpoint 可恢复；数据库重建在临时库校验后原子安装，不覆盖失败前的活动库。

## 当前运行与研究状态

- 一次性 `mystery-quant run` 按 [配置](config/settings.yaml) 的 `platform_modules` 开关执行数据库、CSV 数据集、模型阶段；上游失败停止下游，不自动优化或执行策略。独立 `data`、`dataset`、`model`、`research`、`swing`、`reso` 命令按显式调用运行，不因开关自动加入 `run`。
- 历史 `short_holding`、`short_swing_v1`、Round2 M2/M3 和 V3 首折均无策略通过证据。V3 首折因校准 B 样本不足停止，未进入评价段或后两折；不得按失败结果调门槛或声称 V3 已通过。详见 [实验知识索引](docs/archive/README.md)。新研究须先冻结独立假设、输入时点、费用、评价门槛及停止条件；不得沿用被拒绝实验的正面叙述。
- 活动库 `data/market.duckdb`、`.env`、模型指针、权重和研究原件是本地资产。未明确授权的任务不执行真实回补、长时间构建/训练、晋级、产物清理或数据库替换；不要将离线 fake 验收描述为真实供应商验收。

## 验收与交付

功能修改用 fake SDK、合成数据和临时 DuckDB/CSV 离线测试；需要真实数据验证时与离线结果分开记录。标准检查按顺序执行：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

纯文档调整核对 UTF-8、相对链接和与当前源码的一致性，不触发真实任务。未明确要求不 commit 或 push；明确要求时只暂存相关文件，使用 `<类型>: <中文摘要>`，不提交密钥、数据库、备份、缓存和本地报告。
