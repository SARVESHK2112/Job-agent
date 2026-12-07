# Job Agent

A daily robot for your job search. Each run it:

1. **Searches** LinkedIn and Naukri for your keywords and locations (e.g. "Operations Manager" in Pune and Remote, posted in the last 24 hours).
2. **Scores** every job from 0 to 100 against your must-have and nice-to-have keywords, your excluded words and your experience. Only jobs above `min_score_to_apply` move forward.
3. **Applies** automatically, using LinkedIn Easy Apply and Naukri Apply (including Naukri's chatbot questions). Form questions are answered from your `answers` rules.
4. **E-mails HR** when a posting contains an HR/careers e-mail address, with your CV attached.
5. **Follows up** after 5 days, at most twice. It stops automatically as soon as anyone from that company replies to your inbox.
6. **Asks for referrals** on LinkedIn:
   - 1st-degree connections at the company get a polite referral request straight away.
   - The job poster and HR/recruiters you're not connected to get a connection request with a short note.
   - On later runs, anyone who has **accepted** your request gets the referral message.
7. **Logs everything** in one tracker, `data/Job_Tracker.xlsx`, with four sheets: Tracker, Referral Contacts, Activity Log and Unanswered Questions.

---

## Setup (once, about 10 minutes)

```bash
# 1. Install (Python 3.10+)
cd job-agent
python -m venv .venv
.venv\Scripts\activate            # Windows   (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
playwright install chromium

# 2. Configure
copy config.example.yaml config.yaml      # Mac/Linux: cp
#    edit config.yaml: profile, CTC, keywords, scoring words, answers
#    put your CV in resume/ and set resume_path

# 3. Gmail app password (or save it later in the dashboard's Control centre) (for HR e-mails + follow-ups)
#    Google Account → Security → 2-Step Verification → App passwords → create one
setx JOB_AGENT_EMAIL_PASSWORD "abcd efgh ijkl mnop"     # Windows (reopen the terminal afterwards)
#    Mac/Linux: export JOB_AGENT_EMAIL_PASSWORD="abcd efgh ijkl mnop"

# 4. Log in once (a browser opens; sign in to LinkedIn and Naukri, including OTP)
python main.py login
```

Your logins are saved in `.browser-profile/`. No passwords are stored in the code or the config.

## The dashboard (recommended)

Double-click **start_dashboard.bat**, or run `python ui.py`. Your browser opens at http://127.0.0.1:8765. Keep the black window open while you use it.

| Page | What you do there |
|---|---|
| **Dashboard** | Totals, a 14-day chart, today's activity against your limits, recent activity and a setup checklist |
| **Jobs** | Every job with its score and status. Click a job to read the description, see why it scored as it did, change its status (Interview, Offer, Rejected…), add notes, or press **Apply now** |
| **Referrals** | Everyone contacted on LinkedIn, and whether they're pending or have been asked |
| **Form answers** | Questions the agent couldn't answer. Type the answer once and stuck jobs are re-queued automatically. You can also edit every answer rule here |
| **Activity log** | Every action, filterable |
| **Control centre** | Run buttons (with a Dry run tick-box), live output, Stop, the daily schedule, the LinkedIn/Naukri login, and your Gmail app password with a test e-mail button |
| **Settings** | Profile, keywords, scoring, limits, templates: everything in config.yaml, as a form |

## First run: always do a dry run

```bash
python main.py run --dry-run
```

A dry run searches, scores and fills the forms up to the Submit button, then discards them. Nothing is sent. Afterwards, open `data/Job_Tracker.xlsx`:

- **Tracker**: check whether the scores make sense. If they don't, adjust the `scoring` words.
- **Unanswered Questions**: add an `answers.rules` entry for each question listed here. The agent gets better every day as you do this.

When you're happy with the results:

```bash
python main.py run
```

## Daily automation

**Windows:** edit the folder path in `run_daily.bat`. Then open Task Scheduler → Create Basic Task → Daily, at around 10:00 → Start a program → choose `run_daily.bat`. The computer must be on and awake at that time.

**Mac/Linux (cron):** add this line with `crontab -e`:
```
0 10 * * * cd /path/to/job-agent && .venv/bin/python main.py run >> data/run.log 2>&1
```

## Commands

| Command | What it does |
|---|---|
| `python main.py run` | Full pipeline: search → apply → referrals → HR e-mails → follow-ups → tracker |
| `python main.py search` | Only find and score new jobs |
| `python main.py apply` | Only apply to shortlisted jobs |
| `python main.py referrals` | Only the LinkedIn referral steps |
| `python main.py email` / `followup` | Only the HR e-mails / follow-ups |
| `python main.py report` | Rebuild the Excel tracker and print a summary |
| `python main.py mark linkedin:4012345678 interview "Call on Tue"` | Update a job yourself (interview / rejected / offer) |
| add `--dry-run` | Do everything except submitting or sending |

## Job statuses

`shortlisted` → `applied` · `needs_manual` (a form question it couldn't answer; open the link and apply yourself) · `external` (the job is applied for on the company's own site; it still gets the HR e-mail if one was found) · `skipped` (low score) · `failed` · and the statuses you set yourself with `mark`: `interview`, `rejected`, `offer`.

## Safety rules built in

- **Daily caps** on applications, connection requests, messages and e-mails, plus random pauses between actions. LinkedIn restricts accounts that send too much activity, so keep the caps modest.
- **Never submits a form with an unanswered question.** The job goes to `needs_manual` and the question is logged for you instead.
- **E-mails only addresses written in the job post.** It never guesses addresses.
- **Follow-ups stop** after `max_followups` messages, or as soon as a reply arrives.
- **One referral attempt per company**, even if you apply to several roles there.
- It runs in a visible browser by default, because LinkedIn is much more suspicious of headless browsers.

## Good to know

- LinkedIn's user agreement does not allow automated tools, so there is some risk to the account. The caps above keep activity close to normal human levels, but the risk is never zero.
- Job sites change their page layouts from time to time. If a step suddenly starts failing, the CSS selectors in `jobagent/sources/linkedin.py` or `naukri.py` will need updating. The Activity Log sheet shows which step failed.
- Free LinkedIn accounts get only a few connection notes per month. After that, the agent sends connection requests without a note, and the referral message goes out once the request is accepted.

## Referral-first pipeline (LinkedIn)

Each daily run (`python main.py run`):

1. Searches LinkedIn and scores jobs against your profile (`scoring` in config.yaml).
2. For each shortlisted job: if you have a **1st-degree connection** at the company, it sends them
   `templates.referral_message` and holds the application. With no connection, it applies directly (Easy Apply).
3. Jobs waiting on a referral are checked every run:
   - they replied → status `referral_replied` (your move)
   - no reply after `referrals.followup_after_days` → one follow-up (`templates.referral_followup`)
   - still no reply after `referrals.apply_after_followup_days` → applies directly
   - the opening closed → dropped

Form questions are answered from `answers.rules` first; anything else is answered by OpenAI from
`resume/resume_text.txt` (set the key in the dashboard's Control centre). A form is never submitted
with an unanswered question; the job goes to **Needs you** instead.

The dashboard's **Pipeline** page shows every job's stage, the people contacted, their replies and the next step.

### Daily schedule on macOS

`scripts/scheduled_run.py` is run every 30 minutes by a LaunchAgent and starts the daily run once a day,
at/after the time set on the dashboard (it runs inside the dashboard when that is open). Example plist:
`~/Library/LaunchAgents/com.jobagent.daily.plist` → ProgramArguments `[.venv/bin/python, scripts/scheduled_run.py]`,
`StartInterval 1800`, `WorkingDirectory` = this folder. Load it with `launchctl load <plist>`.
