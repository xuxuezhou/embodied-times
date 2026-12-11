"""Daily pipeline: fetch arXiv -> rate -> summarize top papers -> write docs/data -> deliver (push, email).

Usage:
  python run.py                    # full run
  python run.py --no-deliver       # build the site data only
  python run.py --limit 80         # rate only the first 80 papers (cheap test)
  python run.py --feed feed.xml    # use a saved RSS file instead of downloading
  python run.py --deliver          # deliver the latest saved day now through every enabled channel
  python run.py --deliver-pending  # deliver the latest day if it has not been delivered yet (the 08:00 run), else nothing
  python run.py --resummarize      # rewrite summaries and overview of the latest saved day (or --resummarize DATE)
  python run.py --add LINK         # add a paper (link, DOI or title) to the library and push it; the page's Add box does this
  python run.py --columns          # update the columns due today: journals, and conference editions in their windows
  python run.py --columns --backfill [--only corl-2025,science-robotics]  # every edition since 2025; resumable
  python run.py --columns-deliver  # one notification for the column papers added since the last one, then mark them
  python run.py --columns-mark-delivered  # mark every column paper delivered without sending (after a backfill)
  python run.py --topics           # file new papers under topics, related papers, rewrite stale surveys; resumable
  python run.py --topics --consolidate  # the weekly pass: also merge small or overlapping topics, split large ones
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

from digest import columns, fetch, library, llm, mailer, notify, topics

ROOT = Path(__file__).parent
DATA = ROOT / "docs" / "data"

log = logging.getLogger("digest")

TOP_PICKS = 3


def load_config() -> dict:
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def pending(xml: bytes, cfg: dict, force: bool = False) -> tuple[str, list[dict]] | None:
    """(date, papers) when the feed holds a complete day that is not built yet (or force), else None."""
    date, papers = fetch.parse_feed(xml, cfg["arxiv"]["announce_types"])
    if not papers or not date:
        log.info("no new announcements (arXiv skips weekends and holidays)")
        return None
    if (DATA / f"{date}.json").exists() and not force:
        log.info("%s already built; nothing to do (use --force to rebuild)", date)
        return None
    if not fetch.settled(xml):
        log.info("%s: the feed is under %d minutes old and arXiv may still be filling it; a later check builds it",
                 date, fetch.SETTLE.total_seconds() // 60)
        return None
    return date, papers


def build_sections(papers: list[dict], overview: dict | None) -> list[dict]:
    """Group papers under the overview's themes; a paper goes to the first theme that lists it, the rest to the end."""
    ranked = sorted(papers, key=lambda p: p["score"], reverse=True)
    themes = (overview or {}).get("themes", [])
    rest = {
        "name": "More papers" if overview else "Today",
        "name_zh": "其他论文" if overview else "今日",
        "description": "",
        "description_zh": "",
        "paper_ids": [p["id"] for p in ranked],
    }
    placed: set[str] = set()
    sections = []
    for g in themes + [rest]:
        ids = [p["id"] for p in ranked if p["id"] in g["paper_ids"] and p["id"] not in placed]
        placed.update(ids)
        if ids:
            sections.append({**g, "paper_ids": ids})
    return sections


