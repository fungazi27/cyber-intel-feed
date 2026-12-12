import os
import re
import json
import hashlib
import logging
import socket
import calendar
import feedparser
import nltk
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo
from nltk.corpus import stopwords
from nltk.tokenize import word_tokenize
import xml.etree.ElementTree as ET


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OPML_FILE = os.path.join(BASE_DIR, "feeds.opml")
FRONTEND_JSON_OUTPUT = os.path.join(
    BASE_DIR, "..", "frontend", "public", "latest_cyber_news.json"
)
# Full article HTML from feeds that include it, keyed by article id. Kept out of
# the web page's JSON (too large to load); read by the Agentic DaC collector.
CONTENT_JSON_OUTPUT = os.path.join(BASE_DIR, "output", "latest_article_content.json")

# Keep every matching post published in the last WINDOW_DAYS days.
WINDOW_DAYS = 7
# Feeds whose newest post is older than this are skipped and reported as quiet.
QUIET_DAYS = 30
# Date formats some feeds use that RFC 822/ISO parsing does not handle
# (e.g. CrowdStrike: "Dec 07, 2026 00:00:00-0600").
EXTRA_DATE_FORMATS = ("%b %d, %Y %H:%M:%S%z", "%b %d, %Y %H:%M:%S %z")
MAX_TAGS = 8
MIN_WORD_LEN = 3
EASTERN_TZ = ZoneInfo("America/New_York")

CUSTOM_STOPWORDS = {
    "cybersecurity",
    "cyber",
    "news",
    "latest",
    "security",
    "attack",
    "attacks",
    "breach",
    "threat",
    "threats",
    "reports",
    "reports",
    "update",
    "updates"
}

KEYWORD_FILTER = {
    "ransomware",
    "malware",
    "apt",
    "phishing",
    "cve",
    "zero-day",
    "vulnerability",
    "breach",
    "exploit",
    "microsoft",
    "google",
    "aws",
    "cloud",
    "linux",
    "windows",
    "macos",
    "apt",
    "campaign",
    "social engineering"
}

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

# feedparser has no timeout of its own; without this one stalled feed blocks the whole run.
FEED_TIMEOUT_SECONDS = 30
socket.setdefaulttimeout(FEED_TIMEOUT_SECONDS)

def ensure_nltk_data() -> None:
    """Download required NLTK resources if they are missing."""
    resources = [
        ("corpora/stopwords", "stopwords"),
        ("tokenizers/punkt", "punkt"),
        ("tokenizers/punkt_tab", "punkt_tab"),
    ]

    for resource_path, resource_name in resources:
        try:
            nltk.data.find(resource_path)
        except LookupError:
            nltk.download(resource_name)

def parse_opml(opml_path: str) -> list[dict[str, str]]:
    tree = ET.parse(opml_path)
    root = tree.getroot()

    feeds: list[dict[str, str]] = []
    for outline in root.findall(".//outline"):
        xml_url = outline.attrib.get("xmlUrl")
        html_url =outline.attrib.get("htmlUrl", "").strip()
        outline_type = outline.attrib.get("type", "").lower()

        title  = (
            outline.attrib.get("text")
            or outline.attrib.get("title")
            or "Untitled Feed"
        ).strip()

        if xml_url and outline_type in {"rss", "atom", ""}:
            feeds.append(
                {
                    "feed_title":title,
                    "feed_url": xml_url.strip(),
                    "site_url": html_url
                }
            )

    seen = set()
    deduped = []
    for feed in feeds:
        if feed["feed_url"] not in seen:
            seen.add(feed["feed_url"])
            deduped.append(feed)
        
    return deduped

