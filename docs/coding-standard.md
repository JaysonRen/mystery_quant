# mystery_quant 开发规范 —— 约束 AI 员工的编码标准

> 适用范围：所有为 mystery_quant 写代码的人与 AI 助手（AI 员工）。
> 定位：这是**强制性**标准，不是建议。AI 生成的代码不满足本规范 = 未完成任务。
> 总纲：**一致性高于个人偏好，工具强制高于自觉**。风格问题交给 ruff 裁决，类型问题交给 mypy 裁决，行为问题交给 pytest 裁决。

---

## 0. 给 AI 员工派单的标准模板（每次任务都用）

```text
任务：<一句话描述要做什么>
上下文：先读 docs/coding-standard.md（本规范）、docs/architecture.md（分层规则）
相关文件：<列出需要读的文件路径>
约束：
  1. 只允许修改与任务直接相关的文件，改动前先列"改动清单"再动手
  2. 遵守分层依赖规则，禁止反向 import
  3. 新增公共函数必须带完整 docstring 和类型标注
  4. 新增/修改功能必须同时提供或更新测试
  5. 密钥/token 一律从 .env（经 config.py）读取，禁止写进代码、配置或日志
验收：ruff check 与 ruff format --check 零告警；mypy 零错误；pytest 全绿
输出：改动文件列表 + 每个文件做了什么 + 自测结果
```

## 1. 硬红线（违反任何一条，整单返工）

1. **禁止未经说明重构无关代码**：不许"顺手"重命名、改格式、优化与任务无关的文件。
2. **禁止为了让测试通过而修改/删除既有测试**。
3. **禁止裸 `except:`**。必须捕获具体异常类型；确有需要时 `except Exception` + 记录日志 + 明确注释理由。
4. **禁止 `print` 调试**：一律用 logging（模块级 `logger = logging.getLogger(__name__)`）。
5. **禁止提交被注释掉的代码块**：要么删除，要么用 `TODO(issue号): 原因` 说明。
6. **禁止 `import *`**。
7. **禁止魔法数字**：任何出现两次以上或含义不明字面量必须进 `constants.py` 或具名常量。
8. **禁止可变默认参数**（`def f(x=[])`）与默认参数引用可变对象。
9. **禁止复制粘贴**：同一逻辑出现第 3 次必须提取为函数；改 bug 要改所有同类点，不许只改碰到的这一处。
10. **禁止在循环里拼 SQL 字符串**：一律参数化查询或批量写入。
11. **禁止引入未声明的第三方库**：新依赖必须先加进 pyproject.toml 并说明用途。
12. **禁止做没人要求的功能**（YAGNI）：不加"以后可能用到"的参数、抽象层、配置项。
13. **禁止写死路径/账号/参数/token**：一切从 `config.py`（pydantic-settings）读取。
14. **禁止跨层 import 具体实现**（见架构文档依赖表）。
15. **禁止在业务层直连 tushare / SQLite**：只准经 `data/repository.py` 接口取数。
16. **禁止让真实密钥离开 `.env`**：token/webhook 不得出现在代码、配置文件、日志、测试快照、commit 历史或任何交付物中；`.env` 永不提交，新增密钥必须同步更新 `.env.example`。

## 2. 代码风格（以 ruff 配置为准，人工要点如下）

- 缩进 4 空格，禁止 tab；行宽 100（`line-length = 100`，与 black 默认的 88 相比对中文注释更友好）。
- 行尾不加分号；一语句一行（极简 if 除外：`if foo: bar()`）。
- 引号统一双引号（ruff format 默认），文件内保持一致；多行字符串用三重双引号；docstring 必须三重双引号。
- 二元运算符两侧加空格；`=` 作关键字参数时不加空格（有类型标注的默认值除外：`x: int = 0`）。
- 括号宁缺毋滥：`if (x):`、`return (foo)` 都是错的。
- 隐式续行用圆括号，禁止反斜杠续行（字符串转义除外）。
- 顶级定义之间空两行，方法之间空一行。
- 序列换行时最后一个元素加尾逗号。
- 字符串拼接用 f-string；循环里禁止 `+=` 累加字符串（用 `list` + `join`）。

### 2.1 控制流与表达式风格（详细细则）

