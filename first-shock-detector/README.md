# first-shock-detector — 首发冲击探测器（实时层）

「大盘异动消息归因」项目的实时层，2026-11-17 按用户确认**直接上线推送档**
（不走影子模式）。定位是回测定的版规格：只做**首发冲击**探测——
推送档（有效分 ≥15）即时 Telegram 告警；观察档（12–14.9）只入库不推送、
永不事后升档；长弧延续/缓和、水平型、分钟级谣言明确不管（设计边界）。

## 运行

```bash
python3 -m src.detector              # 常驻轮询（systemd 方式）
python3 -m src.detector --once       # 跑一轮退出
python3 -m src.detector --once --dry-run   # 跑一轮，推送只打印
python3 -m src.detector --test-push  # 发一条 🧪 上线测试样例消息
python3 tests/selfcheck.py           # 连通性实测 + 回放断言
```

## 部署

```bash
bash systemd/install.sh   # 安装并启动 first-shock-detector.service
systemctl status first-shock-detector.service
tail -f logs.txt
```

**VM 替换/重启后必须重跑 `bash systemd/install.sh`**：unit 里烘焙了本机
代理 + CA 环境变量（systemd 不继承交互 shell 的 env，没有代理本机连不上
Telegram/Nasdaq/Yahoo/Binance），install.sh 会用当前 shell 的 env 重新生成。

## 结构

- `src/config.py` — 全部规则常量：事件表（D4/σ）、财报名单+CIK、头条模板、
  D2 源分级、级联阈值、72h 冷却。规则对应冻结 v2 rubric，改规则须有回测依据。
- `src/scoring.py` — 纯函数打分引擎（定时数据 / 财报 / 头条模板 / FOMC 声明
  文本差异代理），自检与实盘共用同一份代码。
- `src/sources.py` — 抓取层（gzip + 3 次重试，沿用 polymarket-monitor 补丁
  模式；EDGAR 带声明 UA）。
- `src/detector.py` — 主循环：日历维护、发布后实际值回填打分、RSS/EDGAR
  轮询与自存档、财报打分、级联轨、Telegram 推送与去重。
- `data/store.db` — SQLite：news_items（前瞻自存档）/ events_scheduled /
  earnings_watch / alerts_sent / cascade_state / vix_daily / fetch_log。
- `.env` — Telegram 凭据（从 market-calendar 复制，chmod 600，不进 git）。

## 数据源（2026-11-17 实测全通）

Nasdaq 经济事件 API（actual/consensus 唯一实际值来源）、Nasdaq 财报 API
（eps + surprise%）、FairEconomy 周历（预期/前值补充，无 actual 字段）、
Fed calendar.json + Fed RSS、SEC 新闻稿 RSS、EDGAR submissions + 全文检索、
白宫 presidential-actions / news feeds、CNBC / MarketWatch / CoinDesk RSS、
Yahoo chart（VIX/SPX）、Binance Vision（BTC/ETH 1h K 线、24h ticker）。
