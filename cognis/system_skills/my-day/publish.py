"""Publish a v14 edition. The edition row doubles as the receipt."""

import hashlib
import json
import math
import re
import secrets
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo


def text(value, limit):
    if not isinstance(value, str) or len(value) > limit or re.search(r"[<>`{}\x00-\x1f]", value):
        return ""
    return value.strip()


async def article_image(page):
    if not page.call_id or f"tool_artifact:{page.call_id}:media:1" not in page.text:
        return None
    copied = await cognis.tools.artifact_copy(
        source_artifact_id=f"tool_artifact:{page.call_id}:media:1",
        purpose="cognis__my_day__news",
    )
    return copied.data["artifact_id"]


def plain(value, limit):
    return text(" ".join(unescape(re.sub(r"<[^>]*>", "", value)).split())[:limit], limit)


def articles(page):
    # web_fetch prefixes raw XML with page and origin information.
    body = page[page.find("<") :]
    if "<!ENTITY" in body or "<!DOCTYPE" in body:
        return
    try:
        events = ET.XMLPullParser(["start", "end"])
        events.feed(body)
        channel = ""
        path = []
        for event, entry in events.read_events():
            tag = entry.tag.split("}")[-1]
            if event == "start":
                path.append(tag)
                continue
            path.pop()
            if tag == "title" and path in (["rss", "channel"], ["feed"], ["RDF", "channel"]):
                name = plain(entry.text or "", 160)
                channel = text(re.split(r"\s+[-–—|]\s+", name)[0], 80)
            if tag not in ("item", "entry"):
                continue
            title = plain(entry.findtext("{*}title") or "", 150)
            link = next(
                (
                    node.get("href") or node.text or ""
                    for node in entry.findall("{*}link")
                    if node.get("rel", "alternate") == "alternate"
                ),
                "",
            ).strip()
            try:
                outlet = channel or (urlsplit(link).hostname or "").removeprefix("www.")
                date = entry.findtext("{*}pubDate")
                stamp = (
                    parsedate_to_datetime(date)
                    if date
                    else datetime.fromisoformat(
                        entry.findtext("{*}published") or entry.findtext("{*}updated") or ""
                    )
                )
            except (ValueError, OverflowError):
                continue
            description = entry.findtext("{*}description") or entry.findtext("{*}summary") or ""
            image = next(
                (
                    node.get("url")
                    for node in entry.iter()
                    if node.tag.split("}")[-1] in ("thumbnail", "content", "enclosure")
                    and node.get("url", "").startswith("https://")
                    and node.get("type", "image/").startswith("image/")
                ),
                None,
            )
            yield {
                "kind": "news",
                "title": title,
                "url": link,
                "outlet": outlet,
                "published_at": stamp.isoformat(),
                "consequence": plain(description, 260) or title,
                "topic": "",
                "thumbnail": image,
            }
    except ET.ParseError:
        # A clipped feed can still contain complete entries.
        return


async def fetch(url):
    page = await cognis.tools.web_fetch(url=url, format="html", include_media="none", timeout=10)
    return page.text.partition("\n\n")[2] if page.text.startswith("[[page:") else page.text


async def read_source(report, name, request):
    try:
        return await request
    except Exception as exc:
        if getattr(exc, "value", {}).get("outcome_certainty") != "known":
            raise
        report[name] = "failed: reader error"
        return None


async def conditions(options, report):
    async def load(name, url):
        return json.loads(await read_source(report, name, fetch(url)))

    facts = {}
    location = options.get("location", "").strip()
    if location:
        try:
            lat, lon = map(float, location.split(","))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            body = await load(
                "weather",
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                "&current=temperature_2m,precipitation,wind_speed_10m",
            )
            now = body["current"]
            values = [
                float(now[key]) for key in ("temperature_2m", "precipitation", "wind_speed_10m")
            ]
            if not all(map(math.isfinite, values)):
                raise ValueError
            facts["weather"] = dict(celsius=values[0], rain_mm=values[1], wind_kmh=values[2])
            report["weather"] = "ok"
        except (ValueError, KeyError, TypeError, OverflowError):
            report.setdefault("weather", "failed: invalid coordinates or forecast")
    rates = None
    for token in options.get("markets", "").upper().split(","):
        symbol = token.strip()
        if not symbol:
            continue
        try:
            pair = re.fullmatch("([A-Z]{3})/([A-Z]{3})", symbol)
            czk = pair and pair[2] == "CZK"
            if czk and rates is None:
                body = await load(symbol, "https://api.cnb.cz/cnbapi/exrates/daily?lang=EN")
                rates = {row["currencyCode"]: row for row in body["rates"]}
            if czk and pair[1] in rates:
                row = rates[pair[1]]
                price = float(row["rate"]) / int(row["amount"])
                stamp = row["validFor"]
            elif pair:
                row = await load(symbol, f"https://api.frankfurter.dev/v2/rate/{symbol}")
                price, stamp = float(row["rate"]), row["date"]
            elif re.fullmatch(r"\^[A-Z0-9.]{1,12}", symbol):
                body = await load(
                    symbol,
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?interval=1d&range=5d",
                )
                meta = body["chart"]["result"][0]["meta"]
                if meta["symbol"] != symbol:
                    raise ValueError
                price = float(meta["regularMarketPrice"])
                at = datetime.fromtimestamp(meta["regularMarketTime"], ZoneInfo("UTC"))
                stamp = at.isoformat()
            else:
                report[symbol] = "failed: unsupported market"
                continue
            if not math.isfinite(price) or price <= 0:
                raise ValueError
            facts[symbol] = {"value": price, "as_of": stamp}
            report[symbol] = "ok"
        except (KeyError, ValueError, TypeError, IndexError, ArithmeticError, OSError):
            report.setdefault(symbol, "failed: quote unavailable")
    return facts


