# Web3 项目发现雷达（Telegram 机器人版）

Web3 空投雷达的第 7 个机器人，和本仓库其他项目一样接入 Telegram `@nora492bot` 推送。
**仓库里只存代码，不存数据库** —— 拉下来配好 `.env` 就能直接用，数据在本地 SQLite 里自己长出来。

同名的 Muse Space 看板（slug `web3-xiang-mu-fa-xian-lei-da`）是另一个独立通道
（网页版，每天 08:00 刷新），两者用同一套雷达过滤/评分口径，互不依赖。

## 它做什么

每 2 小时（偶数小时 :30，Asia/Shanghai）抓一次 DeFiLlama 全量协议列表
`GET https://api.llama.fi/protocols`（约 9,076 个协议），按雷达口径筛出
「未发币空投候选」，去重后：

- **新项目才即时推**：一个项目第一次出现在筛选名单里（且不是播种轮）才推，
  合并成尽量少的消息，每轮最多推综合分最高的 8 个，多的只报余数。
  标签分两种：`listedAt` 在最近 45 天内 =「🆕 新收录」；更老的协议新达标
  （如 TVL 涨过 $1M）=「📈 新入榜」。每条含：项目名、中文分类、链、
  TVL、7 日涨跌、综合分（潜力分）、收录日期、**融资评估**（见下）、官方链接。
- **每日总结一次**：每天第一轮 ≥08:30 的轮询发一条日报（实际即 08:30 那轮）：
  当前候选总数 + 综合分 Top 20 项目列表（每条带融资额/评级，Top 项目带
  投资方名单）+ 过去 24 小时新发现的项目名 +
  源健康行（DeFiLlama 近期抓取失败时）。靠 `digests_sent` 表按日期去重，
  保证每天恰好一条；全文控制在 Telegram 4096 字上限内。
- **看过的永不再即时推**：项目掉出名单再回来也不会重复推（明确选择的
  最简正确规则，防刷屏）。掉榜项目不删库。
- **首次运行只播种不推送**，不会一上来刷屏。

## 雷达口径（与 Space 看板一致，含其审计修正）

- 未发币：DeFiLlama `symbol == '-'`
- `tvl >= $1,000,000`
- 排除类别：`Bridge`、`Canonical Bridge`、`Cross Chain Bridge`（已发行资产的
  跨链包装）、`CEX`（Bybit/Bitfinex/Robinhood 等交易所条目）、`Chain`
- 排除已发行/包装资产名：`WBTC`、`USDT0`、`USDD`（名单在 `src/config.py`）
- 排除名字含 `staked`（不分大小写）的质押包装：Binance staked ETH、
  Bybit Staked SOL、Coinbase Wrapped Staked ETH 等——它们包装的是已发行
  资产，自身不会空投

2026-11-19 实测：9,076 个协议 → 未发币且 TVL≥$1M 共 563 个 → 全部
排除后约 432 个候选。

## 潜力分（透明公式，满分约 100）

- TVL 规模（对数）：`min(40, max(0, (log10(tvl)-6)*10))`，$1M=0、$100M=20、$1B=30、$10B=40
- 7 日增速：`clamp(change_7d, 0, 50)/50*25`，负增长记 0
- 审计加分：做过审计（`audits != '0'`）+15
- 资料完整度：有项目介绍 +7、有 Twitter +7、有官网 +6

未发币只是空投候选信号，**不保证发币或空投**，推送里也会带这句提醒。

## 融资评估（2026-11-19 加）

每个候选还会查一遍 **RootData** 的融资记录（DeFiLlama `/raises` 已转
Pro 付费 $300/月、CryptoRank 融资数据 $475/月起，均不可用；RootData
skill API 免注册自动发 key、约 200 次/分钟，实测可用）：

- **查什么**：累计融资额、全部投资方、领投方（轮次记录里带
  `lead_investor` 标记）、轮次名/日期/单轮金额、最高估值
- **匹配纪律**：项目名规范化后必须精确相等（或只差
  protocol/finance 等通用后缀）才采用——宁可「未披露」，绝不把
  别人的融资安到这个项目头上
- **融资分（0–100）**：融资规模（对数，满 50：$1M=12.5、$10M=25、
  $100M=37.5、$1B=50）+ 投资方质量（满 40：顶级机构 1 家 24、2 家 32、
  3+ 家 40，顶级领投再 +5；二级机构 12–16；其他机构按家数最多 10）
  + 轮次披露（满 10）；评级 S≥75 / A≥60 / B≥40 / C≥20 / D>0。
  顶级机构名单（a16z、Paradigm、红杉、Coinbase Ventures、
  Binance Labs/YZi Labs、Pantera、Polychain、Dragonfly、
  Founders Fund、Haun 等）在 `src/funding.py` 里写死可查。
  无金额且无一/二级机构的「薄记录」按未披露处理，不算分。
- **综合分** = 潜力分×0.7 + 融资分×0.3（仅当融资已知时）；
  **查不到公开融资不扣分**（综合分 = 潜力分），推送会标注
  「融资未披露」。排序、即时推和日报都用综合分。
- **成本纪律**：融资一周才变一次，结果缓存 7 天（`funding_cache`
  表）；每轮最多查 25 个（新项目优先，其次潜力分最高的待查项），
  约一天轮完 430 个候选，之后每轮只刷新到期项 + 新项目。
  RootData 的 key 自动申请一次并缓存在 DB 的 meta 表里
  （`.env` 里写了 `ROOTDATA_SKILL_KEY` 则优先用它），不进日志。

实测首轮（2026-11-19）：Top 25 候选查完，15 个在 RootData 精确
命中，5 个有公开融资额，如 Symbiotic 累计 $34.8M（Paradigm、
Pantera、Coinbase Ventures）融资分 75.8 = S 级，综合分 59→64。

另：DeFiLlama 抓取加了 curl 兜底——2026-11-19 晚间起代理对
urllib 的 ~9MB 响应频繁截断（IncompleteRead），curl 同通道完整。

## 运行

```bash
cp .env.example .env   # 填 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，chmod 600
python3 -m src.radar --once --dry-run   # 跑一轮，只打印不发送（首次会播种）
python3 -m src.radar --test-push        # 发一条连通测试消息
python3 -m src.radar --once             # 跑一轮并真实推送
python3 -m src.radar --digest-now       # 立即强制发今天的日报
bash systemd/install.sh                  # 装成 systemd 定时（每 2 小时）
python3 tests/selfcheck.py               # 离线自检
python3 tests/selfcheck.py --live        # 自检 + DeFiLlama 实测抓取
```

状态在 `data/store.db`（不进 git）：`projects`（以 DeFiLlama id 为主键，
含 first_seen / listed_at / 潜力分 / pushed 标记）、`digests_sent`、
`meta`（seeded 标记、抓取健康）、`fetch_log`。
VM 更换后重跑 `systemd/install.sh` 即可恢复（和其他项目一样）。
