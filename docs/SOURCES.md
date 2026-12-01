# Sources you switch on

Compass already scans about 190 public job boards. These add LinkedIn, Naukri, Workday companies and the wider web.
Each is optional and is skipped until its credentials exist. Add every value to `.env` for local runs and as a
repository secret (Settings > Secrets and variables > Actions) for the scheduled scan. Never commit them.

## 1. Job-alert mailbox (LinkedIn, Naukri, Workday companies, Indeed, ...)

1. Create a mailbox used only for job alerts. Gmail works: turn on 2-step verification, then create an
   **app password** (Google account > Security > App passwords). IMAP is on by default.
2. Subscribe that address to alerts. Suggested searches, each with location India (or Remote) and the newest first:
   - **LinkedIn**: Jobs > search "software engineer", "backend developer", "data engineer"; filter Experience
     = Entry level + Associate, Date posted = past week; turn on the alert (daily). Repeat per search.
   - **Naukri**: create job alerts for the same keywords, experience 0-2 years.
   - **Workday companies** (NVIDIA, Adobe, Salesforce, Barclays, Citi, Amex, Walmart, Mastercard, PayPal and the
     others on the dashboard): open each careers page from the dashboard links, search, then "Create job alert".
   - Also good: Indeed, Instahyre, Wellfound, Cutshort, Glassdoor.
3. Secrets: `JOBMAIL_IMAP_HOST` (`imap.gmail.com`), `JOBMAIL_USER`, `JOBMAIL_PASSWORD` (the app password).

Compass opens the mailbox **read-only** (nothing is deleted or marked) and reads each email once. It recognises job
links from LinkedIn, Naukri, Indeed, Workday, Wellfound, Instahyre, Glassdoor, Cutshort, Greenhouse, Lever and Ashby,
and reads title, company and location from the text around each link. Alert emails rarely include the full
description, so these jobs are scored on title, company and location, and a job whose title matches your target roles
is sent to Telegram even below the score threshold: your saved search already did the filtering.
The parser was built against sample layouts, not your real emails: if a site's alerts are missed, forward one to me.

## 2. Job-search APIs

| Source | Get a key | Secrets | Notes |
|---|---|---|---|
| Adzuna | developer.adzuna.com (free) | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | India search, up to 20 requests per scan |
| Jooble | jooble.org/api/about (free, by request) | `JOOBLE_API_KEY` | up to 10 requests per scan |
| Careerjet | careerjet.co.in partners API (free affiliate id) | `CAREERJET_AFFID` | up to 10 requests per scan |
| Google for Jobs (JSearch) | rapidapi.com, subscribe to JSearch | `JSEARCH_API_KEY` | Full descriptions from LinkedIn, Naukri, Workday and company sites. Small free tier, then paid: 3 requests per scan by default. JSearch gets its data from Google search results, so its terms are its own responsibility |

The keywords searched are `search_queries` in `config/preferences.yml` (also editable in Settings).
Request budgets per scan: `ADZUNA_MAX_REQUESTS`, `JOOBLE_MAX_REQUESTS`, `CAREERJET_MAX_REQUESTS`, `JSEARCH_MAX_REQUESTS`.

These feeds' terms ask you to link back and not republish, so their jobs (and alert-email jobs) appear in Telegram and
the dashboard but are kept off the public Pages snapshot. A job found by several sources is stored once: employer names
are matched across sources ("Amazon Development Centre (India) Pvt Ltd" = "Amazon").

## The full jobs page

When the `PAGE_PASSWORD` repository secret is set, the scan publishes **every** job scoring 55+ that passes your rules,
from every source and with no per-company cap, encrypted with that password (PBKDF2-SHA256, AES-256-GCM). Open the
page, enter the password once (optionally "remember on this device").

- **Applied** checkbox and **Remove** button: saved in your browser at once.
- **Sync**: sends your marks, encrypted with the same password, to the repository's `feedback` branch. The next scan
  marks those jobs applied or not interested, so they stop being alerted, and removed jobs disappear from the page.
  Sync needs a GitHub fine-grained token (button "GitHub token"): repository access *only this repository*,
  permission *Contents: read and write*. It is stored in this browser only. Other pages on the same
  `<you>.github.io` address share that browser storage, so use a token limited to this repository.

Without `PAGE_PASSWORD` the page falls back to the open list of company-board jobs.
