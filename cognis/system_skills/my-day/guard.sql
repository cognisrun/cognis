CREATE OR REPLACE VIEW b.cognis_guard AS
SELECT 'Invalid edition' AS problem FROM b.editions
WHERE setup IS DISTINCT FROM (SELECT value FROM b.meta WHERE key = 'setup')
   OR zone IS DISTINCT FROM (SELECT value FROM b.meta WHERE key = 'zone')
   OR edition_id <> setup || ':' || CAST(local_date AS VARCHAR) || ':' || phase
   OR NOT coalesce(length(trim(CASE WHEN phase = 'morning' THEN decision ELSE recap END)) BETWEEN 1 AND 500, false)
UNION ALL
SELECT 'Invalid story' FROM b.stories s LEFT JOIN b.editions e USING (edition_id)
WHERE e.edition_id IS NULL OR s.lead <> (s.rank = 1) OR NOT starts_with(s.url, 'https://');
