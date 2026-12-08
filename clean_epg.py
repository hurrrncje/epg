"""Generate cleaned XMLTV listings for dynamic live-event and football channels."""

from __future__ import annotations

import ast
import hashlib
import gzip
import json
import os
import re
import time
import unicodedata
from collections import Counter
from copy import deepcopy
from datetime import datetime, time as datetime_time, timedelta, timezone
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types


EPG_URL = "https://opop.pro/JKmjctL4MbfezAX"
FOOTBALL_TEAM_CHANNELS_FILE = Path(__file__).with_name("football_team_channels.tsv")
UK_NEWS_EPG_URL = "https://epgshare01.online/epgshare01/epg_ripper_UK1.xml.gz"
UK_NEWS_CHANNELS = (
    (("bbcnews.uk", "BBC.News.be"), "BBC.NEWS.HD.uk"),
    (("skynews.uk", "Sky.News.be"), "Sky.News.HD.uk"),
    (("skysportsnews.uk", "Sky.Sports.News.cz"), "SkySp.News.HD.uk"),
)
POLISH_EPG_CHANNELS_FILE = Path(__file__).with_name("polish_epg_channels.tsv")
POLISH_EPG_URLS = (
    "https://epg.ovh/pl.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_PL1.xml.gz",
)
OUTPUT_GZ_FILE = Path("cleaned_epg.xml.gz")
FOOTBALL_MIRROR_IDS_FILE = Path("football_mirror_channel_ids.txt")
EVENT_MIRROR_IDS_FILE = Path("event_mirror_channel_ids.txt")
AI_CACHE_FILE = Path("ai_cache.json")
GEMINI_MODEL = "gemini-3.8-flash"
GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
AI_CACHE_VERSION = 1
CACHE_FAILURE_COOLDOWN = timedelta(hours=6)
AI_FAILURE_POLICY = 2
AI_TRANSIENT_COOLDOWN = timedelta(minutes=5)
AI_ITEM_COOLDOWN = timedelta(minutes=15)
AI_CACHE_MAX_AGE = timedelta(days=30)
GZIP_COMPRESSLEVEL = 6
# Browser-grounded requests must stay small enough to finish before the timeout.
BATCH_SIZE = 10
DESCRIPTION_BATCH_SIZE = 5
TARGET_CHANNELS = (
    {f"LIVE EVENT {number:02d}" for number in range(1, 37)}
    | {f"[PPV EVENT {number:02d}]" for number in range(37, 41)}
)
MAX_RETRIES = 3
REQUEST_TIMEOUT = (10, 120)
EASTERN = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
UTC = timezone.utc
GMT = UTC
TIME_PATTERN = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE)
LIVE_EVENT_PREFIX_PATTERN = re.compile(
    r"^\s*(?:LIVE\s+EVENT\s+\d{1,2}|\[?\s*PPV\s+EVENT\s+\d{1,2}\]?)"
    r"\s*(?:[-:–—]+\s*)?",
    re.IGNORECASE,
)
DAZN_LABEL_PREFIX_PATTERN = re.compile(
    r"^\s*DAZN\s+UK\s*\d{1,3}\s*:\s*", re.IGNORECASE
)
LEADING_EVENT_TIME_PATTERN = re.compile(
    r"^\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)\b\s*[-:–—]*\s*", re.IGNORECASE
)
TRAILING_GMT_TIME_PATTERN = re.compile(
    r"\s+at\s+(\d{1,2}):(\d{2})\s+GMT\s*$", re.IGNORECASE
)
NEXT_GAME_PATTERN = re.compile(
    r"Next Game:\s*(?P<away>.+?)\s+@\s+(?P<home>.+?)\s+on\s+"
    r"(?P<date>\d{4}-\d{2}-\d{2})\s+at\s+"
    r"(?P<clock>\d{1,2}(?::\d{2})?\s*[AP]M)\s+"
    r"(?P<zone>EDT|EST|GMT|UTC)\b",
    re.IGNORECASE,
)
MATCHUP_PATTERN = re.compile(
    r"^(?P<prefix>.*?)(?P<away>[^@\n]+?)\s+@\s+"
    r"(?P<home>[^@\n]+?)(?P<suffix>\s+on\s+.*)?$",
    re.IGNORECASE,
)
EPL_EFL_CHANNEL_PATTERN = re.compile(
    r"^(?P<league>EPL|EFL)\s*(?P<number>0?[1-9]|[12]\d|3[0-5]):\s*"
    r"(?P<details>.*)$",
    re.IGNORECASE,
)
EUROPEAN_LEAGUE_CHANNEL_PATTERN = re.compile(
    r"^(?P<league>Bundesliga|La\s*Liga|LaLiga|Serie\s*A|Ligue\s*1|Ligue1|"
    r"Scottish\s+Premiership|Scottish\s+Championship|Scottish\s+Cup|FA\s+Cup|"
    r"UEFA\s+Champions\s+League|UEFA\s+Europa\s+League|"
    r"UEFA\s+Europa\s+Conf\.?\s+League)\s*"
    r"(?P<number>\d{1,3})\s*[:–—-]\s*(?P<details>.*)$",
    re.IGNORECASE,
)
EPL_FIXTURE_PATTERN = re.compile(
    r"^(?P<home>.+?)\s+(?P<clock>(?:[01]?\d|2[0-3]):[0-5]\d)\s+"
    r"(?P<away>.+?)\s+(?P<day>\d{1,2})/(?P<month>\d{1,2})"
    r"(?:/(?P<year>\d{4}))?$"
)
EUROPEAN_LEAGUE_FIXTURE_PATTERN = re.compile(
    r"^(?P<matchup>.+?)\s*@\s*(?P<date>"
    r"\d{1,2}\s+[A-Za-z]{3}|[A-Za-z]{3}\s+\d{1,2})"
    r"(?:\s+(?P<year>\d{4}))?\s+"
    r"(?P<clock>\d{1,2}:\d{2}\s*[AP]M)\s+"
    r"(?P<zone>London|UK|BST|GMT|UTC|ET|EDT|EST)$",
    re.IGNORECASE,
)
MLS_CHANNEL_PATTERN = re.compile(
    r"^MLS\s*(?P<number>0?[1-9]|[1-4]\d|50):?\s*(?P<details>.*)$",
    re.IGNORECASE,
)
MLS_FIXTURE_PATTERN = re.compile(
    r"^(?P<home>.+?)\s+(?P<clock>\d{1,2}:\d{2}\s*[AP]M)\s+"
    r"(?P<away>.+?)\s+(?P<date>\d{1,2}/\d{1,2})(?:/(?P<year>\d{4}))?$",
    re.IGNORECASE,
)
MLS_AT_FIXTURE_PATTERN = re.compile(
    r"^(?P<matchup>.+?)\s*@\s*(?P<date>\d{1,2}\s+[A-Za-z]{3})"
    r"(?:\s+(?P<year>\d{4}))?\s+"
    r"(?P<clock>\d{1,2}:\d{2}\s*[AP]M)\s*(?P<zone>ET|EST|EDT)$",
    re.IGNORECASE,
)
ESPN_LIGUE1_SCOREBOARD_URL = (
    "https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/scoreboard"
)
LIGUE1_TEAM_ALIASES = {
    "aj auxerre": "auxerre",
    "angers sco": "angers",
    "estac troyes": "troyes",
    "fc lorient": "lorient",
    "havre ac": "le havre",
    "le havre ac": "le havre",
    "le mans fc": "le mans",
    "lille osc": "lille",
    "losc": "lille",
    "olympique de marseille": "marseille",
    "rc strasbourg": "strasbourg",
    "rc strasbourg alsace": "strasbourg",
}
LEAGUE_NAME_PREFIX_PATTERN = re.compile(
    r"^(?:Bundesliga|La\s*Liga|LaLiga|Serie\s*A|Ligue\s*1|"
    r"Scottish\s+Premiership|Scottish\s+Championship|Scottish\s+Cup|FA\s+Cup|"
    r"UEFA\s+Champions\s+League|UEFA\s+Europa\s+League|"
    r"UEFA\s+Europa\s+Conf\.?\s+League)\s*:?\s*",
    re.IGNORECASE,
)
LEAGUE_MATCHUP_PATTERN = re.compile(r"^(?P<home>.+?)\s+vs\.?\s+(?P<away>.+?)$", re.IGNORECASE)
PARAMOUNT_CHANNEL_PATTERN = re.compile(
    r"^Paramount\+\s*(?P<number>0?[1-9]|[1-9]\d|100):\s*(?P<details>.*)$",
    re.IGNORECASE,
)
DISNEY_EVENT_CHANNEL_PATTERN = re.compile(
    r"^Disney\+\s*Events?\s*(?P<number>\d{1,3}):\s*(?P<details>.*)$",
    re.IGNORECASE,
)
ESPN_EVENT_CHANNEL_PATTERN = re.compile(
    r"^ESPN\+\s*(?P<number>\d{1,3}):\s*(?P<details>.*)$",
    re.IGNORECASE,
)
MAX_UK_CHANNEL_PATTERN = re.compile(
    r"^MAX\s+UK\s*(?P<number>0?[1-9]|[1-9]\d|100):\s*(?P<details>.*)$",
    re.IGNORECASE,
)
DAZN_CHANNEL_PATTERN = re.compile(
    r"^DAZN\s+UK\s*(?P<number>0?[1-9]|[1-9]\d|100):\s*(?P<details>.*)$",
    re.IGNORECASE,
)
EPL_EVENT_DURATION = timedelta(minutes=150)
PARAMOUNT_FIXTURE_PATTERN = re.compile(
    r"^(?P<title>.+?)\s+@\s+(?P<date>\d{1,2}\s+[A-Za-z]{3})"
    r"(?:\s+(?P<year>\d{4}))?\s+"
    r"(?P<clock>\d{1,2}:\d{2}\s*[AP]M)\s+(?P<zone>ET|EDT|EST)$",
    re.IGNORECASE,
)
SPORTS_EVENT_FIXTURE_PATTERN = re.compile(
    r"^(?P<title>.+?)\s+@\s*(?P<date>"
    r"\d{1,2}\s+[A-Za-z]{3}|[A-Za-z]{3}\s+\d{1,2})\s+"
    r"(?P<clock>\d{1,2}(?::\d{2})?\s*[AP]M)\s+"
    r"(?P<zone>ET|EDT|EST|London|UK|BST|GMT|UTC)$",
    re.IGNORECASE,
)
DAZN_FIXTURE_PATTERN = re.compile(
    r"^(?P<title>.+?)\s*@\s*(?P<date>\d{1,2}\s+[A-Za-z]{3})"
    r"(?:\s+(?P<year>\d{4}))?\s+"
    r"(?P<clock>\d{1,2}:\d{2}\s*[AP]M)\s+London$",
    re.IGNORECASE,
)


def _event_number_and_suffix(display_name: str) -> tuple[str, str] | None:
    """Return a supported event channel's stable name and changing suffix."""
    match = re.match(r"^(LIVE EVENT \d{2})(?=$|[\s-])(.*)$", display_name.strip(), re.IGNORECASE)
    if match:
        core = match.group(1).upper()
        if core in TARGET_CHANNELS:
            return core, match.group(2).strip().lstrip("-:–— ").strip()

    ppv_match = re.match(
        r"^\[?\s*(?P<core>PPV EVENT (?P<number>3[7-9]|40))\]?"
        r"(?=$|[\]\s:–—-])(?P<suffix>.*)$",
        display_name.strip(),
        re.IGNORECASE,
    )
    if not ppv_match:
        return None
    core = f"[PPV EVENT {int(ppv_match.group('number')):02d}]"
    if core not in TARGET_CHANNELS:
        return None
    return core, ppv_match.group("suffix").strip().lstrip("-:–— ]").strip()


def _is_no_event_title(title: str) -> bool:
    cleaned = _clean_live_event_title(title).strip(" []-:–—").casefold()
    return not cleaned or bool(re.fullmatch(
        r"no\s+(?:live\s+)?(?:events?|matches?|games?)(?:\s+(?:today|scheduled|available))?",
        cleaned, re.I,
    ))


def _clean_programme_date_labels(title: str) -> str:
    """Remove separated scheduling dates, preserving dates within event names."""
    weekday = r"(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"
    number = r"(?:0?[1-9]|[12]\d|3[01])"
    date = rf"(?:{number}/{number}(?:/(?:\d{{4}}|\d{{2}}))?|\d{{4}}-\d{{2}}-\d{{2}})"
    label = rf"(?:{weekday}\.?\s*,?\s*)?{date}"
    # Include dates after generated Upcoming Event/Match prefixes as well.
    prefix = re.match(r"^(Upcoming (?:Event|Match):\s*)(.*)$", title, re.I)
    heading, cleaned = (prefix.group(1), prefix.group(2)) if prefix else ("", title.strip())
    cleaned = re.sub(rf"^(?:{label})\s*[,|:–—-]\s*(?=\S)", "", cleaned, flags=re.I)
    cleaned = re.sub(rf"\s+[-–—|]\s*(?:{label})\s*$", "", cleaned, flags=re.I)
    return heading + (cleaned.strip() or title.strip())


def _clean_live_event_title(title: str) -> str:
    """Remove a dynamic channel label and kickoff clock from an event title."""
    cleaned = LIVE_EVENT_PREFIX_PATTERN.sub("", title.strip(), count=1)
    cleaned = DAZN_LABEL_PREFIX_PATTERN.sub("", cleaned, count=1)
    cleaned = LEADING_EVENT_TIME_PATTERN.sub("", cleaned, count=1)
    return _clean_programme_date_labels(cleaned.strip(" -:–—"))


def _format_gmt_time(value: datetime) -> str:
    """Format a GMT clock as 2pm or 2.30pm for display in programme titles."""
    local = value.astimezone(GMT)
    hour = local.hour % 12 or 12
    minute = f".{local.minute:02d}" if local.minute else ""
    meridiem = "am" if local.hour < 12 else "pm"
    return f"{hour}{minute}{meridiem}"


def _format_title_event_name(title: str) -> str:
    """Clean a title and render any trailing GMT clock in compact 12-hour form."""
    cleaned = _clean_live_event_title(title)
    match = TRAILING_GMT_TIME_PATTERN.search(cleaned)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            when = datetime(2000, 1, 1, hour, minute, tzinfo=GMT)
            cleaned = cleaned[:match.start()] + " at " + _format_gmt_time(when)
    return cleaned.strip()


# Ordered rules: specific formats take precedence over the broader sport names.
# Durations are deliberately editable here and never require an AI request.
EVENT_DURATION_RULES = (
    (r"\b(?:press conference|the golics|rich eisen|pat mcafee|talk show|highlights?|sportscenter|sec now)\b", 2),
    (r"\b(?:golf|pga|lpga|ryder cup|cricket|test match|t20|odi)\b", 6),
    (r"\b(?:american football|nfl|ncaaf|college football|baseball|mlb|softball)\b", 4),
    (r"\b(?:basketball|nba|wnba|ncaab)\b", 3),
    (r"\b(?:football|soccer|premier league|champions league|europa league|la liga|laliga|bundesliga|serie a|ligue 1|fa cup|efl|mls)\b", 2.5),
)
DEFAULT_EVENT_DURATION = timedelta(hours=4)


def _normalize_cbs_sports_hq_text(text: str) -> str:
    return re.sub(r"cbssportshq", "CBS Sports HQ", text, flags=re.I)


