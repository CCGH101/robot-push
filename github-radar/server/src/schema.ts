import { integer, real, sqliteTable, text } from "drizzle-orm/sqlite-core";

export const repos = sqliteTable("repos", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  fullName: text("full_name").notNull().unique(),
  name: text("name").notNull(),
  owner: text("owner").notNull(),
  description: text("description").notNull().default(""),
  descriptionZh: text("description_zh").notNull().default(""),
  htmlUrl: text("html_url").notNull(),
  stars: integer("stars").notNull().default(0),
  forks: integer("forks").notNull().default(0),
  watchers: integer("watchers").notNull().default(0),
  openIssues: integer("open_issues").notNull().default(0),
  language: text("language").notNull().default(""),
  topics: text("topics").notNull().default("[]"), // JSON array string
  lensTags: text("lens_tags").notNull().default("[]"), // JSON array string
  radarScore: real("radar_score").notNull().default(0),
  repoCreatedAt: text("repo_created_at").notNull().default(""),
  repoPushedAt: text("repo_pushed_at").notNull().default(""),
  fetchedAt: integer("fetched_at", { mode: "timestamp_ms" }).notNull().$defaultFn(() => new Date()),
});

export const favorites = sqliteTable("favorites", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  fullName: text("full_name").notNull().unique(),
  createdAt: integer("created_at", { mode: "timestamp_ms" }).notNull().$defaultFn(() => new Date()),
});

export const radarMeta = sqliteTable("radar_meta", {
  key: text("key").primaryKey(),
  value: text("value").notNull(),
  updatedAt: integer("updated_at", { mode: "timestamp_ms" }).notNull().$defaultFn(() => new Date()),
});

