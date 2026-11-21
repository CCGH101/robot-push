# 机器人推送项目合集

本仓库 9 个项目全部以子目录形式存放在一起，方便统一备份，根目录只放合集说明和一键部署脚本 `deploy.sh`。共 9 个项目：前 8 个是 Telegram 推送项目，共用同一个 Telegram 机器人推送，凭据各自放在项目目录的 `.env` 里（不进仓库，格式见根目录 `.env.example`）；`global-deal-hunter` 和 `web3-radar` 各另有一个同名 Muse Space 网页看板，是独立通道——本仓库存的是它们的 Telegram 机器人版纯代码（不存数据、不存快照，拉下来配 `.env` 即可运行）。第 9 个 `github-radar` 不同：它本身就是 Muse Space 网页看板，本仓库存的是它的看板源码备份（不含数据库与构建产物），暂无 Telegram 机器人版。

| 项目 | 位置 | 做什么 | 频率 |
|---|---|---|---|
| polymarket-monitor | `polymarket-monitor/` | Polymarket 新市场 / 异动 / 放量推送 | 每 5 分钟轮询 |
| polymarket-smart-money | `polymarket-smart-money/` | Polymarket 聪明钱追踪：周/月 PnL 榜钱包自动分类（剔除高频/做市噪音）后盯大额买入/卖出/持续买入/多人共识（≥3 钱包 1h 同买同一结果），🆕新开仓标记，单笔信号限 5%–95% 价格带；`--profile <用户名\|地址>` 出单人档案，`--add-watch` 加 ⭐自选盯人；日报 08:30（月榜 Top 10 + 24h 共识） | 每 2 分钟轮询 |
| market-calendar | `market-calendar/` | 宏观事件 + 代币解锁日历日报（今日 + 未来 30 天） | 每日 08:00 (Asia/Shanghai) |
| etf-flow-tracker | `etf-flow-tracker/` | 机构资金跟踪日报（纯跟踪无跟单）：加密 ETF 流量 + 稳定币 + 衍生品杠杆 + 期权 + Coinbase/韩国溢价 + Strategy 8-K 买盘 + 美股背景 + 美联储净流动性 | 每日 09:30 (Asia/Shanghai) |
| liquidity-leverage-alert | `liquidity-leverage-alert/` | 流动性/杠杆/强平/价量异动预警（实时层）：OKX 永续盘口深度/价差、资金费率、持仓量、多空比 + OKX 实盘强平单（5m/15m 窗口 + 级联组合信号）+ 价量异动，12 个主流币分档阈值，触发即推 | 每 60 秒轮询 |
| breaking-alert | `breaking-alert/` | 重大突发事件预警：多家独立媒体短时间内集中报道同一事件才推送（单源永不推） | 每 60 秒轮询 |
| web3-radar | `web3-radar/` | Web3 空投项目发现雷达 Telegram 机器人：抓 DeFiLlama 全量协议（约 9,076 个），按未发币 + TVL≥$1M 筛空投候选，并排除 CEX / 跨链桥 / 已发行包装资产（WBTC/USDT0/USDD）/ 质押包装，透明潜力分（TVL 规模 + 7 日增速 + 审计 + 资料完整度）+ 融资评估（2026-11-19 加，RootData：累计融资额 / 投资方含领投与顶级机构标记 / 轮次 / 估值 → 融资分 S–D 级，综合分 = 潜力×0.7 + 融资×0.3，查不到不扣分；缓存 7 天、每轮≤25 查、新项目优先）排序（2026-11-19 实测候选 431 个）；只有新项目才即时推（🆕 新收录 / 📈 新入榜，每轮最多 8 个，带融资行），项目列表每天 08:30 汇总日报（Top 20 + 候选总数 + 24h 新发现，每条带融资额/评级）；首次运行只播种不刷屏，看过的项目永不重复即时推 | 每 2 小时轮询（00/02/…/22 点 :30），日报 08:30 (Asia/Shanghai) |
| github-radar | `github-radar/` | GitHub 有意思项目发现雷达（Muse Space 网页看板源码）：服务端用 GitHub Search API 的 5 个透镜（新星涌现 / 热门活跃 / AI·LLM / 开发者工具 / 好玩创意）每轮抓约 120 个真实仓库，按雷达分（Star 量级 + 新鲜度 + 活跃度）排序；项目简介统一中文（自带中文的原样输出，纯英文的扫描时服务端翻译存库，页面只显示中文）；卡片带 GitHub 直达按钮，支持透镜切换 / 中文搜索 / 收藏；无凭据（只用 GitHub 公开 API） | 每日早上自动刷新 + 手动重新扫描 (Asia/Shanghai) |
| global-deal-hunter | `global-deal-hunter/` | 羊毛监控 Telegram 机器人（2026-11-19 删旧重写 + 同日扩容，2026-11-20 砍数字软件类，入口 `src/monitor.py`）：只监控两类，共 20 源 — Crypto 羊毛（Airdrops.io / Airdrop Alert 的 RSS+列表、FreeCoins24）/ VPS（LowEndBox / LowEndTalk Offers+共享 / LowEndSpirit / VPSGO / HostingDiscussion），另 9 个综合源（DealNews / DansDeals / NodeSeek / V2EX / OzBargain / HotUKDeals / Slickdeals / XDA / 9to5Google）按标题关键词严格门控接入；**推送第一原则是不能遗漏：是羊毛全推，无评分门槛/条数上限，本轮全推 + 未推成功下轮补发（7 天内）+ 新源首发推新鲜条目**，只拦 checker/评测/教程/recap 与求购二手帖；**推送只带中文简述+中文简介+链接（硬门槛）：专名拼中文简述，译不出的描述性标题暂扣重试，绝不推英文；简介来自源描述翻译，空投列表用动作词表离线拼中文简介** | 每 2 小时轮询（01/03/…/23 点） |

