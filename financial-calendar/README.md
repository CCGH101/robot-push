# financial-calendar — 金融事件日历 TG 每日播报

每天自动更新一次「未来 30 日重要金融事件日历」，通过 Telegram 机器人
`@nora492bot` 推送给用户。与本仓库其他推送项目共用同一个机器人。

## 口径

- 只保留能影响市场的重要事件：央行决议（美联储/欧央行/英央行/日央行等）、
  PCE/CPI、非农、GDP、中国 PMI/CPI/经济数据、OPEC+、美国零售销售/PPI。
  次要数据（JOLTS、ADP、ISM、普通财报）不进。
- 每条带：北京时间日期时间、市场预期、前值。没有可靠一致预期的不编数，
  只给前值并注明「暂无一致预期」；发布前约 5 天补最新一致预期/定价概率。
- 滚动 30 日窗口：剔除已过事件，补入新进入窗口的重要事件。

## 运行方式

本项目不是常驻服务，由 Muse 定时任务驱动（`financial-calendar-daily-tg`，
每天约 08:32 北京时间）：

1. 检索核对各事件最新预期，更新 `BASELINE.md`（事件清单与预期基线）；
2. 生成当日播报稿 `message.txt`；
3. 用 `send_tg.py` 推送到 Telegram，并回主聊天报告 message_id 与主要变化。

手动推送一版：

```bash
python3 send_tg.py message.txt
```

## 凭据

`send_tg.py` 先读本目录 `.env`（格式见 `.env.example`），没有则回退到本机
`~/workspace/crypto-price-monitor/.env`（几个 TG 项目共用同一机器人凭据）。
凭据永不进 git（见 `.gitignore`）。

## 文件

- `send_tg.py` — Telegram 发送脚本（自动按 3900 字分片，纯文本）
- `BASELINE.md` — 事件清单 + 预期基线，每日更新时覆盖
- `message.txt` — 最近一版播报稿样本
