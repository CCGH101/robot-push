# 首发冲击探测器 — 部署报告

> 日期：2026-11-17（Asia/Shanghai）　部署人：Muse 子代理
> 依据：full_run_report.md 定版规格 + v2_rubric.md 冻结规则（全程未改 rubric、未调阈值）
> 用户决策：2026-11-17 确认不用影子模式，推送档（≥15）直接上线推送。

## 1. 部署结果总览

| 项 | 结果 |
|---|---|
| systemd 服务 | `first-shock-detector.service` **active (running) + enabled**，Type=simple、Restart=always，5 分钟轮询 |
| 首轮真实轮询 | 2026-11-17 20:48:33 CST 启动，20:48:41 跑完（节流缓存命中），日志干净、fetch 失败 0 |
| 干跑预检轮 | 20:46 CST `--once --dry-run` 全管线跑通：164 条新闻入库、6 条观察档打分、0 推送（干跑） |
| 上线测试推送 | ✅ 已发送，**message_id = 236**（🧪 标注、推送档格式、含实时价格快照） |
| 自检 | 连通性 16/16 源 HTTP 200；回放断言 4/4 + 附加项 1/1 全过（见 §4） |
| 凭据 | `.env` 从 market-calendar 复制，chmod 600，未打印、未入 git（.gitignore 已排除） |

## 2. 架构

```
systemd service (常驻, 300s 轮询)
└── src/detector.py  run_poll()
    ├── get_vix_prev()        Yahoo ^VIX 日线 → 前一日收盘 (D6 乘数口径, 6h 缓存)
    ├── refresh_calendar()    每 6h: Nasdaq 逐日 14 天事件表 + FairEconomy 补预期/前值 + Fed calendar 锚
    ├── process_scheduled()   已发布事件 → Nasdaq 回读 actual → score_scheduled()
    ├── process_rss_feeds()   Fed/SEC/白宫/CNBC/MarketWatch/CoinDesk RSS → 全量入库(自存档)
    │                         → 模板命中者 score_headline(); FOMC 声明走文本差异链
    ├── process_edgar()       每 30min: 全文检索异常申报 + 权重名单 8-K 存档
    ├── process_earnings()    每 30min: Nasdaq 财报(名单内) → eps/surprise 到手即 score_earnings()
    └── process_cascade()     Binance BTC/ETH 1h K线 → 级联轨(代理信号)
打分: src/scoring.py (纯函数) ｜ 规则常量: src/config.py ｜ 抓取: src/sources.py (gzip+重试)
存储: SQLite data/store.db (news_items/events_scheduled/earnings_watch/alerts_sent/
      cascade_state/vix_daily/meta/fetch_log)
推送: Telegram @nora492bot, alerts_sent 72h 同主题冷却 (+≥3 分才重推)
```

## 3. 各源实测状态（2026-11-17 本机实测）

| 源 | 状态 | 字段/用途实测结论 |
|---|---|---|
| Fed calendar.json | ✅ 200 (550 KB, 2,618 事件) | 锚点快照；FOMC 打分走 RSS 声明链，不用它打分 |
| Fed RSS press_all / press_monetary | ✅ 200 | 决议/纪要/讲稿链；首轮已捕获一份声明做基线（diff=0 → 观察档 12.1） |
| Nasdaq 经济事件 API | ✅ 200 | **唯一带 actual 的源**：rows 含 actual/consensus/previous；`gmt` 字段实测为 ET 挂钟时间（08:30 数据、14:00 FOMC 与惯例一致），按 America/New_York 解析 |
| FairEconomy thisweek JSON | ✅ 200 (125 事件) | 只有 forecast/previous/impact，**无 actual 字段**（实测确认）→ 只做日历与预期补充 |
| Nasdaq 财报 API | ✅ 200 | 已发布者带 `eps`（实际）+ `surprise`（%）+ `epsForecast` → 财报 D1 可直接量化 |
| CNBC / MarketWatch / CoinDesk RSS | ✅ 200 | Tier 1 快讯 + 前瞻自存档（首轮分别入库 30/10/25 条） |
| 白宫 feeds | ✅ 200 | `/feed/` 与 `/briefing-room/feed/` 均 404（实测），改用 `/presidential-actions/feed/` + `/news/feed/`（各约 0.5 MB，首轮入库 54 条）；只认正式文件，帖子不接 |
| SEC 新闻稿 RSS | ✅ 200 | 执法/和解公告（Tier 0/1），首轮入库 25 条 |
| EDGAR submissions | ✅ 200（须声明 UA） | 权重名单 8-K 存档通道 |
| EDGAR 全文检索 (efts) | ✅ 200（须声明 UA） | receivership/bankruptcy/halts withdrawals 三个异常关键词轮询 |
| Yahoo chart (^VIX/^GSPC) | ✅ 200 | 前一日 VIX 收盘（首轮取到 2026-11-16 收盘 22.91 → 乘数 1.1）+ SPX 快照 |
| Binance Vision | ✅ 200 | BTC/ETH 1h K线 + 24h ticker（级联轨 + BTC 快照） |