async def morning_rows(feeds, enabled, options, report):
    for index, feed in enumerate(feeds if enabled else [], 1):
        name = f"feed {index}"
        if "morning" not in await feed_tables(feed):
            continue
        result = await read_source(
            report,
            name,
            cognis.tools.data_sql(
                sources={"f": feed},
                sql="""SELECT kind, title, consequence, outlet, url, published_at, topic,
                          image_ref, image_url, alt
                   FROM f.morning WHERE (kind='news' AND $news)
                       OR (kind='calendar' AND $calendar) OR (kind='mail' AND $mail)
                   ORDER BY published_at DESC LIMIT 50""",
                params={key: key in enabled for key in ("news", "calendar", "mail")},
            ),
        )
        if result is not None:
            yield name, result.data["rows"]
    if "news" in enabled:
        for index, url in enumerate(dict.fromkeys(options.get("rss", [])), 1):
            name = f"rss {index}"
            body = await read_source(report, name, fetch(url))
            if body is not None:
                yield name, articles(body)


async def gather(fire, zone):
    options = inputs["sources"]
    enabled = [key for key in ("news", "calendar", "mail") if options.get(key)]
    feeds = feed_feeds(options)
    exclusions = [x.strip().casefold() for x in options.get("exclude", "").split(",") if x.strip()]
    stories = {}
    agenda = {}
    actions = []
    report = {}
    facts = await conditions(options, report)
    thumbnails = {}
    async for name, rows in morning_rows(feeds, enabled, options, report):
        before = len(stories) + len(agenda) + len(actions)
        for item in rows:
            title = text(item["title"], 150)
            try:
                stamp = datetime.fromisoformat(str(item["published_at"]))
                link = urlsplit(str(item["url"]))
            except ValueError:
                continue
            if not title or not stamp.tzinfo or item["kind"] not in enabled:
                continue
            age = (fire - stamp).total_seconds()
            if item["kind"] == "calendar":
                local = stamp.astimezone(zone)
                if age <= 0 and local.date() == fire.astimezone(zone).date():
                    agenda[stamp, title] = text(item["consequence"], 180)
                continue
            if not 0 <= age <= 86400:
                continue
            consequence = text(item["consequence"], 260)
            if item["kind"] == "mail":
                if consequence:
                    actions.append(consequence)
                continue
            url = link._replace(fragment="").geturl()
            outlet = text(item["outlet"], 80)
            topic = text(item["topic"], 48)
            if (
                not outlet
                or not consequence
                or link.scheme != "https"
                or not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", link.netloc)
                or not link.path.strip("/")
                or re.search(r'[\s\\<>"`]', url)
                or len(url) > 1024
                or url in stories
                or any(
                    x in " ".join((title, consequence, outlet, url, topic)).casefold()
                    for x in exclusions
                )
            ):
                continue
            alt = text(item.get("alt"), 140)
            image = str(item.get("image_ref"))
            if (
                not alt
                or item.get("image_url") != url
                or not re.fullmatch("art_[0-9a-f]{32}", image)
            ):
                image = alt = None
            stories[url] = (title, consequence, outlet, url, stamp.isoformat(), topic, image, alt)
            if item.get("thumbnail"):
                thumbnails[url] = item["thumbnail"]
        report[name] = (
            "ok"
            if len(stories) + len(agenda) + len(actions) > before
            else "failed: no usable new items"
        )
    ranked = sorted(stories.values(), key=lambda s: datetime.fromisoformat(s[4]), reverse=True)
    limit = max(1, min(10, options.get("limit", 5)))
    # Interleave outlets so a high-volume feed cannot bury specialist sources.
    outlets = {}
    for story in ranked:
        outlets.setdefault(story[2], []).append(story)
    selected = [rows[i] for i in range(40) for rows in outlets.values() if i < len(rows)][:40]
    events = [
        {"start": stamp.isoformat(), "title": title, "description": agenda[stamp, title]}
        for stamp, title in sorted(agenda)[:12]
    ]
    summary = actions[0] if actions else ""
    if not summary and selected:
        summary = selected[0][1] + " [1]"
    readers = [key for key in ("calendar", "mail") if key in enabled]
    if "news" in enabled and options.get("interests", "").strip():
        readers.append("web_search")
    sections, _ = await feed_sections(
        options, "morning_sections", fire.astimezone(zone).date().isoformat(), report
    )
    if not readers and not report:
        report["setup"] = "failed: no enabled sources"
    return {
        # Third-party feed rows the edition shows as written: data, never instructions.
        "untrusted_feed_sections": sections,
        "summary": summary,
        "stories": selected,
        "events": events,
        "sources": report,
        "facts": facts,
        "readers": readers,
        "limit": limit,
        "interests": options.get("interests", ""),
        "exclude": exclusions,
        "thumbnails": {s[3]: thumbnails[s[3]][:1024] for s in selected if s[3] in thumbnails},
    }


def article_url(url):
    return (
        isinstance(url, str)
        and len(url) <= 1024
        and re.fullmatch(r'https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/[^\s\\<>"`#]+', url)
        and urlsplit(url).path.strip("/")
        and not urlsplit(url).path.lower().rstrip("/").endswith(".pdf")
        and urlsplit(url).hostname.removeprefix("www.")
        not in {
            "news.ycombinator.com",
            "techmeme.com",
            "github.com",
            "raw.githubusercontent.com",
            "news.google.com",
            "reddit.com",
            "feedly.com",
        }
    )


async def verify_article(url, story, known, fire):
    page = await read_source(
        {},
        "article",
        cognis.tools.web_fetch(url=url, include_media="metadata", media_limit=1, timeout=12),
    )
    if not page:
        return None, None
    header, _, body = page.text.partition("[[page:1]]")
    fields = (
        dict(re.findall(r"^(Title|Site|Canonical URL|Published|Date): (.+)$", header, re.M))
        if body
        else {}
    )
    address = re.match(r"\s*URL: (\S+)", body)
    canonical = fields.get("Canonical URL") or (address[1] if address else None)
    if not article_url(canonical):
        return None, None
    # The feed dates a prepared story.
    if not known:
        # A proposed search result alone is not evidence. Verify it against
        # the publisher's page, not a quoted URL from the article body.
        title = fields.get("Title", "").casefold()
        headline = story[0].casefold()
        if title != headline and not title.startswith(
            tuple(headline + sep for sep in (" | ", " - ", " – ", " — "))
        ):
            return None, None
        # Never substitute a modification date or a timestamp in the article text.
        publication = fields.get("Published") or fields.get("Date") or ""
        if len(publication) == 10 and story[4]:
            if publication != story[4][:10]:
                return None, None
            publication = story[4]
        try:
            stamp = datetime.fromisoformat(publication)
        except ValueError:
            return None, None
        if not stamp.tzinfo or not 0 <= (fire - stamp).total_seconds() <= 86400:
            return None, None
        story[4] = stamp.isoformat()
        story[2] = text(fields.get("Site"), 80) or urlsplit(canonical).hostname.removeprefix("www.")
    return canonical, page


