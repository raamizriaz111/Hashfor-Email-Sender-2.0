# Hashfor Email Sender

Leads CSV → Hashfor audit of each website → score → matching email template + branded score picture → sent from your mailbox.

| Score | Template |
|---|---|
| below 50 | `templates/low.html` |
| 50–69 | `templates/medium.html` |
| 70 and above | `templates/high.html` |

## One-time setup

1. **Python environment** (already done on this Mac; on a new machine run):
   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   ```
2. **Your mailbox:** copy `.env.example` to `.env` and fill in the SMTP details.
   Gmail/Google Workspace needs an **App Password** (Google Account → Security → 2-Step Verification → App passwords).
3. **Your details:** edit `config.yaml`: sender name and email, company postal address, daily limit.
4. **Your message:** edit `templates/low.html`, `medium.html` and `high.html`. The first line is the subject, then `---`,
   then the message. `templates/_layout.html` is the shared branded frame (header, colours, footer) around every email.

## The app (easiest way)

```bash
.venv/bin/python server.py
```

It opens **http://127.0.0.1:8787** in your browser (it runs only on this computer; stop it with Ctrl+C in the terminal).

| Page | What you do there |
|---|---|
| **Dashboard** | Emails sent today vs. your daily limit, average score, template mix, setup checklist, latest emails |
| **Campaign** | Pick a leads file, choose *Preview* / *Send tests to me* / *Send to leads*, start, and watch each site get audited and emailed live. Stop at any time |
| **Leads** | Drag and drop CSV files, see which rows are usable, already contacted or skipped (and why) |
| **Sent emails** | Every sent, test, preview and failed email. Click one to see exactly what the lead received |
| **Templates** | Edit the low / medium / high messages with a live preview of the finished email |
| **Settings** | Mailbox (SMTP + app password, with a *Test connection* button), sender, company, score bands, daily limit and waits, do-not-contact list |

Settings are saved to `config.yaml` and `.env`. Closing the browser tab doesn't stop a running campaign, but stopping the server does.
The command line below does the same things, if you prefer it.

## Daily use (command line)

Put the CSV in `leads/`. It needs an email column and a website column. Names like `email`/`emails` and
`website`/`url` are detected automatically, and so are business name, city and category columns.

```bash
# 1. Preview: audits every site and saves the emails + score images into output/. Sends nothing.
.venv/bin/python run.py leads/my_leads.csv

# 2. Test: sends every email to YOU, so you can see exactly what leads will get
.venv/bin/python run.py leads/my_leads.csv --test-to you@yourdomain.com --limit 3

# 3. Real send
.venv/bin/python run.py leads/my_leads.csv --send
```

- Rows without an email, or whose "website" is only a Facebook/Instagram/Google page, are skipped.
- Everything is logged to `data/sent_log.csv`. Leads already emailed are never emailed again.
- Anyone who replies "stop": add their email or domain to `data/do_not_contact.txt`.
- The `daily_limit` in `config.yaml` caps sends per day. Running again the next day continues where it left off.
- Audits are cached for 30 days in `data/audits/`, so re-running doesn't re-audit. Use `--refresh` to force a new audit.
- Stop at any time with Ctrl+C. Progress is kept.

Each email contains a short message, a score-card picture styled like the hashfor.com dashboard (generated per lead
by `app/scorecard.py`, shown inside the email, and clicking it starts a reply), and a "Get my free fix plan" reply button.
The issues themselves are not listed in the email. Brand fonts/logo: put `PlusJakartaSans-SemiBold.ttf`,
`PlusJakartaSans-Bold.ttf`, `Poppins-Regular.ttf`, `Poppins-Medium.ttf`, `Poppins-SemiBold.ttf` in `assets/fonts/` and
the square logo as `assets/logo.png`. They're used automatically (otherwise Avenir Next is used).

Placeholders you can use in templates: `{{ score_image }}`, `{{ cta_button }}`, `{{ reply_link }}`, `{{ greeting }}`, `{{ business_name }}`, `{{ first_name }}`, `{{ website }}`,
`{{ domain }}`, `{{ city }}`, `{{ category }}`, `{{ score }}`, `{{ findability }}`, `{{ readability }}`,
`{{ selectability }}`, `{{ issue_count }}`, `{{ top_issues }}` (list with `.title` and `.fix`), `{{ sender_name }}`,
`{{ company_name }}`, `{{ company_website }}`, `{{ company_address }}`.

## How the audit works

`https://www.hashfor.com/api/audits` doesn't run audits. It only saves finished results and emails them
to whoever filled in the form. The real audit runs on Hashfor's backend on Hugging Face (`moizshah956/HASHFOR_BACKEND`),
and hashfor.com combines its SEO and AI results into the overall score. `app/audit.py` does the same thing, using the
same formula, so the score matches what the lead would see on hashfor.com. If Hashfor's backend changes, only that
file needs updating.

## Using this for another business later

| Change | File |
|---|---|
| Sender, company, address, score cutoffs | `config.yaml` |
| Email wording | `templates/*.html` |
| Mailbox | `.env` |
| PDF branding and wording | `app/report.py` |
| What "audit" means (a different tool or API) | `app/audit.py`: return a score + issues |
