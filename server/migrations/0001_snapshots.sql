-- Only the latest snapshot of each fleet is kept.
CREATE TABLE snapshots (
  fleet TEXT PRIMARY KEY,
  taken_at TEXT NOT NULL,
  body TEXT NOT NULL
);
