# Polymarket 监控（polymarket-monitor）

盯 Polymarket 的三类信号，推送到 Telegram `@nora492bot`（与 RSS 新闻预警同一个机器人）：

1. **突发异动（即时推）**：概率大动或成交量异动的市场
2. **新开市场（即时推）**：突发事件后新上的非周期性市场
3. **每日热门（每天 08:00）**：24h 成交量 Top 10 + 「今日定局」栏

## 推送规则（2026-11-16 与 Thomas 定）

- 即时推只推**还没定局**的盘：现价须在 5%–95% 之间。快定死的盘涨跌是结算机制（到期收敛到 0/100），不是新闻信号。
- 当天到期盘、天气盘、周期性 Up or Down 盘不进即时推；其中成交量大的到期事件进每日汇总的「今日定局」栏（事件 24h 量 ≥ $250k、到期窗口 -12h..+36h）。
- **体育类不推（2026-12-15 新增）**：官方分类标签 `sports` 及其子标签（`nba`、`nfl`、`soccer`、`tennis`、`esports`、`games` 等，大小写不敏感）命中的事件，即时推、新开市场、每日热门、今日定局四处全部排除——冠军盘、赛季盘也算，不只是单场。
- 概率异动：24h 量 ≥ $20k 且（1 天涨跌 ≥ 10 点 或 1 小时涨跌 ≥ 3 点）。
- 成交量异动：24h 量 ≥ $100k、价格还没大动的，取前 3 — 量先行往往是新闻刚出来。
- 去重（2026-12-15 改，重复事件短时间不推、变动到上次 1.5 倍可推）：三层冷却——同一市场 12 小时（成交量异动 24 小时）；同一事件 12 小时（任一子盘推过，整个事件静默，如 BTC 跌到 3 万/3.5 万/4 万是同一事件的不同子盘）；近重复家族 6 小时（slug 只差日期/数字的系列变体互相静默，如停火到 12-15 与到 12-18）。窗口内重复推的唯一条件是 1.5 倍突破：概率异动的变动幅度（|1天|、|1小时| 涨跌取大者）达到上次推送时的 1.5 倍，且同一市场价格又新动了 ≥3 点；成交量异动的 24h 量达到上次的 1.5 倍。每次突破后基准抬高，下一次要再涨 1.5 倍。窗口过期后恢复正常。同一轮扫描内每事件/家族只取最强一条，一条消息最多打包 6 条概率异动 + 2 条量异动 + 2 条新开。
- 每日汇总：08:00 CST，热门按事件 24h 量排序、去掉体育和娱乐类。
- **娱乐/文化类不推（2026-11-20 新增）**：官方分类标签 `pop-culture`（Culture/文化）及其子标签（`celebrities`、`movies`、`tv`、`music`、`awards`、`oscars`、`gaming`、`video-games`、`youtube`、`twitch`、`streamer`、`live-streams`、`box-office`、`entertainment`）命中的事件，即时推、新开市场、每日热门、今日定局四处全部排除。

## 数据源

Gamma API `https://gamma-api.polymarket.com`（官方、免 key），每 5 分钟扫按 24h 量排序的前 200 个事件。带 `locale=zh` 取官方中文标题/问题/结果（是/否），链接指向 /zh/ 站点。注意：标签过滤必须按 tag slug（games/weather/...），label 会随语言本地化。纯 Python 标准库，无第三方依赖。

## 运行

本项目位于仓库的 `polymarket-monitor/` 子目录，以下命令都在该目录内运行；
也可以在仓库根目录用 `bash deploy.sh polymarket-monitor` 一键部署。

```bash
cd polymarket-monitor                     # 从仓库根目录出发时
python3 -m src.monitor --once --dry-run   # 单次扫描，只打印不发送
python3 -m src.monitor --once             # 单次扫描并真实发送
bash systemd/install.sh                   # 装成 systemd 服务（开机自启+崩溃重启）
```

凭据在 `.env`（`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`，权限 600，不进 git）。状态在 `data/state.json`（不进 git）。