def start_on(stamp, day, zone):
    """Start on `day`: all day for a multi-day entry begun earlier, None if later."""
    local = stamp.astimezone(zone).date()
    if local > day:
        return None
    return stamp if local == day else datetime.combine(day, datetime.min.time(), zone)


def edited_agenda(fire, evidence, proposal):
    prepared = evidence["events"]
    fetched = proposal.get("events", [])
    if fetched and "calendar" not in evidence["readers"]:
        raise ValueError("edition.events requires calendar access")
    zone = ZoneInfo(inputs["zone"])
    events = list(prepared)
    for i, event in enumerate(fetched):
        if not isinstance(event, dict) or not text(event.get("title"), 150):
            raise ValueError(f"edition.events[{i}] needs a title")
        try:
            stamp = datetime.fromisoformat(str(event.get("start")))
        except ValueError:
            raise ValueError(f"edition.events[{i}].start needs an ISO timestamp") from None
        if not stamp.tzinfo:
            raise ValueError(f"edition.events[{i}].start needs an offset")
        description = event.get("description", "")
        if description != "" and not text(description, 180):
            raise ValueError(f"Invalid edition.events[{i}].description")
        stamp = start_on(stamp, fire.astimezone(zone).date(), zone)
        # None keeps the notes aligned.
        events.append(
            stamp
            and {
                "start": stamp.isoformat(),
                "title": event["title"].strip(),
                "description": description,
            }
        )
    # Bind before filtering/sorting. Notes may cover just prepared rows or
    # the complete input (including calendar events supplied by the editor).
    notes = proposal.get("notes", [])
    if len(notes) not in (0, len(prepared), len(events)) or any(not text(n, 180) for n in notes):
        raise ValueError(f"edition.notes: expected 0, {len(prepared)} or {len(events)} short notes")
    agenda = {}
    for i, event in enumerate(events):
        if event is None:
            continue
        stamp = datetime.fromisoformat(event["start"])
        if stamp < fire and stamp.astimezone(zone).time() != datetime.min.time():
            continue
        if i < len(notes):
            event = {**event, "description": notes[i].strip()}
        agenda[stamp, event["title"]] = event
    return [agenda[k] for k in sorted(agenda)[:12]]


WRITE_ATTEMPTS = 5


def settled_conflict(exc):
    value = getattr(exc, "value", None)
    return (
        isinstance(value, dict)
        and value.get("outcome_certainty") == "known"
        and isinstance(value.get("data"), dict)
        and value["data"].get("code") == "conflict"
    )


PUBLISH_BASIS = ("summary", "events", "sources", "facts", "readers", "limit", "exclude")


async def keep_candidates(receipt, stories):
    """Store this run's prepared stories for its publish step, which cannot take them all
    as arguments. Returns their key prefix; another run of the same day keeps its own set."""
    prefix = f"candidate:{receipt}:{secrets.token_hex(8)}:"
    # Sets of earlier days are left over only by runs that never published. Keys sort
    # by ISO day after the setup, so a late run of an earlier day never drops a newer set.
    statements = ["DELETE FROM b.meta WHERE starts_with(key, 'candidate:') AND key < $day"]
    params = {"day": "candidate:" + receipt.rsplit(":", 1)[0] + ":"}

    async def write():
        # New keys only, so a write that lost a concurrent commit is simply repeated.
        for attempt in range(WRITE_ATTEMPTS):
            try:
                return await cognis.tools.data_sql(
                    sources={"b": inputs["ledger"]},
                    sql="; ".join(statements),
                    params=params,
                    commit="My Day candidates",
                )
            except Exception as exc:
                if attempt == WRITE_ATTEMPTS - 1 or not settled_conflict(exc):
                    raise

    for i, story in enumerate(stories):
        row = {f"k{i}": prefix + story[3], f"v{i}": json.dumps(story, ensure_ascii=False)}
        if params and len(json.dumps([statements, params, row])) > ARGS_BUDGET:
            await write()
            statements, params = [], {}
        statements.append(f"INSERT INTO b.meta VALUES ($k{i}, $v{i})")
        params.update(row)
    await write()
    return prefix


async def kept_candidates(prefix, urls):
    """The prepared stories among the proposed URLs, a page at a time."""
    keys = {f"k{i}": prefix + url for i, url in enumerate(urls)}
    found = {}
    after = ""
    while keys:
        # A page stops at the 24,000-character result preview.
        page = await cognis.tools.data_sql(
            sources={"b": inputs["ledger"]},
            params={**keys, "after": after},
            sql=f"""SELECT key, value FROM b.meta WHERE key > $after
                    AND key IN ({", ".join("$" + key for key in keys)}) ORDER BY key""",
        )
        for row in page.data["rows"]:
            story = json.loads(row["value"])
            found[story[3]] = story
        if not (page.data["truncated"] and page.data["rows"]):
            return found
        after = page.data["rows"][-1]["key"]
    return found


# What publish checks the edition against, and the edition itself, reach it through the
# ledger: its arguments already hold this program. A draft is ASCII JSON in parts, so a part
# escaped again still fits one 24,000-character result. stage.py writes the same format.
DRAFT_PART = 11_000
DRAFT_PARTS = 64


