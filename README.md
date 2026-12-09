# The Embodied Times

Every weekday this pulls the day's arXiv announcements (cs.RO, cs.LG, cs.CV, cs.CL) and has Claude rate every
paper against your interests. Claude then writes a structured summary for the top ones and a daily overview,
in English and Simplified Chinese from the same call, and each top paper gets the first figure from its arXiv
HTML page when it has one. The page has an EN / 中文 toggle.
The result is published as a static page on GitHub Pages that installs as an app. Each new day arrives as a push
notification with the headline and the top picks, and a tap opens that day. Email still works and is turned off
in `config.yaml`.

Claude runs through **your own Claude subscription** via the Claude Code CLI (`claude -p`), not the API, the same
way [veldr](https://github.com/davidliyutong/veldr) does. Each call is isolated: no tools, no settings, MCP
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
   arXiv publishes each weekday's feed at midnight US Eastern and fills it in over about 25 minutes. The first
   check at least an hour later builds the digest and sends the notification, at about 14:00 Beijing time,
   Monday to Friday. A check that finds nothing new ends in seconds and does not call Claude.

**B. This Mac (uses the `claude` login already here)**
1. `cp .env.example .env` and fill in the push settings, and the Gmail settings if you turn email on.
2. `sh scripts/install-launchd.sh` checks for a new day every 2 hours. A run that builds a day pushes `docs/data`
   to GitHub, if this folder is a git repo with a remote, and then sends the notification once Pages serves the
   day. It runs only while the Mac is awake; launchd runs a missed check when the Mac wakes.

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

## Run by hand

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python run.py --limit 80 --no-deliver # quick test: rate only 80 papers, send nothing
sh scripts/run-local.sh                         # full run, git push, then deliver
.venv/bin/python run.py --deliver               # resend the latest digest (push, and email if enabled)
.venv/bin/python run.py --check                 # say whether a new day is ready to build: new=true or new=false
.venv/bin/python run.py --resummarize           # rewrite the latest day's summaries (or --resummarize DATE)
cd docs && python3 -m http.server               # preview the site at localhost:8000
```

## Tuning

- `ranking.model`: `sonnet` by default, to save subscription usage; `opus` ranks a little better.
- `ranking.top_n` / `email.top_n`: how many papers go on the page and in the email.
- `arxiv.categories`: drop one to cut volume; cs.LG and cs.CV are the largest.
- `concurrency`: parallel `claude` processes (default 3).
