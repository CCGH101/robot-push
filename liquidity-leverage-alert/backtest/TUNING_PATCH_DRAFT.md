# 调参补丁草案（DRAFT — 未应用，等 Anthony 拍板）

来源：`backtest/REPORT.md`（2026-11-21，样本 11-06~11-19，14 天，12 币，48,384 根 5m 线）。
决定待定：主聊 / 聪明钱侧聊里 13:07 已把报告和这两条建议发给 Anthony，等他定。
**不要在没有他点头的情况下把下面改动推到实盘。**

## 改动 1 — ls_extreme：穿越触发 + 6 小时冷却（治 90% 刷屏）

证据：重放 1,429 条预警里 1,291 条是 ls_extreme 对 54 个极端状态每 45 分钟的重推；
实盘同理：ETH 3.29 / DOGE 3.84 自 12:45 起持续极端，按现规则每 45 分钟重推一次。

### 1a. engine.py — 只在穿越进极端区时发（`evaluate_alerts` 的 ls 段，现约 162–169 行）

现状是水平触发：`ls >= LS_RATIO_HIGH (3.2) 或 ls <= LS_RATIO_LOW (0.45)` 就出 alert，
全靠 monitor 的 45 分钟冷却去重。

改为：取 `hist` 里最近一个 `ls_ratio` 非空的快照记为 `prev_ls`（LS 每 5 轮才刷新一次，
多数快照的 `ls_ratio` 是 None，必须跳过空值取上一条有值的；`hist` 是按 ts 升序、不含当前轮的），
仅当 `prev_ls` 在极端区外、当前 `ls` 在极端区内时才出 `ls_extreme`：

```python
# high side: prev_ls < 3.2 and ls >= 3.2 ; low side: prev_ls > 0.45 and ls <= 0.45
# prev_ls is None（冷启动 / 无历史）时不发 —— warmup 原则：没历史就不猜
```

另加一条可选的退出提示（同类型、低优先级，可单独决定是否要）：`prev_ls` 在区内、
当前回到区内侧时发一次“拥挤解除”，文案与极端 alert 区分开，避免和极端 alert 共用
`alerts_sent` 的 key 导致互相压冷却。

### 1b. monitor.py — ls_extreme 冷却单独 6 小时（穿越逻辑的后备）

`cooldown_ok()` 现按 severity 查 `COOLDOWN_MIN`（warn 45 分钟）。
改为按 alert type 覆盖：key 以 `:ls_extreme` 结尾时冷却取 360 分钟，
其余类型不动。配置写进 `config.py`：

```python
LS_EXTREME_COOLDOWN_MIN = 360  # 穿越触发的后备：同一极端状态 6h 内最多推一次
```

## 改动 2 — ls_shift：35% → 分档 15% / 20% / 25%

证据：14 天里 BTC 的 1h 最大变化 34.2%，离 35% 线差 0.8 个点；山寨最大仅 ~9%。
现阈值基本是摆设，从未触发。

```python
# config.py：LS_SHIFT_1H = 0.35  改为
LS_SHIFT_1H = {"A": 0.15, "B": 0.20, "C": 0.25}  # tier -> 1h 相对变化
# engine.py 约 173 行：abs(ls1h) >= C.LS_SHIFT_1H  改为  abs(ls1h) >= C.LS_SHIFT_1H[tier]
```

注意：`ls1h` 由 `_change(hist, "ls_ratio", 3600, now, ls)` 算出，是相对变化；
分档后 A 档 15% 在回测样本里 BTC 曾到 34.2%，会触发，B/C 档 20%/25% 在样本里
山寨最大 ~9%，仍偏高——这是有意留的余量（OKX 口径与币安回测口径不完全相同），
先跑实盘观察，不再继续下调。

## 不动的（报告原话：宁缺毋滥）

- funding（0.05%/0.10%）、OI 激增/骤降、imbalance 3.5×：保持不动。
- depth_drop：实盘规则不动；只在下次回测把严格判定门槛改成相对波幅口径。

## 应用步骤（Anthony 点头后）

1. 先改仓库副本 `~/workspace/robot-push/liquidity-leverage-alert/src/`（config.py、engine.py、monitor.py），
   再同步到运行副本 `~/workspace/liquidity-leverage-alert/src/`（两份现已核对一致，无差异）。
2. `python3 -m src.monitor --once --dry-run` 自检 + 合成回放：构造一个持续极端 3 小时的
   ls 序列喂 engine，确认只出 1 条 ls_extreme；构造 BTC ls 1h +16% 序列，确认 ls_shift 触发。
3. 重启服务（systemd `liquidity-leverage-alert`），确认保活巡检 OK。
4. 记入 GitHub 待推队列（robot-push 仓库）。

## 应用后当下会发生什么（先说清）

- ETH / DOGE 现在正处极端状态（12:45 首推 3.29 / 3.84）。改动上线后，
  这波已发生的穿越不会补推——按设计，下一次推送要等它先退出极端区、再重新进入，
  或 6 小时冷却兜底。这是治刷屏的本意，不是漏报。
- 回测结论只在阴跌样本上成立：急涨方向 price_5m/15m 的好成绩、ls_extreme 的
  反转提示属性，都需要上涨/震荡样本复验；强平/级联轨道首次实盘评估约 11-28
  （上线满 7 天攒够真实强平数据后）。
