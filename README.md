# Cloud Desk

**One local page for every coding agent you run.** Claude Code in four terminals, Codex on two repos, an Antigravity window: Cloud Desk opens on the agents that are waiting for you, then shows what the others are doing, where you left each project and what to do next, what got committed, and what it all cost.

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-38bdf8.svg)](server.py)
[![Python >= 3.9](https://img.shields.io/badge/python-%3E%3D3.9-brightgreen.svg)](server.py)
[![English / 中文](https://img.shields.io/badge/docs-中文-orange.svg)](README_CN.md)

> **100% local · read-only · Python standard library only · one HTML file**

<p align="center"><img src="assets/demo.gif" alt="Cloud Desk in 26 seconds (demo data): the home page with two agents waiting, a session's step list, three agents working, project cards with next steps, the week timeline and the cost page" width="900"><br><sub>Demo data, recorded with <a href="https://github.com/glassboxlab/demo-director">demo-director</a> from <a href="assets/demo.script.json"><code>assets/demo.script.json</code></a></sub></p>

## Why

When you run many agents across many projects, the work is scattered over hundreds of transcript files in `~/.claude`, `~/.codex` and `~/.gemini`, plus git logs and notes in each repo. Cloud Desk reads all of it in place and answers the questions you actually have:

- Which agents are running right now, and which are waiting for me?
- What did they do today and this week, per project?
- Where did I leave each project, and what is the next step?
- How many tokens, and roughly how many dollars, went where?

## Quick Start (30 seconds)

```bash
git clone https://github.com/glassboxlab/cloud-desk.git
cd cloud-desk

python3 server.py --demo     # made-up projects and sessions, nothing read from your machine
python3 server.py            # your own Claude Code / Codex / Antigravity sessions
```

Or, with Node installed, skip the clone:

```bash
npx @glassboxlab/cloud-desk --demo
npx @glassboxlab/cloud-desk
```

(The npm package runs the same Python server and keeps its to-dos and `config.json` in `~/.cloud-desk`.)

The page opens in your browser at <http://127.0.0.1:7788>. No install step, no `pip`, no build. Python 3.9 or newer. If no agent session is found yet, the page shows which folders it read and how to point it at yours.

Options: `--port 8000`, `--no-open` (do not open the browser). If port 7788 is taken, the next free one is used and printed. Your projects are found under `~/code` by default; see [Configuration](#configuration).

### Reading the page

<p align="center"><img src="assets/screenshot-home.png" alt="Cloud Desk home page (demo data): a headline saying two agents are waiting, the two waiting sessions with what each one asks, three working sessions with progress, today's to-dos and project cards with next steps" width="900"></p>

Every running session has one of three states, and the page is sorted by them:

| State | Meaning |
| :--- | :--- |
| **Needs you** | Stopped on a permission prompt. It cannot continue until you approve or deny; the card shows the command it wants to run. |
| **Your turn** | Finished its turn and is waiting for your reply; the card shows what it said and the question it asked. |
| **Working** | Running a task right now; the row shows the current step and plan progress. A session that ended its turn but left commands running in the background stays here too, until they finish. |

The browser tab shows the number waiting, as in `(2) Cloud Desk`. Click the bell and you also get a desktop notification the moment an agent starts waiting. Click any session for its step list and a **Copy resume command** button (`claude --resume <id>` or `codex resume <id>` in the right folder).

## Features

| Page | What it shows |
| :--- | :--- |
| **Home** | A one-line answer to "does anything need me?", the sessions waiting for you with what each asks, the sessions at work with their current step, today's agent time, commits and spend, today's to-dos, a **recap** of today or yesterday (worked on, shipped, done, due) that copies as Markdown for a standup, and one card per project: latest session, the **next steps** from its newest handoff note (or its latest commits), a 14-day activity sparkline, sessions, spend, branch and uncommitted files. Filter by name, sort by recent, spend or name. Click a card for the project's notes, commits and every session. |
| **Live** | Every running session as a card: what you asked, the current step, plan progress, what it said and what it asks. Checked every 5 s, on every page. |
| **To-dos** | A plain list with Today / This week / Later, project labels and due dates. Add, edit in place, move, check off. Agent sessions that finished in the last day are added to **Done** by themselves, once each. |
| **Timeline** | A weekly summary (agent time per day, where the time went, what got finished) and a day view: an hour strip by project and one feed of sessions, commits, notes and done to-dos. |
| **Usage** | Tokens and estimated cost by day, project, model and tool, for 7 / 30 / 90 days. |
| **Search** | One box over session titles and prompts, handoff notes and to-dos. Press `/` to focus it, arrow keys and Enter to open a result. |

Plus a session panel with the full step list of a Claude Code session (asks, replies, tool calls, failed steps), a help panel (`?`) that explains the page, dark and light themes, a layout that works on a phone, and a `--demo` mode for screenshots.

### Keyboard

| Key | Does |
| :--- | :--- |
| `1` – `5` | Home, Live, To-dos, Timeline, Usage |
| `/` | Search (`↑` `↓` `Enter` to pick a result) |
| `←` `→` | Previous / next day on the Timeline |
| `n` | New to-do |
| `r` | Refresh |
| `t` | Light / dark theme |
| `Esc` | Close the panel or search |
| `?` | Help and these shortcuts |

<p align="center">
  <img src="assets/screenshot-live.png" alt="Live view (demo data, dark theme): five running agents with status, what was asked, current step, plan progress and the question one of them asks" width="440">
  <img src="assets/screenshot-timeline.png" alt="Timeline view (demo data): week summary and a day feed of sessions, commits and notes" width="440">
</p>
<p align="center"><img src="assets/screenshot-usage.png" alt="Usage view (demo data, dark theme): estimated cost per day, by project and by model" width="720"></p>

### Handoff notes

If your agents keep notes in each project's `md-files/` folder (for example `md-files/2026-05-04-rate-limits.md`), the newest one shows on the project card. Its next steps are the bullets under a heading such as *Next steps*, *Open*, *To-do* or *Remaining*, any unchecked `- [ ]` box, and `next:` lines of a terse log. A line in your agent instructions like *"end each session with a dated note in md-files/ that has a Next steps section"* is enough.

### Costs

Costs are **estimates at public API list prices** from [`prices.json`](prices.json) (longest model-id prefix wins). They are useful for comparing projects and days; a subscription plan is billed differently. Models without a price count as $0 and are listed on the Usage page so you can add them.

What is counted:

- **Every billed reply once.** A Claude Code reply split over several log lines is counted once; history that Claude Code copies into a new transcript (a fork, a resumed session, a moved folder) is counted only in the transcript it came from.
- **Subagents.** Claude Code writes each subagent's work to its own file (`<session>/subagents/*.jsonl`); its tokens are added to the session that started it. A Codex subagent thread (one with a `parent_thread_id`) is handled the same way and is not listed as a session of its own.
- **Cache writes by lifetime.** 5-minute cache writes use the price list's cache-write rate; 1-hour writes cost 2x input, Anthropic's rule, unless a fifth price is given.
- **Fast mode** turns (`speed: "fast"`) cost 2x and show as `model (fast)`.
- **Codex** reports cumulative totals; Cloud Desk counts their growth, and cached input as cache reads.
- **Antigravity** lines without a model are priced as the session's model, or else the model chosen in Antigravity's settings (`agyModel` in the config to override); the Usage page says when this happened.
- Router ids such as `anthropic/claude-opus-5.5` are merged with `claude-opus-5-5`.

## Privacy

- **Everything stays on your machine.** No network calls, no telemetry, no API keys, no LLM calls. Desktop notifications are off until you click the bell, and are raised by your own browser.
- **Read-only** on `~/.claude`, `~/.codex`, `~/.gemini` and your project folders (it runs `git log` / `git status`, never a git command that writes).
- Its own state (to-dos, a scan cache) lives in `./data/`, which is git-ignored.
- The server binds `127.0.0.1` only and refuses requests whose `Host` header is not `localhost` / `127.0.0.1` (blocks DNS-rebinding pages). Writes also require a JSON body and a same-origin `Origin`, so another website cannot change your to-dos.
- Notes are served only from `md-files/` folders under your project roots.

## Configuration

Defaults work for most setups. Override with environment variables or `data/config.json` (copy [`config.example.json`](config.example.json)):

| Setting | Env var | Default |
| :--- | :--- | :--- |
| Project roots | `CLOUD_DESK_ROOTS` (`:`-separated) | `~/code` |
| Port | `CLOUD_DESK_PORT` | `7788` |
| Data folder | `CLOUD_DESK_DATA` | `./data` |
| Claude Code / Codex / Gemini folders | `CLOUD_DESK_CLAUDE`, `CLOUD_DESK_CODEX`, `CLOUD_DESK_GEMINI` | `~/.claude`, `~/.codex`, `~/.gemini` |
| Folders holding several projects (group one level deeper) | `containers` in config.json | none |
| Notes folder name | `notesDir` | `md-files` |
| Turn finished sessions into done to-dos | `autoDoneTodos` | `true` |
| Ignore sessions whose folder contains | `ignore` | none |
| Model for Antigravity turns that name none | `agyModel` | the model in Antigravity's settings |

A session belongs to the first-level folder under a root it ran in: `~/code/api-gateway/src` is project `api-gateway` (with nested roots, the deepest one wins). Sessions in the home folder go to `home`, in temp folders to `scratch`, which is hidden on the Home page until you tick "show quiet" (its sessions still count in Usage and Timeline).

## How it works

```
server.py              HTTP server (stdlib), routes, Host/Origin checks
index.html             the whole UI, vanilla JS + CSS
clouddesk/sources.py   resumable transcript parsers for Claude Code, Codex and Antigravity; running-session detection
clouddesk/desk.py      projects, live, usage, timeline, search, done-sync
clouddesk/gitnotes.py  git state, commits per day, md-files notes and next steps
clouddesk/store.py     the to-do list (data/todos.json)
clouddesk/demo.py      the --demo data set
```

Transcripts are parsed once; the scanner keeps each file's byte offset and parser state in `data/scan-cache.json`, so when a transcript grows only the new lines are read, and a restart does not re-read anything. If a file was rewritten rather than appended to, it is read again from the start. A line in an unexpected format is skipped, not fatal. Measured on one laptop with about 3.5 GB of transcripts (about 2,400 sessions): the first scan takes about 6 s, a restart about 0.1 s, and a refresh with nothing new about 20 ms. Running Claude Code sessions are found from `~/.claude/sessions/<pid>.json` and a live pid; Codex and Antigravity sessions count as running while they are mid-task and recently active.

## Tests

```bash
python3 -m unittest discover -s tests
```

The screenshots and the GIF in `assets/` come from demo mode with a pinned clock: `CLOUD_DESK_DEMO_NOW=2026-12-12T16:20 python3 server.py --demo --no-open`.

Fixture transcripts cover prompt counting, per-message usage de-duplication, subagent and copied-history accounting, cache-write lifetimes, Codex cumulative token counters, Antigravity model fill-in, incremental parsing (resuming at every cut point of a transcript gives the same result as a full read), odd and malformed log lines, project grouping, cost, notes, the to-do API, the Host/Origin checks, the demo's running sessions and the port fallback at startup. (42 tests.)

## License

MIT © GlassBox Lab Contributors. Built alongside **`agent-roster`** and **`context-xray`**.
