# The Embodied Times

A private research paper digest that runs on your Mac. Every weekday it reads the new arXiv papers in your fields,
has Claude rate each one against your interests, and writes an English and Chinese summary of the best ones. You read
them on a web app that installs on your phone. The app also keeps a library of papers you add by link, columns of
award and oral papers from the major robotics, ML and vision venues, research topics with surveys, and a chat with
Claude about any paper.

Everything runs on your own Mac and your own Claude subscription:

- Claude runs through Claude Code (`claude -p`), not the API, so it uses your plan and not an API key.
- Your settings, summaries, tags and keys stay in this folder on your Mac. Git ignores them.
- Your devices reach the app through [Tailscale](https://tailscale.com) at a private https address that only your
  own devices can open.

## What you need

- A Mac that stays on or wakes regularly. The jobs run under launchd.
- Python 3.10 or newer: `brew install python`.
- A Claude subscription (Pro or Max) and [Claude Code](https://claude.com/claude-code), signed in. Run `claude` once
  to sign in.
- A free Tailscale account, with the Tailscale app installed and signed in on the Mac and on each device.

## Install

1. Clone this repo and open the folder:

	```sh
	git clone https://github.com/<owner>/embodied-times.git
	cd embodied-times
	```

2. Run the setup script:

	```sh
	sh scripts/setup.sh
	```

	The first run creates `config.yaml` and prints a note about it.

3. Open `config.yaml` and replace the example under `interests:` with your own interests, in your own words.
   Claude ranks every paper against this text.
4. Run the setup script again:

	```sh
	sh scripts/setup.sh
	```

	It prints the address of your app, such as `https://my-mac.tail1234.ts.net`.

	If Tailscale asks you to enable HTTPS for your tailnet, open the link that it prints, enable HTTPS, and run the
	script again.

The script installs five launchd jobs. Run it again after you edit `config.yaml` or pull a new version. It gives the
same result each time.

| Job | When | What it does |
|---|---|---|
| `serve` | Always on | Serves the app and its API on `127.0.0.1:8791`. Tailscale Serve publishes it on your tailnet. |
| `build` | Every 2 hours | Builds the day's digest after arXiv publishes it, at midnight US Eastern on weekdays. |
| `deliver` | 08:00 | Sends the notification for the latest digest, then one for new column papers. |
| `columns` | 04:00 | Updates the conference and journal columns. |
| `topics` | 05:00 | Files new papers under topics. On Sundays it also merges and splits topics. |

All times are the Mac's local time. A job that misses its time while the Mac sleeps runs when the Mac wakes.

## Use it on your devices

Open the address from step 4 on any device that is signed in to your Tailscale account.

- **iPhone or iPad:** open the address in Safari. Tap **Share**, then **Add to Home Screen**. Open the app from the
  Home Screen, tap **Settings**, then **Turn on** under notifications. iOS sends notifications only to an app on the
  Home Screen.
- **Android:** open the address in Chrome. Tap **Install app** in the menu, then turn on notifications in
  **Settings**.
- **Mac or PC:** open the address in a browser. Turn on notifications in **Settings** if you want them.

Turn on notifications once on each device. The Mac keeps the list of devices in `state/push.json`.

In the app:

- **Add** takes a link, a DOI or a title. The Mac finds the paper, summarizes it and sends a notification when it is
  in the library. If it cannot add the paper, the notification says why.
- **Unread**, **Read**, **Deep-read** and the star save to the Mac, so every device shows the same tags.
- The chat box under each paper asks Claude about that paper. Pick the model and the effort level in the box.

## Configure

`config.yaml` holds every setting. The comments in [`config.example.yaml`](config.example.yaml) explain each one.
These are the ones you are most likely to change:

| Setting | Default | Effect |
|---|---|---|
| `interests` | An example | The text that Claude ranks every paper against. |
| `boost_keywords` | A short list | A paper that mentions one of these words gets 1 extra point. |
| `arxiv.categories` | `cs.RO`, `cs.LG`, `cs.CV`, `cs.CL` | The arXiv categories to read. `cs.LG` and `cs.CV` are the largest. |
| `ranking.model` | `sonnet` | The model that rates every paper. `opus` ranks a little better and uses more of your plan. |
| `ranking.top_n` | `30` | How many papers get a summary each day. |
| `summary.model` | `opus` | The model that writes the summaries. |
| `push.enabled` | `true` | Send notifications. |
| `email.enabled` | `false` | Also send the digest by email. Put the Gmail settings in `.env`. |
| `concurrency` | `3` | How many `claude` processes run at the same time. |

A full day takes about 35 rating calls and 31 summary calls, about 3 minutes. These calls count against your plan's
usage limits. If a job reaches a limit, it stops and keeps its work. The next run continues from there.

## Run a job by hand

```sh
sh scripts/run-local.sh build                         # build today's digest if arXiv has published it
.venv/bin/python run.py --limit 80 --no-deliver       # a quick test: rate only 80 papers, send nothing
.venv/bin/python run.py --deliver                     # send the latest digest again
.venv/bin/python run.py --resummarize                 # rewrite the latest day's summaries
.venv/bin/python run.py --add https://arxiv.org/abs/2612.10741   # add a paper to the library
.venv/bin/python run.py --columns --backfill          # fill the columns with every edition since 2025 (many calls)
.venv/bin/python run.py --columns-mark-delivered      # after a backfill: send no notification for those papers
.venv/bin/python run.py --topics --consolidate        # the Sunday topics pass
```

Each job writes its log to `logs/<job>.log`.

## Where your data is

Everything that is yours is in this folder, and git ignores it:

| Path | What it holds |
|---|---|
| `config.yaml` | Your settings and interests. |
| `.env` | `SITE_URL`, and the email settings if you use email. |
| `docs/data/` | The digests, the library, your tags, the columns and the topics. The app reads these files. |
| `state/` | The push key pair (`vapid.pem`), the subscribed devices (`push.json`), and the state of the columns and topics jobs. |
| `logs/` | The job logs. |

Back up this folder to keep your data. Time Machine includes it. To move to a new Mac, copy the folder and run
`sh scripts/setup.sh` there.

The app accepts a request only from the Mac itself or from a device on your tailnet. It refuses a request from any
other web page.

## Remove it

```sh
sh scripts/setup.sh --uninstall
```

This command removes the launchd jobs and the Tailscale address. It keeps your data. To remove the data too, delete
the folder.

## Troubleshooting

- **The address does not open.** Check that Tailscale is on, on both the Mac and the device. Check that the Mac is
  awake. Then run `curl http://127.0.0.1:8791/api/health` on the Mac, and look in `logs/serve.log`.
- **No digest today.** arXiv publishes nothing on weekends and US holidays. Otherwise look in `logs/build.log`. A
  usage limit shows there as a clear message.
- **No notifications on iPhone.** Open the app from the Home Screen icon, not from Safari, and turn notifications on
  in **Settings**. If you ran setup on a new Mac, turn them on again: each Mac has its own push key.
- **The chat or Add does nothing.** The Mac must be awake. The app shows saved pages while the Mac sleeps, but only
  the Mac can run Claude.

## License

[MIT](LICENSE)