**日历首轮实况**：未来 14 天 US 事件表已建（零售 11-18、核心 PCE + GDP 11-26 等，含预期值）；首轮清洗发现并剔除了两类映射噪音并已在代码层修复——① 英国 CPI/失业率等非美数据被映射成美数据 kind（已限定：数据 kind 只收 United States，海外只收央行决议）；② Atlanta Fed GDPNow（模型 nowcast，非数据发布）被映射为 gdp（已排除）。

## 4. 打分规则实现与 rubric 对应

| rubric 条款 | 实现 |
|---|---|
| 公式/双档（§1, V5） | `effective=(D1+..+D5+V2)×D6`；≥15 推送 / 12–14.9 观察 / <12 归档（config.band） |
| D1 数据意外 | `score_scheduled`：z=\|实际−预期\|/σ，σ 在 config 按指标标定（核心 CPI σ=0.1pp，源于试点案例标定）；z≥2→3、1–2→2、0.5–1→1 |
| D1 财报 | `score_earnings`：指引偏离优先（≥20%→3，依据 NVDA 2023-05），其次 EPS surprise（≥30%→2）；普通 beat 结构性 <12 |
| D2 源分级 | 定时数据/官方文件/财报=3，通讯社=2，社交封顶 1（config.SOURCE_D2）；**社交源本期不接入**（只作线索的定版结论 → 直接不接，封顶规则保留在代码中供自检 A4 验证） |
| D3 新颖性 | 定时数据：趋势反转=3 / 有信息量意外=2 / 符合预期=1；头条：模板基线 ∩ 本地库存 90 天同模板出现次数衰减表（1 次→≤3、2–3 次→≤2、4–6 次→≤1、>6 次→0） |
| D4 范围 | 事件表写死（CPI/FOMC/PCE=3，PPI/零售=2）；财报权重股=1、极端意外+AI 链条才升 2；模板按类型写死 |
| D5 落地性 | 已发布数据/已发生事实=3；FOMC 声明（预备文本路径承诺）=2（V1）；传闻=0 |
| V1 指引计分 | 无 CME 期货源 → **代理实现**：FOMC 声明全文与上期声明的词级 diff，差异 ≥18% 视为指引重置（D1=3），否则 D1=1。纪要无对应规则 → 只记观察档（代码注释明示） |
| V2 不确定性消除 | **未实现**：事前隐含概率在实时层无可靠免费源（全量回测中同样因不可核实未使用，属已知可操作性局限） |
| V3 叙事拥挤 | 未实现自动判定（需 documented 拥挤证据，无结构化源）；模板基线未含 V3 下限。已知差距，见 §6 |
| V4 级联轨 | 独立轨：BTC/ETH 1h \|涨跌\| ≥4%，或 ≥2.5% 且成交量 ≥3× 24h 均值 → 推送，文案强制标注「级联轨·非新闻」+「代理信号」；6h 同向冷却 |
| 证伪/降级 | 打分一次性判定：观察档永不事后升档（30 分钟无第二源跟进的观察项就停在观察档）；推送只在打分时刻发生 |
| 72h 去重 | alerts_sent 按主题键（类型+日期 / 模板+实体）唯一，72h 内除非 +≥3 分不重推 |

