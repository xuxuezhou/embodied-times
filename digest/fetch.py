"""Fetch today's arXiv announcements from the official RSS feed."""

from __future__ import annotations

import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

RSS_URL = "https://rss.arxiv.org/rss/{cats}"
HTML_URL = "https://arxiv.org/html/{id}"
# arXiv publishes each day's feed at midnight US Eastern and then fills it in over about 25 minutes
# (seen on 2026-12-09: 0, 607, 921, 986, 986 items at 0, 17, 20, 23 and 26 minutes). A copy built this long
# after publication is complete.
SETTLE = timedelta(hours=1)
NS = {
    "arxiv": "http://arxiv.org/schemas/atom",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def fetch_feed(categories: list[str], timeout: int = 60) -> bytes:
    # A unique query string skips the CDN, which kept serving an empty copy of the new feed for 16+ minutes.
    url = RSS_URL.format(cats="+".join(categories)) + f"?t={time.time():.0f}"
    req = urllib.request.Request(url, headers={"User-Agent": "embodied-times/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed(xml_bytes: bytes, announce_types: list[str]) -> tuple[str | None, list[dict]]:
    """Return (announcement date YYYY-MM-DD, papers)."""
    root = ET.fromstring(xml_bytes)
    channel = root.find("channel")
    date = None
    pub = channel.findtext("pubDate") if channel is not None else None
    if pub:
        date = parsedate_to_datetime(pub).date().isoformat()

    papers: dict[str, dict] = {}
    for item in root.iter("item"):
        atype = (item.findtext("arxiv:announce_type", namespaces=NS) or "").strip()
        if atype not in announce_types:
            continue
        link = (item.findtext("link") or "").strip()
        arxiv_id = link.rsplit("/", 1)[-1]
        if not arxiv_id or arxiv_id in papers:
            continue
        desc = item.findtext("description") or ""
        abstract = desc.split("Abstract:", 1)[-1].strip()
        abstract = re.sub(r"\s+", " ", abstract)
        authors = [a.strip() for a in (item.findtext("dc:creator", namespaces=NS) or "").split(",") if a.strip()]
        cats = [c.text.strip() for c in item.findall("category") if c.text]
        papers[arxiv_id] = {
            "id": arxiv_id,
            "title": re.sub(r"\s+", " ", (item.findtext("title") or "").strip()),
            "authors": authors,
            "abstract": abstract,
            "categories": cats,
            "announce_type": atype,
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf": f"https://arxiv.org/pdf/{arxiv_id}",
        }
    return date, list(papers.values())


def settled(xml_bytes: bytes) -> bool:
    """Whether this copy of the feed was built at least SETTLE after the feed was published, so arXiv had filled it."""
    channel = ET.fromstring(xml_bytes).find("channel")
    pub, built = channel.findtext("pubDate"), channel.findtext("lastBuildDate")
    return not (pub and built) or parsedate_to_datetime(built) - parsedate_to_datetime(pub) >= SETTLE


class _Page(HTMLParser):
    """The src of the first non-inline <img> inside a <figure class="...ltx_figure...">, and the text of the author
    block (<div class="ltx_authors">): names, institutions, notes, as the paper typesets them."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0  # how many ltx_figure elements we are inside
        self.src: str | None = None
        self.in_authors = 0  # element depth inside ltx_authors
        self.authors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        cls = a.get("class") or ""
        if self.in_authors:
            self.in_authors += 1
        elif "ltx_authors" in cls:
            self.in_authors = 1
        if tag == "figure" and "ltx_figure" in cls:
            self.depth += 1
        elif tag == "img" and self.depth and self.src is None:
            src = (a.get("src") or "").strip()
            if src and not src.startswith("data:"):
                self.src = src

    def handle_endtag(self, tag: str) -> None:
        if self.in_authors:
            self.in_authors -= 1
        if tag == "figure" and self.depth:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.in_authors:
            self.authors.append(data)


def arxiv_page(arxiv_id: str) -> dict:
    """From the paper's arXiv HTML page: {"figure": URL of the first figure or None, "authors": the author block's
    text, up to 2,000 characters, or ""}. Anything that fails gives None and ""."""
    try:
        req = urllib.request.Request(HTML_URL.format(id=arxiv_id), headers={"User-Agent": "embodied-times/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            final_url = resp.geturl()
            page = resp.read(800_000).decode("utf-8", "replace")
        parser = _Page()
        parser.feed(page)
        # Resolve as a browser does: the page is served at /html/<id> and its srcs start with "<id>v1/".
        return {"figure": urljoin(final_url, parser.src) if parser.src else None,
                "authors": " ".join("".join(parser.authors).split())[:2000]}
    except Exception:
        return {"figure": None, "authors": ""}