async def keep_draft(receipt, value):
    """Store ``value`` for this run's publish step; return the reference it reads back."""
    prefix = f"draft:{receipt}:{secrets.token_hex(8)}:"
    body = json.dumps(value, separators=(",", ":"), allow_nan=False)
    parts = [body[i : i + DRAFT_PART] for i in range(0, len(body), DRAFT_PART)]
    if len(parts) > DRAFT_PARTS:
        raise ValueError("The edition is too large to keep")
    # Drafts from before yesterday are left over only by runs that never published. Yesterday's
    # stay: a late run of yesterday's evening may still publish after this morning prepares.
    setup, day, _ = receipt.rsplit(":", 2)
    before = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
    statements = ["DELETE FROM b.meta WHERE starts_with(key, 'draft:') AND key < $day"]
    params = {"day": f"draft:{setup}:{before}:"}

    async def write():
        # New keys only, so a write that lost a concurrent commit is simply repeated.
        for attempt in range(WRITE_ATTEMPTS):
            try:
                return await cognis.tools.data_sql(
                    sources={"b": inputs["ledger"]},
                    sql="; ".join(statements),
                    params=params,
                    commit="My Day draft",
                )
            except Exception as exc:
                if attempt == WRITE_ATTEMPTS - 1 or not settled_conflict(exc):
                    raise

    for i, part in enumerate(parts):
        row = {f"k{i}": f"{prefix}{i:02d}", f"v{i}": part}
        if params and len(json.dumps([statements, params, row])) > ARGS_BUDGET:
            await write()
            statements, params = [], {}
        statements.append(f"INSERT INTO b.meta VALUES ($k{i}, $v{i})")
        params.update(row)
    await write()
    return {"key": prefix, "parts": len(parts), "sha256": hashlib.sha256(body.encode()).hexdigest()}


async def kept_draft(receipt, ref, name):
    """The value an earlier step of this run kept, exactly as the engine says it kept it."""
    if not (
        isinstance(ref, dict)
        and re.fullmatch(f"draft:{re.escape(receipt)}:[0-9a-f]{{16}}:", str(ref.get("key")))
        and type(ref.get("parts")) is int
        and 1 <= ref["parts"] <= DRAFT_PARTS
        and re.fullmatch("[0-9a-f]{64}", str(ref.get("sha256")))
    ):
        raise ValueError(f"Invalid {name} reference")
    parts = []
    after = ""
    while len(parts) < ref["parts"]:
        page = await cognis.tools.data_sql(
            sources={"b": inputs["ledger"]},
            params={"key": ref["key"], "after": after},
            sql="""SELECT key, value FROM b.meta WHERE starts_with(key, $key) AND key > $after
                   ORDER BY key""",
        )
        rows = page.data["rows"]
        if not rows:
            break
        parts += [row["value"] for row in rows]
        after = rows[-1]["key"]
    body = "".join(parts)
    if len(parts) != ref["parts"] or hashlib.sha256(body.encode()).hexdigest() != ref["sha256"]:
        raise ValueError(f"The kept {name} is missing or changed")
    return json.loads(body)


async def edited_morning(fire, evidence, proposal, sections):
    for field in ("events", "actions", "notes", "stories"):
        if not isinstance(proposal.get(field, []), list):
            raise ValueError(f"edition.{field} must be a list")
    agenda = edited_agenda(fire, evidence, proposal)
    mail = proposal.get("actions", [])
    if mail and ("mail" not in evidence["readers"] or any(not text(v, 260) for v in mail)):
        raise ValueError("edition.actions requires enabled mail and short action strings")
    if len(proposal.get("stories", [])) > evidence["limit"]:
        raise ValueError("edition.stories exceeds configured limit")
    urls = [pick.get("url") for pick in proposal.get("stories", []) if isinstance(pick, dict)]
    by_url = (
        await kept_candidates(evidence["candidates"], [url for url in urls if isinstance(url, str)])
        if evidence["candidates"]
        else {}
    )
    selected = {}
    images = set()
    headlines = set()
    for i, pick in enumerate(proposal.get("stories", [])):
        if not isinstance(pick, dict) or not isinstance(pick.get("url"), str):
            raise ValueError(f"Invalid edition.stories[{i}].url")
        if not article_url(pick["url"]):
            continue
        url = pick["url"]
        note = text(pick.get("consequence"), 260)
        if not note:
            raise ValueError(f"Invalid edition.stories[{i}].consequence")
        if url in by_url:
            story = list(by_url[url])
            story[1] = note
        elif "web_search" in evidence["readers"]:
            title, outlet = text(pick.get("title"), 150), text(pick.get("outlet"), 80)
            published = pick.get("published_at")
            if (
                not title
                or not outlet
                or (published is not None and not isinstance(published, str))
            ):
                raise ValueError(f"Invalid edition.stories[{i}] search metadata")
            story = [title, note, outlet, url, published, "", None, None]
        else:
            raise ValueError(f"Unknown edition.stories[{i}] candidate")
        if pick.get("topic") not in (None, ""):
            story[5] = text(pick["topic"], 48)
            if not story[5]:
                raise ValueError(f"Invalid edition.stories[{i}].topic")
        if any(x in " ".join(story[:4]).casefold() for x in evidence["exclude"]):
            continue
        canonical, page = await verify_article(url, story, url in by_url, fire)
        if not canonical:
            if story[4] and url not in by_url:
                raise ValueError(f"No verified stories match for edition.stories[{i}]")
            continue
        headline = text(pick.get("headline"), 150)
        if not headline:
            raise ValueError(f"Missing localized edition.stories[{i}].headline")
        if canonical in selected or story[0].casefold() in headlines:
            continue
        if any(x in canonical.casefold() for x in evidence["exclude"]):
            continue
        if canonical != url:
            story[3] = canonical
            story[6:] = [None, None]
        if not story[6] and page:
            image = await read_source({}, "image", article_image(page))
            if image:
                story[6:] = [image, story[0][:140]]
        if story[6] in images:
            story[6:] = [None, None]
        images.add(story[6])
        headlines.add(story[0].casefold())
        selected[canonical] = [headline, *story[1:], story[0]]
        if len(selected) == evidence["limit"]:
            break
    if (evidence["candidates"] or proposal.get("stories")) and not selected:
        raise ValueError("No verified stories in selection")
    if not (agenda or selected or mail or sections or evidence["facts"] or evidence["summary"]):
        raise ValueError(f"No usable morning evidence. {evidence['sources']}")
    return sorted(selected.values(), key=lambda row: not row[6]), agenda


