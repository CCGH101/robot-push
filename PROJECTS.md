# 机器人推送项目合集

本仓库现保留 3 个 Telegram 推送项目，全部以子目录形式存放在一起，方便统一备份，根目录只放合集说明和一键部署脚本 `deploy.sh`。三个项目共用同一个 Telegram 机器人推送，凭据各自放在项目目录的 `.env` 里（不进仓库，格式见根目录 `.env.example`）。

> 2026-11-22 精简：原合集中的 polymarket-smart-money、market-calendar、etf-flow-tracker、liquidity-leverage-alert、web3-radar、global-deal-hunter、github-radar 已删除，本仓库不再包含这些项目。

| 项目 | 位置 | 做什么 | 频率 |
|---|---|---|---|
| polymarket-monitor | `polymarket-monitor/` | Polymarket 新市场 / 异动 / 放量推送 | 每 5 分钟轮询 |
| breaking-alert | `breaking-alert/` | 重大突发事件预警：多家独立媒体短时间内集中报道同一事件才推送（单源永不推） | 每 60 秒轮询 |
| crypto-anomaly-monitor | `crypto-anomaly-monitor/` | 加密货币实时异动：价格 / 成交量 / 爆仓三类提醒，TG 菜单增删监测币种（默认 BTC） | OKX 永续 WebSocket 秒级 |

## 部署

一键部署（推荐）：在仓库根目录运行 `bash deploy.sh`，它会把每个子目录同步到各项目 systemd 模板写死的 `~/workspace/<项目名>/`，再逐个调用项目自己的 `systemd/install.sh` 安装服务；也可以 `bash deploy.sh <项目名>` 只部署指定项目，或先加 `--dry-run` 看计划、`--list` 看可部署清单。

手动部署：每个项目目录下都有自己的 `systemd/install.sh`，把子目录拷到 `~/workspace/<项目名>/` 后在该目录运行即可。无论哪种方式，运行前先在部署目录建好 `.env`：

```
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

共享小工具只存一份在 `shared/common.py`，部署时由 `deploy.sh` 自动复制进各项目 `src/`（本地自检前先跑 `python3 tools/sync_shared.py`）。

注：`polymarket-monitor/src/monitor.py` 含 2026-11-17 的两个本地补丁（gzip 拉取 + 截断重试、Telegram 响应异常时按已送达处理），已随推送合入仓库。

## 防掉

三层，按故障类型分工：

1. **进程崩溃**：常驻型 `Restart=always` + `StartLimitIntervalSec=0`（旧设置 Burst=10/300s 会在崩溃循环 10 次后永久放弃，已去掉上限）。
2. **进程假死**（活着但不轮询了，Restart 管不了）：各配一个 `<项目>-watchdog.timer`，每 5 分钟跑 `systemd/watchdog.sh` 检查 logs.txt 新鲜度——breaking-alert 停更 >360s、polymarket-monitor 停更 >1200s 就 restart；服务不在跑则 start。动作记在项目目录的 watchdog.log。
3. **VM 替换把 /etc 里的单元全清掉**：根目录 `ensure.sh` 幂等巡检修复（缺单元重装、停掉的拉起、.env 缺失报 FAILED），可由 Muse 定时任务 `robot-push-ensure` 每 30 分钟调用一次；全部 OK 时不打扰用户，有修复/失败才汇报。手动跑也安全：`bash ~/workspace/robot-push/ensure.sh`。

## 沙盒版

无 systemd 的持久 Linux 盒子（如 Altare Sandbox）用 `sandbox/` 那套：`bash sandbox/deploy_sandbox.sh` 一键部署（同步 shared、装 .env、起进程），`sandbox/sandbox_ctl.py` 管进程，详见 `sandbox/README.md`。同一项目不要在两台机器同时跑，会重复推送。