```python
# ✅ 早返回：异常情况先退出，主干逻辑保持浅嵌套
if not bars:
    return pd.DataFrame()
# ✅ return 后不要接 else
if result is None:
    raise DataError("no data")
return result

# ✅ 用 falsy 判断空容器/空字符串
if not symbols:          # 而不是 if len(symbols) == 0
if trade_date:           # 而不是 if trade_date != ""
# ✅ 真值比较用 is / is not（None 判断），不用 ==
if value is None:

# ✅ 推导式只用于简单映射/过滤，带副作用或双分支一律用 for 循环
codes = [c.split(".")[0] for c in ts_codes]
# ❌ 嵌套推导式超过一层禁止

# ✅ 字典取值：缺失有默认值时用 get，需要标记缺失用 sentinel
vol = row.get("vol", 0.0)
# ✅ 计数器用 collections.Counter，禁止手写 dict.get(x, 0) + 1 样板

# ✅ 海象运算符仅在"复用表达式结果且提升可读性"时使用，一行一用
if (n := len(bars)) > 100:
    logger.warning("bars too many: %s", n)

# ✅ 布尔返回直接写表达式，不写 if/else 包装
def is_suspended(flag: int) -> bool:
    return flag == 1
```

- 循环遍历用 `enumerate`/`zip`，禁止 `range(len(x))` 取下标。
- 禁止修改迭代中的容器；需要过滤时构建新列表/生成器。
- `if/elif` 分支超过 4 个时考虑映射表（dict 分发）或拆函数。
- 禁止 `else` 与 `try/except` 之外的流程绑定：`for...else`、`while...else` 一律改写为显式标志变量。

## 3. 命名规范（违反即返工）

| 类型             | 规则                   | 示例                       |
| -------------- | -------------------- | ------------------------ |
| 包 / 模块         | `lower_with_under`   | `trading_calendar.py`    |
| 类 / 异常         | `CapWords`           | `FactorBase`、`SyncError` |
| 函数 / 方法        | `lower_with_under()` | `get_daily_bars()`       |
| 常量             | `CAPS_WITH_UNDER`    | `DEFAULT_LOOKBACK = 20`  |
| 实例变量 / 参数 / 局部 | `lower_with_under`   | `trade_date`             |
| 模块内部私有         | 前缀 `_`               | `_parse_row()`、`_cache`  |

- 禁止：单字符名（`i/j/k` 仅限短循环计数、`e` 仅限 except、`f` 仅限 with 文件）、无意义缩写、名字里带类型（`id_to_name_dict` → `id_to_name`）、拼音。
- 标识符、日志、错误消息用**英文**；注释与 docstring 用**中文**（团队一致）。
- 文件名只能 `.py` 结尾，不用连字符。

## 4. docstring 与注释（Google 风格）

- 公共 API（公开函数、类、方法）必须有 docstring；单行概述以句号结尾，概述与详情之间空一行。
- 函数 docstring 结构：

```python
def fetch_daily(
    ts_code: str,
    start_date: str,
    end_date: str,
    retry: int = 3,
) -> pd.DataFrame:
    """拉取单只股票日线行情。

    自动处理限流与重试，返回按交易日升序排列的后复权数据。

    Args:
        ts_code: tushare 股票代码，如 "000001.SZ"。
        start_date: 起始日期，格式 YYYYMMDD。
        end_date: 结束日期，格式 YYYYMMDD。
        retry: 失败重试次数。

    Returns:
        列包含 trade_date/open/high/low/close/vol 的 DataFrame，
        其中 trade_date 为升序。

    Raises:
        SyncError: 重试耗尽后仍未成功。
    """
```

- 类 docstring 加 `Attributes:` 段描述公开属性。
- 重写父类方法且行为不变：`"""See base class."""` + `@override` 装饰器（Python 3.12+ 的 `typing.override`）。
- 注释写"为什么"，不写"做什么"（代码自己会说话）。技巧性代码必须在操作前写注释。
- 注释规范：`# ` 后空格，代码与 `#` 之间至少两空格；不垂直对齐 `#`。
- 弃用代码写 `TODO: <issue链接或日期> - <做什么>`，格式统一便于搜索。

## 5. 类型标注

- 所有公共 API 必须完整标注参数与返回值；私有函数至少标注易错处。
- 用 `X | None`，禁用隐式 Optional（`def f(a: str = None)` 是错的）。
- 容器用内置泛型 `list[int]`、`dict[str, float]`；参数类型优先 `collections.abc` 抽象（`Sequence` 而非 `list`）。
- 前置引用用 `from __future__ import annotations`。
- 类型别名 `CapWords`（模块私有加 `_`），如 `BarFrame: TypeAlias = pd.DataFrame`。
- 禁止无意义 `# type: ignore`；确有冲突需注明原因。
- 循环依赖是代码坏味道：用 `TYPE_CHECKING` 或重构，不允许留环。

