# adaptive-short V1 权益结算小样本开发合同

日期：2026-10-14。依据[权益输入验收](equity-input-acceptance-20261014.md)另立独立结算诊断，不修改旧研究合同或解除 probe 输入限制。配套[审计说明](equity-settlement-audit-20261014.md)、[机器合同](equity-settlement-contract-20261014.json)与[交接状态](equity-settlement-implementation-20261014.md)。

## 目标与固定输入

当前 997 项完整工程验收、四股采集及接入预检已核验；研究为 input_limited，四年 probe 未启动。上一阶段源码已提交推送为 bf19e02；本阶段新增代码待独立验收。

固定证据包为 adaptive-short-equity-20261014-v1 的 sample/manifest.json。数据层先验证完整包哈希与派生语义，再核对已保存的发行人 PDF、source_archive.json、来源 URL、大小及固定 SHA-256。公告条款采用经过审阅的固定转录，绑定 PDF 内容哈希及页码说明；本阶段不新增 PDF 解析依赖，不自动推断未覆盖事项。

| 固定案例 | 登记/除权日 | 每股税前现金 | 每股转增 | 上市/派息日 |
| --- | --- | --- | --- | --- |
| 000625.SZ | 2019-07-25 / 2019-07-26 | 0.018 元 | 0 | 无新增股 / 2019-07-26 |
| 603078.SH | 2020-04-30 / 2020-05-06 | 0.1 元 | 0.3 股 | 2020-05-07 / 2020-05-06 |

长安原件 SHA 为 1e7ee0161d00b2079f3e8af9a1c39c7caae50a8759d04a80032d9aa37307ee50；江化微为 22960e102c231d4dd97730a28e813057cd87725b80469ac3f6e75040c824287d。来源分别为[长安公告](https://disc.static.szse.cn/disc/disk02/finalpage/2019-07-20/c346354d-108c-41b3-9be4-eedcf119edba.PDF)、[江化微公告](https://static.cninfo.com.cn/finalpage/2020-04-27/1207620809.PDF)。江化微公告说明本次转增来自股本溢价，不扣税；不能推广到所有送股或资本公积。

供应商 cash_div_tax 为税前每股金额，cash_div 为供应商标注的税后每股金额；以税前金额与发行人公告对照，NULL 不补零，送转拆分不由总比例强行推导。[官方字段说明](https://tushare.pro/document/2?doc_id=103)

## 纯模拟结算口径

投资者固定为境内自然人、普通流通 A 股、单一批次。买入 1,000 股，长安买入 2019-07-24、全卖 2019-07-29；江化微买入 2020-04-29、全卖 2020-05-07。仅使用机器合同列出的交易日；上市安排是公告日程代理，不是券商到账记录。

1. 每日记录 before_open、after_open、close。登记资格按登记日收市后剩余原股份确定，登记日开盘卖出不享有已卖部分权益，登记后新仓不获得该事件旧权益。买入当天不得卖出；交易日输入缺口保留未知。
2. 登记日收盘建立现金和股份应收。公告派息日在 close 把应收现金转入到账代理；该日开盘不释放此现金。公告上市日 before_open 将整数新增股份转为可卖日程代理，之前不能卖出。新增股份上市晚于原股份出售，义务仍保留。
3. 金额用 Decimal，按每批次人民币分 ROUND_HALF_UP；不按每股先舍入。股份非整数不舍入，不按 100 股整手向下截断，输出 fractional_shares_unresolved。
4. 仅支持一个自然月以内的原股份转让，累计卖出符合登记资格的原股份后按税前现金 20% 计税，累计金额舍入避免逐笔漂移。转增股份销售不重复计入原现金红利税基。超过此期限、未卖完或税种缺证保持未解决。
5. 税负与扣款分开。实际固定样本没有税款扣收日期，因此税额列为负债、tax_paid_proxy=0；测试中的显式扣款只在已计税且现金足够时处理。日期不足不自动扣款，不以税负已算出宣称已结清。

持有期按自然月，月末采用税务机关示例的对应日截断口径：1 月 28—31 日取得、2 月 28 日转让属于一个月。[持有期说明](https://shanghai.chinatax.gov.cn/zcfw/zcjd/201211/t400944.html)、[2015 年补税政策](https://www.chinatax.gov.cn/chinatax/n810341/n810765/n1465977/n1466017/c1967339/content.html)。本模块只模拟历史固定股东类型，不是税务建议或完整税务系统。

预期长安毛现金 1,800 分、税负 360 分；江化微毛现金 10,000 分、税负 2,000 分、转增 300 股。该诊断没有交易价格、买卖金额或账户收益，不输出 NAV、年化、回撤或费后策略评价；以后接入价格成交时须继续计入原费用合同。

## 接口、产物和停止

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-settlement-sample --audit-id adaptive-short-equity-settlement-20261014-v1 --equity-input outputs/adaptive_short_equity/adaptive-short-equity-20261014-v1/sample/manifest.json --no-progress
```

支持 --resume、--log-file、--progress/--no-progress，不提供股票、日期或参数搜索。data.equity_settlement_evidence 只读文件，strategies.adaptive_short_equity 定义最小类型，backtest.adaptive_short_equity 做纯计算，research.adaptive_short_equity_settlement 编排。CLI 不创建数据库或供应商客户端。

产物写 outputs/adaptive_short_equity_settlement/<audit_id>/；.work/sample 完成后原子发布为 sample。包含 request、逐案例 ledger、terms-comparison、coverage、data-gaps、summary、decision、resources、checkpoint 和完整 manifest。来源清单在 request.evidence.identity 中；合同在 request.contract 中。日志只允许位于该 ID 的 logs/。

累计预算 900 秒、进程树 RSS 2 GiB、产物 100 MiB、供应商调用 0 次；输入验证、读取、计算、复核和写出计入预算。复用现有监测与原子发布。每案例完成后登记哈希，恢复复核合同/代码/来源、完整案例及计算语义，保留累计资源；未登记案例复算一致后才登记。触限发布 .work/sample-stop.json，不延长预算、不允许重启已停止 ID。

完整停止报告退出码 0，结论仍为 input_limited；诊断链路是否完成单独记录 diagnostic_status。身份冲突退出 2、工程失败 1、人工中断 130。模拟状态为 simulated_complete 或 unresolved，实际 settlement_verified 始终 false；清单/公告缺证为 input_limited。

## 覆盖合同和下一步

覆盖按股票、窗口、事件类型、来源分别记录。已知现金分红/股本溢价转增不证明该窗口无配股、合并、拆并股、退市结算或其他事项。clear_records 恒为空，公告采集日期不流入历史信号、选股或开盘筛选。原 probe 与 precision_noise_v1 不变。

完成含义是两例的应收、数量、时间与税负可复核；实际登记、现金/股份到账、税款扣收、零碎股和其他公司行为仍需明确证据。根据本轮 data-gaps 规划下一阶段，不自动扩大供应商采集或启动四年研究。

返回 [V1 索引](README.md)。
