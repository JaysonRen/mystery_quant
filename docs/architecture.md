# mystery_quant 当前架构

## 收益驱动小账户 V1 实现与软件验收边界（2026-10-30）

[算法合同](research/capital-growth/v1/algorithm.md)和[开发合同](research/capital-growth/v1/development.md)已实现三批软件主体；[实现交接](research/capital-growth/v1/implementation-20261028.md)记录命令及验证边界。`dataset.capital_growth`经repository投影分块读取raw；`factors.capital_growth`计算48列、资格分母和市场统计；`model.capital_growth`拟合固定9候选，策略冻结计划，backtest独立保存5万/10万元Decimal权益和分币现金。研究编排、资源及保存统计位于research；人工CSV、每日5+5和时钟位于selection。工件原子写入outputs，模型包与完整日检查点验证后恢复。

独立注册`research capital-growth study/review`与`capital-growth train/daily`，不接入根`run`。compare复核冻结唯一选择后才可evaluate；只有evaluate及复核支持时登记本研究配方，不替换平台指针。PowerShell入口只调用现有八表增量，写入完成后冻结信号和人工账户，再串行月度训练与日报；独立watchdog负责截止与本次受控进程。2026-10-29[软件验收](research/capital-growth/v1/acceptance-20261029.md)记录保留；用户真实compare已完成647/970日、391个模型包后资源暂停，未形成经济结论。

2026-10-30[运行时修复](research/capital-growth/v1/runtime-upgrade-20261030.md)新增`dataset.capital_growth_cache`的float64月块/mmap缓存（权威CSV不变，内存映射及保留磁盘块限额1 GiB），仅capital-growth进程树RSS预算改为6 GiB。`research.capital_growth_compat`只登记本次旧计算身份；显式升级保留原identity、日链和模型，新增绑定输入/模型清单和切换边界的记录，复核验证两段身份。模型仍串行、每头4线程，费用及数量复用不改变经济合同。阶段耗时、命中与资源写入运行产物；本轮全量pytest和真实恢复待用户启动，尚未同步、登记、部署计划任务或完成夜间实机验收。

新研究仅消费已有8张raw表，允许后续显式日更；不新增分钟行情或权限。复权模拟权益与真实现金/股数分开，15%回撤暂停需人工复核，20%为风险预算。下面低波动和adaptive-short的验收数字只适用于各自已结束版本，不构成本研究验收。

## 低波动 V1 当前实现与验收范围（2026-10-23）

最近完成的独立研究为[低波动中期选股 V1](research/low-vol/v1/development.md)，运行交接见[实现说明](research/low-vol/v1/implementation-20261022.md)。`research low-vol probe` 已实现预检、月块、恢复和中文报告；[验收记录](research/low-vol/v1/acceptance-20261023.md)确认 1038 项 pytest 通过，48 月、3840 条事件及费用、分母、配对可核对。10bp 主方案费后事件均值 −0.12909%，月批次配对增益 +0.30745 个百分点，按冻结规则结束 V1，不启动该研究连续组合。真实任务约 25.83 分钟、峰值约 453.32 MiB，无资源告警。adaptive-short V2 仍结束，不为新研究改写旧报告。

`dataset.low_vol` 经 repository 缓存 127 日价格/因子/必要停牌窗口，T 状态独立读取；`factors.low_vol` 向量化计算相邻日波动率、流动性资格和排名；`strategies.low_vol` 冻结每名额 5000 元整数手；`backtest.low_vol` 评价 T+1/T+21 原始开盘和延期重试；`research.low_vol_probe` 按 48 月保存、验证和发布，`low_vol_statistics` 分开计算事件与共同月份结果。冻结规则在 `selection.low_vol_contract`，资源开关在配置 `low_vol`，不接入根 `run`。

复用开盘约束、历史费用和复权代理，不读取公告或 daily_basic。共用内容身份与来源变动核查已从 V2 编排提取为 `research.provenance`，`dataset.adaptive_short.read_raw` 支持限定消费字段；V2 默认行为不变。每月仅为冻结股票构造执行对象，按需读取延期日期，不构建全市场多年执行对象。未知不补零；独立事件不命名为实盘策略或账户净值。连续组合及其他期限尚未开发。