def write_day(day: dict, cfg: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / f"{day['date']}.json").write_text(json.dumps(day, ensure_ascii=False, indent=1))
    index_path = DATA / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"days": []}
    overview = day.get("overview") or {}
    delivered = next((d["delivered"] for d in index["days"] if d["date"] == day["date"] and d.get("delivered")), None)
    entry = {
        "date": day["date"],
        "headline": overview.get("headline", ""),
        "headline_zh": overview.get("headline_zh", ""),
        "selected": day["stats"]["selected"],
        "total": day["stats"]["total"],
        **({"delivered": delivered} if delivered else {}),  # a rebuilt day is not sent again
    }
    days = [d for d in index["days"] if d["date"] != day["date"]] + [entry]
    index = {
        "title": cfg["site"]["title"],
        "subtitle": cfg["site"]["subtitle"],
        "categories": cfg["arxiv"]["categories"],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "days": sorted(days, key=lambda d: d["date"], reverse=True),
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def latest_day() -> dict:
    index = json.loads((DATA / "index.json").read_text())
    return json.loads((DATA / f"{index['days'][0]['date']}.json").read_text())


def read_pages(papers: list[dict]) -> None:
    """Each paper's first figure, and its author block for the summary call to read the institutions from."""
    with ThreadPoolExecutor(6) as pool:
        for p, page in zip(papers, pool.map(fetch.arxiv_page, [p["id"] for p in papers])):
            p["figure"] = page["figure"] or p.get("figure")
            p["author_block"] = page["authors"]
    log.info("found figures for %d of %d papers", sum(1 for p in papers if p["figure"]), len(papers))


def deliver(day: dict, cfg: dict) -> None:
    """Send the day through every channel config.yaml enables."""
    if cfg["push"]["enabled"]:
        notify.send_push(notify.render_push(day, cfg))
    if cfg["email"]["enabled"]:
        mailer.send_email(*mailer.render_email(day, cfg))
        log.info("email sent")


def add_paper(text: str, cfg: dict) -> dict:
    """Add a paper to the library and push it; a failure is pushed too, so the reader learns either way."""
    try:
        entry, new = library.add(text, cfg)
    except (library.LibraryError, llm.ClaudeError) as e:
        log.error("could not add %r: %s", text, e)
        if cfg["push"]["enabled"]:
            notify.send_push(notify.render_library_failure(text, str(e)))
        raise
    log.info("%s %s: %s", "added" if new else "updated", entry["id"], entry["title"])
    if cfg["push"]["enabled"]:
        notify.send_push(notify.render_library_push(entry, cfg))
    return entry


def update_columns(cfg: dict, backfill: bool, only: str) -> int:
    """Update the columns; a usage limit stops the run with what was saved kept, and a rerun resumes."""
    try:
        results = columns.run(cfg, backfill, [x for x in only.split(",") if x] or None)
    except llm.ClaudeError as e:
        log.error("columns stopped: %s. What was saved is kept; run the same command again to resume.", e)
        return 1
    for r in results:
        log.info("%s", r)
    return 1 if any("error" in r for r in results) else 0


def deliver_columns(cfg: dict) -> None:
    """One notification for every column paper added since the last one. The mark is written first, so a failed
    channel never sends the same papers twice."""
    new = columns.pending()
    if not new:
        log.info("columns: nothing new to deliver")
        return
    payload = columns.render_push(new, cfg)
    log.info("columns push: %s", json.dumps(payload, ensure_ascii=False))
    columns.mark_delivered()
    if cfg["push"]["enabled"]:
        notify.send_push(payload)


def update_topics(cfg: dict, consolidate: bool) -> int:
    """Topics, related papers and surveys; a usage limit stops the run with what was saved kept, and a rerun resumes."""
    try:
        report = topics.run(cfg, consolidate)
    except llm.ClaudeError as e:
        log.error("topics stopped: %s. What was saved is kept; run the same command again to resume.", e)
        return 1
    log.info("topics: %s", json.dumps(report, ensure_ascii=False))
    return 0


def mark_delivered(date: str) -> None:
    """Record in index.json when the day's notification went out."""
    index_path = DATA / "index.json"
    index = json.loads(index_path.read_text())
    for d in index["days"]:
        if d["date"] == date:
            d["delivered"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def send(day: dict, cfg: dict) -> None:
    """Mark the day delivered, then deliver it. Marking first means a day goes out at most once, even when a channel
    fails partway; --deliver sends it again by hand."""
    mark_delivered(day["date"])
    deliver(day, cfg)
    log.info("delivered %s", day["date"])


def deliver_pending(cfg: dict) -> None:
    """Deliver the latest day if it has not been delivered. An older day that never went out is stale and stays unsent."""
    days = json.loads((DATA / "index.json").read_text())["days"]
    if not days or days[0].get("delivered"):
        log.info("nothing to deliver%s", f": {days[0]['date']} went out at {days[0]['delivered']}" if days else "")
        return
    send(json.loads((DATA / f"{days[0]['date']}.json").read_text()), cfg)


def resummarize(date: str, cfg: dict) -> None:
    """Rewrite a saved day's summaries, overview and sections; ratings, figures, top picks and order stay."""
    day = latest_day() if date == "latest" else json.loads((DATA / f"{date}.json").read_text())
    papers = day["papers"]
    old = {p["id"]: p.get("summary") for p in papers}
    read_pages(papers)
    llm.summarize_papers(papers, cfg)
    for p in papers:  # a failed call keeps the old summary rather than erasing it
        p["summary"] = p["summary"] or old[p["id"]]
    failed = sum(1 for p in papers if p["summary"] is old[p["id"]])
    overview = llm.write_overview(papers, day["stats"]["total"], cfg)
    if overview is None:
        log.warning("overview failed; keeping the old one")
    day["overview"] = overview or day.get("overview")
    day["sections"] = build_sections(papers, day["overview"])
    write_day(day, cfg)
    log.info("rewrote docs/data/%s.json: %d of %d summaries new", day["date"], len(papers) - failed, len(papers))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-deliver", action="store_true", help="build only; send no push or email")
    ap.add_argument("--deliver", action="store_true", help="deliver the latest saved day now through every enabled channel")
    ap.add_argument("--deliver-pending", action="store_true",
                    help="deliver the latest saved day if it has not been delivered yet, else do nothing")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--feed", type=Path)
    ap.add_argument("--force", action="store_true", help="rebuild even if this date already exists")
    ap.add_argument("--resummarize", nargs="?", const="latest", metavar="DATE",
                    help="rewrite the summaries and overview of a saved day (default: latest); delivers nothing")
    ap.add_argument("--add", metavar="LINK", help="add a paper (link, DOI or title) to the library and push it")
    ap.add_argument("--columns", action="store_true", help="update the columns due today")
    ap.add_argument("--backfill", action="store_true", help="with --columns: every edition since 2025 and journals since the start date")
    ap.add_argument("--only", default="", metavar="IDS", help="with --columns: only these columns or venues, comma-separated")
    ap.add_argument("--columns-deliver", action="store_true", help="notify about column papers added since the last notification")
    ap.add_argument("--columns-mark-delivered", action="store_true", help="mark every column paper delivered, sending nothing")
    ap.add_argument("--topics", action="store_true", help="file new papers under topics, related papers, stale surveys")
    ap.add_argument("--consolidate", action="store_true", help="with --topics: merge small or overlapping topics, split large ones")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()

    if args.deliver:
        send(latest_day(), cfg)
        return 0
    if args.deliver_pending:
        deliver_pending(cfg)
        return 0

    if args.add:
        try:
            add_paper(args.add, cfg)
        except (library.LibraryError, llm.ClaudeError):
            return 1
        return 0

    if args.columns:
        return update_columns(cfg, args.backfill, args.only)
    if args.columns_deliver:
        deliver_columns(cfg)
        return 0
    if args.columns_mark_delivered:
        columns.mark_delivered()
        return 0

    if args.topics:
        return update_topics(cfg, args.consolidate)

    if args.resummarize:
        resummarize(args.resummarize, cfg)
        return 0

    xml = args.feed.read_bytes() if args.feed else fetch.fetch_feed(cfg["arxiv"]["categories"])
    found = pending(xml, cfg, args.force)
    if not found:
        return 0
    date, papers = found
    log.info("%s: %d papers", date, len(papers))
    total = len(papers)
    if args.limit:
        papers = papers[: args.limit]

    llm.rate_papers(papers, cfg)
    ranked = sorted(papers, key=lambda p: p["score"], reverse=True)
    top = [p for p in ranked if p["score"] >= cfg["ranking"]["min_score"]][: cfg["ranking"]["top_n"]]
    if not top:
        log.error("no paper passed rating; check API errors above")
        return 1

    read_pages(top)
    llm.summarize_papers(top, cfg)
    log.info("found the institutions of %d of %d papers", sum(1 for p in top if p.get("affiliations")), len(top))
    overview = llm.write_overview(top, total, cfg)
    for i, p in enumerate(top):  # top is sorted by score; a fixed few stay meaningful when every score is high
        p["top_pick"] = i < TOP_PICKS

    day = {
        "date": date,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "overview": overview,
        "sections": build_sections(top, overview),
        "stats": {"total": total, "rated": len(papers), "selected": len(top)},
        "papers": top,
    }
    write_day(day, cfg)
    log.info("wrote docs/data/%s.json", date)

    if not args.no_deliver:
        mark_delivered(day["date"])
        deliver(day, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