## 部署

一键部署（推荐）：在仓库根目录运行 `bash deploy.sh`，它会把每个子目录同步到各项目 systemd 模板写死的 `~/workspace/<项目名>/`，再逐个调用项目自己的 `systemd/install.sh` 安装服务；也可以 `bash deploy.sh <项目名>` 只部署指定项目，或先加 `--dry-run` 看计划、`--list` 看可部署清单。`github-radar` 没有 systemd 安装脚本，会被自动跳过。

手动部署：每个项目目录下都有自己的 `systemd/install.sh`，把子目录拷到 `~/workspace/<项目名>/` 后在该目录运行即可。无论哪种方式，运行前先在部署目录建好 `.env`：

```
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

共享小工具只存一份在 `shared/common.py`，部署时由 `deploy.sh` 自动复制进各项目 `src/`（本地自检前先跑 `python3 tools/sync_shared.py`）。

注：`polymarket-monitor/src/monitor.py` 含 2026-11-17 的两个本地补丁（gzip 拉取 + 截断重试、Telegram 响应异常时按已送达处理），已随本次推送合入仓库。

## 防掉（2026-11-19 加）

三层，按故障类型分工：

1. **进程崩溃**：常驻型 `Restart=always` + `StartLimitIntervalSec=0`
   （旧设置 Burst=10/300s 会在崩溃循环 10 次后永久放弃，已去掉上限）；
   定时型 oneshot 加 `Restart=on-failure` + `RestartSec=180`，一小时内
   最多启动 4 次（StartLimitBurst=4），失败不再直接丢掉当天/当轮。
2. **进程假死**（活着但不轮询了，Restart 管不了）：常驻型各配一个
   `<项目>-watchdog.timer`，每 5 分钟跑 `systemd/watchdog.sh` 检查
   logs.txt 新鲜度——breaking-alert 停更 >360s、polymarket 等常驻项目
   停更 >1200s 就 restart；服务不在跑则 start。动作记在项目目录的
   watchdog.log。
3. **VM 替换把 /etc 里的单元全清掉**（2026-11-19 实际发生过，17:56 后
   集体掉线）：根目录 `ensure.sh` 幂等巡检修复（缺单元重装、停掉的
   拉起、.env 缺失报 FAILED），由 Muse 定时任务 `robot-push-ensure`
   每 30 分钟调用一次；全部 OK 时不打扰用户，有修复/失败才汇报。
   手动跑也安全：`bash ~/workspace/robot-push/ensure.sh`。

另外两个日报项目加了同日补跑触发（去重保证不会重复推送）：
market-calendar 08:00 主触发 + 09:45 补跑，etf-flow-tracker
09:30 主触发 + 11:15 补跑；2 小时一轮的 web3-radar /
global-deal-hunter 不加补跑，下一轮本身就是补跑。

## 沙盒版（2026-11-20 加）

无 systemd 的持久 Linux 盒子（如 Altare Sandbox）用 `sandbox/` 那套：
`bash sandbox/deploy_sandbox.sh` 一键部署（同步 shared、装 .env、起
进程），`sandbox/sandbox_ctl.py` 管进程——常驻型用重启包装代替
Restart=always，定时型用内置 CST 调度器复刻 systemd timer 的全部
时点（含 09:45 / 11:15 补跑），详见 `sandbox/README.md`。本地现成
副本在 `~/workspace/robot-push-sandbox/`（含真实 .env，只存本地，
绝不进 GitHub）。同一项目不要在两台机器同时跑，会重复推送。
