# Cloud Desk

**One local page for every coding agent you run.** Claude Code in four terminals, Codex on two repos, an Antigravity window: Cloud Desk shows which projects they touched, which ones are running now and what each is doing, what got committed, what the handoff notes say to do next, and what it all cost.

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-38bdf8.svg)](server.py)
[![Python >= 3.9](https://img.shields.io/badge/python-%3E%3D3.9-brightgreen.svg)](server.py)
[![English / 中文](https://img.shields.io/badge/docs-中文-orange.svg)](README_CN.md)

> **100% local · read-only · Python standard library only · one HTML file**

<p align="center"><img src="assets/screenshot-projects.png" alt="Cloud Desk projects view (demo data): one card per project with agent sessions, spend, git state and the latest handoff note's next steps" width="900"></p>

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

Then open <http://127.0.0.1:7788>. No install step, no `pip`, no build. Python 3.9 or newer.

Options: `--port 8000`, `--open` (open the browser). Your projects are found under `~/code` by default; see [Configuration](#configuration).

## Features

| Page | What it shows |
| :--- | :--- |
| **Projects** | One card per project folder: sessions per tool (Claude Code, Codex, Antigravity), last active, prompts, estimated spend, a 14-day activity sparkline, git branch, uncommitted files and last commits, and the newest handoff note in `md-files/` with its **next steps**. Click through to every session of the project. |
| **Live** | Sessions running now, sorted by who needs you: *needs you* (waiting on a permission), *your turn* (finished, waiting for your reply, with the question it asked), *working* (current tool step and plan progress). Refreshes every 5 s. |
| **To-dos** | A plain list with Today / This week / Later, project labels and due dates. Add, edit in place, move, check off. Agent sessions that finished in the last day are added to **Done** by themselves, once each. |
| **Timeline** | A weekly summary (agent time per day, where the time went, what got finished) and a day view: an hour strip by project and one feed of sessions, commits, notes and done to-dos. |
| **Usage** | Tokens and estimated cost by day, project, model and tool, for 7 / 30 / 90 days. |
| **Search** | One box over session titles and prompts, handoff notes and to-dos. Press `/` to focus it. |

Plus a session panel with the full step list of a Claude Code session (asks, replies, tool calls, failed steps), dark and light themes, and a `--demo` mode for screenshots.

<p align="center">
  <img src="assets/screenshot-live.png" alt="Live view (demo data): running agents with status, current step, plan progress and the question each one asked" width="440">
  <img src="assets/screenshot-timeline.png" alt="Timeline view (demo data): week summary and a day feed of sessions, commits and notes" width="440">
</p>
<p align="center"><img src="assets/screenshot-usage.png" alt="Usage view (demo data, dark theme): estimated cost per day, by project and by model" width="720"></p>

### Handoff notes

If your agents keep notes in each project's `md-files/` folder (for example `md-files/2026-05-04-rate-limits.md`), the newest one shows on the project card. Its next steps are the bullets under a heading such as *Next steps*, *Open*, *To-do* or *Remaining*, any unchecked `- [ ]` box, and `next:` lines of a terse log. A line in your agent instructions like *"end each session with a dated note in md-files/ that has a Next steps section"* is enough.

### Costs

Costs are **estimates at public API list prices** from [`prices.json`](prices.json) (longest model-id prefix wins). They are useful for comparing projects and days; a subscription plan is billed differently. Models without a price count as $0 and are listed on the Usage page so you can add them.

## Privacy

- **Everything stays on your machine.** No network calls, no telemetry, no API keys, no LLM calls.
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

A session belongs to the first-level folder under a root it ran in: `~/code/api-gateway/src` is project `api-gateway`. Sessions in the home folder go to `home`, in temp folders to `scratch`, which is hidden on the Projects tab until you tick "show hidden" (its sessions still count in Usage and Timeline).

## How it works

```
server.py              HTTP server (stdlib), routes, Host/Origin checks
index.html             the whole UI, vanilla JS + CSS
clouddesk/sources.py   transcript parsers for Claude Code, Codex and Antigravity; running-session detection
clouddesk/desk.py      projects, live, usage, timeline, search, done-sync
clouddesk/gitnotes.py  git state, commits per day, md-files notes and next steps
clouddesk/store.py     the to-do list (data/todos.json)
clouddesk/demo.py      the --demo data set
```

Transcripts are parsed once and cached by size and modification time in `data/scan-cache.json`, so a restart is quick even with gigabytes of logs. Running Claude Code sessions are found from `~/.claude/sessions/<pid>.json` and a live pid; Codex and Antigravity sessions count as running while they are mid-task and recently active.

## Tests

```bash
python3 -m unittest discover -s tests
```

Fixture transcripts cover prompt counting, per-message usage de-duplication, Codex cumulative token counters, project grouping, cost, notes, the to-do API and the Host/Origin checks.

## License

MIT © GlassBox Lab Contributors. Built alongside **`agent-roster`** and **`context-xray`**.
