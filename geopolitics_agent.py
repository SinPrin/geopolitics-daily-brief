"""Build a source-linked daily brief from Google News RSS results."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any


FEED_QUERIES = {
    "diplomacy": "diplomacy OR negotiations OR summit OR " + '"international relations"',
    "conflict": "war OR conflict OR ceasefire OR military",
    "governance": "election OR government OR parliament OR coup",
    "security": "sanctions OR security OR " + '"territorial dispute" OR border',
    "economy": "trade OR tariffs OR energy OR geopolitics",
}
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
STOP_WORDS = {
    "about", "after", "amid", "among", "and", "are", "around", "been",
    "before", "between", "but", "from", "have", "into", "more", "over",
    "says", "said", "that", "their", "them", "there", "these", "they",
    "this", "through", "under", "with", "will", "would", "what", "when",
    "where", "while", "which", "whose", "officials", "report", "reports",
    "latest", "live", "update", "updates",
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "div", "li", "p"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain_text(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(html.unescape(value))
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, name: str) -> str:
    for child in element:
        if _local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        result = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


@dataclass(frozen=True)
class Article:
    title: str
    url: str
    source: str
    published: datetime | None
    summary: str
    query: str


@dataclass
class Topic:
    articles: list[Article]
    score: float

    @property
    def lead(self) -> Article:
        return max(
            self.articles,
            key=lambda article: article.published or datetime.min.replace(tzinfo=timezone.utc),
        )

    @property
    def sources(self) -> list[str]:
        return sorted({article.source for article in self.articles if article.source})


def parse_rss(xml_content: bytes, query: str) -> list[Article]:
    """Parse RSS or Atom entries into normalized articles."""
    root = ET.fromstring(xml_content)
    entries = [node for node in root.iter() if _local_name(node.tag) in {"item", "entry"}]
    articles: list[Article] = []
    for entry in entries:
        title = _child_text(entry, "title")
        link = _child_text(entry, "link")
        if not link:
            for child in entry:
                if _local_name(child.tag) == "link":
                    link = child.attrib.get("href", "")
                    if child.attrib.get("rel", "alternate") == "alternate":
                        break
        source = _plain_text(_child_text(entry, "source")) or "Unknown source"
        title = _plain_text(title)
        source_suffix = f" - {source}"
        if source != "Unknown source" and title.casefold().endswith(source_suffix.casefold()):
            title = title[: -len(source_suffix)].rstrip()
        description = _child_text(entry, "description") or _child_text(entry, "summary")
        summary = _plain_text(description)
        if summary.casefold() in {title.casefold(), f"{title} - {source}".casefold()}:
            summary = ""
        date_text = _child_text(entry, "pubDate") or _child_text(entry, "published")
        date_text = date_text or _child_text(entry, "updated")
        published = _parse_date(date_text)
        if title and link:
            articles.append(
                Article(
                    title=title,
                    url=html.unescape(link),
                    source=source,
                    published=published,
                    summary=summary,
                    query=query,
                )
            )
    return articles


def fetch_feed(query_name: str, query: str, timeout: int = 15) -> list[Article]:
    params = urllib.parse.urlencode(
        {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    request = urllib.request.Request(
        f"{GOOGLE_NEWS_RSS}?{params}",
        headers={"User-Agent": "GeopoliticsDailyBrief/1.0 (RSS reader)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return parse_rss(response.read(), query_name)


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]{3,}", text.lower())
        if token not in STOP_WORDS
    }


def _headline_similarity(first: str, second: str) -> float:
    first_tokens = _tokens(first)
    second_tokens = _tokens(second)
    if not first_tokens or not second_tokens:
        return 0.0
    return len(first_tokens & second_tokens) / len(first_tokens | second_tokens)


def cluster_articles(articles: list[Article]) -> list[list[Article]]:
    """Group near-identical headlines while keeping unrelated stories distinct."""
    unique: list[Article] = []
    seen: set[str] = set()
    for article in articles:
        key = " ".join(sorted(_tokens(article.title)))
        if key and key not in seen:
            unique.append(article)
            seen.add(key)

    clusters: list[list[Article]] = []
    for article in unique:
        destination: list[Article] | None = None
        for cluster in clusters:
            representative = max(cluster, key=lambda item: len(_tokens(item.title)))
            overlap = _tokens(article.title) & _tokens(representative.title)
            if len(overlap) >= 3 and _headline_similarity(article.title, representative.title) >= 0.32:
                destination = cluster
                break
        if destination is None:
            clusters.append([article])
        else:
            destination.append(article)
    return clusters


def rank_topics(articles: list[Article], hours: int = 24, now: datetime | None = None) -> list[Topic]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now.astimezone(timezone.utc) - timedelta(hours=hours)
    recent = [
        article
        for article in articles
        if article.published and article.published >= cutoff
    ]
    topics: list[Topic] = []
    for cluster in cluster_articles(recent):
        newest = max(article.published for article in cluster if article.published)
        age_hours = max(0.0, (now.astimezone(timezone.utc) - newest).total_seconds() / 3600)
        source_count = len({article.source for article in cluster if article.source})
        query_count = len({article.query for article in cluster})
        score = max(0.0, 12.0 - age_hours / 2) + min(source_count, 5) * 2 + min(query_count, 5) * 1.5
        topics.append(Topic(articles=cluster, score=score))
    return sorted(topics, key=lambda topic: (topic.score, topic.lead.published), reverse=True)


def _llm_summaries(topics: list[Topic], api_key: str, model: str) -> list[dict[str, str]]:
    evidence = []
    for index, topic in enumerate(topics, start=1):
        evidence.append(
            {
                "index": index,
                "coverage": [
                    {
                        "source": article.source,
                        "headline": article.title,
                        "description": article.summary[:500],
                        "url": article.url,
                    }
                    for article in topic.articles[:5]
                ],
            }
        )
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "Summarize only the supplied reporting. Do not add facts or infer causes. "
                    "Return JSON: {\"topics\":[{\"index\":1,\"summary\":\"...\","
                    "\"why_it_matters\":\"...\"}]}. Each field should be one or two sentences."
                ),
            },
            {"role": "user", "content": json.dumps(evidence, ensure_ascii=True)},
        ],
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        result = json.loads(response.read())
    content = result["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    summaries = parsed.get("topics")
    if not isinstance(summaries, list):
        raise ValueError("The summarization response did not contain a topics list")
    return summaries


def _topic_output(topic: Topic, summary: dict[str, str] | None = None) -> dict[str, Any]:
    lead = topic.lead
    return {
        "title": lead.title,
        "summary": (summary or {}).get("summary", lead.summary),
        "why_it_matters": (summary or {}).get("why_it_matters", ""),
        "coverage": len(topic.sources),
        "sources": [
            {"name": article.source, "url": article.url}
            for article in topic.articles[:5]
        ],
        "published": lead.published.isoformat() if lead.published else None,
    }


def collect_digest(
    hours: int = 24,
    limit: int = 5,
    timeout: int = 15,
    use_llm: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    articles: list[Article] = []
    failures: list[str] = []
    for query_name, query in FEED_QUERIES.items():
        try:
            articles.extend(fetch_feed(query_name, query, timeout=timeout))
        except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError) as error:
            failures.append(f"{query_name}: {error}")

    topics = rank_topics(articles, hours=hours)[:limit]
    summaries: list[dict[str, str]] | None = None
    api_key = os.getenv("OPENAI_API_KEY")
    if topics and api_key and use_llm:
        try:
            summaries = _llm_summaries(topics, api_key, os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as error:
            failures.append(f"AI summaries unavailable: {error}")

    summary_by_index = {
        item.get("index"): item for item in summaries or [] if isinstance(item, dict)
    }
    output = [
        _topic_output(topic, summary_by_index.get(index))
        for index, topic in enumerate(topics, start=1)
    ]
    return output, failures


def _print_topics(output: list[dict[str, Any]], hours: int) -> None:
    print(f"Top {len(output)} geopolitical topics | last {hours} hours\n")
    for index, data in enumerate(output, start=1):
        print(f"{index}. {data['title']}")
        if data["summary"]:
            print(f"   {data['summary']}")
        if data["why_it_matters"]:
            print(f"   Why it matters: {data['why_it_matters']}")
        print(f"   Coverage: {data['coverage']} source(s)")
        for source in data["sources"][:3]:
            print(f"   - {source['name']}: {source['url']}")
        print()


def serve_dashboard(host: str = "127.0.0.1", port: int = 8765) -> None:
    class DashboardHandler(BaseHTTPRequestHandler):
        def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            route = urllib.parse.urlsplit(self.path)
            if route.path == "/":
                try:
                    page = Path(__file__).with_name("dashboard.html").read_bytes()
                except OSError:
                    self._send(b"Dashboard file unavailable", "text/plain; charset=utf-8", 500)
                    return
                self._send(page, "text/html; charset=utf-8")
                return
            if route.path == "/api/topics":
                params = urllib.parse.parse_qs(route.query)
                try:
                    hours = int(params.get("hours", ["24"])[0])
                except ValueError:
                    hours = 24
                if hours not in {24, 72, 168}:
                    hours = 24
                topics, errors = collect_digest(hours=hours, limit=5, timeout=12)
                payload = {
                    "generated_at": datetime.now().astimezone().isoformat(),
                    "hours": hours,
                    "topics": topics,
                    "errors": errors,
                }
                body = json.dumps(payload, ensure_ascii=True).encode("ascii")
                self._send(body, "application/json; charset=utf-8")
                return
            self._send(b"Not found", "text/plain; charset=utf-8", 404)

        def log_message(self, format: str, *args: Any) -> None:
            print(f"[{self.log_date_time_string()}] {format % args}")

    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"Geopolitics Daily Brief: http://{host}:{port}")
    print("Press Ctrl+C to stop the local server.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Get today's top geopolitical topics from current news.")
    parser.add_argument("--hours", type=int, default=24, help="Look back this many hours (default: 24).")
    parser.add_argument("--limit", type=int, default=5, help="Number of topics to show (default: 5).")
    parser.add_argument("--timeout", type=int, default=15, help="Timeout per news feed in seconds.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    parser.add_argument("--no-llm", action="store_true", help="Use source descriptions without an LLM summary.")
    parser.add_argument("--serve", action="store_true", help="Start the local web dashboard.")
    parser.add_argument("--host", default="127.0.0.1", help="Dashboard bind address (default: localhost).")
    parser.add_argument("--port", type=int, default=8765, help="Dashboard port (default: 8765).")
    args = parser.parse_args(argv)
    if args.hours < 1 or args.limit < 1:
        parser.error("--hours and --limit must be positive integers")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.serve:
        serve_dashboard(args.host, args.port)
        return 0

    output, failures = collect_digest(
        hours=args.hours,
        limit=args.limit,
        timeout=args.timeout,
        use_llm=not args.no_llm,
    )
    if failures:
        print(f"Note: {len(failures)} news feed(s) could not be read.", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
    if not output:
        print("No recent articles were returned. Check your internet connection and try again.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=True))
    else:
        _print_topics(output, args.hours)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())