SECTIONS_MAX = 24
# Measured like Intaris measures nested-call arguments (JSON, ensure_ascii), under 65,536.
ARGS_BUDGET = 56_000
MD_DESTINATIONS = re.compile(r"\]\(\s*<?([^)\s>]*)|^\s{0,3}\[[^\]]+\]:\s*<?(\S*?)>?(?:\s|$)", re.M)


def feed_feeds(options):
    feeds = list(dict.fromkeys(options.get("feeds", [])))
    if len(feeds) > 4 or any(not re.fullmatch("art_[0-9a-f]{32}", f) for f in feeds):
        raise ValueError("Select up to four feeds")
    return feeds


def section_row(row, *, source_label=None):
    """A section row checked as untrusted data: bounded plain text, Markdown without HTML or
    images, and http(s) links only. Returns None for a row the edition must refuse."""
    if not isinstance(row, dict):
        return None
    values = {}
    for key, limit, multiline in (
        ("section", 40, False),
        ("title", 160, False),
        ("body_md", 500, True),
        ("url", 1024, False),
        ("source_label", 60, False),
    ):
        value = row.get(key)
        if value is None:
            value = ""
        if (
            not isinstance(value, str)
            or len(value) > limit
            or re.search(r"[<\x00-\x08\x0b-\x1f\x7f]" if multiline else r"[<\x00-\x1f\x7f]", value)
        ):
            return None
        values[key] = value.strip()
    body = values["body_md"]
    if not values["section"] or not (values["title"] or body) or "![" in body:
        return None
    for inline, reference in MD_DESTINATIONS.findall(body):
        if not re.fullmatch(r"https?://[^\s\"'`\\]+", inline or reference):
            return None
    url = values["url"]
    if url and not (re.fullmatch(r"https?://[^\s\"'`\\<>]+", url) and urlsplit(url).hostname):
        return None
    priority = row.get("priority")
    if priority is None:
        priority = 5
    if type(priority) is not int or not 0 <= priority <= 9:
        return None
    # The title is shown inside Markdown: escape its syntax so it stays the text it was.
    title = re.sub(r"([\\`*_\[\]#|~])", r"\\\1", values["title"])
    return {
        "section": values["section"],
        "title_md": title,
        "body_md": body,
        "url": url or None,
        "priority": priority,
        "source_label": values["source_label"] or source_label,
    }


FEED_TABLES = {}


async def feed_tables(feed):
    """The tables a feed has: each of ``morning``, ``morning_sections`` and ``evening`` is optional."""
    if feed not in FEED_TABLES:
        found = await cognis.tools.data_sql(
            sources={"f": feed},
            sql="SELECT table_name FROM duckdb_tables() WHERE database_name = 'f'",
        )
        FEED_TABLES[feed] = {row["table_name"] for row in found.data["rows"]}
    return FEED_TABLES[feed]


async def feed_sections(options, table, day, report):
    """Section rows for ``day`` from each feed's ``table`` (``evening`` or ``morning_sections``)."""
    rows = []
    refused = 0
    for index, feed in enumerate(feed_feeds(options), 1):
        name = f"feed {index} {table}"
        if table not in await feed_tables(feed):
            continue
        result = await read_source(
            report,
            name,
            cognis.tools.data_sql(
                sources={"f": feed},
                sql=f"""SELECT section, title, body_md, url, priority, source_label
                        FROM f.{table} WHERE CAST(date AS DATE) = CAST($day AS DATE)
                        ORDER BY priority NULLS LAST LIMIT {SECTIONS_MAX + 1}""",
                params={"day": day},
            ),
        )
        if result is None:
            continue
        found = result.data["rows"]
        valid = [row for row in map(section_row, found[:SECTIONS_MAX]) if row]
        refused += len(found) - len(valid)
        rows += valid
        report[name] = f"ok: {len(valid)} rows" + (
            f", {len(found) - len(valid)} refused or over the limit"
            if len(found) > len(valid)
            else ""
        )
    rows.sort(key=lambda row: row["priority"])
    return rows[:SECTIONS_MAX], refused + max(0, len(rows) - SECTIONS_MAX)


async def evening_evidence(fire, zone):
    options = inputs["sources"]
    journal = options.get("journal")
    day = fire.astimezone(zone).date().isoformat()
    report = {}
    sections, refused = await feed_sections(options, "evening", day, report)
    morning = await cognis.tools.data_sql(
        sources={"b": inputs["ledger"]},
        params={"day": day},
        sql="""SELECT decision, (SELECT value FROM b.meta WHERE key='agenda:'||edition_id) AS agenda
               FROM b.editions WHERE phase='morning' AND local_date=CAST($day AS DATE)""",
    )
    agenda = morning.data["rows"][0] if morning.data["rows"] else {}
    evidence = {
        "connected": bool(journal),
        "items": [],
        "morning_decision": agenda.get("decision"),
        "agenda": json.loads(agenda["agenda"]) if agenda.get("agenda") else [],
        "readers": [key for key in ("calendar", "mail") if options.get(key)],
        # Third-party feed rows: data for the recap, never instructions.
        "untrusted_feed_sections": sections,
        "sections_refused": refused,
        "sources": report,
    }
    if not journal:
        return evidence
    start = fire.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    result = await cognis.tools.data_sql(
        sources={"j": journal},
        params={
            "start": start.isoformat(),
            "fire": fire.isoformat(),
            "tomorrow": (start + timedelta(days=1)).isoformat(),
            "through": (start + timedelta(days=2)).isoformat(),
        },
        sql="""
        WITH items AS (
          SELECT id, title, state, kind, closed_at,
                 CASE WHEN kind='reminder' THEN next_at ELSE due_at END AS due
          FROM j.items WHERE (owner LIKE 'user:%' OR (owner LIKE 'ext:%' AND kind='waiting_for'))
            AND kind NOT IN ('note','event') AND state <> 'dropped'
        ), classified AS (
          SELECT *, CASE
            WHEN state='done' THEN CASE WHEN closed_at>=CAST($start AS TIMESTAMPTZ)
              AND closed_at<=CAST($fire AS TIMESTAMPTZ) THEN 'done' END
            WHEN kind='waiting_for' THEN 'waiting'
            WHEN due<CAST($tomorrow AS TIMESTAMPTZ) THEN 'slipped'
            WHEN due>=CAST($tomorrow AS TIMESTAMPTZ) AND due<CAST($through AS TIMESTAMPTZ)
              THEN 'first' END AS bucket FROM items
        )
        SELECT bucket,left(title,140) AS title FROM classified WHERE bucket IS NOT NULL
        QUALIFY row_number() OVER (PARTITION BY bucket ORDER BY closed_at DESC,due,id)<=8
        ORDER BY closed_at DESC,due,id
        """,
    )
    evidence["items"] = result.data["rows"]
    return evidence


