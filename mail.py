"""Reads Gmail over IMAP. Mailboxes are opened read-only, so nothing here can change an inbox."""
import email
import email.policy
import email.utils
import imaplib
import re
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

LOOKBACK_DAYS = 14
FETCH_BYTES = 300_000  # enough for the text; avoids downloading large attachments
ALL_MAIL = '"[Gmail]/All Mail"'  # shortcut: the name on English accounts, look it up by its \All flag for others
URL = re.compile(r"https?://[^\s<>\"')\]]+")


@dataclass
class Mail:
    account: str
    gmail_id: str
    thread_id: str
    message_id: str
    sender: str
    subject: str
    received: str  # ISO 8601, UTC
    text: str  # links appear as [L0], [L1]... pointing into `links`
    links: list[str]


class _TextWithLinks(HTMLParser):
    SKIP = ("style", "script", "title")
    BREAKS = ("p", "div", "br", "tr", "li", "td", "h1", "h2", "h3", "h4")

    def __init__(self):
        super().__init__()
        self.out, self.links, self.skipping, self.href = [], [], 0, None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.out.append("\n")
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            self.href = href if href.lower().startswith(("http://", "https://")) else None

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BREAKS:
            self.out.append("\n")
        elif tag == "a" and self.href:
            self.out.append(f" [L{_index(self.links, self.href)}] ")
            self.href = None

    def handle_data(self, data):
        if not self.skipping:
            self.out.append(data)


def _index(links, url):
    if url not in links:
        links.append(url)
    return links.index(url)


def extract_text(msg):
    """Return (text, links) for a parsed message, with every URL swapped for a short marker."""
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return "", []
    try:
        body = part.get_content()
    except (LookupError, ValueError):  # unknown charset, or cut off by FETCH_BYTES
        body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        parser = _TextWithLinks()
        parser.feed(body)
        parser.close()
        text, links = "".join(parser.out), parser.links
    else:
        links = []
        text = URL.sub(lambda m: f"[L{_index(links, m.group())}]", body)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    # LinkedIn prints the reader's own headline here, which would pass for a job's requirements
    return re.sub(r"^This email was intended for .*", "", text, flags=re.MULTILINE), links


def parse(account, gmail_id, thread_id, received, raw):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    text, links = extract_text(msg)
    return Mail(
        account=account,
        gmail_id=gmail_id,
        thread_id=thread_id,
        message_id=str(msg.get("Message-ID", "")).strip(),
        sender=str(msg.get("From", "")),
        subject=str(msg.get("Subject", "")) or "(no subject)",
        received=received,
        text=text,
        links=links,
    )


def _ok(result):
    status, data = result
    if status != "OK":
        raise imaplib.IMAP4.error(f"Gmail answered {status}: {data}")
    return data


def _received(meta):
    internal = email.utils.parsedate_to_datetime(
        re.search(rb'INTERNALDATE "([^"]+)"', meta).group(1).decode().replace("-", " ", 2)
    )
    return internal.astimezone(UTC).isoformat(timespec="seconds")


@contextmanager
def _open(account, password, folder):
    # imaplib does not check the server's certificate unless given a context
    with imaplib.IMAP4_SSL("imap.gmail.com", ssl_context=ssl.create_default_context(), timeout=60) as imap:
        imap.login(account, password)
        _ok(imap.select(folder, readonly=True))
        yield imap


def _download(imap, account, uids, size=FETCH_BYTES):
    """Return these emails in the order given, leaving out any that are gone."""
    found = {}
    for start in range(0, len(uids), 25):
        data = _ok(imap.uid("FETCH", ",".join(uids[start:start + 25]),
                            f"(X-GM-MSGID X-GM-THRID INTERNALDATE BODY.PEEK[]<0.{size}>)"))
        for part, after in zip(data, [*data[1:], b""], strict=True):
            if isinstance(part, tuple):
                meta = part[0] + b" " + (after if isinstance(after, bytes) else b"")
                uid, gmail_id, thread_id = (re.search(rb"\b%s (\d+)" % name, meta).group(1).decode()
                                            for name in (b"UID", b"X-GM-MSGID", b"X-GM-THRID"))
                found[uid] = parse(account, gmail_id, thread_id, _received(meta), part[1])
    return [found[uid] for uid in uids if uid in found]


def fetch_many(account, password, gmail_ids):
    """Return these emails by Gmail id, leaving out any that were deleted."""
    with _open(account, password, ALL_MAIL) as imap:
        uids = [uid.decode() for i in gmail_ids for uid in _ok(imap.uid("SEARCH", "X-GM-MSGID", i))[0].split()]
        return _download(imap, account, uids)


def search(account, password, words, limit=5):
    """Return the newest emails matching a Gmail search. Their text is cut short."""
    # shortcut: drops accents and other non-ASCII letters, use an IMAP literal if that ever matters
    words = re.sub(r'[^\x20-\x7e]|["\\]', " ", words).strip()
    if not words:
        return []
    with _open(account, password, ALL_MAIL) as imap:
        uids = _ok(imap.uid("SEARCH", "X-GM-RAW", f'"{words}"'))[0].split()[-limit:]
        return _download(imap, account, [uid.decode() for uid in reversed(uids)], 20_000)


def fetch_unseen(account, password, is_seen, days=LOOKBACK_DAYS, limit=None, folder="INBOX"):
    """Return mail from the last `days` that `is_seen(gmail_id)` rejects, newest first, at most `limit`."""
    with _open(account, password, folder) as imap:
        since = (datetime.now(UTC) - timedelta(days=days)).strftime("%d-%b-%Y")
        uids = _ok(imap.uid("SEARCH", "SINCE", since))[0].split()
        new = []
        for start in range(0, len(uids), 500):  # Gmail refuses very long commands
            for line in _ok(imap.uid("FETCH", b",".join(uids[start:start + 500]).decode(), "(X-GM-MSGID)")):
                gmail_id, uid = re.search(rb"X-GM-MSGID (\d+)", line or b""), re.search(rb"\bUID (\d+)", line or b"")
                if gmail_id and uid and not is_seen(gmail_id.group(1).decode()):  # Gmail may add unrelated lines
                    new.append(uid.group(1).decode())
        return _download(imap, account, new[::-1][:limit])
