"""Check every inbox once, sort what is new, and print everything flagged so far."""
import os
from functools import partial
from pathlib import Path
from urllib.parse import quote

import mail
import sorter
from store import Store

OPEN_PAGE = "https://cadensantiagoat.github.io/discord-bot-email-summarizer/"
HEADINGS = {"urgent": "URGENT", "important": "IMPORTANT", "opportunity": "OPPORTUNITIES", "maybe": "MAYBE"}


def accounts(setting):
    pairs = [entry.strip().partition(":") for entry in setting.split(",") if entry.strip()]
    if not pairs or not all(address and password for address, _, password in pairs):
        raise SystemExit("GMAIL_ACCOUNTS must look like you@gmail.com:apppassword,other@gmail.com:apppassword")
    return [(address.strip(), password.replace(" ", "")) for address, _, password in pairs]


def gmail_link(account, gmail_id, thread_id):
    """Link to docs/index.html, which opens the Gmail app on an iPhone and the browser elsewhere."""
    # a conversation's id is its first message's id, a good guess for items saved before thread ids were
    return f"{OPEN_PAGE}#{quote(account)}/{gmail_id}/{thread_id or gmail_id}"


def check(store, gmail_accounts, api_key, profile, days=mail.LOOKBACK_DAYS, limit=None):
    """Sort new mail from every account. Returns a list of problems; one bad account does not stop the rest."""
    problems, new, message_ids = [], [], set()
    for address, password in gmail_accounts:
        try:
            unseen = mail.fetch_unseen(address, password, partial(store.is_done, address), days, limit)
        except Exception as error:  # noqa: BLE001 - reported to the user, and the other inboxes still run
            problems.append(f"Could not read {address}: {error}")
            continue
        for m in unseen:
            if store.is_duplicate(m.message_id):
                store.finish(m, [])
            elif m.message_id not in message_ids:  # else: same email in both inboxes, caught next check
                if m.message_id:
                    message_ids.add(m.message_id)
                new.append(m)
    new.sort(key=lambda m: m.received, reverse=True)
    print(f"{len(new)} new emails to sort")
    try:
        sorter.sort_all(api_key, profile, new, store)
    except sorter.OutOfQuota:
        problems.append("Groq's free allowance is used up for now. The remaining emails will be sorted later.")
    except (OSError, RuntimeError) as error:
        problems.append(f"Could not reach Groq: {error}")
    return problems


def summary(items):
    lines = []
    for category, heading in HEADINGS.items():
        group = [i for i in items if i["category"] == category]
        if group:
            lines.append(f"\n{heading}")
        for i in group:
            place = i["location"] and i["location"] + (" (relocation)" if i["relocation"] else "")
            lines.append(f"#{i['id']} " + " | ".join(filter(None, [i["title"], i["company"], place])))
            lines.append(f"   {i['reason']}" + (f" Deadline: {i['deadline']}" if i["deadline"] else ""))
            lines.append(f"   From {i['sender']}: {i['subject']}")
            lines.append(f"   Email: {gmail_link(i['account'], i['gmail_id'], i['thread_id'])}")
            if i["link"]:
                lines.append(f"   Posting: {i['link']}")
    return "\n".join(lines).strip() or "Nothing to report."


def settings():
    """Return (database path, Gmail accounts, Groq key, profile), or exit saying what is missing."""
    here = Path(__file__).parent
    gmail_accounts = accounts(os.environ.get("GMAIL_ACCOUNTS", ""))
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise SystemExit("GROQ_API_KEY is not set")
    profile = here / "profile.md"
    if not profile.exists():
        raise SystemExit("profile.md is missing. Copy profile.example.md to profile.md and edit it.")
    return os.environ.get("DB_PATH", here / "inbox.db"), gmail_accounts, api_key, profile.read_text()


def main():
    path, gmail_accounts, api_key, profile = settings()
    store = Store(path)
    problems = check(store, gmail_accounts, api_key, profile)
    store.prune()
    print(summary(store.items_after(0)))
    for problem in problems:
        print(f"\nPROBLEM: {problem}")


if __name__ == "__main__":
    main()
