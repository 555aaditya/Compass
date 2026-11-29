# Setup

## Requirements
Python 3.11+, Node 20+. Optional: a LaTeX distribution (`latexmk`/`pdflatex`/`xelatex`) and `pdftotext` (poppler).
Without LaTeX, everything works except PDF compilation; `finalize` reports "No LaTeX compiler found".
On macOS: `brew install --cask basictex` (then `sudo tlmgr install latexmk preprint enumitem titlesec marvosym fancyhdr`) and `brew install poppler`.

## Install
```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
cd frontend && npm install && npm run build && cd ..
cp .env.example .env            # then edit
python scripts/import_master.py ~/Documents/GitHub/Quant-Journal/V2.0/10-Resume-Wiki/main.tex
```
`git pull` Quant-Journal before syncing; the wiki is read from `WIKI_PATH`.

## Run
```bash
cd backend && ../.venv/bin/uvicorn app.main:app --port 8000     # API + built dashboard at http://localhost:8000
cd frontend && npm run dev                                       # dev UI at :5173 with API proxy
python scripts/resume.py sync | scan | jobs
```
The scheduler (scan every `JOB_SCAN_INTERVAL_HOURS`, wiki sync every `WIKI_SYNC_INTERVAL_HOURS`) starts with the API.
Set `SCHEDULER_ENABLED=false` to run manually, or run `python scripts/resume.py scan` from cron / GitHub Actions.

## Tailoring a resume for one job (Claude Code session)
1. Dashboard job page -> **Generate resume** (or `python scripts/resume.py prepare <job_id>`).
2. In Claude Code, open the printed folder and ask: "Follow TAILOR.md and tailor resume.tex".
3. `python scripts/resume.py finalize <job_id>` -> read `ats_report.md` and `changes.md`.
4. Approve in the Resume Center (or `approve <job_id>`); `--force` only for claims you can personally stand behind.

## Tuning matching (no code)
| File | What |
|---|---|
| `config/preferences.yml` | Max/min years of experience, skills you have (`declared`, matching only), `target` skills, `avoid` skills, freshness, alert threshold, internships, jobs per company. Dashboard Settings overrides it key by key |
| `config/skills.yml` | Extra skill names and regex patterns the matcher should recognise in postings |
| `Quant-Journal/.../skills.md` | Your evidenced skills (the source of truth for resumes) |

Experience is read per sentence: the strictest *required* figure wins, preferred figures never reject, and each job shows
how it was decided (`stated`, `fresher`, `level` from the title, `inferred` from a requirements list with no years, `unknown`).

## Credentials (all optional)
| Integration | How |
|---|---|
| Telegram | @BotFather -> token; message the bot; chat id from `https://api.telegram.org/bot<token>/getUpdates` |
| Email | SMTP host/port, address, app password (Gmail: app password) |
| WhatsApp | Official Cloud API only; `WHATSAPP_ENABLED=true` plus token, phone number id, recipient. Pricing and template rules apply |
| GitHub token | Not needed for the local wiki |

## Tests
`cd backend && ../.venv/bin/python -m pytest` and `cd frontend && npx vitest run`.

## Quotas and limits
All job sources are free public JSON APIs (Greenhouse, Lever, Ashby) with no key; the scan makes one request per
company, with retry and backoff. Telegram is free. Gmail SMTP is free within Google's daily limits. Services may change
terms; nothing here requires a paid plan. Deployment: a small VPS or your laptop with the scheduler; a GitHub Actions
cron running `scripts/resume.py scan` also works but needs the database persisted (artifact or repo branch).

## Finding more companies
`python3 scripts/resume.py discover` tries every Y Combinator company that hires remotely or in India, plus the names in
`config/company_names.txt` (add your own, `Name` or `Name|https://website`), as board names on Greenhouse, Lever and Ashby.
Boards with at least one India or remote-friendly posting are written to `config/boards.json` and scanned from then on.
It takes about 10 minutes because it is throttled. Re-run it whenever you add names.

## Workday companies
Workday rate-limits, so those boards are scanned slowly and incrementally: one request at a time with a pause
(`WORKDAY_PAUSE_SECONDS`, default 10), at most `WORKDAY_MAX_DETAILS` (default 40) job-detail requests per company per
scan, `WORKDAY_TOTAL_MINUTES` (default 30; 70 in Actions) shared between all Workday companies, and jobs already stored or already judged are not requested again. If Workday answers HTTP 429 the scan stops for
that company and the next scan continues, so the first few scans fill in gradually and later ones are quick. Add a
company in Settings with source `workday` and token `host|tenant|site`
(from its careers URL `https://<tenant>.wd5.myworkdayjobs.com/<site>`).
