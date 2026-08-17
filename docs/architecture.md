# mystery_quant 项目结构规划

> 量化选股研究项目：
> 目标实现本金5W到100W的快速翻倍。（1）每日4点30分开始拉取（更新） tushare 数据到本地 SQLite → 因子计算 → 策略生成信号 → 输出股票池 → 钉钉推送到群。其中第一次量化策略的参数调优需要通过回测验证（后续每月1号夜间执行一次）。 （2）每日2点30分要拉取实时数据（不存本地SQLite）进行分析尾盘买入数据，确保2点45前能跑出结果推送到钉钉。
> tushare账号由第三方服务商提供，第三方服务商可能更换，但是我们都会选择使用15000积分的tushare号。
> 代码质量规划的目标是：未来 2~3 年持续开发时只增文件、不重构结构。

---

## 1. 设计原则

1. **分层单向依赖**：数据 → 因子 → 策略 → 选股 → 回测，依赖只允许"自下而上、自左向右"。
2. **数据源与存储可替换**：tushare 只出现在一个模块里；SQLite 只被两个模块接触。将来备用 akshare、换 DuckDB，只改数据层内部。
3. **策略与回测解耦**：回测引擎只认识 `Strategy` 协议，不认识任何具体策略。
4. **全链路可测试**：每层通过依赖注入获取资源，测试用合成数据，不依赖网络与真实数据库。
5. **一次配置，处处读取**：路径、参数只从 `config.py`（pydantic-settings）读取，禁止硬编码。
6. **密钥集中管理**：所有 token/密钥只存在于根目录 `.env`，经 `config.py` 读取；`.env` 永不提交，`env.example`为模板，未来钉钉推送等新密钥照此办理。

## 2. 目录结构

```text
mystery_quant/
├── pyproject.toml               # 依赖、ruff/mypy/pytest 配置的唯一入口
├── uv.lock                      # 依赖锁文件（必须提交到 git）
├── README.md
├── .gitignore                   # 排除 data/、outputs/、.venv/、.env、__pycache__/
├── .pre-commit-config.yaml
├── .env.example                 # 环境变量模板（提交）：全部变量的占位符与说明
├── .env                         # 真实密钥（永不提交）：token、webhook 等
├── config/
│   └── settings.yaml            # 非敏感配置；敏感项一律引用 .env 环境变量
├── src/
│   └── mystery_quant/
│       ├── __init__.py
│       ├── config.py            # pydantic-settings：全项目唯一配置入口
│       ├── constants.py         # 全局常量（表名、默认窗口等），禁止魔法数字
│       ├── data/                # ① 数据层：tushare → SQLite
│       │   ├── __init__.py
│       │   ├── fetcher.py       # 唯一允许 import tushare 的模块
│       │   ├── storage.py       # SQLite 连接管理、建表、批量写入、事务
│       │   ├── repository.py    # 上层唯一的数据查询接口（返回 DataFrame）
│       │   ├── schemas.py       # 表结构定义（DDL 与字段说明）
│       │   ├── adjust.py        # 复权、除权除息处理，统一口径（后复权）
│       │   └── sync.py          # 增量同步任务编排（全量/增量、断点续传）
│       ├── factors/             # ② 因子层
│       │   ├── __init__.py
│       │   ├── base.py          # Factor 抽象基类 + 因子注册表
│       │   ├── momentum.py      # 动量 / 反转类因子
│       │   ├── value.py         # 估值类因子
│       │   ├── quality.py       # 质量 / 盈利类因子
│       │   └── neutral.py       # 行业市值中性化、去极值、标准化（截面内进行）
│       ├── strategies/          # ③ 策略层（信号层）
│       │   ├── __init__.py
│       │   ├── base.py          # Strategy 协议：全项目唯一的策略契约
│       │   ├── multi_factor.py  # 多因子打分选股
│       │   ├── momentum_rotation.py  # 动量轮动
│       │   ├── signal.py        # 信号归一、持仓目标生成
│       │   └── params.py        # 参数 dataclass（默认值与取值范围）
│       ├── backtest/            # ④ 回测层
│       │   ├── __init__.py
│       │   ├── engine.py        # 回测主循环（先向量化，后可按需加事件驱动）
│       │   ├── broker.py        # 撮合、佣金、印花税、滑点模型
│       │   ├── metrics.py       # 年化收益、夏普、最大回撤、IC/IR、换手率
│       │   ├── report.py        # 结果输出：JSON（机器读）+ HTML（人读）
│       │   └── context.py       # 回测上下文与状态容器
│       ├── selection/           # ⑤ 选股输出层
│       │   ├── __init__.py
│       │   ├── runner.py        # 信号 → 股票池与权重
│       │   ├── universe.py      # 股票池过滤（ST、停牌、次新股、退市）
│       │   ├── constraints.py   # 行业 / 个股权重上限、最大持股数
│       │   ├── rank.py          # 截面排序与打分汇总
│       │   └── output.py        # 结果落盘（CSV/Excel）与导出
│       ├── utils/               # 横切工具（只依赖标准库，禁止 import 业务层）
│       │   ├── __init__.py
│       │   ├── logger.py        # 统一日志配置
│       │   └── trading_calendar.py  # A 股交易日历与日期工具
│       ├── notify/              # ⑥ 通知层（输出通道）
│       │   ├── __init__.py
│       │   ├── base.py          # Notifier 协议：send(message, level) -> None
│       │   ├── dingtalk.py      # 钉钉群机器人（webhook + 加签验签）
│       │   └── console.py       # 本地打印实现（调试/兜底）
│       └── cli/                 # 命令行入口
│           ├── __init__.py
│           └── main.py          # 子命令：sync / factors / backtest / select
├── tests/                       # 测试镜像 src 结构，一一对应
│   ├── conftest.py              # fixtures：临时 SQLite、合成行情、样例策略
│   ├── data/
│   ├── factors/
│   ├── strategies/
│   ├── backtest/
│   └── selection/
├── scripts/                     # 一次性脚本（数据迁移、临时分析），不进包
├── data/                        # 运行时数据（git 忽略）
│   └── market.db
├── outputs/                     # 回测报告、选股结果（git 忽略）
└── docs/
    ├── architecture.md          # 本规划文档
    └── coding-standard.md       # AI 员工编码规范（约束 AI 写代码的标准）
```

