DROP TABLE IF EXISTS entries;
--> statement-breakpoint
CREATE TABLE repos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  owner TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  html_url TEXT NOT NULL,
  stars INTEGER NOT NULL DEFAULT 0,
  forks INTEGER NOT NULL DEFAULT 0,
  watchers INTEGER NOT NULL DEFAULT 0,
  open_issues INTEGER NOT NULL DEFAULT 0,
  language TEXT NOT NULL DEFAULT '',
  topics TEXT NOT NULL DEFAULT '[]',
  lens_tags TEXT NOT NULL DEFAULT '[]',
  radar_score REAL NOT NULL DEFAULT 0,
  repo_created_at TEXT NOT NULL DEFAULT '',
  repo_pushed_at TEXT NOT NULL DEFAULT '',
  fetched_at INTEGER NOT NULL
);
--> statement-breakpoint
CREATE TABLE favorites (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL UNIQUE,
  created_at INTEGER NOT NULL
);
--> statement-breakpoint
CREATE TABLE radar_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
