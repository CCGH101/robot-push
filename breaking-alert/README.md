# breaking-alert — 重大突发事件预警（多源爆发探测）

定位（用户 2026-11-18 定）：不靠关键词单源触发，而是当**多个独立
消息源在相近时间内突然报道同一事件**时才推送 Telegram
（@nora492bot）。单源消息永不推送——多源爆发本身就是「重大」的定义。

## 推送规则

- **爆发档**：≥3 家独立媒体、首报跨度 ≤30 分钟 → 推送
- **严重事件档**：标题含严重词（地震/爆炸/入侵/暗杀/空难等）时
  ≥3 家 ≤45 分钟 → 推送
- **广覆盖档**：≥4 家、跨度 ≤60 分钟 → 推送
- **常规新闻抑制**：体育/娱乐类需 ≥5 家才推（除非带严重词）
- **持续扩散**：已推送事件涨到 6 家 / 10 家时各补一条跟进
- 同一事件只推一次（事件簇 2 小时窗口内去重）

独立性按**媒体（outlet）**计数：BBC 的两个 feed 只算 1 家；
聚合器（Google News）不作信源，避免转载冒充多源确认。

## 信源（24 feed / 22 家，2026-11-18 本机实测全通）

BBC、Guardian、Al Jazeera、France 24、DW、NPR、CNBC、MarketWatch、
Euronews、Sky News、CBC、ABC Australia、NHK、SCMP、Straits Times、
Anadolu、Xinhua、UN News、CoinDesk、Cointelegraph、USGS、GDACS。

## 聚类方法

标题清洗 → 内容词规范化（同义词折叠，如 quake→earthquake）→
与活跃事件簇比对：共享数字+≥2 词，或 ≥3 词且包含度 ≥0.30，
或 ≥4 词且 Jaccard ≥0.15。数字不一致能有效区分同类不同事件
（如日本 7.2 级 vs 智利 6.1 级地震不会误合并）。

## 运行

```bash
python3 -m src.detector                 # 常驻（systemd）
python3 -m src.detector --once          # 跑一轮
python3 -m src.detector --once --dry-run
python3 -m src.detector --test-push     # 发一条测试消息
python3 tests/selfcheck.py              # 合成案例 + 实源自检
bash systemd/install.sh                 # 安装/刷新 systemd 单元
```

首次启动第一轮只建种子（现存新闻全标记已见、不聚类不推送），
防止开机洪泛。VM 替换后必须重跑 `systemd/install.sh`（与其他
TG 项目同规矩）。凭据只在 `.env`（600，不进 git/记忆）。