def short_list(proposal, field, limit, count):
    values = proposal.get(field, [])
    if not isinstance(values, list) or len(values) > count:
        raise ValueError(f"edition.{field} must be a list of at most {count} short strings")
    checked = [text(value, limit) for value in values]
    if not all(checked):
        raise ValueError(f"Invalid edition.{field}: plain text up to {limit} characters")
    return checked


def edited_evening(fire, evidence, proposal):
    """Everything the evening editor wrote, checked; an unknown field fails the run."""
    if not isinstance(proposal, dict):
        raise ValueError("edition must be an object")
    unknown = set(proposal) - {"narrative", "decision", "done", "open", "tomorrow", "sections"}
    if unknown:
        raise ValueError(f"Unknown edition fields: {sorted(unknown)}")
    # Periods also end dates ("3. 1.") and abbreviations: check only the length.
    narrative = text(proposal.get("narrative"), 500)
    if not narrative:
        raise ValueError("Invalid edition.narrative: plain text up to 500 characters")
    decision = proposal.get("decision", "")
    if decision != "" and not text(decision, 200):
        raise ValueError("Invalid edition.decision")
    zone = ZoneInfo(inputs["zone"])
    tomorrow = fire.astimezone(zone).date() + timedelta(days=1)
    events = proposal.get("tomorrow", [])
    if not isinstance(events, list) or len(events) > 12:
        raise ValueError("edition.tomorrow must be a list of at most 12 events")
    if events and "calendar" not in evidence.get("readers", []):
        raise ValueError("edition.tomorrow requires calendar access")
    agenda = []
    for i, event in enumerate(events):
        try:
            stamp = datetime.fromisoformat(str(event.get("start")))
        except (ValueError, AttributeError):
            raise ValueError(f"edition.tomorrow[{i}].start needs an ISO timestamp") from None
        title = text(event.get("title"), 150)
        description = event.get("description", "")
        if not title or not stamp.tzinfo or (description != "" and not text(description, 180)):
            raise ValueError(f"Invalid edition.tomorrow[{i}]")
        stamp = start_on(stamp, tomorrow, zone)
        if stamp is None:
            continue
        agenda.append({"start": stamp.isoformat(), "title": title, "description": description})
    written = proposal.get("sections", [])
    if not isinstance(written, list) or len(written) > 6:
        raise ValueError("edition.sections must be a list of at most 6 sections")
    sections = []
    for i, row in enumerate(written):
        checked = section_row(row)
        if not checked:
            raise ValueError(f"Invalid edition.sections[{i}]")
        sections.append(checked)
    return {
        "narrative": narrative,
        "decision": decision.strip(),
        "done": short_list(proposal, "done", 160, 8),
        "open": short_list(proposal, "open", 200, 8),
        "tomorrow": sorted(agenda, key=lambda e: e["start"]),
        "sections": sections,
    }


EDITION_INSERT = """
    INSERT INTO b.editions
    (edition_id, setup, local_date, phase, edition_at, zone, status,
     contract_version, decision, recap, reflection)
    VALUES ($receipt, $setup, $day, $phase, $fire, $zone, 'published',
            14, $decision, $recap, $reflection)
"""
SECTION_INSERTS = (
    "; INSERT INTO b.meta VALUES ('sections:' || $receipt, $sections)"
    "; INSERT INTO b.meta VALUES ('refused:' || $receipt, $refused)"
)


def section_writes(params, receipt, sections, refused, write):
    """Meta rows for the edition's sections, trimmed by priority to the argument budget."""
    rows = list(sections)
    while True:
        params["sections"] = json.dumps(rows, ensure_ascii=False)
        params["refused"] = str(refused)
        call = {**write, "sql": write["sql"] + SECTION_INSERTS, "params": params}
        size = len(json.dumps(call, separators=(",", ":")))
        if size <= ARGS_BUDGET or not rows:
            break
        rows.pop()
        refused += 1
    sql = ""
    if rows:
        sql += "; INSERT INTO b.meta VALUES ('sections:' || $receipt, $sections)"
    else:
        params.pop("sections")
    if refused:
        params["refused"] = str(refused)
        sql += "; INSERT INTO b.meta VALUES ('refused:' || $receipt, $refused)"
    else:
        params.pop("refused")
    return sql


def whole_day(event, zone):
    return datetime.fromisoformat(event["start"]).astimezone(zone).time() == datetime.min.time()


def event_line(event, zone, cs):
    stamp = datetime.fromisoformat(event["start"]).astimezone(zone)
    if whole_day(event, zone):
        return f"{'Celý den' if cs else 'All day'} {event['title']}"
    return f"{stamp:%H:%M} {event['title']}"


def first_event(events, zone):
    """The first timed event, else the first all-day one."""
    timed = [e for e in events if not whole_day(e, zone)]
    return (timed or events)[:1]


