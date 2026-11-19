# market-calendar — 市场重大事件 + 代币解锁 每日日报

**推送方式（用户 2026-11-17 确认简化）：每天只推一次。**
每天 08:00 CST 由 systemd timer 触发，向 Telegram `@nora492bot` 发送一条日报：
排版（用户 2026-11-17 定版）：**事件与解锁分开排版、B 级宏观信号不报**。日报分四块——【今日·宏观事件】【今日·代币解锁】【未来30天·宏观事件】【未来30天·代币解锁】；宏观只收 S/A 级（LPR、ADP、JOLTS、PMI、初请、信心指数、Oracle 财报等 B 级已全部剔除，数据仍在库里、查询层过滤，随时可恢复）；解锁全收（已筛选清单）。同日 S/A 宏观 + 大额解锁的日期在两块里互相标注 ⚠️ 重叠。未来 30 天为用户要求（只提前一周预警没用），每天滚动。整条约 1,750 字，一条消息发完。
原方案的 T-7/T-3/T-1/T-0 阶梯预警已取消，不再有盘中打扰。

## 运行

```bash
python3 -m src.calendar_daily                 # 今日日报（已发过会跳过，防重复）
python3 -m src.calendar_daily --dry-run       # 只打印不发送
python3 -m src.calendar_daily --date=2026-11-24 --dry-run   # 指定日期预览
python3 -m src.calendar_daily --force         # 强制重发今日
python3 -m src.calendar_daily --preview       # 发送明日预告（试运行用，不标记已发）
```

## 数据

- `data/seed.json`：手工核实的种子日历，**部署本地文件、不进 git**
  （仓库只存代码）。原种子覆盖 2026-11-18 → 2026-12-17，来源为官方机构
  日程 + DeFiLlama 原始 emissions 数据交叉核对，完整方案见
  `~/workspace/your_files/market-events-token-unlock-calendar-plan.md`。
  缺失时不崩溃：日报靠每日实时刷新继续发，只是没有种子里的解锁数据。
- 每日运行时最佳努力刷新：Fed `calendar.json` 快照校验 + DeFiLlama
  emissions（14 个 slug）快照存 `data/snapshots/`，`fetch_log` 表留痕；
  刷新失败不阻塞日报（用种子继续发）。
- 解锁金额保留「总归属 / 流通冲击」双口径与可信度标注（verified/disputed）：
  追踪站口径可差 6 倍（SUI 案例），disputed 条目在日报里带 ⚠️。
- SQLite：`data/store.db`（macro_events / unlocks / digests_sent / fetch_log）。
  `digests_sent` 按日期唯一，保证每天只发一次。

## 部署

```bash
bash systemd/install.sh    # 安装 oneshot service + 每日 08:00 timer
systemctl list-timers market-calendar.timer
journalctl -u market-calendar.service   # 或看 logs.txt
```

`.env` 复用 polymarket-monitor 的 Telegram 凭据（@nora492bot），chmod 600，不进 git。

## 窗口外

核心种子窗口到 2026-12-17；窗口外头条（12-18 BoJ、12-23 PCE、12-25 Deribit 大到期、12-30 FOMC 纪要、2027-01-18 ONDO 巨型解锁）已提升为正式条目入库，保证滚动 30 天视图不断档。
2026-12 月下旬起需要再滚动补入下一期种子（或接 Nasdaq/FairEconomy 富集，二期）。