## 3. 依赖规则（import 边界）

| 层                            | 允许 import                                             | 禁止 import                                   |
| ---------------------------- | ----------------------------------------------------- | ------------------------------------------- |
| `config / constants / utils` | 仅标准库、第三方库                                             | 任何业务层                                       |
| `data`                       | config、utils、constants                                | factors / strategies / backtest / selection |
| `factors`                    | `data.repository`（仅接口）、config、utils                   | strategies 及以上；data 内部实现（fetcher/storage）   |
| `strategies`                 | `data.repository`、factors、config、utils                | backtest、selection                          |
| `backtest`                   | `data.repository`、`strategies.base`（仅协议）、config、utils | selection；factors/strategies 的具体实现          |
| `selection`                  | `data.repository`、factors、strategies、config、utils     | backtest                                    |
| `notify`                     | config、utils、constants                                | 任何业务层                                       |
| `cli / scripts`              | 一切业务层 + notify（编排层，不产出可复用逻辑）                          | —                                           |

三条硬规则：

1. **单向依赖**：上层可依赖下层，禁止反向。谁违反了 import 图立即出现环，`ruff` 的 import 规则 + 人工 review 都能抓到。
2. **数据隔离**：业务层禁止直连数据源与存储，只能经 `data/repository.py` 取数。tushare 只允许出现在 `data/fetcher.py`。
3. **接口交互**：跨层只依赖协议/抽象基类，禁止 import 具体实现。新增一个数据源或一个策略，不允许修改上层任何代码。

## 4. 数据流

```text
tushare API
   │ fetcher.py（限流、重试、分页）
   ▼
SQLite（storage.py：建表、批量写入、事务、WAL 模式）
   │ repository.py（统一查询接口，返回 DataFrame）
   ├──► factors/（因子计算，截面内去极值+标准化）
   │        │
   │        ▼
   ├──► strategies/（信号生成）
   │        │
   │        ├──► selection/（股票池 + 权重，落盘 outputs/）
   │        └──► backtest/（engine 注入策略对象与数据接口，产出 metrics + 报告）
   └──► backtest/（历史行情直接供回测）

cli 编排层（sync / factors / backtest / select 子命令）
   └──► notify/（任务完成/失败 → 钉钉推送；只依赖 config/utils，业务层不感知）
```