2026-10-28 [归因与小账户复盘](research/low-vol/v1/retrospective-20261028.md)仅通过 `outputs/` 中的独立脚本读取保存产物，复用费用与统计核验，不访问数据库、不新增产品接口或依赖。5万—10万元、3—5只股票的四个边界只检查信号时约束；持续持仓候选证据不足，未立项或实现连续组合。

## V2 当前实现与验收边界（2026-10-22）

[adaptive-short V2 开发书](research/adaptive-short/v2/adaptive-short-v2-development.md)是该研究最后版本规划。[代码交付](research/adaptive-short/v2/implementation-20261022.md)记录其接口、保存产物结果及用户手动任务；下文 V1 记录只解释历史。

| 边界 | 当前实现 | 待完成 |
| --- | --- | --- |
| 公告权益 | 五个 CLI、公告/PDF/审阅/专用结算模块已删除，共享 HTTP 错误识别保留 | 不继续补公告 |
| 研究 | 保存 48 月经济复核完成；probe 为原动态规则的复权代理；mechanism-diagnostic 只作固定端点评价，两者共用月块与统计；1016 项 pytest 与真实 48 月动态产物已验收 | 当前版本研究结束，无待跑验收任务 |
| 来源与身份 | 首次消费摘要，发布核验产物；数据层 read_guard 排斥同步写入；元数据变化时复核消费范围 | 不宣称提供完整内容不变保证 |
| 恢复 | 相关计算 AST、参数、日历和依赖版本绑定；文档、注释及报告措辞不阻断；完整块校验后复用 | 旧 V1 终态不能原地恢复 |
| 资源 | 两小时和 1 GiB 仅告警；当前进程树 RSS 2 GiB、磁盘余量 2 GiB 触发安全边界暂停；真实研究约 74.14 分钟、峰值约 443.23 MiB | 峰值只报告；恢复对照依据离线测试，本次未另跑真实全历史对照 |
| 经济结果 | 固定期限 10bp 主策略事件均值 −2.63698%；动态 10bp 为 −1.89654%、基线 −0.69823%，日期配对增益 −0.08891%，共同日期 959/970 | 动态结果不支持继续，第三批连续组合不启动；旧来源复验仍为 116/377 |

`research.adaptive_short_probe` 统一预检、月块编排、恢复和发布；`backtest.adaptive_short_events` 负责动态退出，`backtest.adaptive_short_mechanism` 负责固定 D1/D5，`strategies.adaptive_short.proxy_costs` 共用费用代理。`research.adaptive_short_saved_review` 只读保存文件，使用独立新目录。消费切片的规范化内容摘要位于 `dataset.artifacts`，旧 surge 调用沿用相同接口与字节口径。

新研究不要求公告、到账或扣税证明；缺价格/因子、路径未知、受阻和右删失仍保留。独立事件不计算账户净值或年化。软件完成、覆盖情况和经济方向分别报告；下方旧 1261 项验收不证明当前源码已通过完整检查。

## V1 实现与验收记录

2026-10-21 内存接续：dataset.adaptive_short_mechanism 在完整集合冻结信号后缩小执行输入，research.adaptive_short_mechanism 保存分阶段资源；research.adaptive_short_mechanism_continuation 校验父包与经济依赖、重冻旧候选/意图、只读复制旧块并补算固定剩余月份，发布前复验全部 raw 来源。1261 项工程通过，310 份输入身份一致；38 月兼容通过，48/48 月已保存。新进程峰值约 826 MiB，来源内容复验完成 116/377 后时间触限；停止记录独立复核通过，累计约 119 分 7 秒。研究仍为 `budget_exceeded`，尚无完整经济结论；严格 probe 保持 `input_limited`。本任务不再恢复，无需重跑完整工程脚本。见[验收与架构边界](research/adaptive-short/v1/mechanism-memory-acceptance-20261021.md)。