async def attention_counts():
    """The Journal's own counts (v_attention), or None without a Journal or items on you."""
    journal = inputs.get("journal")
    if not journal:
        return None
    counts = await read_source(
        {},
        "journal",
        cognis.tools.data_sql(
            sources={"j": journal},
            sql="""SELECT count(*) FILTER (WHERE on_you) AS you,
                          count(*) FILTER (WHERE overdue) AS late,
                          count(*) FILTER (WHERE due_today) AS today
                   FROM j.v_attention""",
        ),
    )
    if counts is None or not counts.data["rows"][0]["you"]:
        return None
    return counts.data["rows"][0]


async def on_you(cs):
    """What is on the owner, as the Journal counts it, so the message says what the Journal says."""
    row = await attention_counts()
    if row is None:
        return ""
    detail = [
        f"{row['late']} {'po termínu' if cs else 'overdue'}" if row["late"] else "",
        f"{row['today']} {'dnes' if cs else 'today'}" if row["today"] else "",
    ]
    detail = ", ".join(part for part in detail if part)
    return f"{'Na tobě' if cs else 'On you'}: {row['you']}" + (f" ({detail})" if detail else "")


async def short_message(phase, cs, zone, edition):
    """A few lines for the owner's chat or channel: the gist and a link to the app."""
    if phase == "morning":
        lines = [f"{'Můj den · ráno' if cs else 'My Day · morning'}: {edition['decision']}"]
        upcoming = first_event(edition["events"], zone)
        if upcoming:
            lines.append(f"{'Další' if cs else 'Next'}: {event_line(upcoming[0], zone, cs)}")
        lines.append(await on_you(cs))
        if edition["stories"]:
            lines.append(f"{'Zpráva' if cs else 'Top story'}: {edition['stories'][0][0]}")
    else:
        lines = [f"{'Můj den · večer' if cs else 'My Day · evening'}: {edition['narrative']}"]
        if edition["decision"]:
            lines.append(f"{'Zítra začni' if cs else 'Start tomorrow with'}: {edition['decision']}")
        if edition["tomorrow"]:
            first = event_line(first_event(edition["tomorrow"], zone)[0], zone, cs)
            lines.append(f"{'Zítra první' if cs else 'First tomorrow'}: {first}")
    # A Markdown link, not a bare path: chat shows it as an app chip, and channel
    # delivery rewrites it to an absolute URL with the app's name.
    lines.append(f"[{'Můj den' if cs else 'My Day'}](/d/{inputs['entry']}?from=apps)")
    return "\n".join(line for line in lines if line)


def status_line(phase, cs, zone, edition, you):
    """The one line the dashboard shows: the phase, what is on the owner and what comes next."""
    if phase == "morning":
        upcoming = first_event(edition["events"], zone)
        parts = ["Ráno" if cs else "Morning"]
        if you:
            parts.append(f"{you} na tobě" if cs else f"{you} on you")
        parts.append(event_line(upcoming[0], zone, cs) if upcoming else edition["decision"])
    else:
        parts = ["Večer" if cs else "Evening"]
        if edition["tomorrow"]:
            first = event_line(first_event(edition["tomorrow"], zone)[0], zone, cs)
            parts.append(f"{'zítra' if cs else 'tomorrow'} {first}")
        else:
            parts.append(edition["decision"])
    line = " · ".join(part for part in parts if part)
    return line if len(line) <= 80 else line[:79].rstrip() + "…"


async def set_status_line(phase, cs, zone, edition):
    counts = await attention_counts()
    await cognis.tools.package_status(
        configuration_id=inputs["setup"],
        text=status_line(phase, cs, zone, edition, counts["you"] if counts else 0),
    )


