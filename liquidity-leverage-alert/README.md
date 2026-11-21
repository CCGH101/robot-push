# liquidity-leverage-alert — 流动性 / 杠杆 / 强平 / 价量异动预警器

常驻预警机器人（每 60 秒一轮），只监控 **BTC、ETH** 的 USDT 永续合约
（v2 范围，2026-11-21 Anthony 改版），四条轨道，触发即推 Telegram：

| 轨道 | 信号 | 数据 |
|---|---|---|
| 流动性 | **只看流动性墙**：单档挂单 ≥ $150万（BTC）/ $100万（ETH）且 ≥ 该侧 ±1% 深度的 20%，连续 2 轮出现 = 新墙；价格进入墙的 0.25% 内 = 价格逼近；墙缩到峰值 30% 以下连续 2 轮且价格未触及 = 撤墙（被价格吃掉的不报） | OKX 盘口 400 档逐档 |
| 杠杆 | 持仓量 15m/1h 激增或骤降（1h +7%/-6%）；**多空额对比**：精英（持仓额前 5%）多空持仓额的多头占比极端（≥52% / ≤43%）或 1h 移仓 ≥1.0 个百分点 / 4h ≥1.5 个百分点；预警里同时打印精英账户比（人）和主动买入额占比（量）做交叉比对 | OKX Rubik 精英持仓额比（CoinGlass 同口径）+ OI |
| 强平 | **真实强平单**：5m 强平总额（≥$500万警告 / ≥$1500万严重）、单笔大额强平（≥$100万）、15m 累计；组合信号「强平级联」= 15m 强平超严重线 1.5 倍 + 价格 15m 异动 + OI 15m 跌 ≥2.5% 三者共振 | OKX 实盘强平单接口（filled liquidation orders） |
| 价量 | 价格 5m/15m/1h 异动（1.2%/2.0%/3.5%）、已收盘 5m K 线放量 ≥3 倍（前 20 根均值）且伴随价格异动 | OKX 行情 / K 线 |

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

## 为什么是 OKX（2026-11-21 实测）

本机出口环境下 Binance 期货 API 返回 451、Bybit 全部 403，
都用不了；OKX 公开接口免 key 全通，且是唯一能拿到**真实强平单**
和**持仓额多空比**的可达源（CoinGlass 官方 API 要付费 key，
已实测；本机器人直接取 CoinGlass 所展示的同一条交易所序列）。
注意：强平数据只覆盖 OKX 一家所，是「OKX 强平强度」而非全市场总量，
推送文案里已注明来源，不要当全网爆仓额读。

## 去重与节奏

- 同币同类预警冷却：警告 45 分钟 / 严重 90 分钟 / 级联 120 分钟；
  冷却内严重度升级（警告→严重）满 10 分钟可再推一次。
  墙按币+侧分开计冷却（买墙和卖墙互不占用）。
- 一轮多条触发合并成一条消息发送（上限 8 条，按严重度排序）。
- 预热诚实：需要本地历史的规则（OI 变化、多空额移仓、1h 涨跌）在
  快照攒够前保持沉默——刚启动的第一轮只播种，不猜。
- 数据源中断自检：OKX 行情连续失败会计数，满 5 分钟给用户发一条
  中断通知、恢复后再发一条（2026-11-21 13:18–13:57 曾瞎跑 40 分钟
  而看门狗没察觉，教训产物）；数据源异常一律写日志不再静默吞掉。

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
- `src/sources.py` — OKX 抓取层（失败返回 None 并把真实异常写日志）
- `src/engine.py` — 纯函数规则引擎（强平/价量/OI/多空额），自检回放与实盘共用同一份代码
- `src/monitor.py` — 主循环：墙状态机 `WallTracker`、强平单去重入库
  （SQLite `data/store.db`：snapshots / liq_events / alerts_sent /
  fetch_log）、冷却判定、Telegram 合并推送、数据源中断/恢复通知
- `.env` — Telegram 凭据（与其他 robot-push 项目共用同一个机器人，
  chmod 600，不进 git）
