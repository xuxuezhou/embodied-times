"""Daily pipeline: fetch arXiv -> rate -> summarize top papers -> write docs/data -> deliver (push, email).

Usage:
  python run.py                    # full run
  python run.py --no-deliver       # build the site data only
  python run.py --limit 80         # rate only the first 80 papers (cheap test)
  python run.py --feed feed.xml    # use a saved RSS file instead of downloading
  python run.py --check [FILE]     # only say whether a new day is ready to build (new=true|false); save the feed to FILE
  python run.py --deliver          # deliver the latest saved day now through every enabled channel, once the site lists it
  python run.py --deliver-pending  # deliver the latest day if it has not been delivered yet (the 08:00 run), else nothing
  python run.py --resummarize      # rewrite summaries and overview of the latest saved day (or --resummarize DATE)
  python run.py --add-paper        # add the paper a GitHub issue submits (ISSUE_NUMBER, ISSUE_TITLE, ISSUE_BODY) to the library
  python run.py --upsert FILE      # write a saved library entry (from --add-paper's ENTRY_FILE) into docs/data/library.json
  python run.py --deliver-paper ID # push the library paper ID, once the published site lists it
  python run.py --chat             # answer the newest question of the paper-chat issue ISSUE_NUMBER into $REPLY_FILE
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
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

from digest import chat, columns, fetch, library, llm, mailer, notify, topics

ROOT = Path(__file__).parent
DATA = ROOT / "docs" / "data"

log = logging.getLogger("digest")

TOP_PICKS = 3


def load_config() -> dict:
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def set_output(key: str, value: str) -> None:
    """Hand a value to later GitHub Actions steps; does nothing outside Actions."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"{key}={value}\n")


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
        **({"vapid_public_key": cfg["push"]["vapid_public_key"]} if cfg["push"]["enabled"] else {}),
        "repo": cfg["site"]["repo"],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "days": sorted(days, key=lambda d: d["date"], reverse=True),
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def latest_day() -> dict:
    index = json.loads((DATA / "index.json").read_text())
    return json.loads((DATA / f"{index['days'][0]['date']}.json").read_text())


def wait_for_site(cfg: dict, path: str, listed, what: str, timeout: int = 600) -> None:
    """Wait until the published site's data file `path` passes `listed`, so a tap on the notification opens the new
    content and not what was there before."""
    url = cfg["site"]["url"].rstrip("/") + "/" + path
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(f"{url}?t={time.time():.0f}", timeout=20) as r:  # the query skips the CDN cache
                if listed(json.load(r)):
                    return
        except Exception as e:
            log.info("waiting for %s: %s", url, e)
        if time.monotonic() > deadline:
            log.warning("%s still does not list %s after %d s; delivering anyway", url, what, timeout)
            return
        time.sleep(15)


def deliver(day: dict, cfg: dict) -> None:
    """Send the day through every channel config.yaml enables."""
    if cfg["push"]["enabled"]:
        notify.send_push(notify.render_push(day, cfg), cfg["push"]["subject"])
    if cfg["email"]["enabled"]:
        mailer.send_email(*mailer.render_email(day, cfg))
        log.info("email sent")


def chat_reply(cfg: dict) -> int:
    """Answer the newest question of the paper-chat issue ISSUE_NUMBER in GITHUB_REPOSITORY; the answer goes to $REPLY_FILE."""
    try:
        text = chat.answer_issue(os.environ["GITHUB_REPOSITORY"], int(os.environ["ISSUE_NUMBER"]), cfg)
    except (chat.ChatError, llm.ClaudeError) as e:
        log.error("no answer: %s", e)
        return 1
    Path(os.environ["REPLY_FILE"]).write_text(text + "\n\n<!-- paper-chat -->\n")
    return 0


def add_paper(cfg: dict) -> int:
    """Add the paper the GitHub issue in ISSUE_NUMBER, ISSUE_TITLE and ISSUE_BODY submits. Writes the entry to
    $ENTRY_FILE and the reply for the issue to $REPLY_FILE when they are set, and the id and status to $GITHUB_OUTPUT."""
    env = os.environ
    try:
        entry, new = library.add_from_issue(int(env["ISSUE_NUMBER"]), env.get("ISSUE_TITLE", ""), env.get("ISSUE_BODY", ""), cfg)
    except (library.LibraryError, llm.ClaudeError) as e:
        log.error("could not add the paper: %s", e)
        if env.get("REPLY_FILE"):
            Path(env["REPLY_FILE"]).write_text(library.failure_reply(str(e)))
        return 1
    if env.get("ENTRY_FILE"):
        Path(env["ENTRY_FILE"]).write_text(json.dumps(entry, ensure_ascii=False, indent=1))
    if env.get("REPLY_FILE"):
        Path(env["REPLY_FILE"]).write_text(library.reply(entry, new, cfg))
    set_output("id", entry["id"])
    set_output("status", "new" if new else "updated")
    print(f"{'added' if new else 'updated'} {entry['id']}: {entry['title']}")
    return 0


