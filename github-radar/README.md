# github-radar — GitHub 有意思项目发现雷达（Muse Space 看板源码）

GitHub 有意思项目发现雷达的网页看板源码备份。实时运行体是 Muse Space
（slug `github-you-yi-si-xiang-mu-fa-xian-lei-da`），本目录是它的源码快照，
2026-11-19 首次推入；暂无 Telegram 机器人版。

## 做什么

- 服务端用 GitHub Search API 的 5 个透镜（新星涌现 / 热门活跃 / AI·LLM /
  开发者工具 / 好玩创意）每轮抓约 120 个真实仓库，按「雷达分」
  （Star 量级 + 新鲜度 + 活跃度）排序
- 项目简介统一中文：简介本身含中文的原样输出，纯英文的在扫描时于服务端
  翻译成简体中文并存库（`description_zh`），翻译失败会自动重试；
  页面只显示中文，不显示英文原文行
- 每张卡片带「GitHub ↗」按钮直达仓库；支持透镜切换、中文搜索、收藏
  （收藏的项目不会被后续扫描淘汰）
- 刷新：每日早上自动刷新（Asia/Shanghai）+ 手动「重新扫描」+ 首次打开自动扫描

## 结构

- `client/` — 前端（React + TypeScript）：`src/App.tsx` 主界面、`src/api.ts` 接口层
- `server/` — 服务端：`src/actions.ts`（抓取 / 翻译 / 雷达分 / 收藏等动作）、`src/schema.ts` 表结构
- `drizzle/` — 数据库迁移：0001 初始、0002 雷达表、0003 新增 `description_zh` 列
- `space.json` / `package.json` / `bun.lock` / `bunfig.toml` / `tsconfig.base.json` — Space 配置与依赖锁定
- `DATA-PLAN.md` — 数据方案；`AGENTS.md` — 该 Space 的构建说明

## 未包含（有意排除）

- `app.db`（运行数据库，含抓取数据与收藏）— 数据不进仓库
- `node_modules/`、`.bun-cache/`、`client/dist/`、`server/dist/`、`.space-build/` — 依赖与构建产物
- `audits/`、`.harness/` — 构建审计与探针记录
- `icon.webp` — 二进制图标，快照推送只接受 UTF-8 文本文件，未随本次推送

## 凭据

无。本项目只调用 GitHub 公开 Search API，不使用任何 token / 密钥，
源码中也没有 `.env`。
