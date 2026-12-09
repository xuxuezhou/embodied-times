# The Embodied Times

Every weekday this pulls the day's arXiv announcements (cs.RO, cs.LG, cs.CV, cs.CL) and has Claude rate every
paper against your interests. Claude then writes a structured summary for the top ones and a daily overview,
in English and Simplified Chinese from the same call, and each top paper gets the first figure from its arXiv
HTML page when it has one. The page has an EN / 中文 toggle.
The result is published as a static page on GitHub Pages that installs as an app. Each new day is on the page in
the afternoon and arrives as a push notification at 08:00 Singapore time the next morning, with the headline and
the top picks; a tap opens that day. Email still works and is turned off
in `config.yaml`. Any other paper, from a link, a PDF, a DOI or just its title, can be added to a **Library** view
with the same summary; see [Add any paper](#add-any-paper).

Claude runs through **your own Claude subscription** via the Claude Code CLI (`claude -p`), not the API, the same
way [veldr](https://github.com/davidliyutong/veldr) does. Each call is isolated: no tools (the library call gets web
search and fetch only), no settings, MCP
servers, hooks or skills, no saved session, an empty scratch directory, and a JSON schema for the reply.
`ANTHROPIC_API_KEY` is removed from the environment, so a call can never be billed to the API by accident.

```
arXiv RSS ──► rate all (~1,300/day, 40 per call, sonnet) ──► top 30 ──► summaries + overview (opus)
                                                                          │
                                       docs/data/YYYY-MM-DD.json ◄────────┴──► push notification (and email if on)
                                       docs/index.html (GitHub Pages)
```

A full day is about 35 rating calls plus 31 summary calls and takes about 3 minutes. That usage counts against
your plan's limits; if a limit is reached, the run stops with a clear message.

## Choose where it runs

**A. GitHub Actions (runs even when your Mac is off)**
1. Run `claude setup-token` on your Mac. It signs in with your subscription and prints a long-lived token.
2. Push this folder to a new GitHub repo. In *Settings → Secrets and variables → Actions*, add:
   | Secret | Value |
   |---|---|
   | `CLAUDE_CODE_OAUTH_TOKEN` | The token from step 1 |
   | `VAPID_PRIVATE_KEY` | The private key that signs each push, as PEM text. See [Get the notifications](#get-the-notifications). |
   | `PUSH_SUBSCRIPTIONS` | A JSON array with one subscription per device, from the page's **Notify** button |
   | `SMTP_USER` | Email only: your Gmail address |
   | `SMTP_PASSWORD` | Email only: a Gmail **app password** (Google Account → Security → 2-Step Verification → App passwords) |
   | `EMAIL_TO` | Email only: where to send the digest (comma-separated for several) |
3. In *Settings → Pages*, choose *Deploy from a branch*, branch `main`, folder `/docs`.
4. Open *Actions → Daily digest → Run workflow* for the first run. After that it checks arXiv every 2 hours.
   arXiv publishes each weekday's feed at midnight US Eastern (13:00 Singapore time; 12:00 in US summer) and fills
   it in over about 25 minutes. The first check at least an hour later builds the digest and updates the page, at
   about 14:00 Singapore time, Monday to Friday. A check that finds nothing new ends in seconds and does not call
   Claude. The notification goes out at 08:00 Singapore time the next morning (Tuesday to Saturday): that run
   delivers the latest day unless it already went out, so each day is delivered once. `docs/data/index.json`
   records when each day was delivered.

**B. This Mac (uses the `claude` login already here)**
1. `cp .env.example .env` and fill in the push settings, and the Gmail settings if you turn email on.
2. `sh scripts/install-launchd.sh` checks for a new day every 2 hours. A run that builds a day pushes `docs/data`
   to GitHub, if this folder is a git repo with a remote. A second job sends the notification at 08:00 in the
   Mac's time zone. Both run only while the Mac is awake; launchd runs a missed job when the Mac wakes.

Either way, edit `config.yaml` first: set `site.url` to your Pages URL and rewrite `interests` in your own words.
That text drives the ranking.

## Get the notifications

The **Notify** button on the page subscribes a device to Web Push and then shows that device's subscription as
JSON. Each device needs its own entry in the `PUSH_SUBSCRIPTIONS` secret.

**iPhone or iPad** (iOS 16.4 or later; Web Push works only in the Home Screen app)
1. Open the page in Safari. Tap **Share**, then **Add to Home Screen**.
2. Open The Embodied Times from the new icon on the Home Screen.
3. Tap **Notify** and allow notifications.
4. Tap **Copy** and add the JSON to `PUSH_SUBSCRIPTIONS`.

**Android, or Chrome, Edge or Firefox on a computer**
1. Open the page, tap **Notify**, and allow notifications. Installing the app from the browser menu is optional.
2. Tap **Copy** and add the JSON to `PUSH_SUBSCRIPTIONS`.

`PUSH_SUBSCRIPTIONS` is a JSON array of those objects, one per device:

```json
[{"endpoint": "https://fcm.googleapis.com/fcm/send/...", "expirationTime": null, "keys": {"p256dh": "...", "auth": "..."}},
 {"endpoint": "https://web.push.apple.com/...", "expirationTime": null, "keys": {"p256dh": "...", "auth": "..."}}]
```

To test, run *Actions → Daily digest → Run workflow* with **resend** checked. When a device stops accepting
pushes, for example after you remove the app, the run log says `subscription expired; remove entry N from
PUSH_SUBSCRIPTIONS`. Delete that entry.

A VAPID key pair signs each push. `push.vapid_public_key` in `config.yaml` is the public half, and the page reads
it from `docs/data/index.json`. To make a new pair:

```bash
openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt -out vapid-private.pem
openssl ec -in vapid-private.pem -pubout -outform DER | tail -c 65 | base64 | tr '/+' '_-' | tr -d '='
```

Paste the text of `vapid-private.pem` into the `VAPID_PRIVATE_KEY` secret, and put the printed public key in
`config.yaml`. The page gets the new key with the next digest. A new pair ends every existing subscription, so
each device taps **Notify** again.

## Add any paper

The page has a **Library** view next to **Daily**, and an **+ Add paper** button. The button opens a short form;
**Continue on GitHub** opens a new issue in this repo with your link and note filled in. Submit it. The *Add paper*
workflow reads the paper, asks Claude to identify it (venue, arXiv version, code, project page) and summarize it in
English and Chinese, adds it to `docs/data/library.json`, sends a notification ("已收录 · <title>") that opens its
summary, replies on the issue with the link and closes it. It takes a few minutes. If it fails, the issue stays
open with the reason; edit the issue to try again. Submitting a paper that is already there updates it in place.

What you can submit in the link box: an arXiv, OpenReview, publisher or project page link, a DOI, a direct PDF
link, the paper's title, or a PDF file. To add a file, attach it to the link box on the GitHub page (drag it in on
a computer; on a phone, tap the bar under the box that says *Paste, drop, or click to add files*).

One-time setup: create a label named `add-paper` (*Issues → Labels → New label*, or `gh label create add-paper`).
The issue form applies it, and the workflow uses the secrets the daily digest already has. Only issues you open
with that label run; anyone else's issue in this public repo is ignored before any step runs.

The Claude call for a paper can use WebSearch and WebFetch and no other tool, in an empty scratch directory. Its
reply is checked before anything is written: links must be http(s), an arXiv id must match the title, and the
summary must be complete. The issue text reaches the scripts only through environment variables. Downloads go only
to public addresses and stop at 30 MB.

## Tags

Every paper can be marked **Unread** (the default), **Read** or **Deep-read** (未读 / 已读 / 已精读), and starred as a
**Favorite** (收藏). On a computer each card has the controls under it; the filter chips (Unread · Read · Deep-read ·
Favorite) combine with the category, tier and kind chips. On a phone the page shows one paper per card: swipe left or
right for the next or previous paper, double-tap for the full summary, or hold a card for a moment and drag it onto one
of the four boxes that appear at the bottom. The **Cards / Grid** switch next to the filters changes the layout.

Tags sync across devices through `docs/data/tags.json` in this repo, so they are public like the rest of the repo:

```json
{"v": 1, "papers": {"arxiv:2612.11841": {"state": "read", "fav": true, "t": "2026-12-09T12:00:00.000Z"}}}
```

A paper's key is `arxiv:<id>` when it has an arXiv id (so a paper tagged in the daily digest is tagged in a column too),
otherwise `library:<id>` or `<column>:<id>`. Unread and not a favorite has no entry. The page writes the file with the
GitHub Contents API, one commit per burst of taps (`tags: 3 papers`); when two devices write at once, the later tag
of each paper wins. Changes made offline or before a token is set wait on the device and are written later.

To turn on syncing on a device, tap **Sync** (同步) next to the filters and follow the steps there:
1. Open <https://github.com/settings/personal-access-tokens/new> on that device.
2. *Repository access*: **Only select repositories**, then this repo.
3. *Permissions → Repository permissions → Contents*: **Read and write**.
4. **Generate token**, copy it and paste it into the Sync box.

The token is kept only in that browser's localStorage and is sent only to `api.github.com`. Every page on the same
origin (`<user>.github.io`) can read it, so give it access to this repo only. Without a token a device shows the
synced tags read-only.

## Columns

The **Columns** view (专栏) keeps one column per conference edition and per journal:

| | Venues | What a column holds |
|---|---|---|
| Robotics | CoRL, RSS, ICRA, IROS | Every award paper (winners, finalists, honorable mentions). CoRL also has its orals and spotlights. RSS presents every paper orally and ICRA and IROS have no oral or spotlight tier, so those are awards only. |
| ML | NeurIPS, ICML, ICLR | Every award paper, plus the orals and spotlights that best match `interests` |
| Vision | CVPR, ICCV, ECCV | Every award paper, plus the orals and highlights (spotlights) that best match `interests` |
| Journals | Science Robotics, T-RO, IJRR, RA-L, Nature, Nature Machine Intelligence, Science | Science Robotics: every research article. The others: the articles that best match `interests`, a few a month |

Orals and spotlights are rated exactly like the daily digest (`ranking.model`, `boost_keywords`, `ranking.min_score`)
and the best `columns.caps` per edition are kept. Each award list comes from one Claude call per edition with web
search and fetch. Nothing is taken on Claude's word: every paper must match a real record (the conference's own
OpenReview or CVF listing, arXiv, or Crossref) by title, and every award must be named on the page Claude cites,
which the job fetches itself. Anything else is dropped and logged in `state/columns/<column>.json`. Each paper gets
the same English and Chinese summary as the daily digest, from its abstract.