def deliver_paper(pid: str, cfg: dict) -> None:
    """Push the library paper `pid` once the published library.json holds this version of it."""
    entry = next(p for p in library.load()["papers"] if p["id"] == pid)
    wait_for_site(cfg, "data/library.json",
                  lambda lib: any(p["id"] == pid and p["issue"] == entry["issue"] for p in lib["papers"]), pid)
    if cfg["push"]["enabled"]:
        notify.send_push(notify.render_library_push(entry, cfg), cfg["push"]["subject"])


def update_columns(cfg: dict, backfill: bool, only: str) -> int:
    """Update the columns; a usage limit stops the run with what was saved kept, and a rerun resumes."""
    try:
        results = columns.run(cfg, backfill, [x for x in only.split(",") if x] or None)
    except llm.ClaudeError as e:
        log.error("columns stopped: %s. What was saved is kept; run the same command again to resume.", e)
        return 1
    for r in results:
        log.info("%s", r)
    added = sum(r.get("added", 0) for r in results)
    set_output("columns_added", str(added))
    return 1 if any("error" in r for r in results) else 0


def deliver_columns(cfg: dict) -> None:
    """One notification for every column paper added since the last one, once the published site lists them. The
    mark is written first, so a failed channel never sends the same papers twice."""
    new = columns.pending()
    if not new:
        log.info("columns: nothing new to deliver")
        return
    payload = columns.render_push(new, cfg)
    log.info("columns push: %s", json.dumps(payload, ensure_ascii=False))
    updated = json.loads(columns.INDEX.read_text())["updated"]
    columns.mark_delivered()
    wait_for_site(cfg, "data/columns/index.json", lambda index: index.get("updated", "") >= updated, "the new column papers")
    if cfg["push"]["enabled"]:
        notify.send_push(payload, cfg["push"]["subject"])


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
    """Mark the day delivered, then deliver it once the published site lists it. Marking first means a day goes out
    at most once, even when a channel fails partway; --deliver sends it again by hand."""
    mark_delivered(day["date"])
    wait_for_site(cfg, "data/index.json", lambda index: any(d["date"] == day["date"] for d in index["days"]), day["date"])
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
    ap.add_argument("--deliver", action="store_true", help="deliver the latest saved day now through every enabled channel, once the published site lists it")
    ap.add_argument("--deliver-pending", action="store_true",
                    help="deliver the latest saved day if it has not been delivered yet, else do nothing")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--feed", type=Path)
    ap.add_argument("--check", nargs="?", const="", metavar="SAVE_FEED_TO",
                    help="only say whether a new day is ready to build: prints new=true|false and writes it to $GITHUB_OUTPUT; "
                         "needs only PyYAML. Optionally saves the feed for a later --feed")
    ap.add_argument("--force", action="store_true", help="rebuild even if this date already exists")
    ap.add_argument("--resummarize", nargs="?", const="latest", metavar="DATE",
                    help="rewrite the summaries and overview of a saved day (default: latest); delivers nothing")
    ap.add_argument("--add-paper", action="store_true",
                    help="add the paper the GitHub issue in ISSUE_NUMBER, ISSUE_TITLE, ISSUE_BODY submits to the library")
    ap.add_argument("--upsert", type=Path, metavar="FILE", help="write a saved library entry into docs/data/library.json")
    ap.add_argument("--deliver-paper", metavar="ID", help="push the library paper ID, once the published site lists it")
    ap.add_argument("--chat", action="store_true", help="answer the newest question of the paper-chat issue ISSUE_NUMBER into $REPLY_FILE")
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

    if args.add_paper:
        return add_paper(cfg)
    if args.upsert:
        entry, new = library.upsert(json.loads(args.upsert.read_text()))
        log.info("%s %s in docs/data/library.json", "added" if new else "updated", entry["id"])
        return 0
    if args.deliver_paper:
        deliver_paper(args.deliver_paper, cfg)
        log.info("delivered %s", args.deliver_paper)
        return 0

    if args.chat:
        return chat_reply(cfg)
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
    if args.check is not None:
        if args.check:
            Path(args.check).write_bytes(xml)
        new = "true" if pending(xml, cfg) else "false"
        set_output("new", new)
        print(f"new={new}")
        return 0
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

    llm.summarize_papers(top, cfg)
    overview = llm.write_overview(top, total, cfg)
    with ThreadPoolExecutor(6) as pool:
        for p, figure in zip(top, pool.map(fetch.find_figure, [p["id"] for p in top])):
            p["figure"] = figure
    log.info("found figures for %d of %d papers", sum(1 for p in top if p["figure"]), len(top))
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
    set_output("built", "true")

    if not args.no_deliver:
        mark_delivered(day["date"])
        deliver(day, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
