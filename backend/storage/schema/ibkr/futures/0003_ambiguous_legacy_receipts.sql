-- Legacy requests recorded their start to whole seconds. If two successful
-- requests shared a timestamp, the first run to finish may not have supplied
-- the retained bar. Correct only the seeded editions with ambiguous evidence.
WITH migration AS (
    SELECT applied_at::TIMESTAMPTZ AS witnessed_at
    FROM _schema_migrations WHERE component = 'futures' AND version = 2
), receipts AS (
    SELECT q.*, CASE
        WHEN try_cast(h.finished_at AS TIMESTAMPTZ) >= try_cast(q.requested_at AS TIMESTAMPTZ)
        THEN try_cast(h.finished_at AS TIMESTAMPTZ)
    END AS finished_at
    FROM futures_history_requests q
    LEFT JOIN futures_history_runs h ON h.id = q.run_id
    WHERE q.status = 'ok'
), ambiguous AS (
    SELECT con_id, what_to_show, use_rth, requested_at,
           CASE WHEN count(finished_at) = count(*) THEN max(finished_at) END AS latest_finish
    FROM receipts
    GROUP BY con_id, what_to_show, use_rth, requested_at
    HAVING count(*) > 1
), corrections AS (
    SELECT e.con_id, e.session_date, e.what_to_show, e.use_rth, e.revision,
           coalesce(CASE WHEN e.revision = 0 THEN a.latest_finish ELSE r.finished_at END,
                    m.witnessed_at) AS known_at
    FROM futures_daily_bar_editions e
    JOIN futures_daily_bars b USING (con_id, session_date, what_to_show, use_rth)
    LEFT JOIN receipts r ON r.id = e.request_id AND r.con_id = e.con_id
        AND r.what_to_show = e.what_to_show AND r.use_rth = e.use_rth
    JOIN ambiguous a ON a.con_id = e.con_id AND a.what_to_show = e.what_to_show
        AND a.use_rth = e.use_rth
        AND a.requested_at = CASE WHEN e.revision = 0 THEN b.first_fetched_at ELSE r.requested_at END
    CROSS JOIN migration m
    WHERE e.first_seen_at <= m.witnessed_at
      AND try_cast(a.requested_at AS TIMESTAMPTZ) <= m.witnessed_at
)
UPDATE futures_daily_bar_editions e
SET first_seen_at = c.known_at
FROM corrections c
WHERE e.con_id = c.con_id AND e.session_date = c.session_date
  AND e.what_to_show = c.what_to_show AND e.use_rth = c.use_rth
  AND e.revision = c.revision AND e.first_seen_at < c.known_at;