2026-10-19 正文补证验收：data.provider_client/fetcher 请求固定来源 PDF、禁止自动跳转；data.equity_body_evidence 核对父来源和本地 pdftotext，research.adaptive_short_equity_body 编排八份采集、继承预算、恢复与原子发布，独立 CLI 为 equity-body-sample。1179 项完整验收、292 份身份和正式保存产物复核通过；八份 PDF/文本已取得，协作者目标条款审阅独立保存 verification，采集包仍保留原始待审状态。累计 20 次 HTTP，剩余 136 份及来源完整性缺口仍未知，无 clear、实际结清或 probe 放行；不接入历史特征或 run。见[正文验收与可行性决定](research/adaptive-short/v1/equity-body-acceptance-20261019.md)。

2026-10-18 审阅验收：data.equity_review_evidence 校验覆盖包、全量待审队列、分红/结算和原 PDF，提供按股票、日期与七类权益的范围核验；research.adaptive_short_equity_review 编排两股块、累计预算、恢复和原子发布。独立 equity-review-sample 只读保存文件，零网络与 DuckDB；probe --equity-review 经数据层重验来源，绑定范围和缺口，不进入历史特征或买入意图。1129 项完整工程验收及 285 份身份已核验，正式保存证据审阅和实际文件消费接口复核通过；146 条记录中两例条款明确、144 条正文未审，覆盖与实际结清仍未知。没有运行新的真实 raw 预检或四年 probe，研究仍 input_limited，见[审阅验收](research/adaptive-short/v1/equity-coverage-review-acceptance-20261018.md)。

上方 V2 节描述当前实现与验收范围，下方带日期的记录保留历史语境；历史实验计划不自动成为新需求。具体使用方式见 [README](../README.md)，代码规则见 [编码规范](coding-standard.md)，实验状态见 [知识索引](archive/README.md)。

平台、指南和研究文档按主题组织，完整入口见 [文档导航](README.md)。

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

2026-10-18 后续：网络诊断取得合法页，同一公开来源新 ID 取回两股 6 页、146 条完整窗口索引并经原页独立核验。产品代码和冻结合同未改，1092 项工程验收继续适用；外层沿革累计计入旧失败、诊断及此前资源，共 11 次调用。索引读取完成仍不生成 clear，生产全类型认证接入尚未实现。详见[恢复记录](research/adaptive-short/v1/equity-public-coverage-recovery-20261018.md)及[下一阶段任务书](research/adaptive-short/v1/equity-coverage-review-development-20261018.md)。

2026-10-18：[公开公告覆盖验收](research/adaptive-short/v1/equity-public-coverage-acceptance-20261018.md)完成 1092 项完整测试和 278 份输入核验。固定窗口真实采集在长安第一页两次网络传输失败后正常发布 input_limited 停止报告，江化微未请求，累计含来源阶段 4 次调用、有效窗口页 0。保存产物及数据层读取/研究证据装配已核验，70 个已知事件、clear=0；未运行新完整预检或四年 probe。下述 2026-10-15“待执行”为交付时状态，冻结合同不改写。

2026-10-15 后续：provider_client 改用实例级 SDK 协议请求校验，HTTP 403/429/5xx、应用错误和非法表不再伪装成功空响应，不修改 SDK 全局对象。data.fetcher/provider_client 另有固定两股公开公告请求，TableSchema 为独立文件证据注册，不加入八张 raw。research adaptive-short equity-coverage-sample 保存公开原页、分页审计、覆盖矩阵及恢复预算；来源门槛已匹配两份已知公告，正式窗口采集/完整验收尚待执行。probe --equity-coverage 只读数据层核验包，绑定事后证据及缺口，不进历史信号，真实局部证据不能启动全市场 probe。见[新版交接](research/adaptive-short/v1/equity-public-coverage-implementation-20261015.md)。

2026-10-15 早先来源核查只执行一次 anns_d，当时响应零行零列、未开发覆盖功能。后续复测确认 HTTP 403 被 SDK 吞成空表，故已取消其必需依赖并由上述公开来源任务替代。旧原件与[核查记录](research/adaptive-short/v1/equity-coverage-feasibility-20261015.md)保留。

