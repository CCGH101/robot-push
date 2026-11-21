# liquidity-leverage-alert — 流动性 / 杠杆 / 强平 / 价量异动预警器

常驻预警机器人（每 60 秒一轮），只监控 **BTC、ETH** 的 USDT 永续合约
（v2 范围，2026-11-21 Anthony 改版），四条轨道，触发即推 Telegram：

| 轨道 | 信号 | 数据 |
|---|---|---|
| 流动性 | **只看流动性墙**：单档挂单 ≥ $150万（BTC）/ $100万（ETH）且 ≥ 该侧 ±1% 深度的 20%，连续 2 轮出现 = 新墙；价格进入墙的 0.25% 内 = 价格逼近；墙缩到峰值 30% 以下连续 2 轮且价格未触及 = 撤墙（被价格吃掉的不报） | 盘口故障转移链：OKX 400 档逐档 → Deribit 100 档 → Hyperliquid 20 档（预警文案注明实际来源；换源时墙状态重置重测） |
| 杠杆 | 持仓量 15m/1h 激增或骤降（1h +7%/-6%）；**多空额对比**：精英（持仓额前 5%）多空持仓额的多头占比极端（≥52% / ≤43%）或 1h 移仓 ≥1.0 个百分点 / 4h ≥1.5 个百分点；预警里同时打印精英账户比（人）和主动买入额占比（量）做交叉比对 | OKX Rubik 精英持仓额比（CoinGlass 同口径）+ OI（OKX 单币 → Hyperliquid → Deribit；快照带来源标签，OI 只与同源历史比，绝不跨所混算） |
| 强平 | **真实强平单**：5m 强平总额（≥$500万警告 / ≥$1500万严重）、单笔大额强平（≥$100万）、15m 累计；组合信号「强平级联」= 15m 强平超严重线 1.5 倍 + 价格 15m 异动 + OI 15m 跌 ≥2.5% 三者共振 | OKX 实盘强平单接口（filled liquidation orders，单币小包） |
| 价量 | 价格 5m/15m/1h 异动（1.2%/2.0%/3.5%）、已收盘 5m K 线放量 ≥3 倍（前 20 根均值）且伴随价格异动 | 价格 = OKX 单币 ticker → Hyperliquid markPx → Deribit，三源中位数交叉比对（主源偏离中位数 >0.5% 时以中位数为准）；K 线 OKX → Hyperliquid |

全部阈值在 `src/config.py`，快照规则引擎 `src/engine.py` 是纯函数，
墙状态机在 `src/monitor.py` 的 `WallTracker`，
`tests/selfcheck.py` 用合成数据回放断言每条规则和墙的完整生命周期。

## v1 → v2 改了什么（2026-11-21）

- 监控范围 12 币 → 只 BTC、ETH。
- 流动性：价差/深度蒸发/深度失衡/跨所价差全部删除，只剩墙。
- 杠杆：资金费率、多空**账户**比删除（回测证据：账户比是重推机器、
  信号不超趋势基线；费率在 -18% 的一周里最高只到 0.016%，线是摆设），
  换成多空**额**（精英持仓额比）。该序列过去 5 天多头占比一直在
  45.3%–47.9%（精英盘是对冲盘、动得慢），所以极端/移仓线按它自己的
  分布校准（见 config.py 头注），不套币安的数——币安精英多头占比
  同期在 64%–66%，两所完全不是一个世界，交叉比对时只看方向不看齐平。

## 数据源 v3（2026-11-21 晚换源，Anthony：不稳定的不要）

v2 的死因：轮询依赖 OKX 两个**批量接口**（全部 SWAP 的 tickers /
open-interest，大包 ~36 KB），经本机 egress proxy 时响应被截断
（IncompleteRead / RemoteDisconnected）——2026-11-21 13:18–13:57
全瞎 40 分钟，14:52 起 30 分钟内批量 tickers 成功率只有约 30%
（logs.txt / store.db fetch_log 实锤）。同期单币小包接口一直正常。