## 6. 模块化与规模软限制

- **函数 ≤ 40 行**（超过先考虑拆分；无法拆分需在 review 时说明）。
- **类 ≤ 200 行**；**模块 ≤ 500 行**（超出按职责拆文件）。
- 一个函数只做一件事；一个模块只有一个职责主题。
- 嵌套层级 ≤ 3（超出提取函数/提前 return）。
- 参数 ≤ 5 个（超出用 dataclass 或配置对象封装）。
- 类职责单一：出现"上帝类"（什么都干的类）必须拆。
- 全局只允许常量；可变状态必须显式传递（依赖注入优先于 import 全局单例）。
- 包内一律绝对导入：`from mystery_quant.data.repository import DataRepository`。

## 7. 错误处理与日志

- 业务异常继承项目自定义基类（如 `QuantError`），按层细分（`DataError`、`BacktestError`）。
- 异常消息三原则：与实际错误精确匹配、插入片段可识别、可 grep。例：`raise SyncError(f"sync failed: {ts_code=} {start_date=}")`。
- 日志模块级 logger，用 `logger.info("msg: %s", value)`（延迟格式化），不用 f-string 日志。
- 资源用 `with` 管理（文件、SQLite 连接、锁）。禁止依赖析构自动关闭。
- 数据校验失败要**快速失败**：入口校验参数，不做静默兜底。

## 8. 测试要求

- 每个公共函数至少一个 happy-path 测试；每个修过的 bug 必须新增回归测试。
- 测试文件镜像 src 结构：`tests/data/test_repository.py` 对应 `src/.../data/repository.py`。
- 测试命名：`test_<被测函数>_<场景>`。
- fixtures 放 `tests/conftest.py`（临时 SQLite、合成行情、样例策略）；测试禁止访问网络与真实数据库。
- 核心层（data/factors/backtest/metrics）覆盖率目标 ≥ 80%。
- 验收三关，全绿才算完成：`ruff check . && ruff format --check . && mypy src && pytest`。

## 9. 配置、常量与密钥管理

### 9.1 配置读取

- 全部配置从 `config/settings.yaml` + `config.py`（pydantic-settings）读取；环境变量优先。
- 路径一律通过配置对象构造，用 `pathlib.Path`，禁止字符串拼接路径。
- 时间统一 `Asia/Shanghai` 时区；日期字符串格式统一 `YYYYMMDD` / `YYYY-MM-DD`（在 constants 中定义并全局复用）。

### 9.2 密钥与敏感信息（.env 管理）

- **统一 `.env` 管理所有 token/密钥**：tushare token、钉钉 webhook 与加签密钥、未来任何推送/接口密钥，全部只存在于项目根目录 `.env`。
- `.env` 永不提交（在 .gitignore 中）；`.env.example` 必须提交，作为全部环境变量的权威清单（占位符 + 用途注释）。
- 读取唯一入口是 `config.py`（pydantic-settings），配置类示例：

```python
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    """全项目唯一配置入口。"""

    model_config = SettingsConfigDict(
        env_file=".env",          # 根目录统一密钥文件
        env_file_encoding="utf-8",
        env_prefix="MQ_",         # 所有变量带 MQ_ 前缀，避免污染
        extra="ignore",
    )

    tushare_token: str
    dingtalk_webhook: str | None = None
    dingtalk_secret: str | None = None
    db_path: Path = Path("data/market.db")

settings = Settings()  # 进程内单例，测试时用依赖注入替换
```

- 新增密钥的流程（三步，缺一不可）：① 写入本地 `.env` → ② 同步占位符到 `.env.example` → ③ 在 Settings 类声明字段。
- 日志禁止打印密钥：记录请求信息时脱敏（webhook 只记前 8 位 + `...`）。
- 测试不得读取真实 `.env`；涉及密钥逻辑用假值注入。

## 10. 工具链（一致性靠工具，不靠自觉）

| 工具                  | 用途                   | 强制程度           |
| ------------------- | -------------------- | -------------- |
| uv                  | 依赖与虚拟环境管理            | 唯一入口，禁止 pip 直装 |
| ruff（format + lint） | 格式化、import 排序、静态检查   | CI 强制，零告警      |
| mypy（strict 渐进）     | 类型检查                 | CI 强制，零错误      |
| pytest + coverage   | 测试与覆盖率               | CI 强制，全绿       |
| pre-commit          | 提交前自动跑上述检查           | 必须安装           |
| Git 提交规范            | Conventional Commits | 强制             |

pyproject.toml 关键配置：