- `research adaptive-short equity-settlement-sample` 独立核查两例保存权益来源与合成单批持仓。data.equity_settlement_evidence 校验供应商包及已登记 PDF，selection 冻结合同/代码/来源，strategies.adaptive_short_equity 定义条款与交易类型，backtest.adaptive_short_equity 纯计算登记资格、应收现金/股份、日终到账代理、上市可卖代理和税负；research 原子发布与累计预算恢复。产物仅在 outputs/adaptive_short_equity_settlement/<id>/sample，不读写 DuckDB、不请求供应商、不输入信号，不提供 NAV 或收益；税款缺证保留负债，clear 为空，实际 settlement_verified=false。1048 项完整验收及保存真实来源加合成持仓的 24 行账本独立复核均通过，研究仍为 input_limited，见[验收记录](research/adaptive-short/v1/equity-settlement-acceptance-20261014.md)。

- `research adaptive-short equity-sample` 是独立文件权益证据入口：`data.fetcher/provider_client` 调用固定四股 `dividend`，`data.schemas` 单独登记证据字段，未加入活动库八张 raw 的建表/同步清单。research 编排累计 15 分钟/12 次/100 MiB 预算、原子发布和恢复；数据层 `data.equity_evidence` 保留并读取原始响应、验证完整清单、复算规范化与覆盖审计。产物仅在 `outputs/adaptive_short_equity/<id>/sample`。`probe --equity-input` 读取后合并旧部分登记并绑定清单身份，分开披露权益与日历缺口；不向因子、排序或开盘筛选提供事后公告，不生成 clear，不结算现金或股份。本轮 997 项完整工程验收、真实四股采集与新 ID 接入预检已核验；仍为 input_limited，四年 probe 未启动，见[验收记录](research/adaptive-short/v1/equity-input-acceptance-20261014.md)。冻结边界见[开发补充](research/adaptive-short/v1/equity-input-development-20261014.md)及[审计说明](research/adaptive-short/v1/equity-input-audit-20261014.md)。

