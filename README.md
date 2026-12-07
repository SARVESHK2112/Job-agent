# Job Agent

A job-search assistant that runs on your own computer once a day. It finds jobs on LinkedIn, asks people you know at each company for a referral, follows up, applies with Easy Apply when nobody replies, and tracks every step on a local dashboard.

- **Referral first.** If you have a 1st-degree connection at the company, it messages them before applying.
- **Applies for you.** LinkedIn Easy Apply forms are filled from your saved answers, then by AI using your resume for anything else.
- **Follows up by itself.** One follow-up after a day of silence, then it applies directly. Closed openings are dropped.
- **Tracks everything.** A Pipeline page shows each job's stage, the people contacted, their replies and the next step. An Excel tracker is rebuilt after every run.
- **Stays on your machine.** Your config, keys, resume, LinkedIn session and tracker never leave your computer. They are all git-ignored.

> LinkedIn's user agreement doesn't allow automated tools, so there is some risk to the account. Daily caps and random pauses keep activity near human levels, but the risk is never zero.

---

## How a daily run works

```mermaid
flowchart LR
    A([Daily run<br/>after 10:00]) --> B[Search LinkedIn<br/>titles × cities]
    B --> C[Score vs your profile]
    C -- below min score --> S([Skipped])
    C -- shortlisted --> F{1st-degree connection<br/>at the company?}
    F -- yes --> R[Send referral message<br/>up to 2 people]
    R --> W([Wait for reply<br/>see next diagram])
    F -- no --> E[Easy Apply]
    E --> AP([Applied])
    E --> NM([Needs you<br/>unanswered question])
    E --> EX([Company site<br/>no Easy Apply])
    AP --> H[Connection request<br/>to poster / HR]
```

The only real fork is whether you know someone at the company. With a connection, the application waits for the referral. Without one, it applies the same day.

## A referral, day by day

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Asked: referral message sent (day 0)
    Asked --> Replied: they replied
    Asked --> Closed: opening closed
    Asked --> FollowedUp: no reply after 1 day
    FollowedUp --> Replied: they replied
    FollowedUp --> Closed: opening closed
    FollowedUp --> Applied: still no reply after 1 more day
    Replied --> [*]: your move (reply, share CV)
    Closed --> [*]: dropped, no more messages
    Applied --> [*]
```

Each daily check opens the job page to see whether it's still open, and opens the chat with every person you asked to see whether they answered after your message. A second job at the same company joins the same conversation, so nobody gets messaged twice. Once someone replies, the agent stops and leaves the next step to you.

## How form questions are answered

```mermaid
flowchart LR
    Q[Form question] --> R1{Saved rule?<br/>answers.rules}
    R1 -- yes --> F[Fill it]
    R1 -- no --> AI{AI knows it<br/>from your resume?}
    AI -- yes --> F
    AI -- "no (UNKNOWN)" --> N([Needs you<br/>form not submitted])
    F --> NX{More steps?}
    NX -- yes --> Q
    NX -- no --> SUB([Submit<br/>or stop here in a dry run])
```

- **Salary** questions use your CTC from `profile`. With `current_ctc_lpa: "20"`, an "in LPA" question gets `20` and a question without a unit gets rupees (`2000000`). The *current* or *expected* figure is chosen from the wording.
- **AI answers** come only from `resume/resume_text.txt`. The AI answers "No" or `0` for skills you don't have, and declines personal data it doesn't know, such as ID numbers or date of birth. Every AI answer is cached in `data/ai_answers.json`, so a question is never paid for twice.
- **One unanswered question stops the form.** The job moves to *Needs you* with that question listed, and the question appears on the dashboard's *Form answers* page so you can answer it once for every future form.

## What's inside

```mermaid
flowchart TB
    subgraph Local["Your computer"]
        UI["ui.py + ui/index.html<br/>dashboard :8765"] -- "starts runs" --> M["main.py<br/>run / search / pipeline / apply"]
        L["launchd → scripts/scheduled_run.py<br/>every 30 min, once a day"] --> M
        M --> P["jobagent/pipeline.py<br/>referral-first state machine"]
        P --> LI["jobagent/sources/linkedin.py<br/>search · job page · Easy Apply · people · chat"]
        LI --> AN["jobagent/answers.py<br/>rules → AI"]
        AN --> AI["jobagent/ai.py<br/>OpenAI, resume as facts"]
        M --> EM["jobagent/emailer.py<br/>HR e-mails + follow-ups"]
        P & LI & EM --> DB[("data/jobs.db<br/>jobs · contacts · events")]
        DB --> UI
        DB --> X["data/Job_Tracker.xlsx"]
    end
    LI <--> LK(("LinkedIn<br/>(your saved session)"))
    AI <--> OA(("OpenAI API"))
    EM <--> GM(("Gmail"))
```

| File | What it does |
|---|---|
| `main.py` | Command line: `run`, `search`, `pipeline`, `apply`, `referrals`, `email`, `followup`, `report`, `login`, `check-login`, `mark` |
| `jobagent/pipeline.py` | Referral-first logic: who to message, follow-ups, when to apply, closed openings |
| `jobagent/sources/linkedin.py` | Everything that touches LinkedIn pages |
| `jobagent/answers.py`, `jobagent/ai.py` | Form answers: saved rules first, then AI from your resume |
| `jobagent/scoring.py` | 0–100 score from must-have / nice-to-have keywords, excluded words and experience |
| `jobagent/referrals.py` | Connection requests to job posters and HR, and the referral message once they accept |
| `jobagent/emailer.py` | E-mails to HR addresses written in job posts, and e-mail follow-ups |
| `jobagent/db.py` | SQLite tracker and the Excel export |
| `ui.py`, `ui/index.html` | The local dashboard |
| `scripts/scheduled_run.py` | Daily scheduler run by macOS launchd |

---

## Setup (about 10 minutes)

```bash
# 1. Install (Python 3.10+)
git clone git@github.com:SARVESHK2112/Job-agent.git job-agent && cd job-agent
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

