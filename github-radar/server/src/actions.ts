import { defineAction, z, type ActionsModule, type Ctx } from "@hatch/space-sdk";
import { desc, eq, inArray } from "drizzle-orm";
import * as schema from "./schema";

// ---------- helpers ----------

function daysAgoISO(days: number): string {
  const d = new Date(Date.now() - days * 24 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
}

type LensId = "new" | "hot" | "ai" | "tools" | "fun";

const LENSES: { id: LensId; query: () => string; perPage: number }[] = [
  { id: "new", perPage: 30, query: () => `created:>${daysAgoISO(14)} stars:>20` },
  { id: "hot", perPage: 25, query: () => `pushed:>${daysAgoISO(7)} stars:500..90000` },
  { id: "ai", perPage: 25, query: () => `topic:llm pushed:>${daysAgoISO(14)} stars:40..90000` },
  { id: "tools", perPage: 25, query: () => `topic:cli pushed:>${daysAgoISO(14)} stars:40..90000` },
  { id: "fun", perPage: 25, query: () => `topic:game created:>${daysAgoISO(30)} stars:>25` },
];

type GhRepo = {
  full_name: string;
  name: string;
  owner: { login: string };
  description: string | null;
  html_url: string;
  stargazers_count: number;
  forks_count: number;
  watchers_count: number;
  open_issues_count: number;
  language: string | null;
  topics?: string[];
  created_at: string;
  pushed_at: string;
};

function radarScore(r: GhRepo, lensCount: number): number {
  const now = Date.now();
  const createdDays = (now - new Date(r.created_at).getTime()) / 86400000;
  const pushedDays = (now - new Date(r.pushed_at).getTime()) / 86400000;
  let score = Math.log10((r.stargazers_count ?? 0) + 1) * 10; // 0..~55
  if (createdDays <= 14) score += 30;
  else if (createdDays <= 30) score += 22;
  else if (createdDays <= 90) score += 13;
  else if (createdDays <= 365) score += 6;
  if (pushedDays <= 3) score += 10;
  else if (pushedDays <= 7) score += 6;
  else if (pushedDays <= 14) score += 3;
  const stars = Math.max(r.stargazers_count ?? 0, 1);
  const forkRatio = (r.forks_count ?? 0) / stars;
  score += Math.min(forkRatio * 20, 8);
  score += Math.max(0, lensCount - 1) * 4;
  return Math.round(Math.min(score, 100) * 10) / 10;
}

const CJK_RE = /[\u3400-\u9fff\uf900-\ufaff]/;
const CJK_RE_G = /[\u3400-\u9fff\uf900-\ufaff]/g;

function hasChinese(s: string): boolean {
  return CJK_RE.test(s);
}

function cjkCount(s: string): number {
  return (s.match(CJK_RE_G) ?? []).length;
}

function latinWordCount(s: string): number {
  return (s.match(/[A-Za-z]{2,}/g) ?? []).length;
}

// A Chinese display text only counts as ready when Chinese actually
// dominates it. Two failure shapes must NOT pass: the English fallback
// stored when a translation was missing (no CJK at all — the old reuse
// check treated any non-empty descriptionZh as a cached translation, so
// those rows stayed English forever), and bilingual originals whose
// English part outweighs the Chinese part.
function isChineseReady(zh: string): boolean {
  if (!zh) return false;
  const cjk = cjkCount(zh);
  if (cjk === 0) return false;
  return latinWordCount(zh) <= Math.max(6, Math.floor(cjk * 0.5));
}

const translationBatch = z.object({
  items: z.array(z.object({ index: z.number(), zh: z.string() })),
});

// Translate a batch of English (or English-heavy bilingual) descriptions to
// concise Simplified Chinese. Returns a map from input index to translation.
// Results without any Chinese are treated as misses, and all misses are
// retried once — a missing entry must never be cached as a "translation".
async function translateBatch(ctx: Ctx, texts: string[]): Promise<Map<number, string>> {
  const out = new Map<number, string>();
  if (texts.length === 0) return out;
  const attempt = async (indices: number[]): Promise<void> => {
    const numbered = indices.map((i) => `${i}. ${texts[i] ?? ""}`).join("\n");
    try {
      const result = await ctx.inference.complete(
        `把下面 GitHub 项目的简介逐条处理成简洁自然的简体中文：纯英文的翻译成中文；中英混排的只保留中文表达、删掉英文重复部分。每条是一句项目简介：保留项目名、产品名、技术名词和代码标识符的原文，不要加任何解释、评价或额外信息，不要把一句话扩写成长段。\n\n${numbered}`,
        { schema: translationBatch },
      );
      for (const item of result.items) {
        const zh = item.zh.trim();
        if (zh && hasChinese(zh)) out.set(item.index, zh.slice(0, 600));
      }
    } catch {
      // Best-effort: missing indices get one retry below.
    }
  };
  await attempt(texts.map((_, i) => i));
  const missing = texts.map((_, i) => i).filter((i) => !out.has(i));
  if (missing.length > 0) await attempt(missing);
  return out;
}

// Chinese display text for stored rows: originals that are already clean
// Chinese pass through; everything else goes through translateBatch.
// Rows the model still cannot handle are simply absent from the result.
async function translateMissing(
  ctx: Ctx,
  rows: { fullName: string; description: string }[],
): Promise<Map<string, string>> {
  const zhByName = new Map<string, string>();
  const toTranslate: { fullName: string; text: string }[] = [];
  for (const r of rows) {
    if (isChineseReady(r.description)) zhByName.set(r.fullName, r.description);
    else toTranslate.push({ fullName: r.fullName, text: r.description });
  }
  for (let i = 0; i < toTranslate.length; i += 20) {
    const chunk = toTranslate.slice(i, i + 20);
    const translated = await translateBatch(ctx, chunk.map((c) => c.text));
    chunk.forEach((c, idx) => {
      const zh = translated.get(idx);
      if (zh) zhByName.set(c.fullName, zh);
    });
  }
  return zhByName;
}

async function fetchLens(lens: (typeof LENSES)[number]): Promise<GhRepo[]> {
  const q = encodeURIComponent(lens.query());
  const url = `https://api.github.com/search/repositories?q=${q}&sort=stars&order=desc&per_page=${lens.perPage}`;
  const res = await fetch(url, {
    headers: {
      Accept: "application/vnd.github+json",
      "User-Agent": "Muse-GitHub-Radar",
      "X-GitHub-Api-Version": "2022-11-28",
    },
  });
  if (!res.ok) {
    throw new Error(`GitHub API ${res.status} for lens ${lens.id}`);
  }
  const data = (await res.json()) as { items?: GhRepo[] };
  return data.items ?? [];
}

async function doRefresh(ctx: Ctx): Promise<{ fetched: number; lensesOk: number; fetchedAt: string }> {
  const byName = new Map<string, { repo: GhRepo; lenses: Set<LensId> }>();
  let lensesOk = 0;
  let lastError = "";
  // Fetch all 5 lenses in parallel (was sequential + 350ms pacing each,
  // which made a scan take several seconds longer than necessary).
  // 5 requests stays well within the unauthenticated search quota (10/min).
  const settled = await Promise.allSettled(LENSES.map((lens) => fetchLens(lens)));
  settled.forEach((result, idx) => {
    const lens = LENSES[idx];
    if (!lens) return;
    if (result.status === "fulfilled") {
      lensesOk++;
      for (const item of result.value) {
        const existing = byName.get(item.full_name);
        if (existing) existing.lenses.add(lens.id);
        else byName.set(item.full_name, { repo: item, lenses: new Set([lens.id]) });
      }
    } else {
      lastError = result.reason instanceof Error ? result.reason.message : String(result.reason);
    }
  });
  if (byName.size === 0) {
    throw new Error(lastError ? `GitHub 暂时不可达：${lastError}` : "GitHub 没有返回任何项目，请稍后再试");
  }

  const db = ctx.db<typeof schema>();
  const now = new Date();

  // Chinese display text per repo: reuse the stored translation when the
  // original description is unchanged; translate only what's new/changed.
  const existingRows = await db
    .select({ fullName: schema.repos.fullName, description: schema.repos.description, descriptionZh: schema.repos.descriptionZh })
    .from(schema.repos);
  const existingZh = new Map(existingRows.map((r) => [r.fullName, r]));

  const entries = [...byName.values()];
  const zhByName = new Map<string, string>();
  const toTranslate: { fullName: string; text: string }[] = [];
  for (const { repo } of entries) {
    const desc = (repo.description ?? "").slice(0, 600);
    if (!desc) {
      zhByName.set(repo.full_name, "");
      continue;
    }
    if (isChineseReady(desc)) {
      // The original itself is already clean Chinese — use it as-is.
      zhByName.set(repo.full_name, desc);
      continue;
    }
    const prev = existingZh.get(repo.full_name);
    // Reuse a stored translation only when it is genuinely Chinese; an
    // English fallback stored by an earlier failed translation must be
    // translated again, not treated as a cache hit.
    if (prev && prev.description === desc && isChineseReady(prev.descriptionZh)) {
      zhByName.set(repo.full_name, prev.descriptionZh);
    } else {
      toTranslate.push({ fullName: repo.full_name, text: desc });
    }
  }
  // Translate in batches of 20 to keep each inference call bounded.
  for (let i = 0; i < toTranslate.length; i += 20) {
    const chunk = toTranslate.slice(i, i + 20);
    const translated = await translateBatch(ctx, chunk.map((c) => c.text));
    chunk.forEach((c, idx) => {
      zhByName.set(c.fullName, translated.get(idx) ?? c.text);
    });
  }

  const rows = entries.map(({ repo, lenses }) => ({
    fullName: repo.full_name,
    name: repo.name,
    owner: repo.owner?.login ?? repo.full_name.split("/")[0] ?? "",
    description: (repo.description ?? "").slice(0, 600),
    descriptionZh: zhByName.get(repo.full_name) ?? (repo.description ?? "").slice(0, 600),
    htmlUrl: repo.html_url,
    stars: repo.stargazers_count ?? 0,
    forks: repo.forks_count ?? 0,
    watchers: repo.watchers_count ?? 0,
    openIssues: repo.open_issues_count ?? 0,
    language: repo.language ?? "",
    topics: JSON.stringify((repo.topics ?? []).slice(0, 12)),
    lensTags: JSON.stringify([...lenses]),
    radarScore: radarScore(repo, lenses.size),
    repoCreatedAt: repo.created_at,
    repoPushedAt: repo.pushed_at,
    fetchedAt: now,
  }));

  // Upsert in batches: one db.batch per chunk instead of ~120 sequential
  // round-trips, which was a large part of the scan time.
  {
    const statements = rows.map((row) =>
      db
        .insert(schema.repos)
        .values(row)
        .onConflictDoUpdate({
          target: schema.repos.fullName,
          set: {
            description: row.description,
            descriptionZh: row.descriptionZh,
            htmlUrl: row.htmlUrl,
            stars: row.stars,
            forks: row.forks,
            watchers: row.watchers,
            openIssues: row.openIssues,
            language: row.language,
            topics: row.topics,
            lensTags: row.lensTags,
            radarScore: row.radarScore,
            repoPushedAt: row.repoPushedAt,
            fetchedAt: row.fetchedAt,
          },
        }),
    );
    type BatchItemT = (typeof statements)[number];
    for (let i = 0; i < statements.length; i += 40) {
      const chunk = statements.slice(i, i + 40) as [BatchItemT, ...BatchItemT[]];
      if (chunk.length > 0) await db.batch(chunk);
    }
  }

  // Prune to top 300 by radar score to keep the table bounded (single select)
  const all = await db.select({ id: schema.repos.id, fullName: schema.repos.fullName }).from(schema.repos).orderBy(desc(schema.repos.radarScore));
  if (all.length > 300) {
    const favRows = await db.select().from(schema.favorites);
    const favSet = new Set(favRows.map((f) => f.fullName));
    const keepIds = new Set(all.slice(0, 300).map((r) => r.id));
    const dropIds = all.filter((r) => !keepIds.has(r.id) && !favSet.has(r.fullName)).map((r) => r.id);
    if (dropIds.length > 0) {
      await db.delete(schema.repos).where(inArray(schema.repos.id, dropIds));
    }
  }

  const fetchedAt = now.toISOString();
  await db
    .insert(schema.radarMeta)
    .values({ key: "last_refresh", value: fetchedAt, updatedAt: now })
    .onConflictDoUpdate({ target: schema.radarMeta.key, set: { value: fetchedAt, updatedAt: now } });
  await db
    .insert(schema.radarMeta)
    .values({ key: "last_refresh_count", value: String(rows.length), updatedAt: now })
    .onConflictDoUpdate({ target: schema.radarMeta.key, set: { value: String(rows.length), updatedAt: now } });

  ctx.invalidateQueries();
  return { fetched: rows.length, lensesOk, fetchedAt };
}

function parseJsonArray(s: string): string[] {
  try {
    const v = JSON.parse(s) as unknown;
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

const repoOut = z.object({
  id: z.number(),
  fullName: z.string(),
  name: z.string(),
  owner: z.string(),
  description: z.string(),
  descriptionZh: z.string(),
  htmlUrl: z.string(),
  stars: z.number(),
  forks: z.number(),
  watchers: z.number(),
  openIssues: z.number(),
  language: z.string(),
  topics: z.array(z.string()),
  lensTags: z.array(z.string()),
  radarScore: z.number(),
  repoCreatedAt: z.string(),
  repoPushedAt: z.string(),
  isFavorite: z.boolean(),
});

const refreshResponse = z.object({ ok: z.literal(true), fetched: z.number(), lensesOk: z.number(), fetchedAt: z.string() });

const backfillResponse = z.object({ ok: z.literal(true), fixed: z.number(), remaining: z.number() });

// ---------- actions ----------

export const Actions = {
  getRadar: defineAction({
    description: "Returns the cached radar feed of interesting GitHub repos with filters, stats, and the top pick.",
    request: z.object({
      lens: z.enum(["all", "new", "hot", "ai", "tools", "fun", "favorites"]).default("all"),
      language: z.string().max(40).default(""),
      query: z.string().max(120).default(""),
      sort: z.enum(["radar", "stars", "newest", "forks"]).default("radar"),
      limit: z.number().int().positive().max(100).default(24),
    }),
    response: z.object({
      repos: z.array(repoOut),
      topPick: repoOut.nullable(),
      total: z.number(),
      filteredTotal: z.number(),
      favoritesCount: z.number(),
      languages: z.array(z.string()),
      lastFetchedAt: z.string(),
      hasData: z.boolean(),
    }),
    async handler(ctx, args) {
      const db = ctx.db<typeof schema>();
      const [allRows, favRows, meta] = await Promise.all([
        db.select().from(schema.repos).orderBy(desc(schema.repos.radarScore)),
        db.select().from(schema.favorites),
        db.select().from(schema.radarMeta).where(eq(schema.radarMeta.key, "last_refresh")),
      ]);
      const favSet = new Set(favRows.map((f) => f.fullName));
      const lastFetchedAt = meta[0]?.value ?? "";

      // Parse JSON columns exactly once per row and reuse for filtering,
      // sorting, the top pick, and the output (previously parsed repeatedly
      // inside every filter predicate).
      const enriched = allRows.map((r) => ({
        row: r,
        topics: parseJsonArray(r.topics),
        lensTags: parseJsonArray(r.lensTags),
        searchHay: `${r.fullName} ${r.description} ${r.descriptionZh}`.toLowerCase(),
      }));

      const toOut = (e: (typeof enriched)[number]) => ({
        id: e.row.id,
        fullName: e.row.fullName,
        name: e.row.name,
        owner: e.row.owner,
        description: e.row.description,
        descriptionZh: e.row.descriptionZh,
        htmlUrl: e.row.htmlUrl,
        stars: e.row.stars,
        forks: e.row.forks,
        watchers: e.row.watchers,
        openIssues: e.row.openIssues,
        language: e.row.language,
        topics: e.topics,
        lensTags: e.lensTags,
        radarScore: e.row.radarScore,
        repoCreatedAt: e.row.repoCreatedAt,
        repoPushedAt: e.row.repoPushedAt,
        isFavorite: favSet.has(e.row.fullName),
      });

      const languages = [...new Set(allRows.map((r) => r.language).filter(Boolean))].sort();
      const topPickEntry = enriched.find((e) => e.lensTags.includes("new")) ?? enriched[0] ?? null;

      let filtered = enriched;
      if (args.lens === "favorites") filtered = filtered.filter((e) => favSet.has(e.row.fullName));
      else if (args.lens !== "all") filtered = filtered.filter((e) => e.lensTags.includes(args.lens));
      if (args.language) filtered = filtered.filter((e) => e.row.language === args.language);
      if (args.query.trim()) {
        const q = args.query.trim().toLowerCase();
        filtered = filtered.filter(
          (e) => e.searchHay.includes(q) || e.topics.some((t) => t.toLowerCase().includes(q)),
        );
      }
      const sorted = [...filtered];
      if (args.sort === "stars") sorted.sort((a, b) => b.row.stars - a.row.stars);
      else if (args.sort === "forks") sorted.sort((a, b) => b.row.forks - a.row.forks);
      else if (args.sort === "newest") sorted.sort((a, b) => (a.row.repoCreatedAt < b.row.repoCreatedAt ? 1 : -1));
      else sorted.sort((a, b) => b.row.radarScore - a.row.radarScore);

      return {
        repos: sorted.slice(0, args.limit).map(toOut),
        topPick: topPickEntry ? toOut(topPickEntry) : null,
        total: allRows.length,
        filteredTotal: filtered.length,
        favoritesCount: favRows.length,
        languages,
        lastFetchedAt,
        hasData: allRows.length > 0,
      };
    },
  }),

  refreshRadar: defineAction({
    description: "Fetches the latest interesting repos from the GitHub Search API across five discovery lenses and updates the cache.",
    request: z.object({}),
    response: refreshResponse,
    async handler(ctx): Promise<z.infer<typeof refreshResponse>> {
      const result = await doRefresh(ctx);
      return { ok: true as const, fetched: result.fetched, lensesOk: result.lensesOk, fetchedAt: result.fetchedAt };
    },
  }),

  backfillTranslations: defineAction({
    description: "Repairs stored repo descriptions whose Chinese text is missing or still English-dominant by translating them now, without a rescan.",
    request: z.object({}),
    response: backfillResponse,
    async handler(ctx): Promise<z.infer<typeof backfillResponse>> {
      const db = ctx.db<typeof schema>();
      const rows = await db.select().from(schema.repos);
      const need = rows.filter((r) => r.description && !isChineseReady(r.descriptionZh));
      if (need.length === 0) return { ok: true as const, fixed: 0, remaining: 0 };
      const zhByName = await translateMissing(
        ctx,
        need.map((r) => ({ fullName: r.fullName, description: r.description })),
      );
      const statements = need
        .filter((r) => zhByName.has(r.fullName))
        .map((r) =>
          db
            .update(schema.repos)
            .set({ descriptionZh: zhByName.get(r.fullName) ?? r.descriptionZh })
            .where(eq(schema.repos.fullName, r.fullName)),
        );
      type BatchItemT = (typeof statements)[number];
      for (let i = 0; i < statements.length; i += 40) {
        const chunk = statements.slice(i, i + 40) as [BatchItemT, ...BatchItemT[]];
        if (chunk.length > 0) await db.batch(chunk);
      }
      if (statements.length > 0) ctx.invalidateQueries();
      return { ok: true as const, fixed: statements.length, remaining: need.length - statements.length };
    },
  }),

  toggleFavorite: defineAction({
    description: "Stars or unstars a repo in the user's local favorites list.",
    request: z.object({ fullName: z.string().min(1).max(200), favorite: z.boolean() }),
    response: z.object({ ok: z.literal(true), isFavorite: z.boolean() }),
    async handler(ctx, args): Promise<{ ok: true; isFavorite: boolean }> {
      const db = ctx.db<typeof schema>();
      if (args.favorite) {
        await db.insert(schema.favorites).values({ fullName: args.fullName }).onConflictDoNothing();
      } else {
        await db.delete(schema.favorites).where(eq(schema.favorites.fullName, args.fullName));
      }
      ctx.invalidateQueries();
      return { ok: true as const, isFavorite: args.favorite };
    },
  }),
} satisfies ActionsModule;
