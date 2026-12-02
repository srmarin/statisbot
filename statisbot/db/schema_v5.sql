-- Schema v5: application metadata that must survive restarts.
--
-- ``app_meta`` records the timezone the stored local_date/local_hour columns
-- were computed with. Changing ``app.tz`` rewrites those derived columns from
-- ts_utc at startup, so a timezone change cannot silently leave every report
-- filtered by the wrong local day.

CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