换源实测（2026-11-21 ~15:30–15:45 CST，本机现行 proxy 环境，
每接口连测 5 次）：OKX 全部单币接口（ticker/OI/books/candles/
强平/Rubik/单币 instruments）5/5、~0.87–0.97 s；Hyperliquid
（l2Book/metaAndAssetCtxs/candleSnapshot）5/5；Deribit
（get_order_book depth=100 / book summary）5/5（ticker 4/5，
不用——盘口响应自带价格与 OI）；Coinbase / Kraken 5/5 但只有
现货、无 OI，不进永续链；Bitget 5/5、Gate 5/5（最慢 ~1.5 s）
列为备用未接线；**aws.okx.com 0/5 直接淘汰**；Binance fapi
复测仍 451、Bybit 仍 403，确认淘汰。OKX 批量接口在本轮窗口
偶然 5/5，但结合生产日志的 ~30% 成功率，按「不稳定的不要」
**彻底删除**（连 bulk instruments 名单一起删，ctVal 改单币查）。

新链（每轮、每币种，首成功者胜，切换必记日志）：
价格 OKX 单币 → Hyperliquid → Deribit（多源中位数交叉比对）；
盘口 OKX → Deribit → Hyperliquid（单位在 sources.py 内统一成
(price, USD)：OKX 张数×ctVal、Deribit 金额本身即 USD、
Hyperliquid 币量×价格）；OI OKX 单币 oiUsd → Hyperliquid
openInterest×markPx → Deribit open_interest（USD），快照带
oi_src 标签、只与同源历史比较；K 线量能 OKX → Hyperliquid。
强平与精英多空额没有免费等价源，保留 OKX 单币小包（实测 5/5），
与价格链解耦，单独失败只降级自己那一轨。
注意：强平数据只覆盖 OKX 一家所，是「OKX 强平强度」而非全市场总量，
推送文案里已注明来源，不要当全网爆仓额读。

## 去重与节奏

- 同币同类预警冷却：警告 45 分钟 / 严重 90 分钟 / 级联 120 分钟；
  冷却内严重度升级（警告→严重）满 10 分钟可再推一次。
  墙按币+侧分开计冷却（买墙和卖墙互不占用）。
- 一轮多条触发合并成一条消息发送（上限 8 条，按严重度排序）。
- 预热诚实：需要本地历史的规则（OI 变化、多空额移仓、1h 涨跌）在
  快照攒够前保持沉默——刚启动的第一轮只播种，不猜。
- 数据源中断自检：三个价格源全断才算中断（v3 口径），连续失败
  计数，满 5 分钟给用户发一条中断通知、恢复后再发一条
  （2026-11-21 13:18–13:57 曾瞎跑 40 分钟而看门狗没察觉，
  教训产物）；任一链切换到备用源、价格交叉比对偏离 >0.2%、
  盘口换源导致墙重置，都写日志；数据源异常一律写日志不静默吞掉。

## 运行

```bash
python3 -m src.monitor                  # 常驻轮询（systemd 方式）
python3 -m src.monitor --once --dry-run # 跑一轮，推送只打印
python3 -m src.monitor --status         # 打印当前 BTC/ETH 快照表，不推送
python3 -m src.monitor --test-push      # 发一条样例消息验通道
python3 tests/selfcheck.py              # 实测数据源 + 合成回放断言
```

## 部署

```bash
bash systemd/install.sh   # 安装并启动 liquidity-leverage-alert.service
systemctl status liquidity-leverage-alert.service
tail -f logs.txt
```

或用 robot-push 根目录的 `bash deploy.sh liquidity-leverage-alert`
同步代码后重启服务。VM 替换/重启后重跑 `bash systemd/install.sh`
（unit 需烘焙本机代理 + CA 环境变量），或跑 `ensure_daemons.sh`——
本项目已列入它的常驻保活名单（watchdog 每 5 分钟查 logs.txt
新鲜度，停更 >600s 重启）。

## 结构

- `src/config.py` — 币种范围与全部阈值常量（含校准依据头注）
- `src/sources.py` — 多源抓取层 v3：OKX 单币小包 + Hyperliquid +
  Deribit，盘口/OI 在此统一成 (price, USD) / USD 口径，含价格
  中位数交叉比对 `resolve_price`（失败返回 None 并把真实异常写日志）
- `src/engine.py` — 纯函数规则引擎（强平/价量/OI/多空额），自检回放与实盘共用同一份代码
- `src/monitor.py` — 主循环：墙状态机 `WallTracker`、强平单去重入库
  （SQLite `data/store.db`：snapshots / liq_events / alerts_sent /
  fetch_log）、冷却判定、Telegram 合并推送、数据源中断/恢复通知
- `.env` — Telegram 凭据（与其他 robot-push 项目共用同一个机器人，
  chmod 600，不进 git）
