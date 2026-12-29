-- The recap (docs/specs/work-board-v2.md §17): what the person did, told from recorded
-- facts. acts.json records the facts, recap.md writes the lines, recaps.json keeps only
-- the lines their facts support. No sweep prunes acts, act_reads, recaps or recap_lines.
--
-- One thing done to one object: once for `finished`, once a day for the other verbs.
-- who: me, agent (named in agent), or unknown: done under the person's account by
-- someone the source cannot name. key ends with |me, |unknown or |agent:<agent>.
CREATE TABLE IF NOT EXISTS w.acts (
  key TEXT PRIMARY KEY, "at" TIMESTAMPTZ NOT NULL, day DATE NOT NULL, who TEXT NOT NULL, agent TEXT, verb TEXT NOT NULL,
  object TEXT NOT NULL, item_id TEXT, title TEXT NOT NULL, line TEXT, url TEXT, source TEXT NOT NULL,
  recorded_at TIMESTAMPTZ NOT NULL, resolved_by TEXT
);
-- members: how many people are in the conversation; space: the team space (w.team_spaces) it came from.
ALTER TABLE w.acts ADD COLUMN IF NOT EXISTS members INTEGER;
ALTER TABLE w.acts ADD COLUMN IF NOT EXISTS space TEXT;
-- milestone: the source marks it as one (a milestone, an epic, a release).
ALTER TABLE w.acts ADD COLUMN IF NOT EXISTS milestone BOOLEAN;
-- run_line: the run whose result the line is; it goes when that result may no longer be told.
ALTER TABLE w.acts ADD COLUMN IF NOT EXISTS run_line TEXT;
-- What was read of a source's activity for each day, by part (a part the source cannot
-- return is `none`). Only `complete` lets a recap say that something did not happen.
CREATE TABLE IF NOT EXISTS w.act_reads (
  source TEXT NOT NULL, part TEXT NOT NULL, day DATE NOT NULL, state TEXT NOT NULL, reason TEXT, tries INTEGER NOT NULL,
  read_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (source, part, day)
);
-- What an agent working for the person did, written by that agent (setup.md). It stays here.
CREATE TABLE IF NOT EXISTS w.agent_acts (
  "at" TIMESTAMPTZ NOT NULL, agent TEXT NOT NULL, verb TEXT NOT NULL, object TEXT, url TEXT, title TEXT NOT NULL, line TEXT,
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- source: the board's source it was done in; members and space as in acts.
ALTER TABLE w.agent_acts ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE w.agent_acts ADD COLUMN IF NOT EXISTS members INTEGER;
ALTER TABLE w.agent_acts ADD COLUMN IF NOT EXISTS space TEXT;
CREATE TABLE IF NOT EXISTS w.act_stage (
  sweep_id TEXT, source TEXT, object TEXT, verb TEXT, "at" TIMESTAMPTZ, performer TEXT, title TEXT, line TEXT, url TEXT,
  members INTEGER, private BOOLEAN, response TEXT
);
-- The guard judges rows as they are staged, never what an earlier sweep left.
ALTER TABLE w.act_stage ADD COLUMN IF NOT EXISTS staged_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE w.act_stage ADD COLUMN IF NOT EXISTS space TEXT;
ALTER TABLE w.act_stage ADD COLUMN IF NOT EXISTS milestone BOOLEAN;
CREATE TABLE IF NOT EXISTS w.act_stage_reads (
  sweep_id TEXT, source TEXT, part TEXT, from_day DATE, to_day DATE, complete BOOLEAN, rows_read INTEGER, reported INTEGER,
  unreachable BOOLEAN, reason TEXT
);
ALTER TABLE w.act_stage_reads ADD COLUMN IF NOT EXISTS staged_at TIMESTAMPTZ DEFAULT now();
-- A written recap. digest: the facts it was written from (w.recap_periods).
CREATE TABLE IF NOT EXISTS w.recaps (
  period TEXT NOT NULL, starts_on DATE NOT NULL, ends_on DATE NOT NULL, language TEXT NOT NULL, digest TEXT NOT NULL,
  dropped INTEGER NOT NULL, written_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (period, starts_on)
);
-- evidence: a snapshot ({key, title, line, url, source, at, who, agent}), so an old recap
-- still opens. The person_ columns are the person's; a recap with one set is never rewritten.
CREATE TABLE IF NOT EXISTS w.recap_lines (
  period TEXT NOT NULL, starts_on DATE NOT NULL, n INTEGER NOT NULL, section TEXT NOT NULL, topic TEXT, text TEXT NOT NULL,
  area TEXT, agents JSON NOT NULL, evidence JSON NOT NULL, as_of DATE,
  person_text TEXT, left_out BOOLEAN, person_at TIMESTAMPTZ, PRIMARY KEY (period, starts_on, n)
);
-- quiet: the days a sentence of the board itself says had nothing recorded.
ALTER TABLE w.recap_lines ADD COLUMN IF NOT EXISTS quiet DATE[];
CREATE TABLE IF NOT EXISTS w.recap_stage (
  sweep_id TEXT, period TEXT, starts_on DATE, n INTEGER, section TEXT, topic TEXT, text TEXT, evidence JSON, absent_from JSON
);
ALTER TABLE w.recap_stage ADD COLUMN IF NOT EXISTS staged_at TIMESTAMPTZ DEFAULT now();
-- The periods and facts the writer was given; a row `none` says the sweep looked (a
-- batch that changes nothing returns no result to its step).
CREATE TABLE IF NOT EXISTS w.recap_seen (sweep_id TEXT NOT NULL, period TEXT NOT NULL, starts_on DATE NOT NULL, ends_on DATE NOT NULL, digest TEXT NOT NULL);
ALTER TABLE w.recap_seen ADD COLUMN IF NOT EXISTS opened_at TIMESTAMPTZ DEFAULT now();

-- The items whose kept state a full sweep itself returned (merge.json): a complete read can
-- also return an older version, and then says nothing about the state that was kept.
CREATE TABLE IF NOT EXISTS w.recap_confirmed (sweep_id TEXT NOT NULL, key TEXT NOT NULL, version TEXT NOT NULL);

-- The open items as they were when the writer was called: a line may rest only on one that
-- is still the same when the line is kept.
CREATE TABLE IF NOT EXISTS w.recap_seen_items (sweep_id TEXT NOT NULL, item_id TEXT NOT NULL, version TEXT NOT NULL);

CREATE OR REPLACE VIEW w.recap_settings AS
SELECT zone, CAST(timezone(zone, now()) AS DATE) AS today, days,
       coalesce(from_json(owners, '["varchar"]'), []) AS owners,
       CASE WHEN language = 'cs' THEN 'cs' ELSE 'en' END AS language,
       coalesce(TRY_CAST(nullif(recap->>'history_from', '') AS DATE),
                CAST(date_trunc('month', timezone(zone, now())) - INTERVAL 1 MONTH AS DATE)) AS history_from
FROM (
  SELECT coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS zone,
         coalesce(from_json(TRY_CAST(max(value) FILTER (WHERE key = 'hours') AS JSON)->'days', '["integer"]'), [1, 2, 3, 4, 5]) AS days,
         max(value) FILTER (WHERE key = 'owners') AS owners,
         max(value) FILTER (WHERE key = 'recap_language') AS language,
         coalesce(TRY_CAST(max(value) FILTER (WHERE key = 'recap') AS JSON), '{}') AS recap
  FROM meta
);

-- Which sources may hold conversations between people. Only a source that says it has none
-- (sources[].conversations: false) is taken for one: an item of a chat does not say how many
-- people are in it, so without that word nothing of it enters the recap.
CREATE OR REPLACE VIEW w.recap_sources AS
SELECT s->>'id' AS source, coalesce(TRY_CAST(s->>'conversations' AS BOOLEAN), true) AS conversations
FROM (SELECT unnest(from_json(coalesce((SELECT max(value) FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s);

-- Every source the board has had, as its setup last described it: a source that was removed
-- leaves its open items, and only this says whether they may be told. The settings write
-- keeps it; here it takes over what an earlier release's setup says.
CREATE TABLE IF NOT EXISTS w.known_sources (source TEXT PRIMARY KEY, label TEXT, conversations BOOLEAN NOT NULL);
INSERT INTO w.known_sources SELECT s->>'id', any_value(coalesce(s->>'label', s->>'id')), bool_or(coalesce(TRY_CAST(s->>'conversations' AS BOOLEAN), true)) FROM (SELECT unnest(from_json(coalesce((SELECT max(value) FROM w.meta WHERE key = 'sources'), '[]'), '["json"]')) AS s) WHERE (s->>'id') IS NOT NULL GROUP BY 1 ON CONFLICT (source) DO UPDATE SET label = excluded.label, conversations = excluded.conversations;

-- The items the recap may name, by how the board knows them. source: a source without chats has
-- it; past: that source was removed; hand: the person added it and no source has read it.
-- A source nobody described counts as one with chats. A hand-added item has no source of its own
-- to vouch for its words, so everything it came from must be known and none of it a chat: each
-- of its links, and each link of the inputs that wrote it. The agent may have opened those.
CREATE OR REPLACE VIEW w.recap_allowed AS
WITH known AS (
  SELECT k.source, k.label, coalesce(c.conversations, k.conversations) AS conversations, c.source IS NOT NULL AS configured
  FROM known_sources k LEFT JOIN recap_sources c ON c.source = k.source
  UNION ALL
  SELECT source, source, conversations, true FROM recap_sources WHERE source NOT IN (SELECT source FROM known_sources)
),
linked AS (
  SELECT l.key, l.item_id, l.url, l.source, k.label, k.configured,
         -- A link no source has read yet (source 'proposal') can be of any account: a chat.
         l.source = 'proposal' OR coalesce(k.conversations, true) AS chat
  FROM links l LEFT JOIN known k ON k.source = l.source
),
made AS (
  SELECT a.item_id, a.kind, p.origin, p.input_links,
         -- An address the board did not keep as a link (http://, www.) is one nobody knows.
         regexp_matches(regexp_replace(coalesce(p.input_text, ''), 'https://[^\s<>"]+', '', 'g'), '(?i)://|\bwww\.') AS elsewhere
  FROM proposal_actions a JOIN proposals p ON p.id = a.proposal_id
  WHERE a.kind IN ('item.create', 'item.update', 'item.link') AND a.target = 'board' AND a.result = 'done'
)
SELECT key AS item_id, CASE WHEN configured THEN 'source' ELSE 'past' END AS known_by, source, label
FROM linked WHERE source <> 'proposal' AND NOT chat
UNION ALL
SELECT i.id, 'hand', 'board', NULL FROM items i
WHERE i.id IN (SELECT item_id FROM made WHERE kind = 'item.create' AND origin = 'quick_input')
  AND NOT EXISTS (SELECT 1 FROM links l WHERE l.key = i.id AND l.source <> 'proposal')
  AND NOT EXISTS (SELECT 1 FROM linked l WHERE l.item_id = i.id AND l.chat)
  AND NOT EXISTS (SELECT 1 FROM made m WHERE m.item_id = i.id AND (m.origin <> 'quick_input' OR m.elsewhere))
  AND NOT EXISTS (
    SELECT 1 FROM (SELECT m.item_id, unnest(from_json(coalesce(m.input_links, '[]'), '["varchar"]')) AS url FROM made m) u
    WHERE u.item_id = i.id AND (u.url NOT IN (SELECT l.url FROM linked l WHERE l.url IS NOT NULL AND NOT l.chat)
                                OR u.url IN (SELECT l.url FROM linked l WHERE l.url IS NOT NULL AND l.chat)));

-- The sources that report what the person did there (sources[].activity).
CREATE OR REPLACE VIEW w.activity_sources AS
SELECT s->>'id' AS source, coalesce(s->>'label', s->>'id') AS label, s->'activity'->>'what' AS what,
       coalesce(s->'activity'->>'performer', 'unknown') AS performer,
       coalesce(TRY_CAST(s->>'conversations' AS BOOLEAN), true) AS conversations,
       coalesce(from_json(s->'activity'->'parts', '["varchar"]'), []) AS parts,
       coalesce(from_json(s->'activity'->'spaces', '["varchar"]'), []) AS spaces
FROM (SELECT unnest(from_json(coalesce((SELECT max(value) FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)
WHERE json_type(s->'activity') = 'OBJECT' AND (s->'collect'->>'kind') = 'skill';

-- What an agent's finished run came to, in one line: the first sentence of its result. Only
-- when neither its item nor what it points to (result_ref) is or may be a chat, since the
-- result may tell what was said there; a page nobody knows yet counts as one.
CREATE OR REPLACE VIEW w.run_lines AS
WITH clean AS (
  SELECT r.work_id, regexp_replace(regexp_replace(regexp_replace(r.result_md, '```.*?(```|$)', chr(10) || chr(10), 'gs'),
           '(?m)^\s*(#.*|\|.*|-{3,}|\*\*[^*]+\*\*)\s*$', chr(10), 'g'), '\n(\s*([-*+>]|[0-9]+[.)])\s)', chr(10) || chr(10) || '\1', 'g') AS text
  FROM runs r JOIN links k ON k.key = r.key JOIN recap_sources c ON c.source = k.source AND NOT c.conversations
  WHERE r.final_state = 'done' AND r.verb NOT IN ('reply', 'follow_up', 'request')
    AND NOT EXISTS (SELECT 1 FROM links o LEFT JOIN recap_sources oc ON oc.source = o.source WHERE (o.item_id = k.item_id OR o.url = r.result_ref OR o.key = r.result_ref) AND coalesce(oc.conversations, true))
    AND (coalesce(r.result_ref, '') NOT LIKE 'http%' OR EXISTS (SELECT 1 FROM links o WHERE o.url = r.result_ref)
         OR EXISTS (SELECT 1 FROM acts t JOIN recap_sources tc ON tc.source = t.source AND NOT tc.conversations WHERE t.url = r.result_ref AND t.source <> 'board' AND t.who <> 'agent'))
),
first AS (SELECT work_id, list_filter(string_split_regex(text, '\n\s*\n'), x -> trim(x, ' ' || chr(10)) <> '' AND NOT regexp_matches(x, ':\s*$'))[1] AS text FROM clean),
plain AS (
  SELECT work_id, trim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(text, '^\s*([-*+>]|[0-9]+[.)])\s+', ''),
           '\[([^\]]*)\]\([^)]*\)', '\1', 'g'), '\*\*|`', '', 'g'), '\s+', ' ', 'g')) AS text
  FROM first
),
sentence AS (SELECT work_id, coalesce(nullif(regexp_extract(text, '^(.*?[.!?])(\s+[\p{Lu}0-9]|$)', 1), ''), text) AS text FROM plain)
SELECT work_id, CASE WHEN length(text) <= 240 THEN text ELSE regexp_extract(left(text, 239), '^(.*)\s', 1) || '…' END AS line FROM sentence WHERE text <> '';

-- The channels and other shared rooms of a source: a conversation there is work, however few
-- people are in it. The setup names them (activity.spaces, each also one of its parts), since a
-- part may as well be a search that returns one-to-one chats. Anything else counts as a chat.
CREATE OR REPLACE VIEW w.team_spaces AS
SELECT DISTINCT source, space FROM (SELECT source, parts, unnest(spaces) AS space FROM activity_sources) WHERE list_contains(parts, space);

-- The staged acts with the one decision whether each may stay, for the guard and acts.json.
-- team_space: the row's space when the setup knows it. A space it does not know, or one given
-- to an item of another source's chats, contradicts itself: the row is judged as a chat, also
-- in a source without chats. Mail needs no size; neither does an event, but one that counts
-- two people in a source with chats, or is a chat the board knows, may be a chat.
CREATE OR REPLACE VIEW w.act_stage_checked AS
WITH named AS (
  SELECT t.*, s.source IS NOT NULL AS reports, s.label AS source_label, s.performer AS source_performer, s.conversations,
         coalesce(trim(t.space), '') <> '' AS claims_space,
         EXISTS (SELECT 1 FROM links l JOIN recap_sources c ON c.source = l.source AND c.conversations LEFT JOIN items i ON i.id = l.item_id
                 WHERE (l.key = t.object OR l.url = t.url) AND coalesce(i.family, '') <> 'meeting') AS known_chat,
         CASE WHEN NOT EXISTS (
           SELECT 1 FROM links l JOIN recap_sources c ON c.source = l.source AND c.conversations
           WHERE (l.key = t.object OR l.url = t.url) AND l.source <> t.source) THEN p.space END AS team_space
  FROM act_stage t LEFT JOIN activity_sources s ON s.source = t.source
  LEFT JOIN team_spaces p ON p.source = t.source AND p.space = t.space
)
SELECT *, NOT reports OR coalesce(private, false) OR (team_space IS NULL AND CASE
         WHEN members > 2 THEN false
         WHEN members IS NOT NULL THEN conversations OR claims_space OR verb IS DISTINCT FROM 'scheduled'
         ELSE claims_space OR known_chat OR (conversations AND verb IS DISTINCT FROM 'scheduled') END) AS refused
FROM named;

-- Agents' records that may not be here, by the same rule. The guard refuses new ones;
-- acts.json clears older ones.
CREATE OR REPLACE VIEW w.agent_acts_refused AS
SELECT g.*, g.rowid AS row_ref FROM agent_acts g LEFT JOIN recap_sources s ON s.source = g.source
LEFT JOIN team_spaces t ON t.source = g.source AND t.space = g.space
WHERE s.source IS NULL
   OR (t.space IS NULL AND (g.members <= 2 OR (g.members IS NULL AND (s.conversations OR coalesce(trim(g.space), '') <> ''))))
   OR (coalesce(g.members, 0) <= 2 AND EXISTS (
     SELECT 1 FROM links l JOIN recap_sources c ON c.source = l.source AND c.conversations
     WHERE (l.key = g.object OR l.url = g.url) AND (t.space IS NULL OR l.source <> g.source)));

-- Each source's days: complete when every part of it, read or listed in its setting, was
-- read completely that day.
CREATE OR REPLACE VIEW w.activity_days AS
SELECT r.source, r.day,
       bool_and(r.state = 'complete') AND len(list_filter(coalesce(any_value(s.parts), []), x -> NOT list_contains(list(r.part), x))) = 0 AS complete,
       bool_or(r.state = 'complete') AS any_complete
FROM act_reads r LEFT JOIN activity_sources s ON s.source = r.source GROUP BY r.source, r.day;

-- The days a source's activity is still to be read, as ranges, latest first: not read
-- yet, or read partially once (a day that stayed partial twice is a named gap). A part
-- the source cannot return is not asked for again.
CREATE OR REPLACE VIEW w.activity_wanted AS
WITH days AS (
  SELECT a.source, CAST(d.day AS DATE) AS day
  FROM activity_sources a
  JOIN (SELECT unnest(generate_series(CAST(history_from AS TIMESTAMP), CAST(today - 1 AS TIMESTAMP), INTERVAL 1 DAY)) AS day FROM recap_settings) d ON true
),
open AS (
  SELECT source, day, day - CAST(row_number() OVER (PARTITION BY source ORDER BY day) AS INTEGER) AS run
  FROM days
  WHERE NOT EXISTS (SELECT 1 FROM act_reads r WHERE r.source = days.source AND r.day = days.day)
     OR EXISTS (SELECT 1 FROM act_reads r WHERE r.source = days.source AND r.day = days.day AND r.state = 'partial' AND r.tries < 2)
     OR EXISTS (SELECT 1 FROM activity_sources s JOIN (SELECT source, unnest(parts) AS part FROM activity_sources) p ON p.source = s.source
                WHERE s.source = days.source AND NOT EXISTS (SELECT 1 FROM act_reads r WHERE r.source = days.source AND r.day = days.day AND r.part = p.part))
)
SELECT source, min(day) AS from_day, max(day) AS to_day,
       row_number() OVER (PARTITION BY source ORDER BY max(day) DESC) AS n
FROM open GROUP BY source, run;

-- The working days a recap may be about: the person did something (what is only on
-- their calendar does not count) or it has a recap, or a source could not be read, which
-- is no day off.
CREATE OR REPLACE VIEW w.recap_days AS
WITH d AS (
  SELECT CAST(unnest(generate_series(CAST(today - 35 AS TIMESTAMP), CAST(today - 1 AS TIMESTAMP), INTERVAL 1 DAY)) AS DATE) AS day, days
  FROM recap_settings
),
w AS (
  SELECT day,
         EXISTS (SELECT 1 FROM acts a WHERE a.day = d.day AND a.who IN ('me', 'unknown') AND a.verb <> 'scheduled')
           OR EXISTS (SELECT 1 FROM recaps r WHERE r.period = 'day' AND r.starts_on = d.day AND r.digest <> 'quiet') AS active,
         EXISTS (SELECT 1 FROM activity_sources s WHERE NOT EXISTS (
           SELECT 1 FROM activity_days r WHERE r.source = s.source AND r.day = d.day AND r.any_complete)) AS unread
  FROM d WHERE list_contains(days, CAST(isodow(day) AS INTEGER))
)
SELECT day, active, unread FROM w;

-- Every period a recap may cover now: the last five working days with something in
-- them, each with the days off after it; the last four weeks, and from Thursday this
-- one so far; last month. facts: what the period's recap was written from.
CREATE OR REPLACE VIEW w.recap_periods AS
WITH s AS (SELECT * FROM recap_settings),
day AS (
  SELECT day AS starts_on, CAST(coalesce(lead(day) OVER (ORDER BY day), s.today) AS DATE) - 1 AS ends_on,
         row_number() OVER (ORDER BY day DESC) AS n, active
  FROM recap_days, s WHERE active OR unread
),
period AS (
  SELECT 'day' AS period, starts_on, ends_on, n FROM day WHERE n <= 5 AND (active OR n = 1)
  UNION ALL
  SELECT 'week', w.start, least(w.start + 6, s.today - 1), w.n + 1
  FROM s JOIN (SELECT CAST(date_trunc('week', s.today) AS DATE) - CAST(t.n AS INTEGER) * 7 AS start, t.n FROM s JOIN range(0, 5) t(n) ON true) w ON true
  WHERE w.n > 0 OR isodow(s.today) >= 4
  UNION ALL
  SELECT 'month', CAST(date_trunc('month', s.today) - INTERVAL 1 MONTH AS DATE), CAST(date_trunc('month', s.today) AS DATE) - 1, 1 FROM s
)
SELECT p.period, p.starts_on, p.ends_on, p.n, count(a.key) AS facts,
       -- 'v4': how lines are written; a new number writes the unedited recaps again.
       md5('v4' || coalesce(string_agg(a.key || '=' || a.who || coalesce(a.agent, ''), '|' ORDER BY a.key), '')) AS digest,
       CASE WHEN p.period = 'day' THEN (SELECT list(d.day ORDER BY d.day) FROM recap_days d WHERE d.day > p.starts_on AND d.day <= p.ends_on) END AS skipped
FROM period p LEFT JOIN acts a ON a.verb <> 'scheduled' AND a.day BETWEEN p.starts_on AND p.ends_on
GROUP BY p.period, p.starts_on, p.ends_on, p.n
HAVING count(a.key) > 0 OR (p.period = 'day' AND p.n = 1);

-- Every period with a recap or something to write, once. A recap keeps the end its period
-- had when it was written, while the period may still grow (days off after a day, a running
-- week): the period as it is now wins, and a recap counts only once its period has left
-- w.recap_periods.
CREATE OR REPLACE VIEW w.recap_spans AS
SELECT period, starts_on, coalesce(p.ends_on, r.ends_on) AS ends_on
FROM recap_periods p FULL JOIN recaps r USING (period, starts_on);

-- What to write now: periods without a recap, and recaps the person has not edited
-- whose facts changed since (a late fact, a performer resolved later).
CREATE OR REPLACE VIEW w.recap_due AS
SELECT p.*, row_number() OVER (ORDER BY p.n > 1, p.period <> 'day', p.period <> 'week', p.n, p.starts_on DESC) AS due_rank
FROM recap_periods p LEFT JOIN recaps r ON r.period = p.period AND r.starts_on = p.starts_on
WHERE r.period IS NULL
   OR ((r.digest <> p.digest OR r.ends_on <> p.ends_on)
       AND NOT EXISTS (SELECT 1 FROM recap_lines l WHERE l.period = r.period AND l.starts_on = r.starts_on AND l.person_at IS NOT NULL))
QUALIFY due_rank <= 8;

-- The words of a recap's own text (its headings, days and months), in its language.
CREATE OR REPLACE VIEW w.recap_words AS
SELECT * FROM (VALUES
  ('en', 'Yesterday', 'Week', '{day} {date}', 'as of {date}',
   ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'],
   ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'],
   ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'], '',
   MAP {'done': 'Done', 'since': 'Since then', 'open': 'Still open', 'today': 'Today', 'blocked': 'Blocked', 'topic': 'By topic', 'carried': 'Carried over', 'outcome': 'Main outcomes', 'missed': 'Didn''t happen'},
   'Nothing was recorded on {days}.', 'and', ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']),
  ('cs', 'Včera', 'Týden', '{day} {date}', 'stav k {date}',
   ['pondělí', 'úterý', 'středa', 'čtvrtek', 'pátek', 'sobota', 'neděle'],
   ['ledna', 'února', 'března', 'dubna', 'května', 'června', 'července', 'srpna', 'září', 'října', 'listopadu', 'prosince'],
   ['Leden', 'Únor', 'Březen', 'Duben', 'Květen', 'Červen', 'Červenec', 'Srpen', 'Září', 'Říjen', 'Listopad', 'Prosinec'], '.',
   MAP {'done': 'Hotovo', 'since': 'Od té doby', 'open': 'Pořád otevřené', 'today': 'Dnes', 'blocked': 'Blokované', 'topic': 'Podle témat', 'carried': 'Přechází dál', 'outcome': 'Hlavní výsledky', 'missed': 'Nestihlo se'},
   '{days} se nic nezaznamenalo.', 'a', ['v pondělí', 'v úterý', 've středu', 've čtvrtek', 'v pátek', 'v sobotu', 'v neděli'])
) t(language, yesterday, week, day_label, as_of, weekdays, months, month_names, dot, sections, nothing, conjunction, on_days);

-- The working days of a day's recap on which nothing was recorded, as the sentence that says so.
CREATE OR REPLACE VIEW w.recap_empty_days AS
SELECT period, starts_on, section, upper(left(text, 1)) || substr(text, 2) AS text, days
FROM (
  SELECT p.period, p.starts_on, CASE WHEN d.day = p.starts_on THEN 'done' ELSE 'since' END AS section,
         replace(any_value(w.nothing), '{days}', regexp_replace(string_agg(w.on_days[isodow(d.day)], ', ' ORDER BY d.day), ', ([^,]*)$', ' ' || any_value(w.conjunction) || ' \1')) AS text, list(d.day ORDER BY d.day) AS days
  FROM recap_periods p JOIN recap_days d ON d.day BETWEEN p.starts_on AND p.ends_on
  JOIN recap_settings z ON true JOIN recap_words w ON w.language = z.language
  WHERE p.period = 'day' AND NOT EXISTS (SELECT 1 FROM acts a WHERE a.day = d.day AND a.verb <> 'scheduled')
  -- More than a week of them is time off, not a day to mention.
  GROUP BY ALL HAVING count(*) <= 5
);

-- What the writer reads, what matters most first. what is only on the calendar is no
-- evidence, so it is not here. work: the piece of work, all facts of one item or object.
-- importance: 1 a finished milestone or large piece of work (marked by its source, named so
-- in its title, or four facts and more), 2 finished work with several facts, 3 a single
-- finished thing, decision or agent's run with a result, 4 the rest.
CREATE OR REPLACE VIEW w.recap_facts AS
WITH f AS (
  SELECT d.period, d.starts_on, a.key, a.day, a."at", a.who, a.agent, a.verb, a.title, a.line, coalesce(s.label, a.source) AS source,
         i.title AS item, a.item_id, coalesce(a.item_id, a.object) AS work,
         a.verb = 'finished' AND (coalesce(a.milestone, false) OR EXISTS (SELECT 1 FROM (VALUES (a.title), (i.title)) t(x)
           WHERE regexp_matches(lower(x), '(^|[^\p{L}])(milestones?|epic|cut-?over|go-?live|launch|migrat(e|ed|ion)|decommission(ed|ing)?|milník|spuštění|migrace|přechod)([^\p{L}]|$)')
             AND NOT regexp_matches(lower(x), '^\W*(fix|hotfix|bugfix|typo|chore|docs?|test|tests|bump|refactor|style|build|oprava|opravit)([^\p{L}]|$)'))) AS big,
         regexp_matches(lower(a.title), '^\W*(fix|hotfix|bugfix|typo|chore|docs?|test|tests|bump|refactor|style|build|oprava|opravit)([^\p{L}]|$)') AS small
  FROM recap_due d JOIN acts a ON a.day BETWEEN d.starts_on AND d.ends_on AND a.verb <> 'scheduled'
  LEFT JOIN (SELECT x.id, l.title FROM items x JOIN links l ON l.key = x.id JOIN recap_sources c ON c.source = l.source AND NOT c.conversations) i ON i.id = a.item_id
  LEFT JOIN activity_sources s ON s.source = a.source
),
weighed AS (
  SELECT *, count(*) OVER part AS work_facts, max("at") OVER part AS work_at, bool_or(big) OVER part AS work_big, bool_and(small) OVER part AS work_small,
         bool_or(verb = 'finished') OVER part AS work_done,
         bool_or(verb = 'decided' OR (who = 'agent' AND line LIKE '% %')) OVER part AS work_told
  FROM f WINDOW part AS (PARTITION BY period, starts_on, work)
),
ranked AS (
  SELECT *, CASE WHEN work_big OR (work_done AND work_facts >= 4 AND NOT work_small) THEN 1 WHEN work_done AND work_facts >= 2 THEN 2
                 WHEN work_done OR work_told THEN 3 ELSE 4 END AS importance
  FROM weighed
)
SELECT period, starts_on, importance, work, work_facts, key, day, who, agent, verb, title, line, source, item, item_id,
       row_number() OVER (PARTITION BY period, starts_on ORDER BY importance, work_big DESC, work_facts DESC, work_at DESC, work,
         list_position(['finished', 'decided', 'reviewed', 'progressed', 'replied'], verb), "at" DESC) AS n,
       count(*) OVER (PARTITION BY period, starts_on) AS of
FROM ranked QUALIFY n <= 250;

-- What a recap line about an item rests on; the merge confirms and the check compares it.
CREATE OR REPLACE VIEW w.recap_versions AS
SELECT l.key, md5(concat_ws('|', l.title, l.state, coalesce(l.owner, ''), coalesce(l.waiting_on, ''), coalesce(CAST(l.last_seen_at AS VARCHAR), ''),
         coalesce(CAST(l.last_verified_at AS VARCHAR), ''), coalesce(CAST(l.missing_since AS VARCHAR), ''))) AS version
FROM links l;

-- The open work a recap may name (recap_allowed): what is the person's move, what they wait for
-- and what they added. An item may link a chat besides, so only what its own source says is
-- told, not the curation's words; of a hand-added one, the person's.
-- seen_on: the day it was last known to be so; what the person added is known by the board, a
-- removed source's item stays at its last read. changed_on: when it last changed.
CREATE OR REPLACE VIEW w.recap_items AS
SELECT f.id AS item_id, coalesce(l.title, f.title) AS title, f.bucket, f.rank, coalesce(l.state, f.lane) AS status,
       CASE WHEN a.known_by = 'hand' THEN f.owner ELSE l.owner END AS owner,
       CASE WHEN a.known_by = 'hand' THEN f.waiting_on ELSE l.waiting_on END AS waiting_on,
       CASE WHEN a.known_by = 'hand' THEN f.waiting_on ELSE coalesce(TRY_CAST(l.attrs->'names' AS MAP(VARCHAR, VARCHAR))[l.waiting_on], l.waiting_on) END AS waiting_name,
       a.source, a.label AS source_label, a.known_by, CASE WHEN a.known_by = 'hand' THEN f.url ELSE l.url END AS url,
       l.last_activity_at, coalesce(l.first_seen_at, f.first_seen_at) AS first_seen_at,
       CASE WHEN a.known_by = 'hand' THEN z.today
            WHEN l.missing_since IS NULL THEN CAST(timezone(z.zone, least(l.last_seen_at, l.last_verified_at)) AS DATE) END AS seen_on,
       CAST(timezone(z.zone, CASE WHEN a.known_by = 'hand' THEN greatest(f.first_seen_at, f.updated_at, f.person_at)
                                  ELSE coalesce(greatest(l.last_activity_at, l.updated_at), greatest(f.first_seen_at, f.updated_at)) END) AS DATE) AS changed_on,
       coalesce(v.version, md5(concat_ws('|', f.title, f.lane, coalesce(f.owner, ''), coalesce(f.waiting_on, ''), coalesce(CAST(f.due_at AS VARCHAR), ''),
         coalesce(CAST(f.updated_at AS VARCHAR), ''), coalesce(CAST(f.person_at AS VARCHAR), '')))) AS version
FROM board_focus f JOIN recap_allowed a ON a.item_id = f.id JOIN recap_settings z ON true
LEFT JOIN links l ON l.key = f.id AND a.known_by <> 'hand' LEFT JOIN recap_versions v ON v.key = l.key
WHERE f.bucket IN ('top', 'next', 'waiting')
   OR (a.known_by = 'hand' AND f.bucket IN ('more', 'triage', 'watch'))
   OR f.id IN (SELECT t.item_id FROM acts t JOIN recap_settings s ON t.day >= s.today - 7);

-- How far each source is known completely, for a sentence that something did not happen.
-- known_from, known_to: its items, by the sweeps' complete reads (to today when the last
-- read was complete, else to the last complete one).
CREATE OR REPLACE VIEW w.source_known AS
SELECT src.source, src.label, h.known_from,
       CASE WHEN h.source IS NULL OR h.ok_at IS NULL THEN NULL
            WHEN h.gap_since IS NULL AND NOT coalesce(h.partial, false) AND CAST(timezone(s.zone, h.ok_at) AS DATE) = s.today THEN s.today
            ELSE least(CAST(timezone(s.zone, h.ok_at) AS DATE), s.today - 1) END AS known_to,
       src.source IN (SELECT source FROM activity_sources) AS reports
FROM (SELECT x->>'id' AS source, coalesce(x->>'label', x->>'id') AS label
      FROM (SELECT unnest(from_json(coalesce((SELECT max(value) FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS x)) src
JOIN recap_settings s ON true
LEFT JOIN (SELECT sh.*, (SELECT CAST(timezone(max(z.zone), min(w2.started_at)) AS DATE) FROM sweeps w2 JOIN recap_settings z ON true
                         WHERE w2.item_key IS NULL AND list_contains(from_json(coalesce(CAST(w2.coverage AS VARCHAR), '[]'), '["varchar"]'), sh.source)) AS known_from
           FROM source_health sh) h ON h.source = src.source;

-- Each reporting source's activity over a period: the first day not read completely.
CREATE OR REPLACE VIEW w.recap_coverage AS
SELECT p.period, p.starts_on, s.source, s.label, count(*) AS days, count(*) FILTER (WHERE r.complete) AS complete_days,
       min(d.day) FILTER (WHERE r.complete) AS first_complete, max(d.day) FILTER (WHERE r.complete) AS last_complete,
       min(d.day) FILTER (WHERE r.complete IS NOT TRUE) AS first_missing
FROM recap_spans p
JOIN activity_sources s ON true
JOIN (SELECT CAST(unnest(generate_series(CAST(least(today - 62, coalesce((SELECT min(starts_on) FROM recaps), today)) AS TIMESTAMP), CAST(today - 1 AS TIMESTAMP), INTERVAL 1 DAY)) AS DATE) AS day FROM recap_settings) d
  ON d.day BETWEEN p.starts_on AND p.ends_on
LEFT JOIN activity_days r ON r.source = s.source AND r.day = d.day
GROUP BY ALL;

-- A period's title in a language: "Yesterday, Monday 14 December", "7–13 December", "November 2026".
CREATE OR REPLACE VIEW w.recap_titles AS
SELECT p.period, p.starts_on, p.ends_on, w.language,
       CASE p.period
         WHEN 'day' THEN CASE WHEN p.starts_on = s.today - 1 THEN w.yesterday || ', ' ELSE '' END
                         || w.weekdays[isodow(p.starts_on)] || ' ' || day(p.starts_on) || w.dot || ' ' || w.months[month(p.starts_on)]
         WHEN 'week' THEN day(p.starts_on) || w.dot || CASE WHEN month(p.starts_on) <> month(p.week_end) THEN ' ' || w.months[month(p.starts_on)] || ' ' ELSE '' END
                          || '–' || CASE WHEN month(p.starts_on) <> month(p.week_end) THEN ' ' ELSE '' END
                          || day(p.week_end) || w.dot || ' ' || w.months[month(p.week_end)]
         ELSE w.month_names[month(p.starts_on)] || ' ' || year(p.starts_on) END AS title
FROM (SELECT *, starts_on + 6 AS week_end FROM recap_spans) p JOIN recap_settings s ON true JOIN recap_words w ON true;

-- A recap's lines as they read: the person's own wording first, without what they
-- left out; a line whose absence was only read up to a day says so.
CREATE OR REPLACE VIEW w.recap_text AS
SELECT l.period || ':' || l.starts_on || ':' || l.n AS id, l.period, l.starts_on, l.n, l.section, l.topic, l.area, l.agents,
       coalesce(l.person_text, l.text) AS own_text,
       CASE WHEN l.section = 'lead' OR l.topic IS NULL THEN '' ELSE l.topic || '. ' END || coalesce(l.person_text, l.text)
         || CASE WHEN l.as_of IS NULL OR l.person_text IS NOT NULL OR (l.as_of = z.today AND r.ends_on >= z.today - 1) THEN ''
                 ELSE ' (' || replace(w.as_of, '{date}', day(l.as_of) || w.dot || ' ' || w.months[month(l.as_of)]) || ')' END AS text,
       w.sections[l.section] AS heading,
       list_position(['lead', 'done', 'since', 'topic', 'outcome', 'open', 'carried', 'missed', 'today', 'blocked'], l.section) AS section_rank,
       l.evidence, l.person_at, r.language
FROM recap_lines l JOIN recaps r ON r.period = l.period AND r.starts_on = l.starts_on
JOIN recap_words w ON w.language = CASE WHEN r.language = 'cs' THEN 'cs' ELSE 'en' END
JOIN recap_settings z ON true
WHERE NOT coalesce(l.left_out, false) AND coalesce(l.person_text, l.text) <> '';

-- How much was recorded, by verb: a piece of work counts once in each column. unknown
-- is what was done under the person's account by nobody named.
CREATE OR REPLACE VIEW w.recap_counts AS
SELECT p.period, p.starts_on, a.verb,
       count(DISTINCT coalesce(a.item_id, a.object)) FILTER (WHERE a.who = 'me') AS me,
       count(DISTINCT coalesce(a.item_id, a.object)) FILTER (WHERE a.who = 'agent') AS agents,
       count(DISTINCT coalesce(a.item_id, a.object)) FILTER (WHERE a.who = 'unknown') AS unknown
FROM recap_spans p
JOIN acts a ON a.day BETWEEN p.starts_on AND p.ends_on
GROUP BY ALL;