# 2. Configure
cp config.example.yaml config.yaml        # then edit: profile, CTC, keywords, templates
cp /path/to/your/CV.pdf resume/           # set profile.resume_path to it
# write resume/resume_text.txt: your resume as plain text (the AI's only source of facts)

# 3. Start the dashboard
python ui.py                              # opens http://127.0.0.1:8765
```

Then, on the dashboard's **Control centre**:

1. **Connect LinkedIn.** A browser opens. Log in (OTP included) and close it. The button turns green once you're connected.
2. **OpenAI API key.** Paste it under *OpenAI API key*. It's used only for questions your rules don't cover.
3. **Gmail app password** (optional, for HR e-mails): Google Account → Security → 2-Step Verification → App passwords.

Keys are saved in `.secrets.json` on your computer only.

## First run: dry run

Tick **Dry run** and press **Full daily run**, or run:

```bash
python main.py run --dry-run
```

A dry run does everything except send. It finds jobs, picks the people it would message (listed as *Planned* on the Pipeline page), and fills each Easy Apply form up to the Submit button before discarding it. Check the Pipeline page and the *Form answers* page. When you're happy, untick **Dry run** to run it for real, and untick **as dry run** under *Daily schedule* so the daily run is live too.

## Daily schedule

- **macOS:** copy `scripts/com.jobagent.daily.plist.example` to `~/Library/LaunchAgents/com.jobagent.daily.plist`, replace `/PATH/TO/job-agent`, and run `launchctl load` on it. It checks every 30 minutes and starts one run a day, at or after the time set on the dashboard. If the Mac was asleep, it runs when it wakes. When the dashboard is open, the run happens there so you can watch it live.
- **Windows:** point Task Scheduler at `run_daily.bat`.
- **Without either:** the dashboard has its own scheduler that runs while it's open.

## Configuration (`config.yaml`)

| Section | Key settings |
|---|---|
| `profile` | name, contact details, `resume_path`, `total_experience_years`, `current_ctc_lpa`, `expected_ctc_lpa`, `notice_period_days` |
| `search` | `keywords`, `locations`, `posted_within_days`, `max_jobs_per_query`, `linkedin_easy_apply_only` |
| `scoring` | `must_have`, `nice_to_have`, `exclude_keywords`, `title_exclude`, `min_score_to_apply` |
| `referrals` | `referral_first`, `max_people_per_company`, `followup_after_days`, `apply_after_followup_days` |
| `templates` | `referral_message`, `referral_followup`, `connection_note`, HR e-mail and follow-up texts. Placeholders: `{first_name}` `{title}` `{company}` `{url}` `{my_name}` `{years}` |
| `answers` | `rules`: "question contains → answer" pairs, checked before the AI |
| `ai` | `enabled`, `model` (default `gpt-5-mini`), `resume_text_path` |
| `limits` | per-day caps on applications, messages, connection requests and e-mails, plus random delays |
| `schedule` | `enabled`, `time`, `dry_run` |

Each `must_have` / `nice_to_have` entry is one word or phrase matched on word boundaries. Search-style syntax such as `"SDE II" OR "SDE 2"` is matched literally as one phrase, so list alternatives as separate entries.

## Job statuses

| Status | Meaning |
|---|---|
| `shortlisted` | Scored above the minimum; handled on the next run |
| `referral_asked` | Referral message sent; follow-up due after `followup_after_days` |
| `referral_followed_up` | Follow-up sent; applies directly after `apply_after_followup_days` |
| `referral_replied` | Someone replied. Your move |
| `applied` | Submitted (directly, or after no reply) |
| `needs_manual` | A form question couldn't be answered. Finish it yourself |
| `external` | No Easy Apply; apply on the company site |
| `closed` | The opening closed and was dropped |
| `skipped` · `failed` | Low score · something broke (see the Activity log) |
| `interview` · `offer` · `rejected` | Set by you on the dashboard |

## Safety rules

- **Daily caps:** by default 25 applications, 20 messages (referrals and follow-ups together) and 15 connection requests, with random pauses between actions.
- **Never submits a form with an unanswered question.**
- **Never messages the same person twice for one company.** One follow-up at most.
- **Stops once someone replies.** The agent never applies on its own after a reply.
- **E-mails only addresses written in the job post.** It never guesses addresses.
- **Visible browser by default.** LinkedIn is more suspicious of headless browsers.

## When LinkedIn changes its pages

LinkedIn changes its layout from time to time. If a step starts failing, the Activity log shows which one. The page logic lives in `jobagent/sources/linkedin.py`:

- **Job cards** are read from `componentkey="job-card-component-ref-<id>"`, with the older `data-job-id` as a fallback.
- **Job pages** take the title and company from the page title (`Title | Company | LinkedIn`).
- **Easy Apply forms** are read generically: each field's label, type and options. Questions come from `aria-label`, so the scrambled class names don't matter.
- **The "Job search safety reminder"** interstitial is clicked through.
