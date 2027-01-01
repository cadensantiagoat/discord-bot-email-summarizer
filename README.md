# Inbox Scout

Reads your Gmail inboxes, picks out important emails and opportunities that fit `profile.md`, and tells you about them on Discord.
It opens mailboxes read-only and stores short records of flagged items, never the email text. To search by meaning, it
also stores a list of numbers (an embedding) for each part of each email from the last 90 days.

The text of each new email is sent to Groq for sorting, parts of up to eight emails are sent when you ask a question
across your email, and short summaries are sent to you through Discord.

## Set up
1. Create a [Gmail app password](https://myaccount.google.com/apppasswords) for each account (needs 2-Step Verification).
2. Create a [Groq API key](https://console.groq.com/keys) on the free plan, and turn on Zero Data Retention in
   [Data Controls](https://console.groq.com/settings/data-controls).
3. `cp .env.example .env` and fill it in.
4. `cp profile.example.md profile.md` and edit it to describe yourself. Git ignores it, so it stays private.

## Set up Discord
1. In the [Discord Developer Portal](https://discord.com/developers/applications), create an application.
   On its **Installation** page, set **Install Link** to **None**, which lets you make the bot private in the next step.
2. On its **Bot** page, reset the token and put it in `.env` as `DISCORD_TOKEN`. Turn off **Public Bot**.
   No privileged intents are needed.
3. On its **OAuth2** page, generate a URL with the `bot` scope and no permissions. Open it and add the bot to a private
   server of your own. Discord only lets a bot message people it shares a server with.
4. In Discord, turn on **Settings > Advanced > Developer Mode**, right-click your own name, and choose **Copy User ID**.
   Put it in `.env` as `DISCORD_USER_ID`.

## Links to emails
"Open email" links go through [docs/index.html](docs/index.html), served by GitHub Pages. It opens the Gmail app on an
iPhone and Gmail in the browser everywhere else. The account and email number come after the `#` in the link, which
browsers do not send to the server. If you fork this, turn on Pages for `main` and `/docs`, and change `OPEN_PAGE` in
`main.py`.

## Run the bot
```bash
uv run --env-file .env bot.py
```
It messages you privately, and answers only you:
- a summary at 8 AM Pacific, even when there is nothing to report
- urgent emails, checked every 15 minutes from 8 AM to 10 PM
- answers to questions such as "tell me more about #3", "find that job in Carlsbad" or "which jobs mention SQL?"

Older email is sorted a little each night at 3 AM, to stay within Groq's free limits.

## How it finds things
For each question, a small model on Groq picks one of these:
- **One flagged item** (#3): looks it up by number.
- **One particular posting:** matches keywords in flagged items, then in Gmail. When it has to use Gmail, it also
  shows the three closest emails by meaning.
- **A question across emails:** retrieval-augmented generation (RAG). [rag.py](rag.py) finds the eight email sections
  closest in meaning, and the model answers from those only and says which emails it used.

Embeddings are made on your own machine by `BAAI/bge-small-en-v1.5`. The first run indexes 90 days of email in the
background, which can take an hour or more.

To measure keyword search against search by meaning on your own email, copy `eval.example.json` to `eval.json` (ignored
by Git), write your own questions, and run `uv run --env-file .env evaluate.py`.

## Run it on a server
Keep the bot running in one place only, or both copies will message you. As a Docker Compose service, next to a clone of this repo:
```yaml
  email-scout:
    build: ../discord-bot-email-summarizer
    container_name: email-scout
    environment:
      - "GMAIL_ACCOUNTS=${GMAIL_ACCOUNTS}"
      - GROQ_API_KEY=${GROQ_API_KEY}
      - DISCORD_TOKEN=${DISCORD_TOKEN}
      - DISCORD_USER_ID=${DISCORD_USER_ID}
    volumes:
      - ./email-scout/profile.md:/app/profile.md:ro
      - ./email-scout/data:/data   # the database; must be writable by user 1000
    read_only: true
    cap_drop: [all]
    security_opt: [no-new-privileges:true]
    restart: unless-stopped
```
Put the four secrets in the `.env` file next to `compose.yml`, then run `docker compose up -d --build email-scout`.

## Check once, without Discord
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