- `mystery-quant run` 是一次性日常入口，由 `platform_workflow.DailyPlatformWorkflow` 顺序编排数据库同步、CSV 数据集和模型训练或预测。`config/settings.yaml` 中 `platform_modules` 可独立关闭阶段；上游失败停止下游，自动运行不做模型优化、研究、交易或组合回测。
- `data`、`dataset`、`model` 提供独立操作命令。正式数据集和模型的固定技术合同见 [平台数据集与模型合同](platform/platform-dataset-model-development-plan.md)，已发生的训练与观察证据见 [模型验收](platform/model-correctness-observation-acceptance.md)。
- `research short-holding*` 是独立 CSV 事件研究；`swing` 的 P2/Round2 和 `swing v3` 是独立历史研究入口；`reso` 是另一组研究命令。它们不会自动加入 `run`。旧实验的合同与拒绝结果在 [归档](archive/README.md)，不能用历史 CLI 存在推断策略已通过。
- `research adaptive-short probe` 是独立 V1 最小诊断入口。dataset 按月经 repository 读取六类 raw 与分区观测，factors 计算过去窗口和主板市场代理，selection 冻结资格及排序，strategies 冻结限价、整数手数量与退出政策，backtest 执行独立事件，research 发布费用、日期配对统计和停止报告。来源、代码、合同及完整月块校验后才允许恢复；产物位于 `outputs/adaptive_short_v1/<id>/preflight` 与 `probe`，完成阶段拒绝覆盖。采用显式权益证据及 `precision_noise_v1`，部分登记之外不能默认为已结清。当前没有连续账户、训练、晋级或影子捕获，亦不加入 `run`；960 项完整工程验收已通过并核验，真实预检正常完成，因权益覆盖证据不足停止为 input_limited，四年 probe 未启动，详见[首轮交接](research/adaptive-short/v1/adaptive-short-v1-implementation-20261013.md)。
- `research surge-v2 audit/build/study/review/freeze/final` 是独立 V2-1 至 V2-6 入口：selection 冻结合同、24 组配方、资格与排序，factors 负责月度质量与 T 基准复权特征；dataset 经 repository 读数，审计全历史身份后按研究截止生成特征、候选、独立标签及日期切分。strategies 的 v2 开盘/日线类型保持时点隔离，backtest 提供显式限制、隔夜现金预算和完整状态恢复的纯账户执行器；research 提供匹配池、控制重放、固定五买入日期块统计及研究编排，账户标签按实际成交门槛生成。model 只消费派生表，提供固定双输出 LightGBM、日期等权和校准，不访问 raw。study 先运行全部规则的八年度/补充段 × 两成本 × 两触价顺序；只有合格机制规则触发模型，选择仅为待冻结建议。CLI 仅装配日志、进度和工作流。检查点及原子发布只写 `outputs/surge_peer_v2/<research_id>/`；各阶段分别记录自身代码身份，build/study/review study/freeze 校验历史父链和研究前缀来源，不消费 03-10 后 raw，也不以新增阶段代码要求重做历史父阶段。完整任务块和双权重校验后才能恢复跳过；中断 fit 从第一轮重做。工程完成、覆盖和研究结论分别保存；study 只读复核从保存账本和标签重算汇总、控制统计及选择，不重放账户或训练；冻结必须消费通过且身份匹配的复核，重算唯一选择，模型仅以 final_fit 研究切分重拟合，失败不切换候选。review/freeze 使用阶段锁与独立临时目录，不提供 resume；发布前复验来源、父产物和自身代码，完成目录拒绝覆盖。有效 no_candidate 是工程完成，不生成冻结配方。final 校验冻结 SHA 与全父链后，经 dataset 分月读取截至 09-10 的 raw，生成唯一配方最终数据；模型仅加载冻结权重预测，四场景账户独立执行，保存成熟标签与不利边界统计，纯函数计算联合门槛。final 月块、账户日及控制任务可恢复，来源/父链/代码/冻结冲突停止，完成目录拒绝覆盖。最终结论可为 historical_proxy_passed/research_rejected/insufficient_evidence，推荐始终 false。final 只读复核已实现：独立 research.surge_v2_final_review 校验完整父链及截至 09-10 的消费来源，只从保存的特征、执行表、预测、账本及标签重算统计和联合门槛，不生成新特征/候选、不训练/预测/重放账户。review/final 独立保存原子发布的 verification、metrics、成本配对及 audit；业务矛盾为工程核验失败，研究失败/缺证与工程状态分开，父产物不改写。不接入 `run`。冻结参数与手动长任务边界见 [开发合同](research/surge/v2/surge-peer-v2-development.md)。
- raw/meta 留在 DuckDB；派生数据、模型、预测、研究记录留在 `outputs/`，本地原件和指针不提交 Git。密钥仅在根 `.env`，非敏感默认配置在 `config/settings.yaml`。源码、参数化 SQL 和数据契约才是新修改的实时权威；归档只说明历史计划及结果。

### 全量审查后的工程语义（2026-10-06）