def _local_event_description(title: str, context: str = "") -> str:
    """Use explicit title/context clues only; never infer a sport from teams."""
    title = _normalize_cbs_sports_hq_text(_clean_programme_date_labels(title)).strip()
    shows = (
        (r"^LALIGA Highlight Show$", "Highlights from Spanish LaLiga football."),
        (r"^The Pat McAfee Show$", "Sports discussion and interviews on The Pat McAfee Show."),
        (r"^The Rich Eisen Show$", "Sports discussion and interviews on The Rich Eisen Show."),
        (r"^The Golics$", "Sports discussion on The Golics."),
        (r"^Futbol Americas$", "Football discussion and analysis on Futbol Americas."),
    )
    for pattern, description in shows:
        if re.fullmatch(pattern, title, re.I):
            return description
    press = re.fullmatch(r"(.+?)\s+(?:Weekly\s+)?Press Conference", title, re.I)
    if press:
        return f"Press conference covering {press.group(1)}."
    if re.search(r"\bGrand Slam of Curling\s*:\s*Masters\b", title, re.I):
        return "Coverage of the Masters event in the Grand Slam of Curling."
    sport = ""
    for pattern, name in (
        (r"\b(?:curling)\b", "curling"),
        (r"\b(?:snooker|International Championship)\b", "snooker"),
        (r"\b(?:basketball|NBA|WNBA)\b", "basketball"),
        (r"\b(?:American football|NFL)\b", "American football"),
        (r"\b(?:baseball|MLB)\b", "baseball"),
        (r"\b(?:ice hockey|NHL)\b", "ice hockey"),
        (r"\b(?:golf|PGA|LPGA)\b", "golf"),
        (r"\bcricket\b", "cricket"),
        (r"\b(?:soccer|football|UEFA|LaLiga|Premier League|FA Cup|MLS|EFL|EPL|Bundesliga|Serie A|Ligue 1|National League TV)\b", "football"),
    ):
        if re.search(pattern, title + " " + context, re.I):
            sport = name
            break
    matchup = re.search(r"\s+(?:vs\.?|v|@)\s+", title, re.I)
    if matchup:
        fixture = title[:matchup.start()] + " against " + title[matchup.end():]
        return f"{sport.capitalize() + ' coverage' if sport else 'Coverage'} of {fixture}."
    return f"Coverage of {title}."


def _apply_local_event_descriptions(
    programmes: list[ET.Element], source: list[ET.Element], contexts: dict[str, str],
) -> None:
    """Retain useful descriptions only from matching source event/time slots."""
    notices = {"No event today", "No match today", "Match ended", "No further event scheduled"}

    def key(title: str) -> str:
        return " ".join(_normalize_cbs_sports_hq_text(
            _clean_mirrored_event_title(title)).split()).casefold()

    def timestamp(value: str | None) -> datetime | None:
        try:
            return datetime.strptime(value or "", "%Y%m%d%H%M%S %z").astimezone(UTC)
        except ValueError:
            return None

    source_by_title: dict[tuple[str | None, str], list[ET.Element]] = {}
    generated_channels = {row.get("channel") for row in programmes}
    for row in source:
        if row.get("channel") not in generated_channels:
            continue
        source_by_title.setdefault((row.get("channel"), key(row.findtext("title", ""))), []).append(row)
    preserved = local = 0
    for row in programmes:
        title = row.findtext("title", "")
        if title in notices or not title:
            continue
        upcoming = re.match(r"^Upcoming (?:Event|Match):\s*(.*?) at \d{1,2}(?:\.\d{2})?[ap]m$", title, re.I)
        event_title = upcoming.group(1) if upcoming else title
        when = timestamp(row.get("stop") if upcoming else row.get("start"))
        description = ""
        for original in source_by_title.get((row.get("channel"), key(event_title)), []):
            start, end = timestamp(original.get("start")), timestamp(original.get("stop"))
            candidate = (original.findtext("desc") or "").strip()
            if (when is not None and start is not None and end is not None and start <= when < end
                and len(candidate) >= 10 and key(candidate) != key(event_title)
                and candidate.casefold() not in {"live event", "no event today", "no match today"}
                and not re.search(r"\b(?:same .* as e\d+|no (?:information|description) available)\b", candidate, re.I)):
                description = candidate
                break
        if description:
            preserved += 1
        else:
            description = _local_event_description(event_title, contexts.get(row.get("channel", ""), ""))
            local += 1
        # All-day rows can represent an event with no parsed start time.
        # Do not present their midnight placeholder as a real scheduled start.
        all_day = (not upcoming and row.get("start", "")[8:14] == "000000"
                   and timestamp(row.get("stop")) == (when + timedelta(days=1) if when else None))
        if when is not None and not all_day:
            description += f"\n\nScheduled start: {when:%d/%m/%Y %H:%M} GMT."
        element = row.find("desc")
        if element is None:
            element = ET.SubElement(row, "desc")
        element.text = description
    print(f"Local description summary: {local} template descriptions; {preserved} provider descriptions preserved; 0 description API calls.")


def _estimated_event_duration(title: str) -> timedelta:
    for pattern, hours in EVENT_DURATION_RULES:
        if re.search(pattern, title, re.I):
            return timedelta(hours=hours)
    # Team names alone do not reliably identify a sport. Use the generic limit.
    return DEFAULT_EVENT_DURATION


def _bound_event_programmes(
    generated: list[ET.Element],
    events: list[ET.Element],
    source_programmes: list[ET.Element],
    now_utc: datetime,
) -> None:
    """Bound timed generic events, preserving matching source programme end times."""
    def timestamp(value: str | None) -> datetime | None:
        try:
            return datetime.strptime(value or "", "%Y%m%d%H%M%S %z").astimezone(UTC)
        except ValueError:
            return None

    def title_key(title: str) -> str:
        title = re.sub(r"\s*\(Started [^)]+\)$", "", title, flags=re.I)
        title = _clean_programme_date_labels(title)
        return " ".join(title.split()).casefold()

    source_ends: dict[tuple[str | None, datetime, str], datetime] = {}
    event_channels = {event.get("channel") for event in events}
    for programme in source_programmes:
        if programme.get("channel") not in event_channels:
            continue
        title = title_key(programme.findtext("title", ""))
        start = timestamp(programme.get("start"))
        end = timestamp(programme.get("stop"))
        # A repeated channel label or "No event today" is not a timed listing
        # for the generated event. Require the same event title and start time.
        if title and start is not None and end is not None and end > start:
            key = (programme.get("channel"), start, title)
            source_ends[key] = min(end, source_ends.get(key, end))

    slot_starts: dict[str | None, list[datetime]] = {}
    for slot in generated:
        slot_start = timestamp(slot.get("start"))
        if slot_start is not None:
            slot_starts.setdefault(slot.get("channel"), []).append(slot_start)
    by_channel: dict[str | None, list[ET.Element]] = {}
    for event in events:
        by_channel.setdefault(event.get("channel"), []).append(event)
    for channel, channel_events in by_channel.items():
        channel_events.sort(key=lambda event: event.get("start", ""))
        for index, event in enumerate(channel_events):
            start = timestamp(event.get("start"))
            if start is None:
                continue
            title = event.findtext("title", "")
            source_end = source_ends.get((channel, start, title_key(title)))
            end = source_end or (start + _estimated_event_duration(title))
            next_start = (timestamp(channel_events[index + 1].get("start"))
                          if index + 1 < len(channel_events) else None)
            if next_start is not None:
                end = min(end, next_start)
            if end <= start:
                # Duplicate start times cannot form a positive programme slot.
                generated.remove(event)
                continue
            event.set("stop", end.strftime("%Y%m%d%H%M%S %z"))
            if source_end is None:
                desc = event.find("desc")
                if desc is None:
                    desc = ET.SubElement(event, "desc")
                desc.text = (desc.text or title) + "\n\nEnd time estimated."
            notice_start = max(end, datetime.combine(now_utc.date(), datetime_time.min, tzinfo=UTC))
            notice_end = next_start or datetime.combine(
                max(end.date(), now_utc.date()) + timedelta(days=1), datetime_time.min, tzinfo=UTC
            )
            # Do not overlap an existing upcoming slot on a subsequent day.
            for slot_start in slot_starts.get(channel, []):
                if notice_start <= slot_start < notice_end:
                    notice_end = slot_start
            if end <= datetime.combine(now_utc.date(), datetime_time.min, tzinfo=UTC):
                generated.remove(event)
            if notice_start < notice_end:
                notice = ET.Element("programme", {
                    "channel": channel or "",
                    "start": notice_start.strftime("%Y%m%d%H%M%S %z"),
                    "stop": notice_end.strftime("%Y%m%d%H%M%S %z"),
                })
                ET.SubElement(notice, "title").text = "No further event scheduled"
                ET.SubElement(notice, "desc").text = "No further event scheduled"
                generated.append(notice)