## 5. 关键设计决策与理由

| 决策点   | 选择                                       | 理由                                                |
| ----- | ---------------------------------------- | ------------------------------------------------- |
| 包布局   | `src/` 布局                                | 强制 `pip install -e .` 后才可导入，杜绝"测试导入的是根目录旧代码"的经典问题 |
| 数据访问  | `fetcher + storage + repository` 三段式     | 数据源、存储、查询各自可替换；上层只见 repository 接口                 |
| 存储    | SQLite（WAL 模式，批量事务）                      | 单机零运维；日线全市场十年约几百万行，SQLite 完全够用；将来不够可平移到 DuckDB    |
| 复权口径  | 统一后复权连续价                                 | 避免训练/回测/实盘口径混用的行业经典事故                             |
| 因子标准化 | 按截面 `groupby(date)` 内进行                  | 全局 z-score 会把未来信息混入训练/回测（未来函数）                    |
| 回测引擎  | 先向量化，接口预留事件驱动                            | 日频选股向量化足够快；协议隔离后将来可替换                             |
| 配置    | yaml + pydantic-settings                 | 类型校验、环境变量覆盖（token 不进代码库）                          |
| 密钥管理  | 根目录 `.env` + pydantic-settings(env_file) | token/webhook 统一一处、代码库零密钥；`.env.example` 记录全部可用变量 |
| 推送通道  | `notify/` 包 + Notifier 协议                | 钉钉先行，邮件/企业微信只加文件不改调用方；业务层不感知推送                    |
| 任务入口  | cli + `python -m`                        | 研究操作可脚本化、可 CI，避免"只能手动在 notebook 里跑"               |
| 依赖管理  | uv + pyproject.toml + 锁文件                | 国内速度快、单文件管理、版本可复现                                 |

## 6. 演进路线（只增文件，不重构）

- **P1 骨架期**：数据层（日线/复权/增量同步）→ 1 个因子 + 1 个多因子策略 → 向量化回测 → JSON/HTML 报告 → 同步/回测完成钉钉推送（notify/）。
- **P2 扩展期**：因子注册表驱动（新增因子=新增文件+注册）→ 多策略 → 参数化实验（config 传参，结果按参数 hash 留存）→ 回测失败/超额告警推送。
- **P3 深化期**：绩效归因（因子贡献分解）→ 必要时加事件驱动回测或 ML 信号合成（新增 `signal/ml.py`，不动现有层）→ 定时任务：每日选股结果自动落盘 + 钉钉推送。

## 7. 反模式（明确禁止的做法）

- ❌ 把 tushare 调用散落在策略或回测代码里（换数据源=全库重写）
- ❌ 回测代码里写死股票池、写死日期（一切走参数/config）
- ❌ 一个 `utils.py` 塞 50 个函数（按职责拆分：时间/日志/IO）
- ❌ 在 notebook 里复制核心逻辑（notebook 只做研究展示，逻辑必须进包）
- ❌ 直接在 factors/strategies 里拼 SQL（只能调 repository 接口）
- ❌ 模块级可变全局变量（全局只允许常量；状态显式传参或注入）
- ❌ 回测过程中写数据库（回测是只读+计算，结果只落 outputs/）
- ❌ 把 token/webhook 写死在代码或 settings.yaml（一律进 `.env`）
- ❌ 把 `.env` 提交到 git；把 `.env.example` 也当机密（它本来就该提交）
- ❌ 在 notify 里 import 业务层（推送只关心消息文本，不关心业务对象）

## 8. 参考来源

- 机构级量化选股系统五层划分（数据/因子/信号/组合/执行）与工程纪律：quant67《机器学习选股：标签构造、防过拟合、SHAP 归因》 https://quant67.com/post/quant/12-ml-alpha/12-ml-alpha.html
- Python 工程化开发指南（Google Python Style Guide 中文版）：https://pyloong.github.io/pythonic-project-guidelines/
- PEP 8 – Style Guide for Python Code：https://peps.python.org/pep-0008/
