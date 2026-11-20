# 羊毛监控 (Wool Monitor)

Telegram 羊毛推送机器人，和 robot-push 舰队共用 `@nora492bot`。
2026-11-19 删旧重写；同日晚扩容到 31 个源并重订推送规则；
2026-11-20 按 Anthony 要求砍掉数字软件类别，只剩两类 20 个源，
且翻译改为硬门槛：没译成中文不许推。

## 第一原则：不能遗漏

**是羊毛就推，不设门槛。** 没有评分下限、没有条数上限、没有
类别配额。评分只用于同一批内的排序，永不决定推不推。

- 每 2 小时轮询一轮，本轮全部新羊毛按类别分组推送，超长自动
  分条（每条 ≤3500 字）。
- 一条只有在 Telegram 确认送达后才标记已推；发送失败、宕机、
  进程中断留下的未推条目，下一轮自动补发（7 天内有效）。
- 新加的源在播种轮会把仍然新鲜的条目（≤48 小时，或无日期的
  在架列表）首发推送一次，扩容不吞活羊毛。
- 唯一不推的是根本不是羊毛的内容：空投查询工具、评测、教程、
  新闻 recap（BLOCKED_WORDS），以及求购/出售/二手/提问帖
  （入库时过滤）。抽奖赠送、领取指南在专用源上是羊毛，照推。

## 只监控两类 · 20 个源

| 类别 | 专用源 |
|---|---|
| 🪙 CRYPTO Crypto羊毛 | Airdrops.io（RSS+列表）、Airdrop Alert（RSS+列表）、FreeCoins24 |
| 🖥️ VPS VPS云服务 | LowEndBox、LowEndTalk（Offers+共享主机）、LowEndSpirit Offers、VPSGO、HostingDiscussion |

另有 9 个综合优惠源（DealNews、DansDeals、NodeSeek、V2EX 推广、
OzBargain、HotUKDeals、Slickdeals、XDA、9to5Google Deals）按
**严格门控**接入：只有标题命中两类关键词的条目才入库，综合
零售进不来。

源的选择经过 83 个候选的实测（`tools/probe_sources.py`、
`tools/probe2.py`）：能抓能解析的全部纳入，被拒候选及原因
记录在 `src/config.py` 末尾（死站、403、返回 HTML、内容不是
羊毛、关键词门控不住等）。

## 其他规则

- 链接规范化去重；条目最长回溯 7 天（宕机恢复不丢羊毛）。
- 估值只从标题解析、上限 $2,000（仅用于批内排序，不展示）。
- **推送格式只有三样：中文简述 + 简介 + 链接**（简述+链接为
  Anthony 2026-11-19 定，简介为 2026-11-20 追加）。简述 =
  MyMemory 中文译题（截断 60 字）；链接为去跟踪参数的规范
  链接。不带类别标签、原题、价值/折扣标签、来源、批次头。
- **简述和简介都必须是中文，这是硬门槛**（Anthony 2026-11-20
  定）：没有不译的源。专有名词（空投项目名等无可译内容）拼成
  中文简述（如「Tzero 空投项目」）；描述性标题翻译失败时
  **暂扣不推**，留待下一轮重试，绝不推英文原文。
- 简介 = 源站描述译成中文后截断 90 字（入库时存原文，推送时
  译并缓存）；空投列表的参与动作（注册/交易/收集积分等）用
  词表离线拼成中文简介，翻译接口限流时照样有内容；实在没有
  可用描述时用类别通用中文简介兜底，绝不推英文简介。

## 运行

```bash
cp .env.example .env   # 填 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，chmod 600
python3 tests/selfcheck.py
python3 -m src.monitor --once --dry-run   # 抓一轮不推送
python3 -m src.monitor --once             # 抓一轮并推送全部新羊毛
python3 -m src.monitor --push-pending     # 立刻补发未推条目
python3 -m src.monitor --test-push        # Telegram 连通测试
bash systemd/install.sh                   # 装 systemd timer（每 2 小时）
```

代码只用 Python 标准库（抓取层带 curl 兜底，应对本机出口代理
对部分 CDN 的 HTTP/1.1 截断）。`src/common.py` 是舰队共享模块
（robot-push 的 `shared/common.py` vendored 副本，不要单独改）。
数据库在 `data/store.db`，不进 git。