平台来源指纹修订为 2；短波段/Round2 标签修订分别为 2/3；短波段模型训练语义修订为 3。分批标签保留未完成的固定观察窗口，日期权重保留半衰期衰减，模型预测和选股校验可用日期。V3 拟合前校验缓存索引和各分片内容；未知 NAV 不形成已知绩效或现金优势证据。旧产物重新生成范围及快速校验限制见 [README](../README.md#全量审查后的产物兼容性2026-10-06)。本轮离线检查与既有历史验收分别记录，不能据新源码认可旧研究结果。

### study 检查点修复与恢复（2026-10-04）

2026-10-06标签口径工程修订：独立事件/控制标签统一要求信号因子与入场因子一致；控制复核改用原信号因子，final复核复用同一入口。共享账户、费用和权益未知状态机未变。源码身份改变后不能恢复或重新发布旧研究ID。86项计算测试通过，全套检查已验收通过（789项pytest，四检查退出码均0），详见[标签一致性修订](research/surge/v2/surge-v2-label-consistency-20261006.md)。

登记资格诊断位于research.surge_equity_eligibility：只消费显式事件、保存成交批次和持仓历史，输出登记资格与公告证据层级；不读取raw、不调用供应商、不接入账户执行，不结算现金或股份。诊断合同、212条保存记录核查及已验收的全套检查（854项pytest，四阶段退出码0）见[登记资格诊断合同](research/surge/precision/surge-equity-eligibility-contract-20261006.md)。

2026-10-05 的真实 audit/build/study 已完成，当前规则选择无候选；正式 study 复核已通过，freeze 已发布 no_candidate / insufficient_evidence 停止结果，最终半年未运行。运行证据、完整进度及停止边界见[本轮验收](research/surge/v2/surge-peer-v2-acceptance-20261005.md)。工程接口完成不意味着研究通过。

study 的工程修复沿用 `study_dual_output_v2` 标记，仍以完整源码哈希校验身份。NAV 中的 NumPy 标量须规范化为 JSON 原生值，未知 NAV 保留为空；JSON 对象键排序不能改变恢复后的表列身份。每日账户检查点先写唯一临时文件，再原子替换正式文件；只有完整任务块校验并发布后才登记完成。

Windows 原子替换对错误 5、32、33 最多尝试 8 次，间隔为 0.1、0.2、0.4、0.8、1、1、1 秒；持续失败保留旧正式文件和临时原件，其他权限错误立即抛出。诊断区分 JSON 检查点、普通文件替换和目录发布，仅记录受控输出相对路径、尝试次数及系统错误码，不记录异常原文或帧变量。study 将四个均线/回撤条件字段读作可空布尔类型，保留缺失值并关闭分块类型推断。

2026-10-04 的本地失败发生在账户索引 34 到 35 的检查点替换，错误码为 5，当时尚无完整账户或模型任务。修复源码后不能直接以旧工作目录 `--resume`：保留旧 `.work/study` 和 `.work/study-partials` 至独立 `diagnostics/` 子目录，再用同一研究 ID 重新开始 study；audit/build 原件保留并继续校验。不得采用未安装的临时检查点。新代码的后续中断可在身份一致时使用 `--resume`。具体命令见 [README](../README.md#study-检查点修复与恢复2026-10-04)。

### 显式微小因子精度政策（2026-10-07）

strategies.surge_v2_factor_policy实现precision_noise_v1，固定信号锚点、Decimal双容差和三位舍入一致，真实事件与参考价缺证优先。日线事件承载显式公司行为及相邻日参考价状态；dataset.execution_sessions只消费保存字段，未知清单不默认放行，日线字段不进入开盘决策。账户、标签、控制及复核共同采用显式政策身份，恢复不允许政策切换。现有真实V2编排保持strict_factor_v1默认；全套工程验收已通过（889项pytest，四阶段退出码0）；后续新合同与编排接入已完成并经900项标准检查验收，真实audit已完成并于2026-10-08通过保存产物验收，真实build已于2026-10-09通过保存产物验收，真实study于2026-10-10完成并通过保存产物验收，无候选；正式study复核已通过，freeze于2026-10-12发布no_candidate / insufficient_evidence，本轮停止，最终段未运行。详见[执行合同](research/surge/precision/surge-factor-precision-contract-20261007.md)。

### 新政策独立研究编排（2026-10-07）

surge-v2 audit新增显式--execution-contract，加载严格校验的新机器合同；build/study/review/freeze/final及final review继承已登记audit合同，原入口未传新合同仍为历史严格政策。合同包含固定精度规则、部分已知事件清单和公告内容SHA-256，策略及统计门槛保留，报告披露已见区间上的事后执行修订。合同哈希、政策和代码身份贯穿恢复与父链；阶段执行前拒绝篡改规则或清单。该接入已通过900项标准全套检查（四阶段退出码0），真实新ID audit于2026-10-07完成、2026-10-08保存产物验收通过（523个文件，覆盖gaps_recorded），build于2026-10-09完成并通过保存产物验收，study于2026-10-10完成并通过保存产物验收，无候选，正式study复核已通过，freeze发布no_candidate / insufficient_evidence，本轮停止；独立合同及长任务交接见[新研究合同](research/surge/precision/surge-precision-research-contract-20261007.md)。
