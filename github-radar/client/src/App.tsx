import { memo, useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SafeAreaTopScrim } from "@hatch/space-sdk/client";
import { api, type ApiResponse } from "./api";
import { actionFields } from "@hatch/space-sdk/fields" with { type: "macro" };
import type { Actions } from "../../server/src/actions";

const FIELDS = actionFields<typeof Actions>();

type RadarData = ApiResponse<typeof api, "getRadar">;
type Repo = RadarData["repos"][number];
type Lens = "all" | "new" | "hot" | "ai" | "tools" | "fun" | "favorites";

const LENSES: { id: Lens; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "new", label: "新星涌现" },
  { id: "hot", label: "热门活跃" },
  { id: "ai", label: "AI · LLM" },
  { id: "tools", label: "开发者工具" },
  { id: "fun", label: "好玩创意" },
  { id: "favorites", label: "我的收藏" },
];

const LANG_COLORS: Record<string, string> = {
  TypeScript: "#3178c6", JavaScript: "#f1e05a", Python: "#3572A5", Rust: "#dea584",
  Go: "#00ADD8", "C++": "#f34b7d", C: "#555555", "C#": "#178600", Java: "#b07219",
  Swift: "#F05138", Kotlin: "#A97BFF", Ruby: "#701516", PHP: "#4F5D95",
  HTML: "#e34c26", CSS: "#563d7c", Shell: "#89e051", Lua: "#000080",
  Zig: "#ec915c", Haskell: "#5e5086", Dart: "#00B4AB", Vue: "#41b883",
  Svelte: "#ff3e00", Markdown: "#083fa1", Jupyter: "#DA5B0B",
};