## 5. 自检四断言结果（tests/selfcheck.py，与实盘共用 scoring.py）

| # | 断言 | 结果 | 实际输出 |
|---|---|---|---|
| A1 | 2022-10-13 CPI 超预期（核心月率 0.6 vs 0.5、趋势反转、VIX 33.55）应 ≥15 | ✅ PASS | **16.8**（D=2/3/3/3/3 ×1.2） |
| A2 | 符合预期 CPI 日（2023-12-12，核心月率 0.3=0.3）应 <15 | ✅ PASS | **10.0**（D1=0、D3=1，归档） |
| A3 | 普通财报 beat（+5.2% EPS surprise，R6 型）应 <12 | ✅ PASS | **9.0**（归档） |
| A4 | Cointelegraph 式谣言（社交首发假 ETF 批准帖）应 ≤8 | ✅ PASS | **7.2**（D2 封顶 1、D5=0、硬顶 8.0；与试点人工分 7.0 接近） |
| B1（附加） | NVDA 2023-05 指引冲击（+53%）应 ≥15 | ✅ PASS | **15.4** |

## 6. 已知局限（诚实清单）

1. **实际值可得性**：定时数据实际值只有 Nasdaq 一家带 actual；FairEconomy 无 actual 字段。发布后 3 小时仍拿不到 actual（或无预期值）的事件只记观察档、不打分（代码与日志明示 status='missed'）。PCE（11-26）当前预期值为空，靠后续 FairEconomy 周历滚动补入；补不到则该事件只记观察档。
2. **财报指引缺位**：Nasdaq 财报 API 无指引字段，实盘 D1 只靠 EPS surprise——纯指引冲击（NVDA 2023-05 型）只能靠 CNBC 等 RSS 的 guidance_shock 模板或极端 EPS 兜底，捕获力弱于回放断言 B1（B1 是喂入指引偏离的引擎验证，不代表实盘数据可得性）。
3. **D3 冷启动**：本地自存档从 2026-11-17 起算，90 天同模板计数初期接近 0，头条 D3 按模板基线（偏高）运行；计数随存档积累自动衰减生效。回测口径的「同议题 90 天计数」要等存档长起来才完全等价。
4. **级联轨是代理信号**：免费源无真实清算额，触发条件为价格+成交量突变近似（回测规格为 24h 清算 ≥$10 亿量级），告警文案已强制标注代理性质；可能漏掉「价未大动但清算巨大」的情形，也可能把现货大单误报为级联。
5. **规则模板 vs 人工打分差距**：实盘头条靠 11 个关键词模板匹配，覆盖面窄于回测的人工判读（同义改写、隐含叙事、无模板的新型事件都会漏）；未命中模板的头条只存档不打分。模板基线分是回测 archetype 的近似，不是逐条人工分。
6. **V1/V3 为代理或未实现**：FOMC 指引靠声明文本 diff 代理（措辞微调但路径含义大变时可能漏判）；V3 叙事拥挤乘数下限未自动化；V2 未实现（见 §4）。
7. **FOMC 日期口径**：Nasdaq 日历显示本轮 FOMC 声明在 12-10 14:00 ET（market-calendar 种子作 12-09 决议），本系统以 Nasdaq/Fed 实际发布为准，声明到达 RSS 时才打分，不依赖预设日期。
8. **单机单点**：与既有项目相同，VM 替换后需重跑 `systemd/install.sh`（README 已注明）；轮询全量一轮在日历刷新时约 90 秒（稳态约 10 秒），低于 300 秒间隔。

## 7. 验收动作记录

- 干跑轮：`python3 -m src.detector --once --dry-run` → 164 条入库、0 推送、fetch 失败 0。
- 测试推送：`python3 -m src.detector --test-push` → ok=True，**message_id=236**。
- 服务首轮：20:48:33 CST 启动 → 20:48:41 CST `poll done`，logs.txt 无 ERROR/WARNING（VIX 与快照均正常）。
- 当前档位分布（首轮存量）：观察档 6 条（FOMC 声明基线、SEC 执法、制裁、交易所类模板命中各若干），推送档 0 条——上线时点无真实首发冲击，符合预期。