The *Columns* workflow runs at 04:00 Singapore time. It reads new journal articles from Crossref every day, and
looks at a conference edition from about five months before it (when orals and spotlights are announced) to three
months after (awards). At 08:00 it sends one notification for everything added since the last one, such as
"专栏更新 · 3 篇 / CoRL 2026 最佳论文 ×2 · Science Robotics ×1", separate from the daily digest; a tap opens the
column. `docs/data/columns/index.json` records when it last went out.

The first fill covered every 2025 and 2026 edition that had taken place, and journal articles from 2026-06-01 (from
2025-01-01 it would have been well over 600 summaries; Science Robotics alone published about 240 articles). It is
resumable: rerun it after a usage limit and it continues, skipping papers it already summarized.

```bash
.venv/bin/python run.py --columns --backfill                   # every edition since 2025; journals since 2026-06-01
.venv/bin/python run.py --columns --backfill --only corl-2025  # one column (or a venue: --only corl)
.venv/bin/python run.py --columns                              # what the daily workflow runs
.venv/bin/python run.py --columns-mark-delivered               # after a backfill: count everything as delivered
```

## Topics

The **Topics** view (方向) files every summarized paper (daily picks, library, columns) under research directions
such as dexterous manipulation, robot world models or LLM agents. A paper shown in several places is one paper, under
the same key as its tags. Each topic page has a survey in three parts (problems, methods, progress) that cites the
collection's papers as links, then the topic's papers as cards. Every card and summary shows its topics as chips,
and every summary lists up to five related papers, each opening where that paper lives.