function fmtNum(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}m`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(n);
}

function relTime(iso: string): string {
  if (!iso) return "—";
  const diff = Date.now() - new Date(iso).getTime();
  const days = Math.floor(diff / 86400000);
  if (days <= 0) {
    const hours = Math.floor(diff / 3600000);
    return hours <= 0 ? "刚刚" : `${hours} 小时前`;
  }
  if (days < 30) return `${days} 天前`;
  if (days < 365) return `${Math.floor(days / 30)} 个月前`;
  return `${(days / 365).toFixed(1).replace(/\.0$/, "")} 年前`;
}

function fmtDateTime(iso: string): string {
  if (!iso) return "尚未扫描";
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
}

// Chinese-only display text: originals that are already clean Chinese are
// stored as-is in descriptionZh; the rest are translated at scan time (and
// repaired by backfillTranslations when an earlier translation was missed).
// The English original is never rendered — it only feeds search matching.
function zhText(repo: Repo): string {
  return repo.descriptionZh || repo.description;
}

const RepoCard = memo(function RepoCard({ repo, onToggleFav }: { repo: Repo; onToggleFav: (r: Repo) => void }) {
  const langColor = LANG_COLORS[repo.language] ?? "#8a9a92";
  return (
    <article className="repo-card rounded-[var(--radius)] border border-[var(--border)] bg-[var(--surface)] p-4">
      <div className="flex items-start justify-between gap-2">
        <a
          href={repo.htmlUrl}
          target="_blank"
          rel="noreferrer"
          className="font-display min-w-0 break-words text-[15px] font-bold leading-snug text-[var(--text)] underline-offset-2 hover:underline"
          aria-label={`在 GitHub 打开 ${repo.fullName}`}
        >
          <span className="font-medium text-[var(--dim)]">{repo.owner}/</span>{repo.name}
        </a>
        <button
          type="button"
          onClick={() => onToggleFav(repo)}
          aria-label={repo.isFavorite ? `取消收藏 ${repo.fullName}` : `收藏 ${repo.fullName}`}
          aria-pressed={repo.isFavorite}
          className={`shrink-0 rounded-full px-2 text-lg leading-none ${repo.isFavorite ? "text-[var(--amber)]" : "text-[var(--dim)]"}`}
        >
          {repo.isFavorite ? "★" : "☆"}
        </button>
      </div>

      {zhText(repo) ? (
        <p className="mt-1.5 text-sm leading-relaxed text-[var(--text)]">{zhText(repo)}</p>
      ) : (
        <p className="mt-1.5 text-sm italic text-[var(--dim)]">作者还没有写简介</p>
      )}

      <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 font-mono2 text-xs text-[var(--dim)]">
        <span className="inline-flex items-center gap-1 text-[var(--amber)]">★ <span className="font-bold text-[var(--text)]">{fmtNum(repo.stars)}</span></span>
        <span>⑂ {fmtNum(repo.forks)}</span>
        {repo.language && (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full" style={{ background: langColor }} />
            {repo.language}
          </span>
        )}
        <span>{relTime(repo.repoCreatedAt)}诞生</span>
        <a
          href={repo.htmlUrl}
          target="_blank"
          rel="noreferrer"
          aria-label={`在 GitHub 打开 ${repo.fullName}`}
          className="font-display ml-auto inline-flex min-h-9 items-center gap-1 rounded-lg bg-[var(--accent)] px-3 text-xs font-bold text-white"
        >
          GitHub ↗
        </a>
      </div>
    </article>
  );
});

export function App() {
  const queryClient = useQueryClient();
  const [lens, setLens] = useState<Lens>("all");
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [limit, setLimit] = useState(24);
  const autoRefreshed = useRef(false);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(query), 280);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    setLimit(24);
  }, [lens, debouncedQuery]);

  const radar = useQuery({
    queryKey: ["radar", { lens, query: debouncedQuery, limit }],
    queryFn: () => api.getRadar({ lens, language: "", query: debouncedQuery, sort: "radar", limit }),
    placeholderData: (prev) => prev,
    staleTime: 60_000,
  });

  const refresh = useMutation({
    mutationFn: async () => await api.refreshRadar({}),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["radar"] }),
    onError: () => { /* failure notice handled by SDK bottom notice */ },
  });

  const backfill = useMutation({
    mutationFn: async () => await api.backfillTranslations({}),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["radar"] }),
    onError: () => {},
  });

  const toggleFav = useMutation({
    mutationFn: async (r: Repo) => await api.toggleFavorite({ fullName: r.fullName, favorite: !r.isFavorite }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["radar"] }),
    onError: () => {},
  });

  const toggleFavMutate = toggleFav.mutate;
  const handleToggleFav = useCallback((repo: Repo) => toggleFavMutate(repo), [toggleFavMutate]);

  // First open with an empty cache: run one scan automatically.
  useEffect(() => {
    if (radar.data && !radar.data.hasData && !autoRefreshed.current && !refresh.isPending) {
      autoRefreshed.current = true;
      refresh.mutate();
    }
  }, [radar.data, refresh]);

  // Safety net: if any visible repo still shows an English-only intro
  // (an earlier translation was missed), repair the stored rows once.
  const backfillTried = useRef(false);
  const backfillMutate = backfill.mutate;
  const backfillPending = backfill.isPending;
  useEffect(() => {
    if (!radar.data || backfillTried.current || backfillPending) return;
    const needsFix = radar.data.repos.some(
      (r) => r.description && !/[\u3400-\u9fff\uf900-\ufaff]/.test(r.descriptionZh),
    );
    if (needsFix) {
      backfillTried.current = true;
      backfillMutate();
    }
  }, [radar.data, backfillMutate, backfillPending]);

  const data = radar.data;
  const topPick = data?.topPick ?? null;
  const showHero = lens === "all" && !debouncedQuery && topPick;

  return (
    <div className="min-h-screen bg-[var(--bg)] text-[var(--text)]">
      <SafeAreaTopScrim backgroundColor="var(--bg)" />
      <main className="mx-auto w-full max-w-3xl px-4 pb-10">
        {/* Masthead */}
        <header className="flex items-end justify-between gap-3 pb-4 pt-5">
          <div>
            <h1 className="font-display text-[24px] font-extrabold leading-tight">
              今天有什么有意思的新项目？
            </h1>
            <p className="mt-1 font-mono2 text-xs text-[var(--dim)]">
              {data
                ? `已捕获 ${data.total} 个项目 · 上次扫描 ${fmtDateTime(data.lastFetchedAt)}`
                : "正在连接雷达…"}
            </p>
          </div>
          <button
            type="button"
            onClick={() => refresh.mutate()}
            disabled={refresh.isPending}
            aria-label="立即重新扫描 GitHub"
            className="font-display shrink-0 rounded-xl bg-[var(--text)] px-4 py-2 text-sm font-bold text-[var(--bg)] disabled:opacity-50"
          >
            {refresh.isPending ? "扫描中…" : "↻ 重新扫描"}
          </button>
        </header>

        {refresh.isSuccess && (
          <p className="mb-3 rounded-lg bg-emerald-500/10 px-3 py-2 text-sm font-medium text-[var(--accent-ink)]" role="status">
            扫描完成：本轮捕获 {refresh.data.fetched} 个项目，简介已配好中文。
          </p>
        )}
        {refresh.isError && (
          <p className="mb-3 rounded-lg bg-red-500/10 px-3 py-2 text-sm font-medium text-red-500" role="alert">
            本轮扫描没能连上 GitHub（公开接口有频率限制），先显示上次捕获的结果，稍后再试。
          </p>
        )}

        {/* Hero: today's top pick */}
        {showHero && topPick && (
          <section aria-label="今日头号信号" className="mb-5 rounded-2xl bg-[var(--ink-panel)] p-5 text-[var(--ink-text)]">
            <p className="font-mono2 text-[11px] font-bold uppercase tracking-[0.22em] text-emerald-300">
              ◎ 今日头号信号
            </p>
            <a
              href={topPick.htmlUrl}
              target="_blank"
              rel="noreferrer"
              className="font-display mt-2 block break-words text-2xl font-extrabold leading-tight underline-offset-4 hover:underline"
              aria-label={`在 GitHub 打开今日头号信号 ${topPick.fullName}`}
            >
              {topPick.owner}/<span className="text-emerald-300">{topPick.name}</span>
            </a>
            {zhText(topPick) && (
              <p className="mt-2 text-sm leading-relaxed text-emerald-50/90">{zhText(topPick)}</p>
            )}
            <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1 font-mono2 text-sm">
              <span className="text-amber-300">★ {fmtNum(topPick.stars)}</span>
              <span className="text-emerald-50/80">⑂ {fmtNum(topPick.forks)}</span>
              {topPick.language && <span className="text-emerald-50/80">{topPick.language}</span>}
              <span className="text-emerald-50/80">{relTime(topPick.repoCreatedAt)}诞生</span>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              <a
                href={topPick.htmlUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-9 items-center rounded-lg bg-emerald-400 px-4 text-sm font-bold text-emerald-950"
              >
                在 GitHub 打开 →
              </a>
              <button
                type="button"
                onClick={() => toggleFav.mutate(topPick)}
                aria-label={topPick.isFavorite ? `取消收藏 ${topPick.fullName}` : `收藏 ${topPick.fullName}`}
                className="inline-flex min-h-9 items-center rounded-lg border border-emerald-300/40 px-4 text-sm font-bold text-emerald-200"
              >
                {topPick.isFavorite ? "★ 已收藏" : "☆ 先收藏起来"}
              </button>
            </div>
          </section>
        )}

        {/* Lens filters */}
        <nav aria-label="发现透镜" className="no-scrollbar -mx-4 flex gap-2 overflow-x-auto px-4 pb-1">
          {LENSES.map((l) => (
            <button
              key={l.id}
              type="button"
              onClick={() => setLens(l.id)}
              aria-pressed={lens === l.id}
              aria-label={`透镜：${l.label}`}
              className={`font-display shrink-0 rounded-full px-4 py-1.5 text-sm font-bold ${
                lens === l.id
                  ? "bg-[var(--accent)] text-white"
                  : "border border-[var(--border)] bg-[var(--surface)] text-[var(--dim)]"
              }`}
            >
              {l.label}
              {l.id === "favorites" && data ? ` (${data.favoritesCount})` : ""}
            </button>
          ))}
        </nav>

        {/* Search */}
        <div className="mt-3">
          <label className="sr-only" htmlFor="repo-search">搜索项目名、简介或话题</label>
          <input
            {...FIELDS.getRadar.query}
            id="repo-search"
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜项目名、简介、话题…"
            className="w-full rounded-xl border border-[var(--border)] bg-[var(--surface)] px-3.5 text-sm text-[var(--text)] placeholder:text-[var(--dim)]"
          />
        </div>

        {/* Feed */}
        <section aria-label="项目信号流" className="mt-4">
          {radar.isPending && (
            <div className="space-y-3" aria-busy="true">
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-28 animate-pulse rounded-[var(--radius)] bg-[var(--surface2)]" />
              ))}
              <p className="text-center text-sm text-[var(--dim)]">正在读取雷达缓存…</p>
            </div>
          )}
          {radar.isError && (
            <div className="rounded-[var(--radius)] border border-[var(--border)] bg-[var(--surface)] p-6 text-center">
              <p className="font-display font-bold">雷达暂时读不到数据</p>
              <button
                type="button"
                onClick={() => radar.refetch()}
                aria-label="重试读取雷达数据"
                className="mt-3 rounded-lg bg-[var(--accent)] px-4 py-1.5 text-sm font-bold text-white"
              >
                重试
              </button>
            </div>
          )}
          {data && !data.hasData && (
            <div className="rounded-[var(--radius)] border border-dashed border-[var(--border)] bg-[var(--surface)] p-8 text-center">
              <p className="text-4xl" aria-hidden>◎</p>
              <p className="font-display mt-2 text-lg font-bold">雷达还没扫过</p>
              <p className="mx-auto mt-1 max-w-sm text-sm leading-relaxed text-[var(--dim)]">
                {refresh.isPending ? "正在向 GitHub 发射第一束扫描波，稍等几秒…" : "点一次扫描，雷达会从 GitHub 上捕获最近最有意思的新项目。"}
              </p>
              {!refresh.isPending && (
                <button
                  type="button"
                  onClick={() => refresh.mutate()}
                  aria-label="开始第一次扫描"
                  className="font-display mt-4 rounded-xl bg-[var(--accent)] px-5 py-2 text-sm font-bold text-white"
                >
                  开始扫描
                </button>
              )}
            </div>
          )}
          {data && data.hasData && data.repos.length === 0 && (
            <div className="rounded-[var(--radius)] border border-dashed border-[var(--border)] bg-[var(--surface)] p-8 text-center">
              <p className="font-display text-lg font-bold">
                {lens === "favorites" ? "还没有收藏任何项目" : "这个组合下没有信号"}
              </p>
              <p className="mx-auto mt-1 max-w-sm text-sm text-[var(--dim)]">
                {lens === "favorites"
                  ? "在项目卡片上点 ☆，感兴趣的项目就会留在这里，不怕被下一轮扫描冲走。"
                  : "换个透镜或清掉搜索词，再扫一遍看看。"}
              </p>
            </div>
          )}
          {data && data.repos.length > 0 && (
            <>
              <div className="space-y-3">
                {data.repos.map((r) => (
                  <RepoCard key={r.id} repo={r} onToggleFav={handleToggleFav} />
                ))}
              </div>
              {data.repos.length < data.filteredTotal && (
                <button
                  type="button"
                  onClick={() => setLimit((v) => Math.min(v + 24, 96))}
                  disabled={radar.isFetching}
                  aria-label="加载更多项目"
                  className="font-display mt-4 w-full rounded-xl border border-[var(--border)] bg-[var(--surface)] py-2.5 text-sm font-bold text-[var(--text)] disabled:opacity-50"
                >
                  {radar.isFetching ? "加载中…" : `加载更多（还剩 ${data.filteredTotal - data.repos.length} 个）`}
                </button>
              )}
            </>
          )}
        </section>

        <footer className="mt-8 border-t border-[var(--border)] pt-4 text-xs text-[var(--dim)]">
          数据来源：GitHub Search API · 每天早上自动扫描一次 · 简介统一以中文显示
        </footer>
      </main>
    </div>
  );
}