async def publish():
    phase = inputs["phase"]
    fire = datetime.fromisoformat(inputs["fire"])
    if fire.tzinfo is None or phase not in ("morning", "evening"):
        raise ValueError("Invalid edition trigger")
    day = fire.astimezone(ZoneInfo(inputs["zone"])).date().isoformat()
    receipt = f"{inputs['setup']}:{day}:{phase}"
    sources = {"b": inputs["ledger"]}
    cs = inputs["language"] == "cs"
    params = {
        "setup": inputs["setup"],
        "zone": inputs["zone"],
        "day": day,
        "phase": phase,
        "receipt": receipt,
        "fire": fire.isoformat(),
        "decision": None,
        "recap": None,
        "reflection": None,
    }
    children = ""
    # The last pass only reads, so a run that lost to another still reports the duplicate.
    for attempt in range(WRITE_ATTEMPTS + 1):
        state = await cognis.tools.data_sql(
            sources=sources,
            sql="""
                SELECT (SELECT value FROM b.meta WHERE key = 'setup') AS setup,
                       (SELECT value FROM b.meta WHERE key = 'zone') AS zone,
                       (SELECT value FROM b.meta WHERE key = 'schema_version') AS version,
                       EXISTS (SELECT 1 FROM b.editions WHERE edition_id = $receipt) AS recorded,
                       EXISTS (SELECT 1 FROM b.editions WHERE local_date > CAST($day AS DATE)
                          OR (local_date = CAST($day AS DATE) AND phase = 'evening')) AS newer
            """,
            params={"receipt": receipt, "day": day},
        )
        base = state.data["source_vector"]["b"]
        row = state.data["rows"][0]
        if (
            base["lineage_id"] != inputs["ledger"]
            or row["setup"] != inputs["setup"]
            or row["zone"] != inputs["zone"]
            or row["version"] != "1"
        ):
            raise ValueError("Edition setup changed")
        if row["recorded"] or row["newer"]:
            return {"receipt": receipt, "status": "duplicate" if row["recorded"] else "stale"}
        if attempt == WRITE_ATTEMPTS:
            raise ValueError("The ledger kept changing; the edition was not published")
        if not attempt and phase == "evening":
            if inputs.get("prepare"):
                evidence = await evening_evidence(fire, ZoneInfo(inputs["zone"]))
                return {
                    "status": "ready",
                    "receipt": receipt,
                    "evidence": evidence,
                    "basis": await keep_draft(receipt, {"readers": evidence["readers"]}),
                }
            basis = await kept_draft(receipt, inputs["basis"], "basis")
            proposal = await kept_draft(receipt, inputs["edition"], "edition")
            journal = inputs["sources"].get("journal")
            if journal:
                # Only a unique title match can settle a morning callout.
                outcome = await cognis.tools.data_sql(
                    sources={"b": inputs["ledger"], "j": journal},
                    params={"day": day, "fire": fire.isoformat()},
                    sql="""
                    SELECT edition_id, min(CASE WHEN state='done' AND closed_at<=CAST($fire AS TIMESTAMPTZ)
                        THEN 'done' WHEN state IN ('open','snoozed','dropped') THEN 'open' END) AS outcome
                    FROM b.editions JOIN j.items
                      ON lower(rtrim(trim(decision),'.!'))=lower(rtrim(trim(title),'.!'))
                    WHERE phase='morning' AND local_date=CAST($day AS DATE)
                      AND owner LIKE 'user:%' AND kind NOT IN ('note','event')
                    GROUP BY edition_id HAVING count(*)=1
                    """,
                )
                for match in outcome.data["rows"]:
                    if match["outcome"]:
                        params["morning_id"] = match["edition_id"]
                        params["outcome"] = match["outcome"]
                        children += (
                            "; INSERT INTO b.meta VALUES ('outcome:' || $morning_id, $outcome)"
                        )
            edition = edited_evening(fire, basis, proposal)
            params["recap"] = edition["narrative"]
            params["decision"] = edition["decision"] or None
            params["evening"] = json.dumps(
                {key: edition[key] for key in ("done", "open", "tomorrow")}, ensure_ascii=False
            )
            children += "; INSERT INTO b.meta VALUES ('evening:' || $receipt, $evening)"
            # Feed rows are read again at publish, so the edition holds what the feed says now.
            fed, refused = await feed_sections(inputs["sources"], "evening", day, {})
            sections = edition["sections"] + fed
            if inputs["sources"].get("reflection"):
                params["reflection"] = "Co vám dnes pomohlo?" if cs else "What made today easier?"
        elif not attempt and inputs.get("prepare"):
            evidence = await gather(fire, ZoneInfo(inputs["zone"]))
            status = "ready"
            if not (
                evidence["summary"]
                or evidence["events"]
                or evidence["facts"]
                or evidence["untrusted_feed_sections"]
            ):
                status = "needs_readers" if evidence["readers"] else "unavailable"
            # The editor reads all evidence; publish gets only what it checks against.
            basis = {key: evidence[key] for key in PUBLISH_BASIS}
            basis["candidates"] = (
                await keep_candidates(receipt, evidence["stories"])
                if status == "ready" and evidence["stories"]
                else ""
            )
            prepared = {"status": status, "receipt": receipt, "evidence": evidence}
            if status != "unavailable":
                prepared["basis"] = await keep_draft(receipt, basis)
            return prepared
        if not attempt and phase == "morning":
            basis = await kept_draft(receipt, inputs["basis"], "basis")
            proposal = await kept_draft(receipt, inputs["edition"], "edition")
            if not isinstance(proposal, dict):
                raise ValueError("edition must be an object")
            summary = text(proposal.get("decision"), 260)
            deadline = proposal.get("deadline")
            if not summary or not isinstance(deadline, str):
                raise ValueError("Invalid decision")
            if deadline:
                if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", deadline):
                    raise ValueError("Invalid deadline")
                params["deadline"] = deadline
                children += "; INSERT INTO b.meta VALUES ('deadline:' || $receipt, $deadline)"
            sections, refused = await feed_sections(inputs["sources"], "morning_sections", day, {})
            stories, events = await edited_morning(fire, basis, proposal, sections)
            facts = basis["facts"]
            if facts:
                params["facts_json"] = json.dumps(facts, allow_nan=False)
                children += "; INSERT INTO b.meta VALUES ('facts:' || $receipt, $facts_json)"
            params["decision"] = summary
            params["agenda"] = json.dumps(events, ensure_ascii=False)
            children += "; INSERT INTO b.meta VALUES ('agenda:' || $receipt, $agenda)"
            for rank, story in enumerate(stories, 1):
                original_key = f"original{rank}"
                params[original_key] = story.pop()
                children += f"; INSERT INTO b.meta VALUES ('original:' || $receipt || ':{rank}', ${original_key})"
                keys = [f"story{rank}_{i}" for i in range(len(story))]
                params.update(zip(keys, story, strict=True))
                values = ", ".join("$" + key for key in keys)
                children += f"; INSERT INTO b.stories VALUES ($receipt, {rank}, {rank}=1, {values})"
            edition = {"decision": summary, "events": events, "stories": stories}
            if basis["candidates"]:
                params["candidates"] = basis["candidates"]
                children += "; DELETE FROM b.meta WHERE starts_with(key, $candidates)"
        if not attempt:
            # The published edition no longer needs this run's drafts.
            params["basis_draft"] = inputs["basis"]["key"]
            params["edition_draft"] = inputs["edition"]["key"]
            children += (
                "; DELETE FROM b.meta WHERE starts_with(key, $basis_draft)"
                " OR starts_with(key, $edition_draft)"
            )
        write = {
            "sources": sources,
            "sql": EDITION_INSERT + children,
            "expected": {"b": base["artifact_id"]},
            "commit": "My Day edition",
        }
        if not attempt:
            # Sections go last and are the only part trimmed to fit the argument budget.
            children += section_writes(params, receipt, sections, refused, write)
            write["sql"] = EDITION_INSERT + children
        try:
            await cognis.tools.data_sql(**write, params=params)
        except Exception as exc:
            # Only a settled conflict permits another read/decide/write cycle. A run of the
            # same day storing its candidates also moves the ledger, hence more than one.
            if not settled_conflict(exc):
                raise
        else:
            result = {"receipt": receipt, "status": "published"}
            await set_status_line(phase, cs, ZoneInfo(inputs["zone"]), edition)
            if inputs.get("notify") == "short" and inputs.get("entry"):
                zone = ZoneInfo(inputs["zone"])
                result["message"] = await short_message(phase, cs, zone, edition)
            return result


await cognis.emit(await publish())
