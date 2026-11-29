# crypto-anomaly-monitor

加密货币实时异动监控，只做三类提醒，触发即推 Telegram（共用合集机器人 @nora492bot）：

| 类型 | 规则（默认阈值，TG 里可改） |
|---|---|
| 价格异动 | 1 分钟 ≥0.6% / 5 分钟 ≥1.2% / 15 分钟 ≥2.0%，每 3 秒评估，触发后同币同类冷却 15 分钟 |
| 成交量异动 | 本分钟成交额 ≥ 近 60 根已收盘 1 分钟 K 线成交额中位数的 3 倍；同一币种 5 分钟内不重复推 |
| 爆仓提醒 | 单笔 ≥$50 万立即推（冷却 5 分钟）；5 分钟累计 ≥$200 万推「爆仓潮」并拆多空（冷却 10 分钟） |

数据源：OKX USDT 永续 WebSocket（`wss://ws.okx.com:443`，tickers + candle1m + liquidation-orders）。
选 OKX 的原因：本机出口访问 Binance 返回 451、Bybit 返回 403（地域限制），OKX 实测连通。
连接需要能访问外网的代理环境时，systemd 模板会由 install.sh 注入当前 shell 的代理变量。

## 管理方式（Telegram 菜单）

本服务是合集里唯一轮询机器人 getUpdates 的项目（其余项目只发送）：

- `/menu` 打开按钮菜单：监测列表 / 实时状态 / 添加币种 / 删除币种 / 提醒开关 / 阈值设置
- `/add ETH`、`/del ETH` 增删监测币种（OKX 有永续合约才加得上），默认只监测 BTC
- `/set price5 1.5`、`/set vol 3`、`/set liq5 2000000` 改阈值
- 配置持久化在 `config.json`，改完即时生效不用重启

## 部署

```bash
# 在 ~/workspace/crypto-anomaly-monitor/ 下：
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
# 建 .env（格式见根目录 .env.example）：TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
bash systemd/install.sh
```

防掉与合集一致：systemd `Restart=always` + watchdog timer（logs.txt 停更 >360 秒重启）+ 根目录 ensure 巡检。
注意：同一机器人不要在两台机器同时跑本服务，getUpdates 会互相抢消息。
