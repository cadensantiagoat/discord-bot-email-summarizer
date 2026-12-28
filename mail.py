"""Reads Gmail over IMAP. Mailboxes are opened read-only, so nothing here can change an inbox."""
import email
import email.policy
import email.utils
import imaplib
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

LOOKBACK_DAYS = 14
FETCH_BYTES = 300_000  # enough for the text; avoids downloading large attachments
URL = re.compile(r"https?://[^\s<>\"')\]]+")


@dataclass
class Mail:
    account: str
    gmail_id: str
    message_id: str
    sender: str
    subject: str
    received: str  # ISO 8601, UTC
    text: str  # links appear as [L0], [L1]... pointing into `links`
    links: list[str]


class _TextWithLinks(HTMLParser):
    SKIP = {"style", "script", "title"}
    BREAKS = {"p", "div", "br", "tr", "li", "td", "h1", "h2", "h3", "h4"}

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
    return re.sub(r"\s*\n\s*", "\n", text).strip(), links


def parse(account, gmail_id, received, raw):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    text, links = extract_text(msg)
    return Mail(
        account=account,
        gmail_id=gmail_id,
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
    return internal.astimezone(timezone.utc).isoformat(timespec="seconds")


def fetch_unseen(account, password, is_seen):
    """Return inbox mail from the last LOOKBACK_DAYS that `is_seen(gmail_id)` rejects, newest first."""
    # imaplib does not check the server's certificate unless given a context
    with imaplib.IMAP4_SSL("imap.gmail.com", ssl_context=ssl.create_default_context(), timeout=60) as imap:
        imap.login(account, password)
        _ok(imap.select("INBOX", readonly=True))
        since = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")
        uids = _ok(imap.uid("SEARCH", "SINCE", since))[0].split()
        if not uids:
            return []
        new = []
        for line in _ok(imap.uid("FETCH", b",".join(uids).decode(), "(X-GM-MSGID)")):
            gmail_id, uid = re.search(rb"X-GM-MSGID (\d+)", line), re.search(rb"\bUID (\d+)", line)
            if gmail_id and uid and not is_seen(gmail_id.group(1).decode()):  # Gmail may add unrelated lines
                new.append((uid.group(1).decode(), gmail_id.group(1).decode()))
        mails = []
        for uid, gmail_id in reversed(new):
            data = _ok(imap.uid("FETCH", uid, f"(INTERNALDATE BODY.PEEK[]<0.{FETCH_BYTES}>)"))
            if not isinstance(data[0], tuple):
                continue  # deleted between the two fetches
            meta = b" ".join(d if isinstance(d, bytes) else d[0] for d in data)
            mails.append(parse(account, gmail_id, _received(meta), data[0][1]))
        return mails
