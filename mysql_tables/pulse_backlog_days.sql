-- Pulse: since when each line already in Backlog has been there (card #634).
--
-- New lines get their day from the page. The ones from before have none, so
-- they would show no days. This reads it from the list's own changes: the last
-- time a line was moved to Backlog, or else when it was added there.
--
-- Optional, one time, and BEFORE the deploy: each device asks for the whole
-- list once when the new page opens, and has the days from then on. Lines that
-- already have a day are left alone, so running it twice does no harm.
-- Pulse's day starts at 0300 Pacific, and the changes have their time in UTC.
--
-- 1. Look first: what each line would get.

SELECT l.id, LEFT(l.text, 40) AS words, DATE(CONVERT_TZ(s.since, 'UTC', 'America/Los_Angeles') - INTERVAL 3 HOUR) AS waits_since
FROM pulse_lines l
INNER JOIN (
    SELECT c.target,
           COALESCE(MAX(CASE WHEN c.kind = 'move' AND JSON_UNQUOTE(JSON_EXTRACT(c.was, '$.place')) <> 'backlog' THEN c.at END),
                    MIN(CASE WHEN c.kind = 'add' THEN c.at END)) AS since
    FROM pulse_changes c
    WHERE c.kind IN ('move', 'add')
    GROUP BY c.target
) s ON s.target = l.id
WHERE l.place = 'backlog' AND l.state = 'open' AND l.day IS NULL AND s.since IS NOT NULL;

-- 2. Then set them. It should say as many rows as step 1 showed.

UPDATE pulse_lines l
INNER JOIN (
    SELECT c.target,
           COALESCE(MAX(CASE WHEN c.kind = 'move' AND JSON_UNQUOTE(JSON_EXTRACT(c.was, '$.place')) <> 'backlog' THEN c.at END),
                    MIN(CASE WHEN c.kind = 'add' THEN c.at END)) AS since
    FROM pulse_changes c
    WHERE c.kind IN ('move', 'add')
    GROUP BY c.target
) s ON s.target = l.id
SET l.day = DATE(CONVERT_TZ(s.since, 'UTC', 'America/Los_Angeles') - INTERVAL 3 HOUR)
WHERE l.id > '' AND l.place = 'backlog' AND l.state = 'open' AND l.day IS NULL AND s.since IS NOT NULL;

-- Rollback: UPDATE pulse_lines SET day = NULL WHERE id > '' AND place = 'backlog';
-- It also clears the days that James set by hand since.
