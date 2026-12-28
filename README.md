# Inbox Scout

Reads your Gmail inboxes, picks out important emails and opportunities that fit `profile.md`, and prints a summary.
It opens mailboxes read-only and stores short records of flagged items, never the email text.

The text of each new email is sent to Groq for sorting.

## Set up
1. Create a [Gmail app password](https://myaccount.google.com/apppasswords) for each account (needs 2-Step Verification).
2. Create a [Groq API key](https://console.groq.com/keys) on the free plan, and turn on Zero Data Retention in
   [Data Controls](https://console.groq.com/settings/data-controls).
3. `cp .env.example .env` and fill it in.
4. `cp profile.example.md profile.md` and edit it to describe yourself. Git ignores it, so it stays private.

## Run
```bash
uv run --env-file .env main.py
```
The first run covers the last 14 days. It sorts about one batch of emails a minute to stay within the free limits,
so it can take half an hour or more. If Groq's free daily allowance runs out, run it again later: it picks up where it stopped.
It prints everything flagged so far, including from earlier runs.

Delete `inbox.db` to start over, for example after changing `profile.md`.

## Test
GitHub runs these on every pull request:
```bash
uv run ruff check
uv run python -m unittest
```