def parse_entry_date(entry) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        value = getattr(entry, attr, None)
        if value:
            try:
                dt = datetime.fromtimestamp(calendar.timegm(value), tz = timezone.utc)
                return dt.astimezone(EASTERN_TZ)
            except Exception:
                pass

    for attr in ("published", "updated", "created"):
        value = getattr(entry, attr, None)
        if value:
            try:
                dt = parsedate_to_datetime(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(EASTERN_TZ)
            except Exception:
                pass

            for fmt in EXTRA_DATE_FORMATS:
                try:
                    return datetime.strptime(value.strip(), fmt).astimezone(EASTERN_TZ)
                except ValueError:
                    pass

    return None

def clean_html(text:str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_keywords(text: str, max_tags: int = 8) -> list[str]:
    if not text:
        return []

    text = text.lower()
    tokens = word_tokenize(text)
    stop_words = set(stopwords.words("english")) | CUSTOM_STOPWORDS

    cleaned = []
    for token in tokens:
        token = token.lower().strip()

        if not re.match(r"^[a-z0-9][a-z0-9\\-_\\.]+$", token):
            continue
        if token in stop_words:
            continue
        if len(token) < MIN_WORD_LEN:
            continue
        if token.isdigit():
            continue

        cleaned.append(token)

    counts = Counter(cleaned)
    ranked = sorted(
        counts.items(),
        key=lambda kv: (
            0 if any(ch.isdigit() for ch in kv[0]) or "-" in kv[0] else 1,
            kv[1],
            len(kv[0]),
        ),
        reverse=True,
    )

    return [word for word, _ in ranked[:max_tags]]


def matches_keyword_filter(text: str) -> bool:
    if not KEYWORD_FILTER:
        return True

    text_lower = text.lower()
    return any(keyword in text_lower for keyword in KEYWORD_FILTER)


def stable_article_id(link: str, title: str) -> str:
    raw = f"{link}|{title}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()[:16]


def get_entry_content(entry) -> str:
    """Full article HTML when the feed carries it (content:encoded / Atom content), else ""."""
    best = ""
    for item in getattr(entry, "content", None) or []:
        value = item.get("value", "") if isinstance(item, dict) else getattr(item, "value", "")
        if len(value) > len(best):
            best = value
    return best


def get_entry_summary(entry) -> str:
    if hasattr(entry, "summary"):
        return clean_html(entry.summary)
    if hasattr(entry, "description"):
        return clean_html(entry.description)
    return ""


def parse_feed(
    feed_title: str,
    feed_url: str,
    site_url: str = "",
    now: datetime | None = None,
) -> tuple[list[dict], str]:
    """Return (articles from the last WINDOW_DAYS days, feed status).

    Status is one of: "ok", "quiet" (no post in QUIET_DAYS days, skipped),
    "undated" (no entry has a date), "empty" (no entries, or unreadable).
    """
    logging.info(f"Reading feed: {feed_title}")
    parsed = feedparser.parse(feed_url)

    if getattr(parsed, "bozo", 0):
        logging.warning(f"Feed may be malformed: {feed_title}")

    if not parsed.entries:
        return [], "empty"

    now = now or datetime.now(EASTERN_TZ)
    window_start = now - timedelta(days=WINDOW_DAYS)

    dated = [(entry, parse_entry_date(entry)) for entry in parsed.entries]
    dates = [d for _, d in dated if d]
    if not dates:
        return [], "undated"
    if max(dates) < now - timedelta(days=QUIET_DAYS):
        return [], "quiet"

    articles = []
    for entry, published in dated:
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        summary = get_entry_summary(entry)
        combined_text = f"{title} {summary}".strip()

        if not title or not link:
            continue

        # Undated entries can't be placed in the window, so they are left out.
        if not published or published < window_start:
            continue

        if not matches_keyword_filter(combined_text):
            continue

        tags = extract_keywords(combined_text, max_tags=MAX_TAGS)

        articles.append(
            {
                "id": stable_article_id(link, title),
                "feed_title": feed_title,
                "feed_url": feed_url,
                "site_url": site_url,
                "title": title,
                "link": link,
                "published_eastern": published.isoformat() if published else None,
                "summary": summary,
                "tags": tags,
                "content_html": get_entry_content(entry),
            }
        )

    return articles, "ok"


def main() -> None:
    ensure_nltk_data()

    if not os.path.exists(OPML_FILE):
        raise FileNotFoundError(f"OPML file not found: {OPML_FILE}")

    feeds = parse_opml(OPML_FILE)
    logging.info(f"Found {len(feeds)} feed(s) in OPML")

    now = datetime.now(EASTERN_TZ)
    all_articles = []
    seen_links = set()
    status_by_feed: dict[str, list[str]] = {}
    for feed in feeds:
        try:
            articles, status = parse_feed(
                feed_title=feed["feed_title"],
                feed_url=feed["feed_url"],
                site_url=feed.get("site_url", ""),
                now=now,
            )
        except Exception as exc:
            logging.exception(f"Failed processing {feed['feed_title']}: {exc}")
            status = "failed"
            articles = []
        status_by_feed.setdefault(status, []).append(feed["feed_title"])
        for article in articles:
            # The same post can appear in more than one feed; keep it once.
            if article["link"] in seen_links:
                continue
            seen_links.add(article["link"])
            all_articles.append(article)

    for status in ("quiet", "undated", "empty", "failed"):
        names = status_by_feed.get(status, [])
        if names:
            logging.info(f"{status.capitalize()} feeds skipped ({len(names)}): {', '.join(sorted(names))}")
    logging.info(
        f"Feeds with posts in the last {QUIET_DAYS} days: {len(status_by_feed.get('ok', []))} of {len(feeds)}"
    )

    all_articles.sort(
        key=lambda x: x["published_eastern"] or "",
        reverse=True,
    )

    # Full text goes to its own file; the web page's JSON stays small.
    content_by_id = {}
    for article in all_articles:
        content = article.pop("content_html", "")
        if content:
            content_by_id[article["id"]] = {"link": article["link"], "content_html": content}

    os.makedirs(os.path.dirname(FRONTEND_JSON_OUTPUT), exist_ok=True)
    with open(FRONTEND_JSON_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(all_articles, f, indent=2, ensure_ascii=False)

    os.makedirs(os.path.dirname(CONTENT_JSON_OUTPUT), exist_ok=True)
    with open(CONTENT_JSON_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(content_by_id, f, ensure_ascii=False)
    logging.info(
        f"Saved full text for {len(content_by_id)} of {len(all_articles)} articles to {CONTENT_JSON_OUTPUT}"
    )

    logging.info(
        f"Saved {len(all_articles)} articles from the last {WINDOW_DAYS} days to {FRONTEND_JSON_OUTPUT}"
    )


if __name__ == "__main__":
    main()