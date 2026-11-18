# 机器人推送项目合集

本仓库根目录是 **polymarket-monitor** 本体，其余项目以子目录形式存放在一起，方便统一备份。其中五个是 Telegram 推送项目，共用同一个 Telegram 机器人推送，凭据各自放在项目目录的 `.env` 里（不进仓库，格式见根目录 `.env.example`）；`global-deal-hunter` 是 Muse Space 情报看板（不走 Telegram），在本仓库存规格、数据导出与静态快照备份。

| 项目 | 位置 | 做什么 | 频率 |
|---|---|---|---|
| polymarket-monitor | 仓库根目录（`src/monitor.py`） | Polymarket 新市场 / 异动 / 放量推送 | 每 5 分钟轮询 |
| market-calendar | `market-calendar/` | 宏观事件 + 代币解锁日历日报（今日 + 未来 30 天） | 每日 08:00 (Asia/Shanghai) |
| etf-flow-tracker | `etf-flow-tracker/` | 机构资金跟踪日报（纯跟踪无跟单）：加密 ETF 流量 + 稳定币 + 衍生品杠杆 + 期权 + Coinbase/韩国溢价 + Strategy 8-K 买盘 + 美股背景 + 美联储净流动性 | 每日 09:30 (Asia/Shanghai) |
| first-shock-detector | `first-shock-detector/` | 市场异动「第一冲击」新闻归因告警（评分 ≥15 才推） | 每 5 分钟轮询 |
| breaking-alert | `breaking-alert/` | 重大突发事件预警：多家独立媒体短时间内集中报道同一事件才推送（单源永不推） | 每 60 秒轮询 |
| global-deal-hunter | `global-deal-hunter/` | GLOBAL DEAL HUNTER 全球羊毛情报中心：AI / Crypto / U 卡 / 海外银行 / VPS / 软件优惠自动采集、验证、分类（实时运行体是 Muse Space，本目录存规格 + 数据 + 快照） | 每 2 小时自动采集 |

## 部署

每个项目目录下都有自己的 `systemd/install.sh`，在目标机器上进入对应目录运行即可安装定时服务（根目录项目在仓库根目录运行 `systemd/install.sh`）。运行前先在该目录建好 `.env`：

```
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

注：根目录 `src/monitor.py` 含 2026-11-17 的两个本地补丁（gzip 拉取 + 截断重试、Telegram 响应异常时按已送达处理），已随本次推送合入仓库。
