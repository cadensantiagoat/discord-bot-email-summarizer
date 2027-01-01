"""Compares keyword search with search by meaning, on your own questions in eval.json. See eval.example.json."""
import json
import re
import time
from functools import partial
from pathlib import Path

import bot
import groq
import mail
import main
import rag
from store import Store

LIMIT = 8
KEYWORDS = "Give the one to three most distinctive keywords to search an inbox with, to answer this. Only the keywords."


def score(mails, pattern):
    """Return (did any email match, share that match)."""
    right = [bool(re.search(pattern, f"{m.sender}\n{m.subject}\n{m.text}", re.IGNORECASE)) for m in mails]
    return any(right), sum(right) / len(right) if right else 0.0


def fetch(gmail_accounts, ids):
    return [m for address, password in gmail_accounts
            if (mine := [gmail_id for account, gmail_id in ids if account == address])
            for m in mail.fetch_many(address, password, mine)]


def by_keyword(store, gmail_accounts, route):
    """Return (emails, came from the bot's own records): its records first, then Gmail."""
    if items := store.search(route["words"], route["days"], LIMIT):
        return fetch(gmail_accounts, [(i["account"], i["gmail_id"]) for i in items]), True
    search = partial(mail.search, words=route["words"] + f" newer_than:{route['days'] or rag.DAYS}d", limit=LIMIT)
    return [m for address, password in gmail_accounts for m in search(address, password)], False


def run():
    path, gmail_accounts, api_key, _ = main.settings()
    store, rows = Store(path), {}
    totals = {"one": [], "many": []}
    for question in json.loads(Path("eval.json").read_text()):
        started = time.monotonic()
        route = groq.complete(api_key, bot.CHAT_MODEL, bot.ROUTER.format(last="unknown"), question["ask"], 500, bot.ROUTE)
        calls = 1
        if not route["words"]:  # a broad question: still give keyword search a fair try
            route["words"] = groq.complete(api_key, bot.CHAT_MODEL, KEYWORDS, question["ask"], 500).replace(",", " ")
            calls = 2
        days = min(route["days"] or rag.DAYS, rag.DAYS)
        rows[days] = rows.get(days) or store.vectors(days)
        words, recorded = by_keyword(store, gmail_accounts, route)
        close = fetch(gmail_accounts, [hit[:2] for hit in rag.nearest(rows[days], question["ask"], LIMIT)])
        # what the bot would really show, which must not depend on knowing the right answer
        if route["action"] == "ask" or (route["action"] == "search" and not words):
            shown = close
        elif route["action"] == "search":
            shown = words if recorded else words + close[:bot.SIMILAR]
        else:
            shown = []
        keyword, meaning, picked = (score(mails, question["right"]) for mails in (words, close, shown))
        totals[question["kind"]].append((keyword, meaning, picked))
        print(f"{question['kind']:4} {route['action']:7} keyword {keyword[0]:d} {keyword[1]:4.0%}  "
              f"meaning {meaning[0]:d} {meaning[1]:4.0%}  bot {picked[0]:d}  {question['ask']}  [{route['words']}]", flush=True)
        time.sleep(max(0, 8 * calls - (time.monotonic() - started)))  # Groq's per-minute limit
    for kind, results in totals.items():
        for n, method in enumerate(("keyword", "meaning", "picked by the bot")):
            found = sum(r[n][0] for r in results)
            print(f"{kind}: {method} found a right email for {found} of {len(results)}, "
                  f"{sum(r[n][1] for r in results) / max(len(results), 1):.0%} of results right")


if __name__ == "__main__":
    run()