```toml
[project]
name = "mystery-quant"
requires-python = ">=3.11"
dependencies = ["pandas", "tushare", "pydantic", "pydantic-settings", "pyyaml", "typer"]

[tool.ruff]
line-length = 100
src = ["src"]

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B", "SIM", "T20", "RUF"]
# E/W: pycodestyle；F: pyflakes；I: import 排序；UP: 现代语法；
# B: bugbear（可变默认参数等）；SIM: 化简；T20: 禁 print；RUF: ruff 专属

[tool.mypy]
python_version = "3.11"
strict = true

[tool.pytest.ini_options]
addopts = "--cov=mystery_quant --cov-report=term-missing"
testpaths = ["tests"]
```

.gitignore 至少包含：`.venv/`、`__pycache__/`、`*.pyc`、`data/`、`outputs/`、`.pytest_cache/`、`.mypy_cache/`、`.ruff_cache/`。

## 11. Git 提交规范

- 格式：`<type>(<scope>): <中文描述>`，描述 ≤ 50 字，动词开头。
- type：`feat`（新功能）/ `fix`（修 bug）/ `refactor`（重构，行为不变）/ `perf` / `test` / `docs` / `chore`（依赖、配置）。
- scope 用层名：`data` / `factors` / `strategies` / `backtest` / `selection` / `cli`。
- 示例：`feat(data): 新增日线增量同步`；`fix(backtest): 修复除权日收益计算`。
- 一个 commit 只做一件事；AI 的一次任务产出应拆成多个语义化 commit，禁止 10 个文件一锅炖（脚手架初始化除外）。

## 12. 量化项目特有规范（比通用规范更严）

1. **防未来函数**：任何 `t` 日决策只能用 `t` 日收盘前可得的数据。财务/公告类数据必须处理披露滞后（PIT）；北向数据用 T-1。
2. **截面统计**：去极值、标准化、中性化必须在每个交易日截面内 `groupby(trade_date)` 进行，禁止全样本全局 z-score。
3. **复权口径**：全项目统一后复权连续价计算收益；原始数据与复权数据分开存，禁止就地覆盖。
4. **停牌/退市**：显式处理，口径必须写进 docstring；禁止把停牌当 0 收益静默跳过。
5. **可复现**：所有随机过程显式 seed；每次回测必须落盘：参数、数据截止日期、代码 commit hash、依赖版本（写入报告元信息）。
6. **回测只读**：回测过程禁止写数据库；结果只写 outputs/。
7. **交易成本**：回测默认计入佣金、印花税、滑点，禁止"无成本"回测当结论。

## 13. AI 员工工作流（标准流程）

1. **派单**：按第 0 节模板下发任务，附上相关文件与验收标准。
2. **改动清单先行**：AI 先输出"将修改哪些文件、每个文件改什么"，确认后才动手。
3. **小步实现**：按依赖顺序实现（先 data 接口 → 再 factors → 再策略），每完成一个模块立即跑该模块测试。
4. **三关验证**：ruff → mypy → pytest，全绿才允许提交；AI 必须贴出自测输出。
5. **人工评审**：重点看 ①是否动了无关文件 ②是否违反依赖方向 ③是否有重复代码 ④测试是否真的覆盖了新增逻辑。
6. **合入**：语义化 commit + 更新 docs/（若有结构变化）。

## 14. 评审清单（Checklist，逐项打勾）

- [ ] 改动范围最小化：未触碰任务外文件
- [ ] import 方向合规：无反向依赖、无业务层直连 tushare/SQLite
- [ ] 命名、docstring、类型标注完整
- [ ] 无魔法数字、无硬编码路径、无 print、无裸 except
- [ ] 无重复代码（第 3 次重复是否已提取）
- [ ] 新增测试真实覆盖了新逻辑（不是为覆盖率凑数）
- [ ] 函数/类/模块规模在软限制内
- [ ] 量化红线已自查：无未来函数、截面内标准化、复权口径一致、回测计费
- [ ] ruff / mypy / pytest 三关全绿

## 15. 参考来源

- Google Python Style Guide（中文工程化版）：https://pyloong.github.io/pythonic-project-guidelines/standard/style_rules
- PEP 8：https://peps.python.org/pep-0008/
- PEP 257（docstring 约定）：https://peps.python.org/pep-0257/
- Conventional Commits：https://www.conventionalcommits.org/
- 量化工程纪律与常见坑（未来函数、复权口径、截面标准化等）：https://quant67.com/post/quant/12-ml-alpha/12-ml-alpha.html