- Claude (`topics.assign_model`, sonnet) gives each new paper one or two topics from the current list, 40 papers a
  call, and may propose a new topic. A proposal becomes a topic once `topics.min_size` papers point to it; a topic
  with fewer primary papers folds into its nearest one, and its id keeps redirecting.
- Related papers need no Claude: TF-IDF cosine over title, abstract, tags and TL;DR, boosted for a shared topic.
- A survey (`topics.survey_model`, opus) is rewritten only once its topic has gained `topics.survey_every` papers.
  Every citation is checked against the papers the survey was given; a key it does not know loses its link.
- Sundays the job also consolidates: Claude may merge a topic that is too small or overlaps another, or split one
  larger than `topics.max_size`, by fixed rules. Merged and split ids redirect, so links keep working.

The *Topics* workflow runs at 05:00 Singapore time and sends nothing. `state/topics.json` holds every paper's
topics and the surveys; `docs/data/topics/` is rebuilt from it on each run. The first run filed 641 papers under 34
topics with about 18 sonnet calls, one opus call for the topic list, and 34 opus surveys.

```bash
.venv/bin/python run.py --topics                # what the nightly workflow runs; resumable
.venv/bin/python run.py --topics --consolidate  # the Sunday pass
```

## Run by hand

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python run.py --limit 80 --no-deliver # quick test: rate only 80 papers, send nothing
sh scripts/run-local.sh                         # full run and git push; sends nothing
sh scripts/run-local.sh deliver                 # the 08:00 job: deliver the latest day if it has not gone out
.venv/bin/python run.py --deliver               # resend the latest digest now (push, and email if enabled)
.venv/bin/python run.py --check                 # say whether a new day is ready to build: new=true or new=false
.venv/bin/python run.py --resummarize           # rewrite the latest day's summaries (or --resummarize DATE)
ISSUE_NUMBER=0 ISSUE_BODY='https://arxiv.org/abs/2612.10741' .venv/bin/python run.py --add-paper  # add one paper locally
cd docs && python3 -m http.server               # preview the site at localhost:8000
```

## Tuning

- `ranking.model`: `sonnet` by default, to save subscription usage; `opus` ranks a little better.
- `ranking.top_n` / `email.top_n`: how many papers go on the page and in the email.
- `arxiv.categories`: drop one to cut volume; cs.LG and cs.CV are the largest.
- `concurrency`: parallel `claude` processes (default 3).
