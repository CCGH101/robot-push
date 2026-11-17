# etf-flow-tracker — 加密 ETF 资金跟单器

**范围（用户 2026-11-17 确认）：只做加密现货 ETF、先回测、每天一次日报、稳健跟单。**
每天 09:30 CST 由 systemd timer 触发，向 Telegram `@nora492bot` 发送一条日报：
BTC（昨日定版流量、主要基金、7/30 日累计、streak、Follow Score 五档 + 回测依据）+
ETH（只报数据 — 方向性信号回测无边际，不给档位）。不盘中推送、不自动下单（只读）。

信号只上线回测存活项（极端流出、流入 streak≥5、IBIT 领跌、轮动中和、累计 regime、
双确认防守），详见回测报告 `~/workspace/your_files/etf-flow-tracker-backtest-report.md`。

## 运行

```bash
python3 -m src.flow_daily                 # 今日日报（已发过会跳过，防重复）
python3 -m src.flow_daily --dry-run       # 只打印不发送（含实时刷新）
python3 -m src.flow_daily --force         # 强制重发今日
python3 -m src.flow_daily --preview       # 发送预览（不标记已发）
python3 tests/selfcheck.py                # 信号数学自检（夹具数据）
python3 backtest/fetch_seed.py            # 重建种子库（21btc + Farside ETH 转录 + Binance 价格）
python3 backtest/backtest.py              # 复跑回测 -> backtest/backtest_result.json
```

## 数据

- BTC：21btc.cc/etf/flows.csv（Farside 数据，含 2024-01-11 起全历史；空单元格 = 未报 ≠ 0）
  + bitcoinalmanack.com API 补定版（抓迟报，如 IBIT）+ BitGuard 快照交叉校验（只记日志）。
- ETH：种子为 Farside 全历史表转录的每日总计（data/eth_totals_farside.csv，583 天，
  总和与 Farside 累计行 11,543.8M 精确一致）；日增量来自 BitGuard 快照（insert-only，
  不覆盖种子），每基金拆分自 2026-11-16 起向前积累。ETH 每基金全历史无免费机器可读源
  （Farside 直连被 Cloudflare 挡、SoSoValue/CoinGlass 需 Key），已明确降级、不编造。
- SQLite：`data/store.db`（etf_flows_daily / etf_flow_totals / signals_log /
  digests_sent / fetch_log），首次运行从 `data/seed.db` 灌入。digests_sent 按日期去重。

## 部署

```bash
bash systemd/install.sh    # 安装 oneshot service + 每日 09:30 timer (Persistent)
systemctl list-timers etf-flow-tracker.timer
journalctl -u etf-flow-tracker.service   # 或看 logs.txt
```

`.env` 复用 market-calendar 的 Telegram 凭据（@nora492bot），chmod 600，不进 git。
