CREATE TABLE IF NOT EXISTS observations (
 source text NOT NULL, region text NOT NULL, metric text NOT NULL,
 period TEXT NOT NULL, value REAL NOT NULL, unit text NOT NULL,
 source_url text NOT NULL, fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(source,region,metric,period)
);
CREATE TABLE IF NOT EXISTS ingestion_runs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, source text NOT NULL, status text NOT NULL,
 detail text NOT NULL, finished_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS observations_history ON observations(region, metric, period DESC);
