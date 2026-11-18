# GLOBAL DEAL HUNTER | 全球羊毛情报中心（Telegram 机器人版）

全球羊毛的第 6 个机器人，和本仓库其他项目一样接入 Telegram `@nora492bot` 推送。
**仓库里只存代码，不存优惠数据、不存快照** —— 拉下来配好 `.env` 就能直接用，
数据在本地 SQLite 里自己长出来。

同名的 Muse Space 看板是另一个独立通道（AI 采集的网页版），两者互不依赖。

## 它做什么

每 2 小时轮询 10 个已验证可用的优惠信息源，按 7 大类自动分类、粗估价值、去重：

- **高价值**（估值 ≥ $100，或 AI/Crypto/VPS/软件/银行类的免费机会，或大折扣）
  → 本轮结束时合并成一条即时推送
- **其余新优惠** → 每天 09:00（CST）汇总成一条「全球羊毛日报」
- 首次运行只播种不推送（把现有条目标记为已见），不会一上来刷屏
- 社区源（OzBargain / HotUKDeals 等用户发帖站）在推送里标注「(社区帖)」，
  和编辑精选源区分；价值是从原帖文本粗估的，带 `~` 号，不是官方核实价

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

没进列表的源和原因写在 `src/config.py` 末尾（Slickdeals RSS 已下线、
LINUX DO 被 Cloudflare 拦且镜像要 key、Reddit RSS 从本机 404 等），别盲目加回。

## 分类（对应最初的 7 个收集范围）

🤖 AI订阅 · 🪙 Crypto羊毛 · 💳 U卡/银行卡 · 🏦 海外银行 ·
🖥️ VPS云服务 · 🧩 软件数字 · 🎁 综合优惠

关键词规则在 `src/config.py` 的 `KEYWORDS`，按序匹配标题+摘要+源分类。

## 运行

```bash
cp .env.example .env   # 填 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，chmod 600
python3 -m src.hunter --once --dry-run   # 跑一轮，只打印不发送（首次会播种）
python3 -m src.hunter --test-push        # 发一条连通测试消息
python3 -m src.hunter --once             # 跑一轮并真实推送
bash systemd/install.sh                  # 装成 systemd 定时（每 2 小时）
python3 tests/selfcheck.py               # 离线自检
python3 tests/selfcheck.py --live        # 自检 + 逐源实测
```

状态在 `data/store.db`（不进 git）；30 天前的记录自动清理。
VM 更换后重跑 `systemd/install.sh` 即可恢复（和其他项目一样）。