def _read_channel_id_manifest(path: Path) -> set[str]:
    """Read one XMLTV channel ID per line from an optional target manifest."""
    try:
        return {
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
    except FileNotFoundError:
        print(f"Optional target manifest not found: {path}; skipping its channels.")
        return set()


# Dated labels may omit the @ separator or use a 24-hour regional clock.
_EVENT_CLOCK_SUFFIX = re.compile(
    r"\s+(?:@\s*)?(?P<date>\d{1,2}\s+[A-Za-z]{3,9}|[A-Za-z]{3,9}\s+\d{1,2})"
    r"\s+(?P<clock>\d{1,2}:\d{2})\s*(?P<period>AM|PM)?\s+"
    r"(?P<zone>[A-Za-z]+(?:[+-]\d{1,2})?)(?:\s+-\s+Special Feed)?$", re.I,
)


def _clean_mirrored_event_title(raw_title: str) -> str:
    """Remove common channel labels, dates, clocks, and feed suffixes."""
    title = _EVENT_CLOCK_SUFFIX.sub("", raw_title.strip())
    # Some mirrored league feeds use a pipe separator rather than a colon,
    # e.g. `FA Cup 01 | Chelsea 15:00 Manchester City 16/05`.
    title = re.sub(
        r"^[A-Za-z][A-Za-z0-9 +&'.-]{0,45}?\s+\d{1,3}\s*\|\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Labels such as `Soccer03:`, `Bar TV 01:`, or `TOD EN 10:` are
    # channel identifiers. Keep the material after that identifier.
    prefix = re.match(
        r"^((?=[^:]*[A-Za-z])[^:]{1,48}\d{1,3})\s*:\s*(.*)$", title
    )
    if prefix:
        title = prefix.group(2).strip()
    title = re.sub(r"^Soccer\s*:\s*", "", title, flags=re.IGNORECASE)
    title = re.sub(
        r"^(?:USA/Canada|North America)\s*-\s*[^:]{2,60}:\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"^\d{1,2}:\d{2}\s*[|:-]\s*", "", title)
    title = re.sub(r"\s*\|\s*all\s*\|.*$", "", title, flags=re.IGNORECASE)
    title = re.sub(
        r"\s*(?:@|\bat\b)\s*(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\s+[A-Za-z]{3,9}|[A-Za-z]{3,9}\s+\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)"
        r"(?:\s+\d{4})?\s+\d{1,2}(?::\d{2})?\s*(?:AM|PM)(?:\s+[A-Za-z_+\-/0-9]+)?\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Also handle league labels where the kickoff precedes the teams and the
    # date is a bare trailing value, such as `Chelsea 15:00 Man City 16/05`.
    title = re.sub(
        r"\s+(?:\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{1,2}-\d{1,2})\s*$",
        "",
        title,
    )
    title = re.sub(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b", "", title)
    title = re.sub(
        r"\s*[@|]\s*(?:\d{1,2}:\d{2}\s*)?(?:AM|PM)\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"\s+\([^)]*(?:feed|broadcast)[^)]*\)\s*$", "", title, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip(" -:–—|.")
    return _clean_programme_date_labels(title)


def _parse_mirrored_start(raw_title: str, today: Any) -> datetime | None:
    """Parse common date/time suffixes from dynamically mirrored channel labels."""
    suffix = _EVENT_CLOCK_SUFFIX.search(raw_title)
    if suffix:
        clock = suffix["clock"]
        period = suffix["period"]
        if not period:
            try:
                clock = datetime.strptime(clock, "%H:%M").strftime("%I:%M%p")
            except ValueError:
                return None
        else:
            clock += period
        raw_title = f"@ {suffix['date']} {clock} {suffix['zone']}"
    match = re.search(
        r"(?:@|\bat\b)\s*(?:(?P<date>\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\s+[A-Za-z]{3,9}|[A-Za-z]{3,9}\s+\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s*)?"
        r"(?P<year>\d{4})?\s*(?P<clock>\d{1,2}(?::\d{2})?\s*(?:AM|PM))"
        r"(?:\s+(?P<zone>[A-Za-z_+\-/0-9]+))?\s*$",
        raw_title,
        re.IGNORECASE,
    )
    if not match:
        # League mirrors often put a 24-hour kickoff between the teams and
        # append a short date, for example `FA Cup 01 | Chelsea 15:00 Man City 16/05`.
        date_match = re.search(
            r"(?P<date>\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{1,2}-\d{1,2})\s*$",
            raw_title,
            re.IGNORECASE,
        )
        clock_match = re.search(r"(?<!\d)(?P<clock>(?:[01]?\d|2[0-3]):[0-5]\d)(?!\d)", raw_title)
        if not date_match or not clock_match:
            return None
        date_text = date_match.group("date")
        numeric_date = re.fullmatch(
            r"(?P<day>\d{1,2})/(?P<month>\d{1,2})(?:/(?P<year>\d{2,4}))?",
            date_text,
        )
        iso_date = re.fullmatch(
            r"(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})",
            date_text,
        )
        parts = numeric_date or iso_date
        if not parts:
            return None
        date_year = parts.group("year")
        if date_year:
            date_year = int(date_year)
            if date_year < 100:
                date_year += 2000
        else:
            date_year = today.year
        try:
            event_date = datetime(
                int(date_year), int(parts.group("month")), int(parts.group("day"))
            ).date()
            # Dates without a year are interpreted as the nearest occurrence;
            # this preserves the usual New Year rollover while detecting old fixtures.
            delta_days = (event_date - today).days
            if not date_year or not parts.group("year"):
                if delta_days > 180:
                    event_date = event_date.replace(year=event_date.year - 1)
                elif delta_days < -180:
                    event_date = event_date.replace(year=event_date.year + 1)
            hour, minute = (int(value) for value in clock_match.group("clock").split(":"))
            return datetime.combine(
                event_date,
                datetime_time(hour, minute),
                tzinfo=LONDON,
            ).astimezone(UTC)
        except (ValueError, OverflowError):
            return None

    date_text = (match.group("date") or "").strip()
    year = int(match.group("year") or today.year)
    local_date = today
    if date_text:
        numeric_date = re.fullmatch(
            r"(?P<day>\d{1,2})/(?P<month>\d{1,2})(?:/(?P<year>\d{2,4}))?",
            date_text,
        )
        iso_date = re.fullmatch(
            r"(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})",
            date_text,
        )
        if numeric_date or iso_date:
            parts = numeric_date or iso_date
            date_year = parts.group("year")
            if date_year:
                date_year = int(date_year)
                if date_year < 100:
                    date_year += 2000
            else:
                date_year = year
            try:
                local_date = datetime(
                    int(date_year), int(parts.group("month")), int(parts.group("day"))
                ).date()
            except ValueError:
                return None
        else:
            for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
                try:
                    local_date = datetime.strptime(f"{date_text} {year}", fmt).date()
                    break
                except ValueError:
                    continue
            else:
                return None
    clock = re.sub(r"\s+", "", match.group("clock")).upper()
    try:
        local_clock = datetime.strptime(
            clock, "%I:%M%p" if ":" in clock else "%I%p"
        ).time()
    except ValueError:
        return None

    zone_name = (match.group("zone") or "ET").upper()
    zone_aliases = {"ET": "America/New_York", "EDT": "America/New_York", "EST": "America/New_York",
                    "AEST": "Australia/Sydney", "AEDT": "Australia/Sydney",
                    "BST": "Europe/London", "UK": "Europe/London",
                    "LONDON": "Europe/London", "GMT": "UTC",
                    "SYDNEY": "Australia/Sydney", "OSLO": "Europe/Oslo",
                    "AMSTERDAM": "Europe/Amsterdam", "ROME": "Europe/Rome",
                    "STOCKHOLM": "Europe/Stockholm", "COPENHAGEN": "Europe/Copenhagen",
                    "PT": "America/Los_Angeles", "PDT": "America/Los_Angeles",
                    "PST": "America/Los_Angeles"}
    zone = zone_aliases.get(zone_name, zone_name)
    try:
        local_start = datetime.combine(local_date, local_clock, tzinfo=ZoneInfo(zone))
    except Exception:
        offset = re.fullmatch(r"GMT([+-])(\d{1,2})(?::?(\d{2}))?", zone_name)
        if not offset:
            return None
        hours = int(offset.group(2))
        minutes = int(offset.group(3) or 0)
        delta = timedelta(hours=hours, minutes=minutes)
        if offset.group(1) == "-":
            delta = -delta
        local_start = datetime.combine(local_date, local_clock, tzinfo=timezone(delta))

    if not match.group("year") and date_text:
        delta_days = (local_date - today).days
        if delta_days > 180:
            local_start = local_start.replace(year=local_start.year - 1)
        elif delta_days < -180:
            local_start = local_start.replace(year=local_start.year + 1)
    return local_start.astimezone(UTC)


def _parse_eastern_starts(suffix: str) -> list[datetime_time]:
    """Read 12-hour start times, including paired labels such as 5:25/8pm."""
    starts: list[datetime_time] = []
    for match in TIME_PATTERN.finditer(suffix):
        meridiem = match.group(3).lower()
        hour = int(match.group(1))
        minute = int(match.group(2) or "0")
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            starts.append(datetime_time(hour % 12 + (12 if meridiem == "pm" else 0), minute))

        # If the preceding slash-separated time omitted AM/PM, inherit the
        # suffix from the explicit time, e.g. 5:25/8pm means 5:25pm and 8pm.
        preceding = suffix[:match.start()]
        paired = re.search(r"(\d{1,2})(?::(\d{2}))?\s*/\s*$", preceding)
        if paired:
            first_hour = int(paired.group(1))
            first_minute = int(paired.group(2) or "0")
            if 1 <= first_hour <= 12 and 0 <= first_minute <= 59:
                first = datetime_time(
                    first_hour % 12 + (12 if meridiem == "pm" else 0), first_minute
                )
                starts.insert(max(0, len(starts) - 1), first)
    return list(dict.fromkeys(starts))


def _format_next_game(match: re.Match[str]) -> str | None:
    """Convert a next-game date/time into a GMT label, honoring EDT or EST."""
    clock = re.sub(r"\s+", "", match.group("clock")).upper()
    date_text = match.group("date")
    try:
        fmt = "%Y-%m-%d %I:%M%p" if ":" in clock else "%Y-%m-%d %I%p"
        local_time = datetime.strptime(f"{date_text} {clock}", fmt)
        zone = match.group("zone").upper()
        if zone in {"EDT", "EST"}:
            # The abbreviation distinguishes the repeated hour at DST fall-back.
            candidates = [
                local_time.replace(tzinfo=EASTERN, fold=fold)
                for fold in (0, 1)
            ]
            local_time = next((dt for dt in candidates if dt.tzname() == zone), None)
            if local_time is None:
                return None
        else:
            local_time = local_time.replace(tzinfo=GMT)
        gmt_time = local_time.astimezone(GMT)
        return (
            f"Next Game: {match.group('home').strip()} vs {match.group('away').strip()} "
            f"on {gmt_time.strftime('%d/%m/%Y')} at {gmt_time.strftime('%H:%M')} GMT"
        )
    except ValueError:
        return None


def _rewrite_football_text(text: str) -> str:
    """Put the home team first and convert a supported Next Game timestamp."""
    # Some provider descriptions contain JSON-style Unicode escapes literally
    # (for example, ``\u0026`` instead of ``&``). Decode them for display.
    text = re.sub(
        r"\\u([0-9a-fA-F]{4})",
        lambda match: chr(int(match.group(1), 16)),
        text,
    )
    next_game = NEXT_GAME_PATTERN.search(text)
    if next_game:
        formatted = _format_next_game(next_game)
        if formatted:
            return text[: next_game.start()] + formatted + text[next_game.end() :]

    matchup = MATCHUP_PATTERN.match(text.strip())
    if not matchup:
        return text
    suffix = matchup.group("suffix") or ""
    return (
        matchup.group("prefix")
        + f"{matchup.group('home').strip()} vs {matchup.group('away').strip()}"
        + suffix
    )


def _normalise_football_notices(root: ET.Element, football_ids: set[str]) -> None:
    """Apply football wording to both provider and generated off-air slots."""
    notices = re.compile(
        r"no\s+(?:live\s+|scheduled\s+)?(?:games?|events?|match(?:es)?)"
        r"(?:\s+(?:scheduled|available))?(?:\s+(?:for\s+)?today)?[.!]?", re.I
    )
    finished = {"match ended", "game ended", "the event has ended"}
    rows = [row for row in root.iter("programme") if row.get("channel") in football_ids]
    match_days = set()
    for row in rows:
        title = row.findtext("title", "").strip().casefold()
        if (title and not notices.fullmatch(title) and not title.startswith(
            ("no further ", "upcoming ", "next match:", "next game:")
        )):
            match_days.add((row.get("channel"), row.get("start", "")[:8]))
    for row in rows:
        for element in row.findall("title") + row.findall("desc"):
            value = (element.text or "").strip()
            if notices.fullmatch(value):
                element.text = "No match today"
            elif value.casefold() in {"no further event scheduled", "no further game scheduled",
                                      "no further match scheduled"}:
                has_match = (row.get("channel"), row.get("start", "")[:8]) in match_days
                element.text = "No further match scheduled" if has_match else "No match today"
            elif value.casefold() in finished:
                element.text = "Match ended"
            elif element.tag == "desc":
                element.text = re.sub(r"\bNext Game:", "Next match:", value, flags=re.I)


def _build_football_matchdays(root: ET.Element, football_ids: set[str], league_ids: set[str] = frozenset()) -> None:
    """Cover free time on each UK match day, keeping separate live programme boundaries."""
    stamp = "%Y%m%d%H%M%S %z"
    prefix = re.compile(r"^(?:next (?:match|game)|upcoming (?:match|event)):\s*", re.I)
    dated = re.compile(r"^Next (?:Match|Game): (.+?) on (\d{2}/\d{2}/\d{4} at \d{2}:\d{2}) GMT$", re.I)
    pairing = re.compile(r"\s+(?:vs\.?|v\.?|@)\s+", re.I)
    by_channel = {}
    for row in root.iter("programme"):
        channel = row.get("channel")
        if channel in football_ids:
            try:
                start, stop = (datetime.strptime(row.get(key, ""), stamp).astimezone(UTC)
                               for key in ("start", "stop"))
            except ValueError:
                continue
            if start < stop:
                by_channel.setdefault(channel, []).append((start, stop, row))

    removed = set()
    additions = []
    for channel, rows in by_channel.items():
        league = channel in league_ids
        fixtures = {}
        idle = set()
        protected = []
        preview_ends = set()
        for _, end, entry in rows:
            teaser = entry.findtext("title", "")
            if prefix.match(teaser):
                label = re.sub(r"\s+at \d{1,2}(?:[.:]\d{2})?\s*(?:am|pm)$", "",
                               prefix.sub("", teaser), flags=re.I)
                preview_ends.add((end, label.casefold()))
        for start, stop, row in rows:
            title = row.findtext("title", "").strip()
            preview = prefix.match(title)
            for value in (title, row.findtext("desc", "")):
                if not prefix.match(value):
                    continue
                value = re.sub(r"^Next Match:", "Next Game:", value, flags=re.I)
                hint = dated.fullmatch(_rewrite_football_text(value))
                if hint:
                    try:
                        kickoff = datetime.strptime(hint[2], "%d/%m/%Y at %H:%M").replace(tzinfo=UTC)
                    except ValueError:
                        continue
                    fixtures.setdefault(kickoff, hint[1])
                    if preview and value == re.sub(r"^Next Match:", "Next Game:", title, flags=re.I):
                        formatted = f"{hint[1]} at {kickoff.astimezone(LONDON):%H:%M}"
                        if league:
                            row.find("title").text = f"Upcoming match: {formatted}"
                        else:
                            # Preserve the date on advance notices. Match-day previews are rebuilt below.
                            row.find("title").text = hint[0]
            if preview or title.casefold() in {"no match today", "match ended", "signing off",
                                               "no further match scheduled"}:
                idle.add(row)
                continue
            protected.append((start, stop))
            if pairing.search(title) or (start, title.casefold()) in preview_ends:
                name = re.sub(r"\s+at \d{2}:\d{2}$", "", _rewrite_football_text(title))
                name = re.sub(r"\s+v(?:s)?\.?\s+", " vs ", name, flags=re.I)
                fixtures[start] = name
                row.find("title").text = name

        if not fixtures:
            continue
        # A preview can already be on air the day before the match.
        if league:
            for start, _, row in rows:
                title = row.findtext("title", "")
                if not prefix.match(title):
                    continue
                label = re.sub(r"\s+at \d{1,2}(?:[.:]\d{2})?(?:am|pm)?$", "",
                               prefix.sub("", title), flags=re.I)
                label = re.sub(r"\s+v(?:s)?\.?\s+", " vs ", label, flags=re.I)
                for kickoff, name in sorted(fixtures.items()):
                    if kickoff >= start and label.casefold() == name.casefold():
                        row.find("title").text = f"Upcoming match: {name} at {kickoff.astimezone(LONDON):%H:%M}"
                        break
        horizon = max(stop for _, stop, _ in rows)
        previews = []
        previous = None
        for kickoff, name in sorted(fixtures.items()):
            midnight = kickoff.astimezone(LONDON).replace(hour=0, minute=0, second=0, microsecond=0)
            begin = midnight.astimezone(UTC)
            if previous:
                begin = max(begin, previous)
            previous = kickoff
            if kickoff < min(item[0] for item in rows) or kickoff > horizon or begin >= kickoff:
                continue
            # Preserve live games and other genuine programming between midnight and kick-off.
            cursor = begin
            for start, stop in sorted(protected):
                if stop <= cursor or start >= kickoff:
                    continue
                if cursor < start:
                    previews.append((cursor, start, name, kickoff))
                cursor = max(cursor, stop)
            if cursor < kickoff:
                previews.append((cursor, kickoff, name, kickoff))
        for start, stop, row in rows:
            if row not in idle:
                continue
            cursor = start
            for begin, end, _, _ in previews:
                if end <= cursor or begin >= stop:
                    continue
                removed.add(row)
                if cursor < begin:
                    part = deepcopy(row)
                    part.attrib.update(start=cursor.strftime(stamp), stop=begin.strftime(stamp))
                    additions.append(part)
                cursor = max(cursor, end)
            if row in removed and cursor < stop:
                part = deepcopy(row)
                part.set("start", cursor.strftime(stamp))
                additions.append(part)
        for start, stop, name, kickoff in previews:
            row = ET.Element("programme", channel=channel, start=start.strftime(stamp), stop=stop.strftime(stamp))
            title = f"{name} at {kickoff.astimezone(LONDON):%H:%M}"
            preview_title = f"Upcoming match: {title}"
            ET.SubElement(row, "title").text = preview_title
            ET.SubElement(row, "desc").text = preview_title
            additions.append(row)
    root[:] = [item for item in root if item not in removed]
    root.extend(additions)
    # Players and subsequent splitting expect each channel's programmes in time order.
    football_rows = [row for row in root if row.tag == "programme" and row.get("channel") in by_channel]
    ordered = iter(sorted(football_rows, key=lambda row: (row.get("channel"), row.get("start", ""))))
    root[:] = [next(ordered) if row.tag == "programme" and row.get("channel") in by_channel else row
               for row in root]


def _clean_team_previews(root: ET.Element, team_ids: set[str]) -> None:
    """Use the fixture's date and clock, independently of the preview slot."""
    names = {c.get("id"): c.findtext("display-name", "") for c in root.iter("channel")}
    football_feed = re.compile(
        r"^monepg\.(?:epl|efl|spfl|serie-a|la-liga|bundesliga|ligue-1|mls|soccer|football)(?:[-.])"
    )
    next_clock = re.compile(
        r"\s[-–]\s*Next:\s*(\w{3}) (\w{3}) (\d{1,2}),\s*(\d{1,2}:\d{2}\s*[AP]M) (GMT|BST|UK)$", re.I
    )
    venue = re.compile(r"Upcoming:\s*(Home to|Away at) (.+), (\w{3}) (\d{1,2}) (\w{3}) (\d{2}:\d{2})$", re.I)
    weekdays = dict(zip("mon tue wed thu fri sat sun".split(),
                        "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()))
    idle_titles = {"no match today", "no game today", "no event today", "signing off",
                   "match ended", "no further match scheduled"}
    club_times = {}
    for row in root.iter("programme"):
        channel = row.get("channel", "")
        title = row.findtext("title", "")
        desc = row.findtext("desc", "")
        if not (channel in team_ids or channel.lower().endswith((".epl", ".efl", ".spfl"))
                or football_feed.match(channel) or ("⚽" in desc and next_clock.search(title))):
            continue
        clock = next_clock.search(title)
        match = venue.fullmatch(title)
        description_clock = re.search(
            r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\w{3}) (\d{1,2}):[^\n]*?"
            r"(\d{1,2}:\d{2}\s*[AP]M) UK\b(?!\s*\()", desc, re.I
        ) if title.strip().casefold() in idle_titles or "next:" in title.casefold() else None
        clock = clock or description_clock
        if clock:
            pairing = re.search(r"\bNext:\s*(.+?\s+vs\.?\s+.+?)(?=\s+on\s|\.\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|$)", desc, re.I)
            if not pairing:
                continue
            teams = re.sub(r"(?:⚽\ufe0f?|\[[^\]]+\])\s*", "", pairing[1]).strip().rstrip(".")
            weekday, month, day = clock.group(1, 2, 3)
            try:
                time_label = datetime.strptime(clock[4].replace(" ", "").upper(), "%I:%M%p").strftime("%H:%M")
            except ValueError:
                continue
        elif match:
            side, opponent, weekday, day, month, time_label = match.groups()
            club = names.get(channel)
            if not club:
                continue
            teams = f"{club} vs {opponent}" if side.casefold() == "home to" else f"{opponent} vs {club}"
        else:
            # Some feeds carry the entire dated notice in the description alone.
            for el in row.findall("title") + row.findall("desc"):
                value = el.text or ""
                if el.tag == "desc" and title.strip().casefold() in idle_titles:
                    marker = re.search(r"\bnext (?:game|match):", value, re.I)
                    if marker:
                        value = value[marker.start():].strip().rstrip(".")
                value = re.sub(r"^Next match:", "Next Game:", value, flags=re.I)
                if not value.lower().startswith("next game:"):
                    continue
                dated = re.fullmatch(r"Next Game: (.+) on (\d{2}/\d{2}/\d{4} at \d{2}:\d{2}) GMT",
                                     _rewrite_football_text(value), re.I)
                if dated:
                    try:
                        local = datetime.strptime(dated[2], "%d/%m/%Y at %H:%M").replace(tzinfo=UTC).astimezone(LONDON)
                    except ValueError:
                        continue
                    el.text = f"Next match: {dated[1]}, {local:%A} {local.day} {local:%b, %H:%M}"
            continue
        weekday = weekdays.get(weekday.lower())
        if weekday:
            label = f"Next match: {teams}, {weekday} {int(day)} {month.title()}, {time_label}"
            row.find("title").text = label
            if clock and row.find("desc") is not None:
                row.find("desc").text = label
            club_times.setdefault((teams.casefold(), f"{weekday} {int(day)} {month.title()}"), set()).add(time_label)

    # Club guides publish UK kick-offs. Reconcile duplicate team feeds only when
    # both opponents and the local fixture date agree on a single club-guide time.
    by_channel = {}
    for row in root.iter("programme"):
        channel = row.get("channel", "")
        if channel in team_ids or channel.lower().endswith((".epl", ".efl", ".spfl")) or football_feed.match(channel):
            by_channel.setdefault(channel, []).append(row)
    for rows in by_channel.values():
        ordered = sorted(rows, key=lambda row: row.get("start", ""))
        for index, row in enumerate(ordered):
            for el in row.findall("title") + row.findall("desc"):
                notice = re.fullmatch(r"Next match: (.+), (\w+ \d+ \w+), \d{2}:\d{2}", el.text or "")
                if notice:
                    clocks = club_times.get((notice[1].casefold(), notice[2]), set())
                    if len(clocks) == 1:
                        el.text = f"Next match: {notice[1]}, {notice[2]}, {next(iter(clocks))}"
                    if el.tag == "desc" and row.findtext("title", "").strip().casefold() in idle_titles:
                        row.find("title").text = el.text
            value = row.findtext("title", "")
            if value.startswith("Next match:"):
                continue
            preview = value.startswith("Upcoming match:")
            fixture = re.fullmatch(r"(.+ vs .+?) at (\d{2}:\d{2})", value.removeprefix("Upcoming match: ")) if preview else re.fullmatch(r"(.+ vs .+)", value)
            if not fixture:
                continue
            stamp = "%Y%m%d%H%M%S %z"
            try:
                start = datetime.strptime(row.get("start", ""), stamp).astimezone(LONDON)
            except ValueError:
                continue
            key = (fixture[1].casefold(), f"{start:%A} {start.day} {start:%b}")
            clocks = club_times.get(key, set())
            if len(clocks) != 1 or (fixture[2] if preview else start.strftime("%H:%M")) in clocks:
                continue
            uk_clock = next(iter(clocks))
            title = f"Upcoming match: {fixture[1]} at {uk_clock}"
            hour, minute = map(int, uk_clock.split(":"))
            kickoff = start.replace(hour=hour, minute=minute).astimezone(UTC)
            if not preview:
                before = ordered[index - 1] if index else None
                if (before is None or before.get("stop") != row.get("start")
                        or before.findtext("title") != title
                        or not (datetime.strptime(before.get("start"), stamp) < kickoff
                                < datetime.strptime(row.get("stop"), stamp))):
                    continue
                row.set("start", kickoff.strftime(stamp))
                before.set("stop", row.get("start"))
            else:
                row.find("title").text = title
                desc = row.find("desc")
                if desc is not None and (desc.text or "").startswith("Upcoming match:"):
                    desc.text = title



def _replace_game_with_match(title: str) -> str:
    """Use football terminology in EPL/EFL programme titles."""
    replacements = {"game": "match", "Game": "Match", "GAME": "MATCH"}
    return re.sub(
        r"\bgame\b",
        lambda match: replacements.get(match.group(0), "match"),
        title,
        flags=re.IGNORECASE,
    )


def _parse_epl_dynamic_label(label: str, today: Any) -> dict[str, Any] | None:
    """Parse numbered EPL/EFL labels such as `EFL01: Team A 12:30 Team B 24/10`."""
    label = re.sub(r"^((?:EPL|EFL)\s*\d{1,2})\s*ⓧ?\s*\|", r"\1:", label.strip(), flags=re.I)
    label = re.sub(r"\s+\((?:CH|L1|L2)\)(?=\s+\d{1,2}/\d{1,2})", "", label, flags=re.I)
    channel_match = EPL_EFL_CHANNEL_PATTERN.match(label.strip())
    if not channel_match:
        return None
    number = int(channel_match.group("number"))
    league = channel_match.group("league").upper()
    if (league == "EPL" and number > 10) or (league == "EFL" and number > 35):
        return None
    details = channel_match.group("details").strip()
    result: dict[str, Any] = {
        "channel_name": f"{league}{number:02d}",
        "league": league,
        "title": "",
        "start_utc": None,
    }
    fixture = EPL_FIXTURE_PATTERN.match(details)
    if not fixture:
        return result

    year = int(fixture.group("year") or today.year)
    month = int(fixture.group("month"))
    day = int(fixture.group("day"))
    try:
        fixture_date = datetime(year, month, day).date()
    except ValueError:
        return result

    # Labels omit the year. A late-December fixture viewed in early January
    # belongs to the previous season-year; otherwise use the current year.
    if not fixture.group("year") and fixture_date - today > timedelta(days=180):
        fixture_date = fixture_date.replace(year=year - 1)

    hour_text, minute_text = fixture.group("clock").split(":", 1)
    local_start = datetime.combine(
        fixture_date,
        datetime_time(int(hour_text), int(minute_text)),
        tzinfo=LONDON,
    )
    result["title"] = f"{fixture.group('home').strip()} vs {fixture.group('away').strip()}"
    result["start_utc"] = local_start.astimezone(UTC)
    return result


def _parse_european_league_label(label: str, today: Any) -> dict[str, Any] | None:
    """Parse numbered football competition labels used for League Changes."""
    # FA Cup mirrors use a pipe instead of the usual colon. Route them through
    # fixture parsing so the clock between the teams becomes "vs", not a gap.
    label = re.sub(r"^(FA\s+Cup\s*\d{1,2})\s*\|", r"\1:", label.strip(), flags=re.I)
    channel_match = EUROPEAN_LEAGUE_CHANNEL_PATTERN.match(label.strip())
    if not channel_match:
        return None

    league_key = re.sub(r"[^a-z0-9]", "", channel_match.group("league").casefold())
    league = {
        "bundesliga": "Bundesliga",
        "laliga": "La Liga",
        "seriea": "Serie A",
        "ligue1": "Ligue 1",
        "scottishpremiership": "Scottish Premiership",
        "scottishchampionship": "Scottish Championship",
        "scottishcup": "Scottish Cup",
        "facup": "FA Cup",
        "uefachampionsleague": "UEFA Champions League",
        "uefaeuropaleague": "UEFA Europa League",
        "uefaeuropaconfleague": "UEFA Europa Conf. League",
    }[league_key]
    number = int(channel_match.group("number"))
    maximum_numbers = {
        "Bundesliga": 10,
        "La Liga": 10,
        "Serie A": 10,
        "Ligue 1": 10,
        "Scottish Premiership": 8,
        "Scottish Championship": 9,
        "Scottish Cup": 10,
        "FA Cup": 20,
        "UEFA Champions League": 20,
        "UEFA Europa League": 20,
        "UEFA Europa Conf. League": 20,
    }
    if number < 1 or number > maximum_numbers[league]:
        return None
    result: dict[str, Any] = {
        "channel_name": f"{league} {number:02d}",
        "league": league,
        "title": "",
        "start_utc": None,
    }
    details = channel_match.group("details").strip()
    if not details or details.casefold() in {"no event", "no match", "no game"}:
        return result

    fixture = EUROPEAN_LEAGUE_FIXTURE_PATTERN.match(details)
    uk_fixture = EPL_FIXTURE_PATTERN.match(details) if not fixture else None
    if not fixture and not uk_fixture:
        return result

    if fixture:
        matchup_text = LEAGUE_NAME_PREFIX_PATTERN.sub(
            "", fixture.group("matchup").strip(), count=1
        )
        matchup = LEAGUE_MATCHUP_PATTERN.match(matchup_text)
        if not matchup:
            return result
        date_text = fixture.group("date")
        year_text = fixture.group("year")
        year = int(year_text or today.year)
        local_date = None
        for date_format in ("%d %b %Y", "%b %d %Y"):
            try:
                local_date = datetime.strptime(f"{date_text} {year}", date_format).date()
                break
            except ValueError:
                pass
        if local_date is None:
            return result
        clock = re.sub(r"\s+", "", fixture.group("clock")).upper()
        try:
            local_clock = datetime.strptime(clock, "%I:%M%p").time()
        except ValueError:
            return result
        zone = fixture.group("zone").upper()
        result["title"] = (
            f"{matchup.group('home').strip()} vs {matchup.group('away').strip()}"
        )
    else:
        year_text = uk_fixture.group("year")
        year = int(year_text or today.year)
        try:
            local_date = datetime(
                year, int(uk_fixture.group("month")), int(uk_fixture.group("day"))
            ).date()
            local_clock = datetime.strptime(
                uk_fixture.group("clock"), "%H:%M"
            ).time()
        except ValueError:
            return result
        zone = "LONDON"
        result["title"] = (
            f"{uk_fixture.group('home').strip()} vs {uk_fixture.group('away').strip()}"
        )

    if not year_text:
        day_delta = (local_date - today).days
        if day_delta > 180:
            local_date = local_date.replace(year=year - 1)
        elif day_delta < -180:
            local_date = local_date.replace(year=year + 1)

    local_start = datetime.combine(local_date, local_clock)
    if zone in {"LONDON", "UK", "BST"}:
        local_start = local_start.replace(tzinfo=LONDON)
    elif zone in {"ET", "EDT", "EST"}:
        candidates = [local_start.replace(tzinfo=EASTERN, fold=fold) for fold in (0, 1)]
        if zone in {"EDT", "EST"}:
            local_start = next((dt for dt in candidates if dt.tzname() == zone), None)
            if local_start is None:
                return result
        else:
            local_start = candidates[0]
    else:
        local_start = local_start.replace(tzinfo=UTC)

    result["start_utc"] = local_start.astimezone(UTC)
    return result


def _clean_mls_programme_title(title: str) -> str:
    """Remove pipe separators and their preceding numeric labels."""
    title = re.sub(r"(?:\b\d+\s*)?\|", " ", title)
    return re.sub(r"\s+", " ", title).strip()


def _parse_mls_label(label: str, today: Any) -> dict[str, Any] | None:
    """Parse dynamic MLS fixture labels with Eastern kickoff times."""
    channel_match = MLS_CHANNEL_PATTERN.match(label.strip())
    if not channel_match:
        return None

    number = int(channel_match.group("number"))
    result: dict[str, Any] = {
        "channel_name": f"MLS {number:02d}",
        "league": "MLS",
        "title": "",
        "start_utc": None,
    }
    details = channel_match.group("details").strip()
    if not details or details.casefold() in {"no event", "no match", "no game"}:
        return result

    fixture = MLS_FIXTURE_PATTERN.match(details)
    at_fixture = MLS_AT_FIXTURE_PATTERN.match(details) if not fixture else None
    if not fixture and not at_fixture:
        return result

    try:
        if fixture:
            year = int(fixture.group("year") or today.year)
            local_date = datetime.strptime(
                f"{fixture.group('date')}/{year}", "%m/%d/%Y"
            ).date()
            home, away = fixture.group("home"), fixture.group("away")
        else:
            year = int(at_fixture.group("year") or today.year)
            local_date = datetime.strptime(
                f"{at_fixture.group('date')} {year}", "%d %b %Y"
            ).date()
            matchup = LEAGUE_MATCHUP_PATTERN.match(at_fixture.group("matchup").strip())
            if not matchup:
                return result
            home, away = matchup.group("home"), matchup.group("away")
        clock_text = re.sub(r"\s+", "", (fixture or at_fixture).group("clock")).upper()
        local_clock = datetime.strptime(clock_text, "%I:%M%p").time()
    except ValueError:
        return result

    if not (fixture or at_fixture).group("year"):
        day_delta = (local_date - today).days
        if day_delta > 180:
            local_date = local_date.replace(year=year - 1)
        elif day_delta < -180:
            local_date = local_date.replace(year=year + 1)

    # Provider labels use Eastern Time (the date determines EST or EDT).
    local_start = datetime.combine(local_date, local_clock, tzinfo=EASTERN)
    result["title"] = f"{home.strip()} vs {away.strip()}"
    result["start_utc"] = local_start.astimezone(UTC)
    return result


def _normalize_ligue1_team_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized).strip()
    normalized = LIGUE1_TEAM_ALIASES.get(normalized, normalized)
    normalized = re.sub(r"\b(?:fc|afc|cf|sc)\b", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _correct_ligue1_kickoff_times(
    targets: dict[str, dict[str, Any]],
) -> None:
    """Replace Ligue 1 feed timestamps with matched ESPN fixture kickoffs.

    The provider's Ligue 1 labels can show a stream/pregame start instead of
    the match kickoff. If the public scoreboard returns one unambiguous match
    for the same home/away teams and UK calendar date, use its UTC start time.
    Leave the provider time intact when lookup or matching is uncertain.
    """
    dates = sorted({
        item["start_utc"].astimezone(LONDON).date()
        for item in targets.values()
        if item.get("league") == "Ligue 1"
        and item.get("title")
        and item.get("start_utc") is not None
    })
    if not dates:
        return

    fixtures_by_date: dict[Any, list[dict[str, Any]]] = {}
    for fixture_date in dates:
        try:
            response = requests.get(
                ESPN_LIGUE1_SCOREBOARD_URL,
                params={"dates": fixture_date.strftime("%Y%m%d")},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            print(f"Ligue 1 kickoff lookup failed for {fixture_date}: {exc}")
            continue

        fixtures: list[dict[str, Any]] = []
        for event in payload.get("events", []):
            competitions = event.get("competitions") or []
            if not competitions:
                continue
            competition = competitions[0]
            competitors = competition.get("competitors") or []
            home = next(
                (item.get("team", {}).get("displayName", "")
                 for item in competitors if item.get("homeAway") == "home"),
                "",
            )
            away = next(
                (item.get("team", {}).get("displayName", "")
                 for item in competitors if item.get("homeAway") == "away"),
                "",
            )
            kickoff_text = competition.get("date") or event.get("date")
            if not home or not away or not kickoff_text:
                continue
            try:
                kickoff = datetime.fromisoformat(kickoff_text.replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
            if kickoff.tzinfo is None:
                continue
            if kickoff.astimezone(LONDON).date() != fixture_date:
                continue
            fixtures.append({"home": home, "away": away, "kickoff": kickoff.astimezone(UTC)})
        fixtures_by_date[fixture_date] = fixtures

    for item in targets.values():
        if (
            item.get("league") != "Ligue 1"
            or not item.get("title")
            or item.get("start_utc") is None
        ):
            continue
        fixture_date = item["start_utc"].astimezone(LONDON).date()
        teams = re.split(r"\s+vs\.?\s+", item["title"], maxsplit=1, flags=re.IGNORECASE)
        if len(teams) != 2:
            continue
        expected_home, expected_away = map(_normalize_ligue1_team_name, teams)
        matches = [
            fixture for fixture in fixtures_by_date.get(fixture_date, [])
            if _normalize_ligue1_team_name(fixture["home"]) == expected_home
            and _normalize_ligue1_team_name(fixture["away"]) == expected_away
        ]
        if len(matches) != 1:
            print(
                f"No unambiguous Ligue 1 kickoff match for {item['title']} "
                f"on {fixture_date}; keeping the provider time."
            )
            continue
        old_start = item["start_utc"]
        item["start_utc"] = matches[0]["kickoff"]
        if old_start != item["start_utc"]:
            print(
                f"Corrected Ligue 1 kickoff for {item['title']}: "
                f"{old_start.strftime('%H:%M GMT')} → "
                f"{item['start_utc'].strftime('%H:%M GMT')}."
            )


def _parse_dazn_dynamic_label(label: str, today: Any) -> dict[str, Any] | None:
    """Parse labels such as `DAZN UK 02: Event @ 25 Oct 07:00 AM London`."""
    channel_match = DAZN_CHANNEL_PATTERN.match(label.strip())
    if not channel_match:
        return None

    number = int(channel_match.group("number"))
    result: dict[str, Any] = {
        "channel_name": f"DAZN UK {number:02d}",
        "title": "",
        "start_utc": None,
        "no_event": False,
    }
    details = channel_match.group("details").strip()
    if _is_no_event_title(details):
        result["no_event"] = True
        return result

    fixture = DAZN_FIXTURE_PATTERN.match(details)
    if not fixture:
        return result

    year = int(fixture.group("year") or today.year)
    try:
        event_date = datetime.strptime(
            f"{fixture.group('date')} {year}", "%d %b %Y"
        ).date()
    except ValueError:
        return result

    if not fixture.group("year"):
        day_delta = (event_date - today).days
        if day_delta > 180:
            event_date = event_date.replace(year=year - 1)
        elif day_delta < -180:
            event_date = event_date.replace(year=year + 1)

    clock = re.sub(r"\s+", "", fixture.group("clock")).upper()
    try:
        local_clock = datetime.strptime(clock, "%I:%M%p").time()
    except ValueError:
        return result

    local_start = datetime.combine(event_date, local_clock, tzinfo=LONDON)
    result["title"] = fixture.group("title").strip()
    result["start_utc"] = local_start.astimezone(UTC)
    return result


def _parse_paramount_dynamic_label(label: str, today: Any) -> dict[str, Any] | None:
    """Parse labels such as `Paramount+ 03: Event @ 24 Oct 07:20 AM ET`."""
    channel_match = PARAMOUNT_CHANNEL_PATTERN.match(label.strip())
    if not channel_match:
        return None
    number = int(channel_match.group("number"))
    details = channel_match.group("details").strip()
    result: dict[str, Any] = {
        "channel_name": f"Paramount+ {number:02d}",
        "title": "",
        "start_utc": None,
        "no_event": False,
    }
    if _is_no_event_title(details):
        result["no_event"] = True
        return result
    fixture = PARAMOUNT_FIXTURE_PATTERN.match(details)
    if not fixture:
        return result

    year = int(fixture.group("year") or today.year)
    try:
        local_date = datetime.strptime(
            f"{fixture.group('date')} {year}", "%d %b %Y"
        ).date()
    except ValueError:
        return result

    if not fixture.group("year"):
        delta = (local_date - today).days
        if delta > 180:
            local_date = local_date.replace(year=year - 1)
        elif delta < -180:
            local_date = local_date.replace(year=year + 1)

    clock = re.sub(r"\s+", "", fixture.group("clock")).upper()
    try:
        local_time = datetime.strptime(
            f"{local_date.isoformat()} {clock}", "%Y-%m-%d %I:%M%p"
        )
    except ValueError:
        return result
    zone_name = fixture.group("zone").upper()
    candidates = [local_time.replace(tzinfo=EASTERN, fold=fold) for fold in (0, 1)]
    if zone_name in {"EDT", "EST"}:
        local_time = next((dt for dt in candidates if dt.tzname() == zone_name), None)
        if local_time is None:
            return result
    else:
        local_time = candidates[0]
    result["title"] = fixture.group("title").strip()
    result["start_utc"] = local_time.astimezone(UTC)
    return result


def _parse_additional_sports_event_label(
    label: str, today: Any, provider: str
) -> dict[str, Any] | None:
    """Parse Disney+, ESPN+, and MAX UK events with provider-local timestamps."""
    if provider == "Disney+ Events":
        channel_pattern = DISNEY_EVENT_CHANNEL_PATTERN
        maximum_number = 500
    elif provider == "ESPN+":
        channel_pattern = ESPN_EVENT_CHANNEL_PATTERN
        maximum_number = 400
    elif provider == "MAX UK":
        channel_pattern = MAX_UK_CHANNEL_PATTERN
        maximum_number = 100
    else:
        raise ValueError(f"Unsupported sports event provider: {provider}")

    channel_match = channel_pattern.match(label.strip())
    if not channel_match:
        return None
    number = int(channel_match.group("number"))
    if not 1 <= number <= maximum_number:
        return None

    result: dict[str, Any] = {
        "channel_name": f"{provider} {number:02d}",
        "title": "",
        "start_utc": None,
        "no_event": False,
        "provider": provider,
    }
    details = channel_match.group("details").strip()
    if _is_no_event_title(details):
        result["no_event"] = True
        return result
    if not details:
        return result

    fixture = SPORTS_EVENT_FIXTURE_PATTERN.match(details)
    if not fixture:
        return result

    date_text = fixture.group("date")
    date_formats = ("%d %b %Y", "%b %d %Y")
    local_date = None
    year_text = fixture.groupdict().get("year")
    year = int(year_text or today.year)
    for date_format in date_formats:
        try:
            local_date = datetime.strptime(f"{date_text} {year}", date_format).date()
            break
        except ValueError:
            continue
    if local_date is None:
        return result

    if not year_text:
        day_delta = (local_date - today).days
        if day_delta > 180:
            local_date = local_date.replace(year=year - 1)
        elif day_delta < -180:
            local_date = local_date.replace(year=year + 1)

    clock = re.sub(r"\s+", "", fixture.group("clock")).upper()
    clock_format = "%I:%M%p" if ":" in clock else "%I%p"
    try:
        local_clock = datetime.strptime(clock, clock_format).time()
    except ValueError:
        return result

    local_time = datetime.combine(local_date, local_clock)
    zone_name = fixture.group("zone").upper()
    if provider == "MAX UK" or zone_name in {"LONDON", "UK", "BST", "GMT", "UTC"}:
        local_time = local_time.replace(tzinfo=LONDON)
    else:
        candidates = [local_time.replace(tzinfo=EASTERN, fold=fold) for fold in (0, 1)]
        if zone_name in {"EDT", "EST"}:
            local_time = next((dt for dt in candidates if dt.tzname() == zone_name), None)
            if local_time is None:
                return result
        else:
            local_time = candidates[0]

    result["title"] = fixture.group("title").strip()
    result["start_utc"] = local_time.astimezone(UTC)
    return result


def _parse_model_response(response: Any) -> list[dict[str, str]]:
    """Parse the model's requested Python-list format, tolerating code fences."""
    text = response if isinstance(response, str) else (getattr(response, "text", None) or "")
    if not text:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            parts = getattr(getattr(candidates[0], "content", None), "parts", []) or []
            text = "".join(getattr(part, "text", "") or "" for part in parts)

    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()

    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        # Backward compatibility with the prompt's Python-list response format.
        result = ast.literal_eval(text)
    if not isinstance(result, list):
        raise ValueError("Model response was not a list")
    for item in result:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str)
            for key in ("raw", "clean_title", "description")
        ):
            raise ValueError("Model returned an item with missing or invalid fields")
    return result


class AIProviderState:
    """Persist provider backoff separately from attempted event failures."""

    def __init__(self, cooldowns: dict[str, str] | None = None) -> None:
        self.cooldowns = cooldowns if cooldowns is not None else {}
        self.exhausted: set[str] = set()
        self.attempted_titles: set[str] = set()
        self.attempted_descriptions: set[str] = set()
        self.groq_tokens = 0
        for provider, value in list(self.cooldowns.items()):
            try:
                if datetime.fromisoformat(value) > datetime.now(UTC):
                    self.exhausted.add(provider)
                else:
                    del self.cooldowns[provider]
            except (TypeError, ValueError):
                del self.cooldowns[provider]

    def record_failure(self, provider: str, exc: Exception) -> None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        quota_error = status == 429 or "RESOURCE_EXHAUSTED" in str(exc) or "429" in str(exc)
        transient = isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError))
        if not quota_error and not transient and not (status and status >= 500):
            return
        now = datetime.now(UTC)
        delay = (CACHE_FAILURE_COOLDOWN if provider == "gemini" else AI_ITEM_COOLDOWN) if quota_error else AI_TRANSIENT_COOLDOWN
        retry_at = now + delay
        headers = getattr(response, "headers", {}) or {}
        retry_header = headers.get("retry-after") or headers.get("Retry-After")
        if retry_header:
            try:
                retry_at = now + timedelta(seconds=max(1, float(retry_header)))
            except (TypeError, ValueError):
                try:
                    retry_at = parsedate_to_datetime(retry_header).astimezone(UTC)
                except (TypeError, ValueError, OverflowError):
                    pass
        elif quota_error:
            match = re.search(r"try again in\s+([\d.hms]+)", str(exc), re.I)
            if match:
                seconds = sum(float(n) * {"h": 3600, "m": 60, "s": 1}[unit]
                              for n, unit in re.findall(r"(\d+(?:\.\d+)?)([hms])", match.group(1)))
                if seconds:
                    retry_at = now + timedelta(seconds=seconds)
        retry_at = max(now + timedelta(seconds=1), retry_at)
        self.exhausted.add(provider)
        self.cooldowns[provider] = retry_at.isoformat()
        print(f"{provider.title()} requests paused until {retry_at:%Y-%m-%d %H:%M:%S GMT}.")

    def item_retry_after(self) -> str:
        candidates = [datetime.now(UTC) + AI_ITEM_COOLDOWN]
        for value in self.cooldowns.values():
            try:
                candidates.append(datetime.fromisoformat(value))
            except (TypeError, ValueError):
                pass
        return min(candidates).isoformat()

    def available(self, client: Any, groq_api_key: str | None) -> bool:
        return bool(
            (client is not None and "gemini" not in self.exhausted)
            or (groq_api_key and "groq" not in self.exhausted)
        )


def _groq_generate_text(
    prompt: str, api_key: str, provider_state: AIProviderState | None = None,
    *, _retry_short_limit: bool = True,
) -> str:
    """Generate a web-grounded response with Groq's built-in browser search."""
    if provider_state is not None and "groq" in provider_state.exhausted:
        raise RuntimeError("Groq quota exhausted earlier in this run; skipping request")
    try:
        response = requests.post(
            GROQ_CHAT_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": GROQ_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "reasoning_effort": "low",
                "max_completion_tokens": 4096,
                "tool_choice": "required",
                "tools": [{"type": "browser_search"}],
            },
            timeout=REQUEST_TIMEOUT,
        )
    except requests.exceptions.RequestException as exc:
        if provider_state is not None:
            provider_state.record_failure("groq", exc)
        raise
    if not response.ok:
        # Include the provider's JSON error: the HTTP status alone doesn't
        # distinguish request-rate, token, daily-quota, or account limits.
        error_detail = response.text.strip()[:2000]
        error = requests.HTTPError(
            f"Groq API returned HTTP {response.status_code}: {error_detail}",
            response=response,
        )
        if provider_state is not None:
            provider_state.record_failure("groq", error)
            retry_at = provider_state.cooldowns.get("groq")
            if response.status_code == 429 and _retry_short_limit and retry_at:
                delay = (datetime.fromisoformat(retry_at) - datetime.now(UTC)).total_seconds()
                if 0 < delay < 60:
                    wait_seconds = int(delay) + 1
                    print(f"Groq requested a short backoff; retrying once in {wait_seconds}s.")
                    time.sleep(wait_seconds)
                    provider_state.exhausted.discard("groq")
                    provider_state.cooldowns.pop("groq", None)
                    return _groq_generate_text(
                        prompt, api_key, provider_state, _retry_short_limit=False
                    )
        raise error
    try:
        payload = response.json()
        usage = payload.get("usage") or {}
        total_tokens = usage.get("total_tokens")
        if provider_state is not None and isinstance(total_tokens, int):
            provider_state.groq_tokens += total_tokens
            print(f"Groq request usage: {total_tokens} total tokens.")
        return payload["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("Groq returned no text content") from exc


def _parse_json_array(text: str) -> list[Any]:
    """Parse a JSON array, allowing a surrounding Markdown code fence."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
    if text.endswith("```"):
        text = text[:-3]
    parsed = json.loads(text.strip())
    if not isinstance(parsed, list):
        raise ValueError("Model response was not a JSON array")
    return parsed


def ai_clean_sport_titles(
    channel_names: list[str], client: genai.Client | None, groq_api_key: str | None = None,
    provider_state: AIProviderState | None = None,
) -> dict[str, dict[str, str]]:
    """Retain every valid title result and retry only omitted items with fallback."""
    provider_state = provider_state or AIProviderState()
    mapping: dict[str, dict[str, str]] = {}
    for provider in ("gemini", "groq"):
        remaining = [title for title in channel_names if title not in mapping]
        if not remaining:
            break
        if provider in provider_state.exhausted:
            continue
        if (provider == "gemini" and client is None) or (provider == "groq" and not groq_api_key):
            continue
        prompt = """Clean these sports event labels. Use search briefly to verify the
specific events. Return only a JSON array of objects with string fields raw,
clean_title. Preserve raw exactly. Return only the cleaned title, without a description.
If search cannot identify the event, use only the supplied label.
Do not invent details or return search notes.

Input titles (JSON):
""" + json.dumps(remaining, ensure_ascii=False)
        provider_state.attempted_titles.update(remaining)
        try:
            if provider == "gemini":
                response = client.models.generate_content(
                    model=GEMINI_MODEL, contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.1, response_mime_type="application/json",
                        tools=[types.Tool(google_search=types.GoogleSearch())],
                    ),
                )
                text = getattr(response, "text", None) or ""
            else:
                text = _groq_generate_text(prompt, groq_api_key, provider_state)
            for item in _parse_json_array(text):
                if (isinstance(item, dict) and isinstance(item.get("raw"), str) and item.get("raw") in remaining
                    and all(isinstance(item.get(field), str) and item[field].strip()
                            for field in ("raw", "clean_title"))):
                    item["description"] = _local_event_description(item["clean_title"])
                    mapping[item["raw"]] = item
            print(f"{provider.title()} returned {len(mapping)} usable title result(s) so far.")
        except Exception as exc:
            provider_state.record_failure(provider, exc)
            print(f"{provider.title()} title cleanup failed: {exc}")
    return mapping


def _make_ai_cache_key(kind: str, payload: dict[str, str]) -> str:
    material = json.dumps(
        {"version": AI_CACHE_VERSION, "model": GEMINI_MODEL, "kind": kind, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _load_ai_cache() -> dict[str, Any]:
    try:
        cached = json.loads(AI_CACHE_FILE.read_text(encoding="utf-8"))
        if cached.get("version") == AI_CACHE_VERSION and isinstance(cached.get("entries"), dict):
            _prune_ai_cache(cached)
            return cached
        print("AI cache version is outdated or invalid; starting a fresh cache.")
    except FileNotFoundError:
        print("No saved AI cache yet; the first run will populate it.")
    except (OSError, json.JSONDecodeError, AttributeError) as exc:
        print(f"Could not read AI cache ({exc}); starting a fresh cache.")
    return {"version": AI_CACHE_VERSION, "entries": {}}


def _prune_ai_cache(cache: dict[str, Any]) -> None:
    """Drop expired failures and successful results older than 30 days."""
    entries = cache["entries"]
    now = datetime.now(UTC)
    cutoff = now - AI_CACHE_MAX_AGE
    stale_keys: list[str] = []

    for key, entry in entries.items():
        if not isinstance(entry, dict) or (entry.get("failed") and entry.get("failure_policy") != AI_FAILURE_POLICY):
            stale_keys.append(key)
            continue

        timestamp_value = entry.get("retry_after") if entry.get("failed") else entry.get("created_at")
        if not isinstance(timestamp_value, str):
            continue
        try:
            timestamp = datetime.fromisoformat(timestamp_value)
        except ValueError:
            continue
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)

        if entry.get("failed"):
            if timestamp <= now:
                stale_keys.append(key)
        elif timestamp < cutoff:
            stale_keys.append(key)

    for key in stale_keys:
        del entries[key]
    if stale_keys:
        print(f"Pruned {len(stale_keys)} expired or stale AI cache entr(y/ies).")


def _save_ai_cache(cache: dict[str, Any]) -> None:
    temporary = AI_CACHE_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(AI_CACHE_FILE)


def _cache_failure_is_active(entry: Any) -> bool:
    if not isinstance(entry, dict) or not entry.get("failed") or entry.get("failure_policy") != AI_FAILURE_POLICY:
        return False
    try:
        retry_after = datetime.fromisoformat(entry["retry_after"])
    except (KeyError, TypeError, ValueError):
        return False
    if retry_after.tzinfo is None:
        retry_after = retry_after.replace(tzinfo=UTC)
    return datetime.now(UTC) < retry_after


def _download_epg_root() -> ET.Element:
    """Retry interrupted downloads and validate XML before changing any output."""
    for attempt in range(MAX_RETRIES):
        try:
            print(f"Downloading EPG XML (attempt {attempt + 1}/{MAX_RETRIES})...", flush=True)
            with requests.get(EPG_URL, timeout=REQUEST_TIMEOUT, headers={
                "Cache-Control": "no-cache", "User-Agent": "Mozilla/5.0 (XMLTV guide refresh)"
            }) as response:
                response.raise_for_status()
                # Parse bytes so XML encoding declarations remain authoritative.
                root = ET.fromstring(response.content)
            if root.tag != "tv":
                raise ValueError("EPG source did not return an XMLTV document")
            return root
        except (requests.exceptions.RequestException, ET.ParseError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            # Authentication and other permanent client errors need intervention.
            if status is not None and 400 <= status < 500 and status not in {408, 429}:
                raise
            if attempt + 1 == MAX_RETRIES:
                raise RuntimeError(
                    f"EPG download failed after {MAX_RETRIES} attempts; "
                    "the published EPG and AI cache were not replaced."
                ) from exc
            delay = 2 ** (attempt + 1)
            print(
                f"EPG download interrupted or invalid ({type(exc).__name__}); "
                f"retrying in {delay}s.",
                flush=True,
            )
            time.sleep(delay)
    raise RuntimeError("No EPG download attempts configured")


def _restore_team_channels(root: ET.Element) -> set[str]:
    """Declare reviewed playlist team IDs even when XMLTV omits idle teams."""
    if not FOOTBALL_TEAM_CHANNELS_FILE.is_file():
        return set()
    channels = {channel.get("id") for channel in root.iter("channel")}
    team_ids = set()
    added = []
    for line in FOOTBALL_TEAM_CHANNELS_FILE.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        channel_id, name = line.split("\t", 1)
        team_ids.add(channel_id)
        if channel_id not in channels:
            channel = ET.Element("channel", id=channel_id)
            ET.SubElement(channel, "display-name").text = name
            added.append(channel)
            channels.add(channel_id)
    first_programme = next((i for i, item in enumerate(root) if item.tag == "programme"), len(root))
    root[first_programme:first_programme] = added
    print(f"Restored {len(added)} omitted team channel(s) using playlist XMLTV IDs.")
    return team_ids


def _fill_uk_news_epg_gaps(root: ET.Element, now: datetime) -> None:
    """Replace generic news placeholders with detailed schedules under exact IDs."""
    channel_ids = {channel.get("id") for channel in root.iter("channel")}
    listings: dict[str, list[ET.Element]] = {}
    for programme in root.iter("programme"):
        listings.setdefault(programme.get("channel", ""), []).append(programme)

    def detailed_rows(channel_id: str, aliases: set[str]) -> list[ET.Element]:
        rows = []
        for programme in listings.get(channel_id, []):
            title = (programme.findtext("title") or "").strip().casefold()
            if not title or title in aliases:
                continue
            try:
                stop = datetime.strptime(programme.get("stop", ""), "%Y%m%d%H%M%S %z")
            except ValueError:
                continue
            if stop > now:
                rows.append(programme)
        return rows

    pending = []
    replacements = {}
    for destination_ids, backup_id in UK_NEWS_CHANNELS:
        aliases = {"bbc news", "bbc news hd", "sky news", "sky news hd", "sky sports news"}
        available = next((rows for channel_id in destination_ids
                          if (rows := detailed_rows(channel_id, aliases))), [])
        missing = [channel_id for channel_id in destination_ids
                   if channel_id in channel_ids and not detailed_rows(channel_id, aliases)]
        if available:
            replacements.update({channel_id: available for channel_id in missing})
        elif missing:
            pending.append((missing, backup_id))
    if pending:
        try:
            with requests.get(UK_NEWS_EPG_URL, timeout=(10, 40)) as response:
                response.raise_for_status()
                data = response.content
            backup = ET.fromstring(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
            if backup.tag != "tv":
                raise ValueError("Expected an XMLTV document")
            backup_rows = {}
            for programme in backup.iter("programme"):
                backup_rows.setdefault(programme.get("channel", ""), []).append(programme)
            listings.update(backup_rows)
            for missing, backup_id in pending:
                available = detailed_rows(backup_id, set())
                if available:
                    replacements.update({channel_id: available for channel_id in missing})
        except (requests.exceptions.RequestException, OSError, EOFError, ET.ParseError, ValueError) as exc:
            print(f"UK news EPG backup unavailable ({type(exc).__name__}).")
    for programme in list(root.iter("programme")):
        if programme.get("channel") in replacements:
            root.remove(programme)
    for channel_id, rows in replacements.items():
        for programme in rows:
            listing = deepcopy(programme)
            listing.set("channel", channel_id)
            root.append(listing)
        print(f"Restored detailed UK news schedule for {channel_id}: {len(rows)} programme(s).")


def _fill_polish_epg_gaps(root: ET.Element, now: datetime) -> None:
    """Fill missing schedules under the editor's exact playlist channel IDs."""
    if not POLISH_EPG_CHANNELS_FILE.is_file():
        return
    mappings = [
        line.split("\t")
        for line in POLISH_EPG_CHANNELS_FILE.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    missing = {playlist_id for playlist_id, *_ in mappings}

    def is_current_or_future(programme: ET.Element) -> bool:
        timestamp = programme.get("stop") or programme.get("start", "")
        if len(timestamp) == 14:
            timestamp += " +0000"
        try:
            return datetime.strptime(timestamp, "%Y%m%d%H%M%S %z") > now
        except ValueError:
            return False

    for programme in root.iter("programme"):
        channel_id = programme.get("channel")
        if channel_id in missing and is_current_or_future(programme):
            missing.remove(channel_id)

    existing_channels = {channel.get("id") for channel in root.iter("channel")}
    added_channels = []
    for source_column, url in enumerate(POLISH_EPG_URLS, start=1):
        destinations_by_source: dict[str, list[str]] = {}
        for row in mappings:
            if row[0] in missing and row[source_column] != "-":
                destinations_by_source.setdefault(row[source_column], []).append(row[0])
        if not destinations_by_source:
            continue
        try:
            with requests.get(url, timeout=(10, 40)) as response:
                response.raise_for_status()
                data = response.content
            backup = ET.fromstring(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
            if backup.tag != "tv":
                raise ValueError("Expected an XMLTV document")
        except (requests.exceptions.RequestException, OSError, EOFError, ET.ParseError, ValueError) as exc:
            print(f"Polish EPG source {url} unavailable ({type(exc).__name__}).")
            continue

        channels = {channel.get("id"): channel for channel in backup.iter("channel")}
        filled = set()
        seen_starts = set()
        for programme in backup.iter("programme"):
            source_id = programme.get("channel")
            destinations = destinations_by_source.get(source_id)
            start = programme.get("start")
            key = (source_id, start)
            if not destinations or source_id not in channels or not start or key in seen_starts:
                continue
            if not programme.findtext("title") or not is_current_or_future(programme):
                continue
            seen_starts.add(key)
            for channel_id in destinations:
                if channel_id not in existing_channels:
                    channel = deepcopy(channels[source_id])
                    channel.set("id", channel_id)
                    added_channels.append(channel)
                    existing_channels.add(channel_id)
                listing = deepcopy(programme)
                listing.set("channel", channel_id)
                root.append(listing)
                filled.add(channel_id)
        missing.difference_update(filled)
        print(f"Polish EPG source {url} filled {len(filled)} channel(s).")

    first_programme = next((i for i, item in enumerate(root) if item.tag == "programme"), len(root))
    root[first_programme:first_programme] = added_channels


def _normalize_paramount_branding(
    root: ET.Element, channel_ids: set[str]
) -> None:
    """Use the readable CBS Sports HQ name on numbered Paramount+ channels."""
    pattern = re.compile("cbssportshq", re.IGNORECASE)
    paramount_ids = set(channel_ids)
    for channel in root.iter("channel"):
        if any(
            re.match(
                r"^Paramount\+\s*(?:0?[1-9]|[1-9]\d|100)(?=\s*:|\s*$)",
                (element.text or "").strip(),
                re.IGNORECASE,
            )
            for element in channel.findall("display-name")
        ):
            paramount_ids.add(channel.get("id", ""))
        if channel.get("id") in paramount_ids:
            for element in channel.findall("display-name"):
                if element.text:
                    element.text = pattern.sub("CBS Sports HQ", element.text)
    for programme in root.iter("programme"):
        if programme.get("channel") in paramount_ids:
            for tag in ("title", "sub-title", "desc"):
                for element in programme.findall(tag):
                    if element.text:
                        element.text = pattern.sub("CBS Sports HQ", element.text)


def _clean_native_dynamic_rows(root: ET.Element, dynamic_ids: set[str], football_ids: set[str]) -> None:
    """Normalise native rows retained when a synced name has no usable fixture time."""
    by_channel: dict[str, list[ET.Element]] = {}
    for row in root.iter("programme"):
        channel = row.get("channel")
        if channel in dynamic_ids:
            by_channel.setdefault(channel, []).append(row)
    remove = set()
    for channel, rows in by_channel.items():
        football = channel in football_ids
        next_start = None
        for row in sorted(rows, key=lambda item: item.get("start", ""), reverse=True):
            title = row.findtext("title", "")
            if title.startswith("Next Match:"):
                title = title.removeprefix("Next Match:").strip()
                prefix = "Upcoming Match" if football else "Upcoming Event"
                if next_start is not None:
                    # The final two-hour preview can overlap the live slot.
                    boundary = next_start.strftime("%Y%m%d%H%M%S %z")
                    if row.get("start", "") >= boundary:
                        remove.add(row)
                        continue
                    if row.get("stop", "") > boundary:
                        row.set("stop", boundary)
                    title = f"{title} at {_format_gmt_time(next_start)}"
                title = f"{prefix}: {title}"
            elif title == "The event has ended":
                title = "Match ended" if football else "No further event scheduled"
            elif title == "No scheduled event":
                title = "No match today" if football else "No event today"
            else:
                try:
                    next_start = datetime.strptime(row.get("start", ""), "%Y%m%d%H%M%S %z").astimezone(UTC)
                except ValueError:
                    next_start = None
                continue
            row.find("title").text = title
            desc = row.find("desc")
            if desc is not None:
                desc.text = title
    if remove:
        root[:] = [item for item in root if item not in remove]


def _cover_event_guide(root, event_ids, football_ids, source_rows, now):
    """Cover today and tomorrow in London, including when the next refresh is late."""
    stamp = "%Y%m%d%H%M%S %z"
    midnight = now.astimezone(LONDON).replace(hour=0, minute=0, second=0, microsecond=0)
    begin = midnight.astimezone(UTC)
    end = (midnight + timedelta(days=2)).astimezone(UTC)
    channels = {c.get("id") for c in root.iter("channel")} & event_ids
    coverage = {channel: [] for channel in channels}
    idle = {channel: [] for channel in channels}
    explicit_idle = {"no scheduled event", "no event today", "no match today", "no game today"}

    for rows, intervals, source in ((root.iter("programme"), coverage, False),
                                    (source_rows, idle, True)):
        for row in rows:
            channel = row.get("channel")
            if channel not in channels:
                continue
            if source and row.findtext("title", "").strip().casefold() not in explicit_idle:
                continue
            try:
                start, stop = (datetime.strptime(row.get(k, ""), stamp)
                               for k in ("start", "stop"))
            except ValueError:
                continue
            start, stop = max(begin, start), min(end, stop)
            if start < stop:
                intervals[channel].append((start, stop))

    for channel in sorted(channels):
        # Sweep the boundaries so even an overlapping upstream idle notice
        # cannot replace an existing fixture, preview, or other programme.
        boundaries = {}
        for kind, intervals in enumerate((coverage[channel], idle[channel])):
            for start, stop in intervals:
                boundaries.setdefault(start, [0, 0])[kind] += 1
                boundaries.setdefault(stop, [0, 0])[kind] -= 1
        cursor = begin
        covered = confirmed_idle = 0
        boundaries.setdefault(end, [0, 0])
        for boundary, (coverage_delta, idle_delta) in sorted(boundaries.items()):
            if cursor < boundary and not covered:
                title = "Awaiting schedule update"
                if confirmed_idle:
                    title = "No match today" if channel in football_ids else "No event today"
                row = ET.SubElement(root, "programme", channel=channel,
                                    start=cursor.astimezone(UTC).strftime(stamp),
                                    stop=boundary.astimezone(UTC).strftime(stamp))
                ET.SubElement(row, "title").text = title
            covered += coverage_delta
            confirmed_idle += idle_delta
            cursor = boundary


def _split_long_event_listings(root: ET.Element, channel_ids: set[str]) -> None:
    """Keep in-progress listings inside Nuvio's six-hour start-time lookup."""
    limit = timedelta(hours=6)
    stamp = "%Y%m%d%H%M%S %z"
    children = []
    for row in root:
        children.append(row)
        if row.tag != "programme" or row.get("channel") not in channel_ids:
            continue
        try:
            start = datetime.strptime(row.get("start", ""), stamp).astimezone(UTC)
            stop = datetime.strptime(row.get("stop", ""), stamp).astimezone(UTC)
        except ValueError:
            continue
        while start + limit < stop:
            start += limit
            boundary = start.strftime(stamp)
            continuation = deepcopy(row)
            row.set("stop", boundary)
            continuation.set("start", boundary)
            children.append(continuation)
            row = continuation
    root[:] = children


def process_epg() -> None:
    client: genai.Client | None = None
    groq_api_key = os.environ.get("GROQ_API_KEY")
    ai_cache = _load_ai_cache()
    provider_state = AIProviderState(ai_cache.setdefault("provider_cooldowns", {}))
    ai_cache_entries: dict[str, Any] = ai_cache["entries"]
    football_mirror_ids = _read_channel_id_manifest(FOOTBALL_MIRROR_IDS_FILE)
    event_mirror_ids = _read_channel_id_manifest(EVENT_MIRROR_IDS_FILE)

    def get_client() -> genai.Client | None:
        nonlocal client
        if client is None:
            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                print("GEMINI_API_KEY is unavailable; trying Groq if configured.")
                return None
            client = genai.Client(api_key=api_key)
        return client

    root = _download_epg_root()
    team_channel_ids = _restore_team_channels(root)
    football_mirror_ids.update(team_channel_ids)

    print("Finding dynamic live-event and football channels...")
    targets: dict[str, dict[str, Any]] = {}
    display_names_by_id: dict[str, list[str]] = {}
    for channel in root.iter("channel"):
        ch_id = channel.get("id")
        if not ch_id:
            continue
        display_names = [(el.text or "").strip() for el in channel.findall("display-name")]
        if not display_names:
            continue
        display_names_by_id[ch_id] = [name for name in display_names if name]
        for display_name in display_names:
            parsed_name = _event_number_and_suffix(display_name)
            if parsed_name:
                core, suffix = parsed_name
                permanent_title = "UFC Special Feed" if core == "LIVE EVENT 01" else ""
                no_event = _is_no_event_title(suffix)
                if suffix and no_event:
                    permanent_title = ""
                event_title = permanent_title or next(
                    (name for name in display_names
                     if not _event_number_and_suffix(name)
                     and not _is_no_event_title(name)),
                    "",
                )
                if not event_title and suffix and not no_event:
                    event_title = _format_title_event_name(suffix)
                if event_title and not permanent_title:
                    event_title = _format_title_event_name(event_title)
                    no_event = _is_no_event_title(event_title)
                    if no_event:
                        event_title = ""
                times = _parse_eastern_starts(suffix)
                targets[ch_id] = {
                    "core": core,
                    "event_title": event_title,
                    "start_times": times,
                    "permanent": bool(permanent_title),
                    "no_event": no_event or not event_title,
                }
                # Use the first matching marker alias; channel names are
                # normalized below regardless of their daily suffix.
                break

    # These channel IDs were reviewed in IPTV Editor as channels whose
    # programme title mirrors the channel name. Use only manifest IDs and
    # verify the mirror still exists in this feed before rewriting anything.
    # PlaylistLabs switches the prefix when Dynamic Event EPG is enabled.
    # Keep the exported ID on every XML element; the numeric part only
    # carries the existing football classification across that change.
    dynamic_ids = {key for key in display_names_by_id if re.fullmatch(r"event-\d+", key)}
    dynamic_football = {key for key in dynamic_ids
                        if key.replace("event-", "dummy-", 1) in football_mirror_ids}
    football_mirror_ids.update(dynamic_football)
    event_mirror_ids.update(dynamic_ids - dynamic_football)
    today_london = datetime.now(LONDON).date()
    # Read the changing label itself, including static-event (dummy) IDs.
    # A provider may leave yesterday's title in every programme row after
    # rotating the channel to a new fixture.
    synced_labels = {}
    for channel_id, names in display_names_by_id.items():
        if channel_id not in event_mirror_ids and channel_id not in football_mirror_ids and not re.fullmatch(r"dummy-\d+", channel_id):
            continue
        for name in names:
            if _parse_mirrored_start(name, today_london) is not None:
                synced_labels[channel_id] = name
                if channel_id not in football_mirror_ids:
                    event_mirror_ids.add(channel_id)
                break
    dynamic_defaults: dict[str, str] = {}
    mirrored_title_counts: dict[str, Counter[str]] = {}
    for programme in root.iter("programme"):
        ch_id = programme.get("channel")
        if ch_id not in football_mirror_ids and ch_id not in event_mirror_ids:
            continue
        title = (programme.findtext("title") or "").strip()
        if ch_id in dynamic_ids and ch_id not in dynamic_defaults:
            if title.casefold() == "no scheduled event":
                dynamic_defaults[ch_id] = "No event today"
            elif title.startswith("Next Match:"):
                # Some synced labels place the clock inside provider-specific
                # text. PlaylistLabs repeats the advertised time in the
                # description; its XMLTV row boundaries are just grid slots.
                clock = re.search(r"\(([^()]*(?:AM|PM))\)\s*$", programme.findtext("desc", ""), re.I)
                if clock and display_names_by_id[ch_id]:
                    label = display_names_by_id[ch_id][0]
                    zone = re.search(r"\b(ET|EDT|EST|London|GMT|UTC|PT|PST|PDT)\s*$", label, re.I)
                    if zone:
                        event = re.sub(r"\s+@\s+London$", "", title.removeprefix("Next Match:").strip(), flags=re.I)
                        dynamic_defaults[ch_id] = f"{event} @ {clock[1].strip()} {zone[1]}"
        if title and title in display_names_by_id.get(ch_id or "", []):
            mirrored_title_counts.setdefault(ch_id, Counter())[title] += 1
    mirrored_titles = {
        ch_id: counts.most_common(1)[0][0]
        for ch_id, counts in mirrored_title_counts.items()
        if counts
    }
    for ch_id in dynamic_ids:
        for name in display_names_by_id[ch_id]:
            if _parse_mirrored_start(name, today_london) or _is_no_event_title(_clean_mirrored_event_title(name)):
                mirrored_titles[ch_id] = name
                break
        else:
            if ch_id in dynamic_defaults:
                mirrored_titles[ch_id] = dynamic_defaults[ch_id]
    mirrored_titles.update(synced_labels)
    # An explicit empty-event alias is sufficient even when the provider has
    # omitted programme rows entirely. Only reviewed event channels qualify.
    for ch_id in event_mirror_ids:
        for name in display_names_by_id.get(ch_id, []):
            if _is_no_event_title(_clean_mirrored_event_title(name)):
                mirrored_titles.setdefault(ch_id, name)
                break

    epl_today = datetime.now(LONDON).date()
    mls_today = datetime.now(EASTERN).date()
    max_uk_today = datetime.now(LONDON).date()
    epl_targets: dict[str, dict[str, Any]] = {}
    european_league_targets: dict[str, dict[str, Any]] = {}
    dazn_targets: dict[str, dict[str, Any]] = {}
    dazn_today = datetime.now(LONDON).date()
    paramount_today = datetime.now(EASTERN).date()
    paramount_targets: dict[str, dict[str, Any]] = {}
    disney_event_targets: dict[str, dict[str, Any]] = {}
    espn_event_targets: dict[str, dict[str, Any]] = {}
    max_uk_targets: dict[str, dict[str, Any]] = {}
    for channel in root.iter("channel"):
        ch_id = channel.get("id")
        if not ch_id:
            continue
        for display_el in channel.findall("display-name"):
            if ch_id in synced_labels and (display_el.text or "").strip() != synced_labels[ch_id]:
                continue
            parsed = _parse_epl_dynamic_label((display_el.text or "").strip(), epl_today)
            if parsed:
                epl_targets[ch_id] = parsed
                continue
            parsed = _parse_european_league_label(
                (display_el.text or "").strip(), epl_today
            )
            if parsed:
                european_league_targets[ch_id] = parsed
                continue
            parsed = _parse_mls_label((display_el.text or "").strip(), mls_today)
            if parsed:
                european_league_targets[ch_id] = parsed
                continue
            parsed = _parse_dazn_dynamic_label(
                (display_el.text or "").strip(), dazn_today
            )
            if parsed:
                dazn_targets[ch_id] = parsed
                continue
            parsed = _parse_paramount_dynamic_label(
                (display_el.text or "").strip(), paramount_today
            )
            if parsed:
                paramount_targets[ch_id] = parsed
                break
            parsed = _parse_additional_sports_event_label(
                (display_el.text or "").strip(), paramount_today, "Disney+ Events"
            )
            if parsed:
                disney_event_targets[ch_id] = parsed
                break
            parsed = _parse_additional_sports_event_label(
                (display_el.text or "").strip(), paramount_today, "ESPN+"
            )
            if parsed:
                espn_event_targets[ch_id] = parsed
                break
            parsed = _parse_additional_sports_event_label(
                (display_el.text or "").strip(), max_uk_today, "MAX UK"
            )
            if parsed:
                max_uk_targets[ch_id] = parsed
                break

    # Some feeds put the complete changing ESPN+ event label in programme
    # titles while the channel display-name is static or formatted differently.
    # Use those titles as a fallback so the channel can still be normalized.
    for programme in root.iter("programme"):
        ch_id = programme.get("channel")
        existing = espn_event_targets.get(ch_id or "")
        if not ch_id or (existing and (existing["title"] or existing["no_event"])):
            continue
        programme_title = (programme.findtext("title") or "").strip()
        parsed = _parse_additional_sports_event_label(
            programme_title, paramount_today, "ESPN+"
        )
        if parsed and (parsed["title"] or parsed["no_event"]):
            espn_event_targets[ch_id] = parsed
            print(f"Recognized ESPN+ event from programme title for {parsed['channel_name']}.")

    # Some providers expose the event title only in the programme entries.
    for programme in root.iter("programme"):
        ch_id = programme.get("channel")
        if ch_id in targets and not targets[ch_id]["event_title"] and ch_id not in dynamic_ids:
            title = (programme.findtext("title") or "").strip()
            clean_title = _format_title_event_name(title)
            if _is_no_event_title(clean_title):
                targets[ch_id]["no_event"] = True
            elif clean_title:
                targets[ch_id]["event_title"] = clean_title
                targets[ch_id]["no_event"] = False
        if ch_id and ch_id not in epl_targets:
            parsed = _parse_epl_dynamic_label(
                (programme.findtext("title") or "").strip(), epl_today
            )
            if parsed:
                epl_targets[ch_id] = parsed
        if ch_id and ch_id not in european_league_targets:
            parsed = _parse_european_league_label(
                (programme.findtext("title") or "").strip(), epl_today
            )
            if parsed:
                european_league_targets[ch_id] = parsed
        if ch_id and ch_id not in european_league_targets:
            parsed = _parse_mls_label(
                (programme.findtext("title") or "").strip(), mls_today
            )
            if parsed:
                european_league_targets[ch_id] = parsed
        if ch_id and ch_id not in dazn_targets:
            parsed = _parse_dazn_dynamic_label(
                (programme.findtext("title") or "").strip(), dazn_today
            )
            if parsed:
                dazn_targets[ch_id] = parsed
        if ch_id and ch_id not in paramount_targets:
            parsed = _parse_paramount_dynamic_label(
                (programme.findtext("title") or "").strip(), paramount_today
            )
            if parsed:
                paramount_targets[ch_id] = parsed
        if ch_id and ch_id not in disney_event_targets:
            parsed = _parse_additional_sports_event_label(
                (programme.findtext("title") or "").strip(),
                paramount_today,
                "Disney+ Events",
            )
            if parsed:
                disney_event_targets[ch_id] = parsed
        if ch_id and ch_id not in espn_event_targets:
            parsed = _parse_additional_sports_event_label(
                (programme.findtext("title") or "").strip(),
                paramount_today,
                "ESPN+",
            )
            if parsed:
                espn_event_targets[ch_id] = parsed
        if ch_id and ch_id not in max_uk_targets:
            parsed = _parse_additional_sports_event_label(
                (programme.findtext("title") or "").strip(),
                max_uk_today,
                "MAX UK",
            )
            if parsed:
                max_uk_targets[ch_id] = parsed

    _correct_ligue1_kickoff_times(european_league_targets)

    current_utc_date = datetime.now(UTC).date()
    event_date = datetime.now(EASTERN).date()
    dazn_event_titles = {
        item["title"] for item in dazn_targets.values()
        if (
            item["title"]
            and item["start_utc"]
            and item["start_utc"].date() >= current_utc_date
        )
    }
    active_titles = sorted({
        item["event_title"] for item in targets.values()
        if (
            item["event_title"]
            and item["start_times"]
            and not item["permanent"]
            and not item["no_event"]
        )
    } | dazn_event_titles)
    print(
        f"Found {len(targets)} LIVE EVENT channel(s), {len(dazn_targets)} DAZN channel(s), "
        f"{len(disney_event_targets)} Disney+ Events channel(s), "
        f"{len(espn_event_targets)} ESPN+ channel(s), "
        f"{len(max_uk_targets)} MAX UK channel(s), "
        f"{len(epl_targets) + len(european_league_targets)} dynamic football channel(s), "
        f"and {len(active_titles)} Event Changes title(s) with parseable start times."
    )

    cleaned_mapping: dict[str, dict[str, str]] = {}
    live_cache_keys = {
        title: _make_ai_cache_key(
            "live-title",
            {"title": title, "event_date": event_date.isoformat()},
        )
        for title in active_titles
    }
    titles_to_clean: list[str] = []
    cached_failures = 0
    for title, cache_key in live_cache_keys.items():
        cache_entry = ai_cache_entries.get(cache_key, {})
        result = cache_entry.get("result") if isinstance(cache_entry, dict) else None
        if (
            isinstance(result, dict)
            and result.get("raw") == title
            and isinstance(result.get("clean_title"), str)
            and isinstance(result.get("description"), str)
        ):
            cleaned_mapping[title] = result
        elif _cache_failure_is_active(cache_entry):
            cached_failures += 1
        else:
            titles_to_clean.append(title)
    print(
        f"Reusing {len(cleaned_mapping)} cached LIVE EVENT title result(s); "
        f"{cached_failures} recent failure(s) held for cooldown; "
        f"{len(titles_to_clean)} need AI cleanup."
    )
    if titles_to_clean:
        gemini_client = get_client()
        if gemini_client or groq_api_key:
            for start in range(0, len(titles_to_clean), BATCH_SIZE):
                if not provider_state.available(gemini_client, groq_api_key):
                    break
                batch = titles_to_clean[start : start + BATCH_SIZE]
                print(f"Cleaning batch {start // BATCH_SIZE + 1} ({len(batch)} titles)...")
                results = ai_clean_sport_titles(batch, gemini_client, groq_api_key, provider_state)
                for result in results.values():
                    result["clean_title"] = _format_title_event_name(result["clean_title"])
                cleaned_mapping.update(results)
                for title, result in results.items():
                    ai_cache_entries[live_cache_keys[title]] = {
                        "kind": "live-title",
                        "created_at": datetime.now(UTC).isoformat(),
                        "result": result,
                    }
                failed_titles = (set(batch) & provider_state.attempted_titles) - results.keys()
                retry_after = provider_state.item_retry_after()
                for title in failed_titles:
                    ai_cache_entries[live_cache_keys[title]] = {
                        "kind": "live-title",
                        "failed": True,
                        "failure_policy": AI_FAILURE_POLICY,
                        "retry_after": retry_after,
                    }

    # Strip all changing event details from display names. Repeated aliases are
    # retained to preserve the XML structure, but contain only the stable label.
    for channel in root.iter("channel"):
        item = targets.get(channel.get("id"))
        if item:
            for display_el in channel.findall("display-name"):
                display_el.text = item["core"]
        item = dazn_targets.get(channel.get("id"))
        if item:
            for display_el in channel.findall("display-name"):
                display_el.text = item["channel_name"]

    # Replace provider placeholder rows on these channels with generated listings.
    source_programmes = list(root.iter("programme"))
    generated: list[ET.Element] = []
    bounded_events: list[ET.Element] = []
    now_utc = datetime.now(UTC)
    # Upcoming slots must include today even when the event starts tomorrow.
    # Starting at the event day's midnight left a gap, or no slot at all for
    # events whose kickoff was exactly midnight.
    guide_day_start = datetime.combine(now_utc.date(), datetime_time.min, tzinfo=UTC)

    def add_all_day_notice(channel_id: str, title: str) -> None:
        day_start = datetime.combine(now_utc.date(), datetime_time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        notice = ET.Element("programme", {
            "start": day_start.strftime("%Y%m%d%H%M%S %z"),
            "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": channel_id,
        })
        ET.SubElement(notice, "title").text = title
        ET.SubElement(notice, "desc").text = title
        generated.append(notice)

    target_ids = set(targets)
    programmes_to_remove = [
        programme
        for programme in root.iter("programme")
        if programme.get("channel") in target_ids
    ]
    for programme in programmes_to_remove:
        root.remove(programme)

    for ch_id, item in targets.items():
        raw_title = item["event_title"]
        if item["permanent"]:
            start_utc = datetime.combine(datetime.now(UTC).date(), datetime_time.min, tzinfo=UTC)
            end_utc = start_utc + timedelta(days=2)
            programme = ET.Element("programme", {
                "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "stop": end_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(programme, "title").text = "UFC Special Feed"
            ET.SubElement(programme, "desc").text = "UFC Special Feed"
            generated.append(programme)
            continue
        if item["no_event"] or not raw_title:
            add_all_day_notice(ch_id, "No event today")
            continue
        result = cleaned_mapping.get(raw_title, {
            "clean_title": raw_title,
            "description": "Live event",
        })
        result["clean_title"] = _format_title_event_name(result["clean_title"])
        if not item["start_times"]:
            day_start = datetime.combine(now_utc.date(), datetime_time.min, tzinfo=UTC)
            day_end = day_start + timedelta(days=1)
            programme = ET.Element("programme", {
                "start": day_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(programme, "title").text = result["clean_title"]
            ET.SubElement(programme, "desc").text = result["description"]
            generated.append(programme)
            continue
        channel_generated_start = len(generated)
        scheduled_starts: list[datetime] = []
        for event_time in item["start_times"]:
            start_eastern = datetime.combine(event_date, event_time, tzinfo=EASTERN)
            start_utc = start_eastern.astimezone(UTC)
            scheduled_starts.append(start_utc)
            end_utc = datetime.combine(
                start_utc.date() + timedelta(days=1), datetime_time.min, tzinfo=UTC
            )
            programme = ET.Element("programme", {
                "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "stop": end_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(programme, "title").text = result["clean_title"]
            ET.SubElement(programme, "desc").text = result["description"]
            generated.append(programme)
            bounded_events.append(programme)

        # Fill the gap before kickoff so UHF has an upcoming listing instead of
        # showing "No information". The pre-event slot ends exactly at kickoff.
        first_start = min(scheduled_starts)
        upcoming_start = guide_day_start
        upcoming_title = (
            f"Upcoming Event: {result['clean_title']} at {_format_gmt_time(first_start)}"
        )
        if upcoming_start < first_start and datetime.now(UTC) < first_start:
            upcoming = ET.Element("programme", {
                "start": upcoming_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": first_start.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = (
                f"{upcoming_title}\n\n{result['description']}"
            )
            generated.insert(channel_generated_start, upcoming)

    # Normalize DAZN UK 01–100 names and replace their provider placeholders.
    dazn_replace_ids = {
        ch_id for ch_id, item in dazn_targets.items()
        if (item["title"] and item["start_utc"] is not None) or item.get("no_event")
    }
    programmes_to_remove = [
        programme
        for programme in root.iter("programme")
        if programme.get("channel") in dazn_replace_ids
    ]
    for programme in programmes_to_remove:
        root.remove(programme)

    for ch_id, item in dazn_targets.items():
        raw_title = item["title"]
        start_utc = item["start_utc"]
        if item.get("no_event"):
            add_all_day_notice(ch_id, "No event today")
            continue
        if not raw_title or start_utc is None:
            print(f"No scheduled listing for {item['channel_name']} (no event or unparsed label).")
            continue

        result = cleaned_mapping.get(raw_title, {
            "clean_title": raw_title,
            "description": "Live event",
        })
        clean_title = _format_title_event_name(result["clean_title"])
        description = _local_event_description(clean_title)
        day_start = datetime.combine(start_utc.date(), datetime_time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)

        upcoming_start = guide_day_start
        if upcoming_start < start_utc and (ch_id in dynamic_ids or now_utc < start_utc):
            upcoming_title = (
                f"Upcoming Event: {clean_title} at {_format_gmt_time(start_utc)}"
            )
            upcoming = ET.Element("programme", {
                "start": upcoming_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = f"{upcoming_title}\n\n{description}"
            generated.append(upcoming)

        event = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        started_title = f"{clean_title} (Started {_format_gmt_time(start_utc)})"
        ET.SubElement(event, "title").text = started_title
        ET.SubElement(event, "desc").text = description
        generated.append(event)
        bounded_events.append(event)

    def football_label(text: str) -> str:
        return "".join(text.strip().rstrip(" :–—-|").casefold().split())

    bare_league_ids = {
        ch_id for ch_id, names in display_names_by_id.items()
        if any(
            _parse_epl_dynamic_label(name + ":", epl_today) is not None
            or _parse_european_league_label(name + ":", epl_today) is not None
            for name in names if ":" not in name and "|" not in name
        )
    }
    football_labels = {
        ch_id: {football_label(name) for name in display_names_by_id.get(ch_id, [])}
        for ch_id in football_mirror_ids | bare_league_ids | epl_targets.keys()
        | european_league_targets.keys()
    }

    def has_fixture_listing(programme: ET.Element, labels: set[str]) -> bool:
        if programme.get("channel") in dynamic_ids and programme.findtext("title", "").casefold() in {
            "no scheduled event", "the event has ended"
        }:
            return False
        try:
            if datetime.strptime(programme.get("stop", ""), "%Y%m%d%H%M%S %z") <= now_utc:
                return False
        except ValueError:
            return False
        return any(
            football_label(title.text or "") not in labels
            and not _is_no_event_title(_clean_mirrored_event_title(title.text or ""))
            for title in programme.findall("title")
        )

    scheduled_football_ids = {
        ch_id for programme in source_programmes
        if (ch_id := programme.get("channel")) in football_labels
        and has_fixture_listing(programme, football_labels[ch_id])
    }

    # Replace repeating source placeholders on the dynamic football event channels.
    dynamic_football_targets = {
        ch_id: item
        for ch_id, item in {**epl_targets, **european_league_targets}.items()
        if item["start_utc"] is not None or ch_id not in scheduled_football_ids
    }
    programmes_to_remove = [
        programme
        for programme in root.iter("programme")
        if programme.get("channel") in dynamic_football_targets
    ]
    for programme in programmes_to_remove:
        root.remove(programme)

    for ch_id, item in dynamic_football_targets.items():
        title = item["title"]
        start_utc = item["start_utc"]
        if not title or start_utc is None:
            print(
                f"No fixture found for {item['channel_name']}; adding an all-day placeholder."
            )
            day_start = datetime.combine(epl_today, datetime_time.min, tzinfo=UTC)
            day_end = day_start + timedelta(days=1)
            no_match = ET.Element("programme", {
                "start": day_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(no_match, "title").text = "No match today"
            ET.SubElement(no_match, "desc").text = "No match today"
            generated.append(no_match)
            continue
        if start_utc.date() < now_utc.date():
            add_all_day_notice(ch_id, "No match today")
            continue
        day_start = datetime.combine(start_utc.date(), datetime_time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        event_end = min(start_utc + EPL_EVENT_DURATION, day_end)
        upcoming_start = guide_day_start
        upcoming_title = f"Upcoming Match: {title} at {_format_gmt_time(start_utc)}"
        description = _local_event_description(title, item.get("league", "Football"))
        if upcoming_start < start_utc and (ch_id in dynamic_ids or now_utc < start_utc):
            upcoming = ET.Element("programme", {
                "start": upcoming_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = (
                f"{upcoming_title}\n\n{description}"
            )
            generated.append(upcoming)
        fixture_programme = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": event_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        ET.SubElement(fixture_programme, "title").text = title
        ET.SubElement(fixture_programme, "desc").text = description
        generated.append(fixture_programme)

        # Keep the channel populated after the 2.5-hour event, but only
        # through midnight on the fixture's GMT date. No next-day placeholder
        # is generated; the next daily source import will provide that day's data.
        if event_end < day_end:
            ended = ET.Element("programme", {
                "start": event_end.strftime("%Y%m%d%H%M%S %z"),
                "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(ended, "title").text = "Match ended"
            ET.SubElement(ended, "desc").text = "Match ended"
            generated.append(ended)

    # Normalize Paramount+ 01–100 names and replace their repeated placeholders.
    for channel in root.iter("channel"):
        item = paramount_targets.get(channel.get("id"))
        if item:
            for display_el in channel.findall("display-name"):
                display_el.text = item["channel_name"]
    paramount_replace_ids = {
        ch_id for ch_id, item in paramount_targets.items()
        if (item["title"] and item["start_utc"] is not None) or item.get("no_event")
    }
    programmes_to_remove = [
        programme
        for programme in root.iter("programme")
        if programme.get("channel") in paramount_replace_ids
    ]
    for programme in programmes_to_remove:
        root.remove(programme)

    for ch_id, item in paramount_targets.items():
        title = item["title"]
        start_utc = item["start_utc"]
        if item.get("no_event"):
            add_all_day_notice(ch_id, "No event today")
            continue
        if not title or start_utc is None:
            print(f"No fixture listing for {item['channel_name']} (empty or unparsed label).")
            continue
        end_utc = datetime.combine(
            start_utc.date() + timedelta(days=1), datetime_time.min, tzinfo=UTC
        )
        upcoming_start = guide_day_start
        upcoming_title = f"Upcoming Event: {title} at {_format_gmt_time(start_utc)}"
        description = _local_event_description(title)
        if upcoming_start < start_utc and (ch_id in dynamic_ids or now_utc < start_utc):
            upcoming = ET.Element("programme", {
                "start": upcoming_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = (
                f"{upcoming_title}\n\n{description}"
            )
            generated.append(upcoming)
        fixture_programme = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": end_utc.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        ET.SubElement(fixture_programme, "title").text = title
        ET.SubElement(fixture_programme, "desc").text = description
        generated.append(fixture_programme)
        bounded_events.append(fixture_programme)

    sports_event_targets = {
        **disney_event_targets,
        **espn_event_targets,
        **max_uk_targets,
    }
    for channel in root.iter("channel"):
        item = sports_event_targets.get(channel.get("id"))
        if item:
            for display_el in channel.findall("display-name"):
                display_el.text = item["channel_name"]
    sports_event_replace_ids = {
        ch_id for ch_id, item in sports_event_targets.items()
        if (item["title"] and item["start_utc"] is not None)
        or item.get("no_event")
    }
    programmes_to_remove = [
        programme
        for programme in root.iter("programme")
        if programme.get("channel") in sports_event_replace_ids
    ]
    for programme in programmes_to_remove:
        root.remove(programme)

    for ch_id, item in sports_event_targets.items():
        title = item["title"]
        start_utc = item["start_utc"]
        if not title or start_utc is None:
            if item.get("no_event"):
                add_all_day_notice(ch_id, "No event today")
                continue
            print(
                f"No fixture listing for {item['channel_name']} "
                "(no event or unparsed label)."
            )
            continue

        day_start = datetime.combine(start_utc.date(), datetime_time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        description = _local_event_description(title)
        upcoming_start = guide_day_start
        upcoming_title = f"Upcoming Event: {title} at {_format_gmt_time(start_utc)}"
        if upcoming_start < start_utc and (ch_id in dynamic_ids or now_utc < start_utc):
            upcoming = ET.Element("programme", {
                "start": upcoming_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = (
                f"{upcoming_title}\n\n{description}"
            )
            generated.append(upcoming)

        event = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": day_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        ET.SubElement(event, "title").text = title
        ET.SubElement(event, "desc").text = description
        generated.append(event)
        bounded_events.append(event)

    handled_channel_ids = (
        set(targets) | set(epl_targets) | set(european_league_targets)
        | set(dazn_targets) | set(paramount_targets) | set(disney_event_targets)
        | set(espn_event_targets) | set(max_uk_targets)
    )
    mirrored_football_targets = {
        ch_id: mirrored_titles[ch_id]
        for ch_id in football_mirror_ids
        if ch_id in mirrored_titles and ch_id not in handled_channel_ids
    }
    mirrored_event_targets = {
        ch_id: mirrored_titles[ch_id]
        for ch_id in event_mirror_ids
        if ch_id in mirrored_titles and ch_id not in handled_channel_ids
    }

    for channel in root.iter("channel"):
        ch_id = channel.get("id")
        raw_title = mirrored_titles.get(ch_id or "")
        if not raw_title or ch_id in handled_channel_ids:
            continue
        # Normalize a changing numbered label to its stable channel prefix.
        prefix = re.match(
            r"^((?=[^:]*[A-Za-z])[^:]{1,48}\d{1,3})\s*:\s*.+$", raw_title
        )
        if prefix:
            stable_name = prefix.group(1).strip()
            sky_number = re.fullmatch(r"Sky\s+Sports\s*\+\s*(\d{1,3})", stable_name, re.I)
            if sky_number:
                stable_name = f"Sky Sports+ {int(sky_number.group(1)):02d}"
            for display_el in channel.findall("display-name"):
                display_el.text = stable_name

    # The provider may omit all guide rows or send only the channel name.
    # Limit the fallback to reviewed team IDs and recognized numbered leagues.
    football_without_fixtures = (
        ((football_mirror_ids | bare_league_ids) & display_names_by_id.keys())
        - handled_channel_ids - mirrored_football_targets.keys()
        - mirrored_event_targets.keys() - scheduled_football_ids
    )
    # A timed channel alias itself can supply the fixture when rows are absent.
    for ch_id in sorted(football_without_fixtures):
        for name in display_names_by_id[ch_id]:
            if _parse_mirrored_start(name, epl_today) is not None:
                mirrored_football_targets[ch_id] = name
                football_without_fixtures.remove(ch_id)
                break

    mirror_ids_to_replace = (
        set(mirrored_football_targets) | set(mirrored_event_targets) | football_without_fixtures
    )
    for programme in list(root.iter("programme")):
        if programme.get("channel") in mirror_ids_to_replace:
            root.remove(programme)

    mirror_today = datetime.now(LONDON).date()
    mirror_now_utc = datetime.now(UTC)
    mirror_day_start = datetime.combine(mirror_now_utc.date(), datetime_time.min, tzinfo=UTC)
    mirror_day_end = mirror_day_start + timedelta(days=1)

    def add_mirror_notice(channel_id: str, title: str) -> None:
        notice = ET.Element("programme", {
            "start": mirror_day_start.strftime("%Y%m%d%H%M%S %z"),
            "stop": mirror_day_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": channel_id,
        })
        ET.SubElement(notice, "title").text = title
        ET.SubElement(notice, "desc").text = title
        generated.append(notice)

    for ch_id, raw_title in mirrored_event_targets.items():
        title = _clean_mirrored_event_title(raw_title)
        no_event = _is_no_event_title(title)
        start_utc = _parse_mirrored_start(raw_title, mirror_today)
        if no_event:
            add_mirror_notice(ch_id, "No event today")
            continue
        if not title:
            add_mirror_notice(ch_id, "No event today")
            continue
        if start_utc is None:
            event = ET.Element("programme", {
                "start": mirror_day_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": mirror_day_end.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(event, "title").text = title
            ET.SubElement(event, "desc").text = title
            generated.append(event)
            continue
        event_day_start = datetime.combine(start_utc.date(), datetime_time.min, tzinfo=UTC)
        event_day_end = event_day_start + timedelta(days=1)
        if mirror_day_start < start_utc and (ch_id in dynamic_ids or mirror_now_utc < start_utc):
            upcoming = ET.Element("programme", {
                "start": mirror_day_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            upcoming_title = f"Upcoming Event: {title} at {_format_gmt_time(start_utc)}"
            ET.SubElement(upcoming, "title").text = upcoming_title
            ET.SubElement(upcoming, "desc").text = upcoming_title
            generated.append(upcoming)
        event = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": event_day_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        ET.SubElement(event, "title").text = title
        ET.SubElement(event, "desc").text = title
        generated.append(event)
        bounded_events.append(event)

    for ch_id in sorted(football_without_fixtures):
        add_all_day_notice(ch_id, "No match today")

    for ch_id, raw_title in mirrored_football_targets.items():
        title = _clean_mirrored_event_title(raw_title)
        title = _replace_game_with_match(_rewrite_football_text(title))
        no_match = bool(re.search(r"\b(?:NO\s+EVENT|NO\s+MATCH|NO\s+GAME)\b", raw_title, re.I))
        start_utc = _parse_mirrored_start(raw_title, mirror_today)
        if no_match or not title or start_utc is None or start_utc.date() < mirror_now_utc.date():
            add_mirror_notice(ch_id, "No match today")
            continue
        match_day_start = datetime.combine(start_utc.date(), datetime_time.min, tzinfo=UTC)
        match_day_end = match_day_start + timedelta(days=1)
        match_end = min(start_utc + EPL_EVENT_DURATION, match_day_end)
        if mirror_day_start < start_utc and (ch_id in dynamic_ids or mirror_now_utc < start_utc):
            upcoming = ET.Element("programme", {
                "start": mirror_day_start.strftime("%Y%m%d%H%M%S %z"),
                "stop": start_utc.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(upcoming, "title").text = (
                f"Upcoming Match: {title} at {_format_gmt_time(start_utc)}"
            )
            ET.SubElement(upcoming, "desc").text = title
            generated.append(upcoming)
        match = ET.Element("programme", {
            "start": start_utc.strftime("%Y%m%d%H%M%S %z"),
            "stop": match_end.strftime("%Y%m%d%H%M%S %z"),
            "channel": ch_id,
        })
        ET.SubElement(match, "title").text = title
        ET.SubElement(match, "desc").text = title
        generated.append(match)
        if match_end < match_day_end:
            ended = ET.Element("programme", {
                "start": match_end.strftime("%Y%m%d%H%M%S %z"),
                "stop": match_day_end.strftime("%Y%m%d%H%M%S %z"),
                "channel": ch_id,
            })
            ET.SubElement(ended, "title").text = "Match ended"
            ET.SubElement(ended, "desc").text = "Match ended"
            generated.append(ended)

    print(
        f"Applied League Changes to {len(mirrored_football_targets)} mirrored football channel(s) "
        f"and Event Changes to {len(mirrored_event_targets)} mirrored event channel(s)."
    )

    description_context = {
        channel_id: item.get("league", "Football")
        for channel_id, item in {**epl_targets, **european_league_targets}.items()
    }
    description_context.update({channel_id: "Football" for channel_id in mirrored_football_targets})
    _clean_native_dynamic_rows(root, dynamic_ids, football_mirror_ids | epl_targets.keys() | european_league_targets.keys())
    _apply_local_event_descriptions(generated, source_programmes, description_context)
    _bound_event_programmes(generated, bounded_events, source_programmes, now_utc)

    first_programme_index = next(
        (index for index, element in enumerate(root) if element.tag == "programme"),
        len(root),
    )
    for offset, programme in enumerate(generated):
        root.insert(first_programme_index + offset, programme)

    football_channel_ids = {
        channel.get("id")
        for channel in root.iter("channel")
        if (
            (channel.get("id") or "").upper().startswith(("EPL", "EFL"))
            or "spfl" in (channel.get("id") or "").casefold()
            or channel.get("id") in european_league_targets
        )
    }
    print(
        f"Applying Team Changes to {len(football_channel_ids)} team channel(s)..."
    )
    for programme in root.iter("programme"):
        if programme.get("channel") not in football_channel_ids:
            continue
        for tag in ("title", "desc"):
            element = programme.find(tag)
            if element is not None and element.text:
                element.text = _rewrite_football_text(element.text)
                if tag == "title":
                    element.text = _replace_game_with_match(element.text)
    wording_ids = _read_channel_id_manifest(Path(__file__).with_name("football_wording_ids.txt"))
    for channel_id, names in display_names_by_id.items():
        if (channel_id.casefold().endswith((".epl", ".efl", ".spfl"))
            or channel_id.replace("event-", "dummy-", 1) in wording_ids
            or any(re.match(r"^SPFL\s*\d+\b", name, re.I) for name in names)):
            wording_ids.add(channel_id)
    matchday_ids = wording_ids | football_channel_ids | football_mirror_ids | bare_league_ids | epl_targets.keys()
    _normalise_football_notices(root, matchday_ids)
    _normalize_paramount_branding(root, set(paramount_targets))

    # Apply after schedule generation so provider rows and Upcoming Match
    # titles receive the same cleanup, including MLS labels we could not parse.
    mls_channel_ids = {
        ch_id for ch_id, names in display_names_by_id.items()
        if any(re.match(r"^MLS\s*\d{1,2}(?=\D|$)", name, re.IGNORECASE) for name in names)
    } | {
        ch_id for ch_id, item in european_league_targets.items()
        if item.get("league") == "MLS"
    }
    for programme in root.iter("programme"):
        if programme.get("channel") in mls_channel_ids:
            for title_element in programme.findall("title"):
                if title_element.text:
                    title_element.text = _clean_mls_programme_title(title_element.text)

    # Clean both generated and retained provider programme rows. Timing remains
    # in the XMLTV start/stop attributes, independent of the displayed title.
    for programme in root.iter("programme"):
        for title_element in programme.findall("title"):
            if title_element.text:
                title_element.text = _clean_programme_date_labels(title_element.text)

    _fill_polish_epg_gaps(root, datetime.now(UTC))
    _fill_uk_news_epg_gaps(root, datetime.now(UTC))
    league_ids = bare_league_ids | epl_targets.keys() | european_league_targets.keys() | {
        channel for channel in matchday_ids
        if channel not in team_channel_ids and not channel.lower().endswith((".epl", ".efl", ".spfl"))
        and any(re.search(r"\d", re.split(r"[:|]", name, maxsplit=1)[0])
                for name in display_names_by_id.get(channel, []))
    }
    _build_football_matchdays(root, matchday_ids, league_ids)
    _clean_team_previews(root, team_channel_ids)
    event_ids = matchday_ids | handled_channel_ids | event_mirror_ids | dynamic_ids
    _cover_event_guide(root, event_ids, matchday_ids, source_programmes, now_utc)
    _split_long_event_listings(root, event_ids)
    tree = ET.ElementTree(root)
    with gzip.open(
        OUTPUT_GZ_FILE, "wb", compresslevel=GZIP_COMPRESSLEVEL
    ) as destination:
        tree.write(destination, encoding="utf-8", xml_declaration=True)
    print(f"Groq reported token usage for successful requests: {provider_state.groq_tokens} total tokens.")
    _save_ai_cache(ai_cache)
    print(f"Generated {OUTPUT_GZ_FILE.resolve()}")


if __name__ == "__main__":
    process_epg()










