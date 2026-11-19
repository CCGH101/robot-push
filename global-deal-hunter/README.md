# GLOBAL DEAL HUNTER | 全球羊毛情报中心（Telegram 机器人版）

全球羊毛的第 6 个机器人，和本仓库其他项目一样接入 Telegram `@nora492bot` 推送。
**仓库里只存代码，不存优惠数据、不存快照** —— 拉下来配好 `.env` 就能直接用，
数据在本地 SQLite 里自己长出来。

同名的 Muse Space 看板是另一个独立通道（AI 采集的网页版），两者互不依赖。

## 它做什么

每 2 小时轮询 25 个已验证可用的优惠信息源（21 个 RSS + 2 个 JSON
+ 2 个网页列表源），按 7 大类自动分类、粗估价值、去重：

- **高价值**（估值 ≥ $100，或 AI/Crypto/VPS/软件/银行类的免费机会，或大折扣）
  → 本轮结束时合并成一条即时推送
- **其余新优惠** → 每天 09:00（CST）汇总成一条「全球羊毛日报」
- **类别纪律（2026-11-19 审计后加）**：即时推只限六大预定类别
  （AI / Crypto / U卡 / 银行 / VPS / 软件），综合优惠退出即时推、
  在日报里最多占 5/20，日报先按类别配额选重点类再补综合类；
  估值与折扣只从标题取数（摘要里的尺寸/型号/其他商品价格曾把
  自行车架估成 $95,932，并让综合类靠假估值占了九成推送）。
  存量数据在规则变更后用 `python3 -m src.hunter --rescore` 按
  标题重算一遍
- **推送标题先译成中文**：英/德标题在推送前用本地离线模型（Argos
  OPUS-MT + CTranslate2）译成中文，原题附在译文下面供核对价格/型号；
  只译真正要推的标题（即时推 ≤8 条 + 日报 ≤20 条），译文缓存在
  SQLite 的 `title_zh` 列、每条只译一次。为什么不用在线翻译接口：
  免费接口（MyMemory / Google）按出口 IP 限流，本机共享出口已被
  限到 429；本地模型无配额、无需凭据。中文源和 Epic 游戏名不译。
  翻译是尽力而为——模型没装好或某条译文不合格（无中文/含样板
  幻觉）就推原题，绝不阻塞推送。日报有 3800 字预算：超长时先
  截断标题，再从最低分条目起逐条去掉「原：」行
- 首次运行只播种不推送（把现有条目标记为已见），不会一上来刷屏；
  后来新增的源也会先单独播种一轮，不会用它的首页刷屏
- 社区源（OzBargain / HotUKDeals 等用户发帖站）在推送里标注「(社区帖)」，
  和编辑精选源区分；价值是从原帖文本粗估的，带 `~` 号，不是官方核实价
- 求购 / 出售 / 二手 / 抽奖 / 提问类帖子不是优惠：社区源直接过滤，
  精选源降权（借鉴 PerkRadar 的信号评分思路）
- 链接入库前规范化（去 utm/ref 等跟踪参数）再去重，并校验链接域名
  属于该源，防止跨源乱链和同款优惠带不同参数重复推
- 某个源连续失败 ≥2 轮会在日报末尾点名（⚠️ 源健康），不用翻日志；
  源返回 0 条也算异常。Epic 只收「正在免费」的游戏，自带真实截止时间
- 限流退避：源返回 429/503 时按它给的 Retry-After 办事——≤20 秒当场
  等，大的就把该源暂停到点（最多采信 6 小时，没给时间默认停 10 分钟）；
  非限流的连续失败满 3 轮也自动暂停 2.5 小时，不反复撞墙

## 信息源（2026-11-19 逐个实测可用）

| 源 | 地区 | 类型 |
|---|---|---|
| DealNews (Editors' Choice) | US | 编辑精选 |
| DansDeals | US | 编辑精选（信用卡/积分/银行多） |
| LowEndBox | 全球 | VPS |
| LowEndTalk Offers | 全球 | VPS |
| OzBargain | AU | 社区 |
| HotUKDeals | UK | 社区 |
| mydealz | DE | 社区 |
| Hip2Save | US | 社区/零售 |
| RedFlagDeals Hot Deals | CA | 社区 |
| NodeSeek | CN | 社区（只收标题带优惠词的帖） |
| V2EX 推广 | CN | 社区 |
| 小众软件 (Appinn) | CN | 编辑精选（软件限免） |
| 果核剥壳 | CN | 编辑精选（软件限免） |
| 异次元软件 | CN | 编辑精选（软件限免） |
| Epic Games 免费游戏 | 全球 | 官方 JSON（只收正在免费，带截止） |
| Doctor of Credit | US | 编辑精选（银行奖励/信用卡，2026-11-19 加） |
| Hustler Money Blog | US | 编辑精选（银行开户奖励专站，同上） |
| 美卡指南 | US | 编辑精选（中文，美国信用卡/里程，同上） |
| Frequent Miler（Quick Deals 栏目） | US | 编辑精选（卡/里程优惠，主 feed 评论太多只用栏目 feed） |
| Airdrops.io | 全球 | 空投聚合（指南/合集帖，同上） |
| Airdrop Alert | 全球 | 空投聚合（feed 混新闻，只收标题带空投词的帖） |
| StackSocial | US | 编辑精选（软件终身版，同上） |
| Airdrops.io 列表 | 全球 | 网页列表解析（首页 Ongoing 空投卡片，RSS 是常青指南给不了新货，2026-11-19 加） |
| Airdrop Alert 列表 | 全球 | 网页列表解析（/farm 在列空投卡片，同上） |
| OpenRouter 免费模型 | 全球 | 官方 JSON（定价为 0 的可免费调用模型，新模型靠链接去重发现，2026-11-19 加） |

没进列表的源和原因写在 `src/config.py` 末尾（Slickdeals RSS 已下线、
LINUX DO 被 Cloudflare 拦且镜像要 key、Reddit RSS 从本机 404 等），别盲目加回。

## 分类（对应最初的 7 个收集范围）

🤖 AI订阅 · 🪙 Crypto羊毛 · 💳 U卡/银行卡 · 🏦 海外银行 ·
🖥️ VPS云服务 · 🧩 软件数字 · 🎁 综合优惠

关键词规则在 `src/config.py` 的 `KEYWORDS`，按序匹配标题+摘要+源分类。

## 运行

```bash
cp .env.example .env   # 填 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，chmod 600
bash tools/setup_translate.sh            # 可选：装本地翻译（venv+模型约 470 MB，不装则推原题）
python3 -m src.hunter --once --dry-run   # 跑一轮，只打印不发送（首次会播种）
python3 -m src.hunter --test-push        # 发一条连通测试消息
python3 -m src.hunter --once             # 跑一轮并真实推送
bash systemd/install.sh                  # 装成 systemd 定时（每 2 小时）
python3 tests/selfcheck.py               # 离线自检
python3 tests/selfcheck.py --live        # 自检 + 逐源实测
```

状态在 `data/store.db`（不进 git）；30 天前的记录自动清理。
VM 更换后重跑 `systemd/install.sh` 即可恢复（和其他项目一样）。
