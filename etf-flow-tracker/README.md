# etf-flow-tracker — 机构资金跟踪器（纯跟踪，无跟单）

**范围（2026-11-18 用户改定）：取消全部跟单功能，只跟踪。**
原 2026-11-17 版为「加密 ETF 资金跟单器」（BTC Follow Score + 五档档位，均经回测）；
2026-11-18 用户决定取消评分/档位/操作语言，日报只报事实数据，并扩围加入
稳定币供应与美股背景（13F 曾短暂加入，同日因滞后过大移除）。回测报告保留在
`~/workspace/your_files/etf-flow-tracker-backtest-report.md`（历史档案，不再驱动日报）。

每天 09:30 CST 由 systemd timer 触发，向 Telegram `@nora492bot` 发送一条日报：

| 面板 | 内容 | 源 |
|---|---|---|
| BTC/ETH ETF | 昨日定版净流量、streak、7/30 日累计、近一年分位、主要基金、IBIT 30 日占比、数据源分歧/滞后警告 | Farside（21btc CSV + Almanack 定版 + BitGuard 交叉校验） |
| 稳定币供应 | 全 USD 稳定币总供应 Δ7/Δ30，USDT/USDC 各自 30 日变化 | DefiLlama `/stablecoins`（一请求带 prevDay/Week/Month） |
| 衍生品杠杆 | BTC/ETH 资金费率（当前/24h 均/7 日均+年化）、Binance 合约未平仓量 Δ7、季度基差年化 | OKX 公开 API（Binance fapi 本机 451、Bybit 403）+ Binance Vision metrics 归档 + Deribit |
| 期权情绪 | DVOL 指数 Δ7、25Δ 偏斜近似（0.9×put IV − 1.1×call IV，~30 天到期）、Put/Call 成交量比 | Deribit 公开 API |
| 现货需求代理 | Coinbase 溢价、韩国溢价（相对 Binance 现货，即时快照） | Coinbase Exchange / Upbit / Frankfurter 汇率 |
| 财库买盘 | Strategy 最新 8-K 购币表：本期购入量/金额/均价、累计持有 | SEC EDGAR（CIK 1050446，周频 8-K，滞后几天） |
| 美股背景 | SPY/QQQ/IWM 收盘与涨跌、BTC-QQQ 90 日/30 日相关性 | Yahoo chart API + Binance Vision |
| 宏观流动性 | 美联储净流动性 = WALCL − TGA − 隔夜逆回购，及近 4 周变化 | FRED fredgraph CSV（注意：项目 UA 会被该站无限挂起，必须用 curl 式 UA） |

美股面板的定位（2026-11-18 实测，2024-01→2026-11 日收益）：BTC-QQQ 相关性
全期 0.40、90 日 0.49、30 日 0.63，R²≈0.16；日频领先/滞后相关两方向均 ≈0
（股→币 -0.06，币→股 +0.00）。即美股是**同步**风险偏好背景，不是领先指标，
美股 ETF 流量本身又是价格的滞后反应，故只跟踪价格与相关性，不做流量估算、
不产生任何信号。

## 运行

```bash
python3 -m src.flow_daily                 # 今日日报（已发过会跳过，防重复）
python3 -m src.flow_daily --dry-run       # 只打印不发送（含实时刷新）
python3 -m src.flow_daily --force         # 强制重发今日
python3 -m src.flow_daily --preview       # 发送预览（不标记已发）
python3 tests/selfcheck.py                 # 跟踪数学自检（streak/累计/分位/相关性）
```

注：13F 季度持仓面板曾于 2026-11-18 短暂加入，同日因披露滞后过大被用户移除
（脚本与快照已移入回收站，30 天内可恢复）。

## 数据

- BTC：21btc.cc/etf/flows.csv（Farside 数据，含 2024-01-11 起全历史；空单元格 = 未报 ≠ 0）
  + bitcoinalmanack.com API 补定版（抓迟报，如 IBIT）+ BitGuard 快照交叉校验（只记日志，
  分歧 ≥$100M 时进日报警告）。
- ETH：种子为 Farside 全历史表转录的每日总计（583 天，总和与 Farside 累计行精确一致）；
  日增量来自 BitGuard 快照（insert-only），每基金拆分自 2026-11-16 起向前积累。
- SQLite：`data/store.db`（etf_flows_daily / etf_flow_totals / digests_sent /
  fetch_log；signals_log 为 v1/v2 跟单时代遗留表，v3 起不再写入）。

## 部署

```bash
bash systemd/install.sh    # 安装 oneshot service + 每日 09:30 timer (Persistent)
systemctl list-timers etf-flow-tracker.timer
```

`.env` 复用 market-calendar 的 Telegram 凭据（@nora492bot），chmod 600，不进 git。
