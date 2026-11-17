# Telegram 推送项目合集

本仓库根目录是 **polymarket-monitor** 本体，其余三个 Telegram 推送项目以子目录形式存放在一起，方便统一备份。四个项目共用同一个 Telegram 机器人推送，凭据各自放在项目目录的 `.env` 里（不进仓库，格式见根目录 `.env.example`）。

| 项目 | 位置 | 做什么 | 频率 |
|---|---|---|---|
| polymarket-monitor | 仓库根目录（`src/monitor.py`） | Polymarket 新市场 / 异动 / 放量推送 | 每 5 分钟轮询 |
| market-calendar | `market-calendar/` | 宏观事件 + 代币解锁日历日报（今日 + 未来 30 天） | 每日 08:00 (Asia/Shanghai) |
| etf-flow-tracker | `etf-flow-tracker/` | 美国现货 BTC/ETH ETF 资金流日报 + BTC 跟单评分 | 每日 09:30 (Asia/Shanghai) |
| first-shock-detector | `first-shock-detector/` | 市场异动「第一冲击」新闻归因告警（评分 ≥15 才推） | 每 5 分钟轮询 |

## 部署

每个项目目录下都有自己的 `systemd/install.sh`，在目标机器上进入对应目录运行即可安装定时服务（根目录项目在仓库根目录运行 `systemd/install.sh`）。运行前先在该目录建好 `.env`：

```
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

注：根目录 `src/monitor.py` 含 2026-11-17 的两个本地补丁（gzip 拉取 + 截断重试、Telegram 响应异常时按已送达处理），已随本次推送合入仓库。
