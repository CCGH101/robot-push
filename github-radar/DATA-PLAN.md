# Data Plan

## Context provenance
- `做一个github有意思项目的发现雷达` (verbatim build request; sole scope — a discovery radar for interesting GitHub projects, daily refreshed)
- No external context applied beyond the verbatim request; categories and filters are builder-chosen discovery lenses, labeled as such in the UI, not claimed as user selections.

## Tested sources
### GitHub Search API (public, no auth)
**Used by**: `refreshRadar` (scheduled + manual), `getRadar` cache-miss path
**Test command**: `curl -s "https://api.github.com/search/repositories?q=created:%3E2026-11-12+stars:%3E20&sort=stars&order=desc&per_page=3" -H "Accept: application/vnd.github+json" -H "User-Agent: Muse-Radar"`
**Sample output**: total_count 2046; items include `krisgfx9/Wireless-Device-Battery-Monitor` 4147★ C++, `erkamyaman/rust-anything` 3740★ Rust, `duwqijlk/muse-protocol` 1631★ Python — each with `full_name`, `html_url`, `description`, `stargazers_count`, `forks_count`, `language`, `topics`, `created_at`, `pushed_at`, `owner.login/avatar_url`
**Second query tested**: `pushed:>2026-11-12 stars:>500 sort=stars` returned 24386 total, top `codecrafters-io/build-your-own-x` 563746★ — proves the active-hot lens works.
**Rate limits observed**: search 10/min unauthenticated, core 60/hr (core exhausted during probing, search still 10 remaining). Design respects this: one refresh = max 5 search requests, results cached in DB, page reads cache only.
**Processing**: 5 lenses per refresh — ① New & Rising (created last 14d, stars>15, sort stars), ② Active Hot (pushed last 7d, stars>800, sort stars), ③ AI & LLM (topic:llm OR topic:ai OR topic:machine-learning, pushed last 14d, stars>100), ④ Dev Tools (topic:developer-tools OR topic:cli, pushed last 14d, stars>100), ⑤ Fun & Creative (topic:game OR topic:creative OR stars>50 created last 30d, sort stars). Dedupe by full_name across lenses, keep lens tags per repo, compute a radar score (log stars + recency + forks ratio), store snapshot. On API failure serve stale cache labeled with its as_of time.

## Long-term data behavior
- **Refresh policy**: Daily morning Asia/Shanghai via artifact cron invoking `refreshRadar`; manual refresh button in UI; `getRadar` serves DB cache and only triggers fetch when cache empty or >24h stale.
- **Growth**: repos table upserted by full_name (unique); snapshots pruned to latest ~300 repos by radar score; favorites table grows only by user action.
- **Ordering**: Default radar score desc; user can sort by stars, newest, most forked.
- **Time semantics**: Repo created_at/pushed_at are GitHub event instants rendered viewer-local; snapshot fetched_at is creation instant rendered with Asia/Shanghai label.

## Rejected approaches
- **Tried**: GitHub Trending page scraping
  **Why rejected**: No official API, HTML scraping brittle and against the plain-fetch preference; Search API covers the same discovery need with structured fields.
- **Tried**: Client-side direct GitHub API fetch
  **Why rejected**: Live-data guidance requires server-backed fetch with caching for rate limits and scheduled refresh; browser fetch would burn the 10/min search quota per visitor.

Imagery not needed: repository discovery is data-first; owner avatars are rendered as generated initial tiles in UI (no remote image bytes), avoiding expiring-host image failures.

## Chinese descriptions + concise page (2026-11-19, user: "简洁页面，有带中文介绍的输出中文，没有的接翻译")
- New column `repos.description_zh` (migration 0003). Filled at scan time in `refreshRadar`: descriptions already containing CJK characters are stored as-is; English ones are translated to concise Simplified Chinese via `ctx.inference.complete` in batches of 20 (project/product/tech names kept verbatim). Translations are cached in the DB and reused on later scans when the original description is unchanged, so only new/changed repos cost inference calls. On translation failure the row falls back to the original text (UI then shows the original only).
- UI shows the Chinese text as the card's main description with the English original in one small line underneath for comparison; search matches against both texts.
- Page simplified in the same pass: removed the radar-dial hero visual, language filter chips, sort dropdown (fixed to radar score), per-lens hint line, card rank numbers / owner initial tiles / lens tag chips / expandable details (topics, issues, watchers), and the verbose footer — kept masthead + rescan, top-pick hero (text only), lens tabs, search, cards, load-more.

## English intros persisted — root cause + fix (2026-11-19, user: "项目介绍还是英文啊")
- Diagnosis from the captured data (120 stored rows): most rows did have Chinese `description_zh`, but (1) the UI still rendered the English original as a small line under every card/hero, (2) 10/100 sampled rows had `description_zh` == the English original: when a translation batch missed an item, the English text was stored as the fallback, and the next scan's reuse check (`prev.descriptionZh` non-empty) treated it as a cached translation — those rows could never be re-translated, (3) bilingual originals containing any CJK were stored as-is even when English-dominant (e.g. jhaizhou-ops/S2Arm).
- Fix: `isChineseReady()` gate (CJK present AND Latin words ≤ max(6, CJK/2)) now decides both "original is already clean Chinese" and "stored translation is reusable"; `translateBatch` discards non-Chinese results and retries misses once; new `backfillTranslations` action repairs all stored rows failing the gate in one pass (also declared as post-submit action so the production rows are fixed on publish); client no longer renders the English original anywhere (search still matches it) and auto-triggers one backfill if a visible row is still English-only.

## Performance pass (2026-11-19, user: "加载速度很慢，优化")
- Removed the Google Fonts `@import` (Sora / JetBrains Mono / Noto Sans SC) from `theme.css` — it was a render-blocking external stylesheet and the single biggest first-paint cost; UI now uses system font stacks (PingFang / Microsoft YaHei / Noto Sans SC fallbacks already on-device).
- First paint now renders 24 cards (was 60) with a "加载更多" button backed by a new `filteredTotal` field on `getRadar`; cards use `content-visibility: auto` and are `React.memo`-ized.
- Search input is debounced (280ms); filter changes keep the previous list via React Query `placeholderData` + 60s `staleTime` instead of flashing skeletons and refetching per keystroke.
- `refreshRadar`: 5 lens fetches now run in parallel (was sequential + 350ms pacing) and repo upserts use chunked `db.batch` (was ~120 sequential round-trips); `getRadar` parses JSON columns once per row and fetches repos/favorites/meta in parallel.
