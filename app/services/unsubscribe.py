"""Find mailing lists from List-Unsubscribe headers and unsubscribe from them.

Methods, in order of preference:
1. RFC 8058 one-click: HTTPS POST of ``List-Unsubscribe=One-Click``. No page
   visit, no confirmation step, and designed to be safe for automated clients.
2. RFC 2369 mailto: send the provider's unsubscribe email from the account.
3. Web page only: cannot be completed automatically; the user opens it.

Plain unsubscribe links are never fetched automatically, because a GET of an
arbitrary link can confirm the address to a spammer or trigger other actions.
"""
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlsplit

from app.services.control import check_cancelled

ONE_CLICK_BODY = "List-Unsubscribe=One-Click"
# A sender still emailing this long after an unsubscribe is listed again.
RESEND_GRACE = timedelta(days=7)


@dataclass
class Subscription:
    sender: str
    name: str = ""
    count: int = 0
    latest_subject: str = ""
    latest_at: datetime | None = None
    one_click_url: str | None = None
    mailto: str | None = None
    web_url: str | None = None
    note: str = ""
    status: str = "pending"
    detail: str = ""
    message_ids: list = field(default_factory=list)

    @property
    def method(self):
        if self.one_click_url:
            return "One-click"
        if self.mailto:
            return "Email"
        if self.web_url:
            return "Web page"
        return "None"


def parse_list_unsubscribe(value, post_value=""):
    """Return (one_click_url, mailto, web_url) from the two headers."""
    one_click = mailto = web = None
    # Folded headers can contain whitespace inside the angle brackets.
    for target in re.findall(r"<([^<>]+)>", value or ""):
        target = re.sub(r"\s+", "", target)
        scheme = target.split(":", 1)[0].lower()
        if scheme == "mailto" and mailto is None:
            mailto = target
        elif scheme in {"https", "http"} and web is None:
            web = target
    if web and web.lower().startswith("https:") and \
            ONE_CLICK_BODY.lower() in (post_value or "").lower().replace(" ", ""):
        one_click = web
    return one_click, mailto, web


def parse_mailto(target):
    """Return (address, subject, body) for a single-recipient mailto URI."""
    parts = urlsplit(target)
    if parts.scheme.lower() != "mailto":
        raise ValueError("Not a mailto link")
    address = unquote(parts.path).strip()
    query = parse_qs(parts.query)
    if not address:
        address = (query.get("to") or [""])[0].strip()
    if (not re.fullmatch(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+", address)
            or len(address) > 254):
        raise ValueError(f"Unsupported unsubscribe address: {address!r}")
    subject = (query.get("subject") or ["unsubscribe"])[0][:200]
    body = (query.get("body") or ["unsubscribe"])[0][:2000]
    if "\r" in subject or "\n" in subject:
        raise ValueError("Unsubscribe subject contains a line break")
    return address, subject or "unsubscribe", body or "unsubscribe"


def group_subscriptions(messages, keep=(), unsubscribed=None):
    """Group header records by sender, newest message's methods winning.

    ``messages`` expose sender, name, subject, received (aware datetime),
    list_unsubscribe and list_unsubscribe_post. Kept senders are dropped;
    senders unsubscribed earlier are dropped unless they kept emailing.
    """
    keep = {address.lower() for address in keep}
    unsubscribed = {key.lower(): value for key, value in (unsubscribed or {}).items()}
    groups = {}
    for message in sorted(messages, key=lambda item: item.received, reverse=True):
        if not message.list_unsubscribe or not message.sender:
            continue
        sender = message.sender.lower()
        if sender in keep:
            continue
        item = groups.get(sender)
        if item is None:
            one_click, mailto, web = parse_list_unsubscribe(
                message.list_unsubscribe, message.list_unsubscribe_post)
            if not (one_click or mailto or web):
                continue
            item = groups[sender] = Subscription(
                sender=sender, name=message.name, latest_subject=message.subject,
                latest_at=message.received, one_click_url=one_click,
                mailto=mailto, web_url=web)
        item.count += 1
        item.message_ids.append(message.id)
    result = []
    for item in groups.values():
        when = unsubscribed.get(item.sender)
        if when:
            try:
                then = datetime.fromisoformat(when.replace("Z", "+00:00"))
            except ValueError:
                then = None
            if then and item.latest_at <= then + RESEND_GRACE:
                continue
            if then:
                item.note = f"Still emailing after unsubscribe on {then:%Y-%m-%d}"
        result.append(item)
    result.sort(key=lambda item: (-item.count, item.sender))
    return result


def check_public_https(url, resolve=socket.getaddrinfo):
    """Refuse links that would make the app call into the local network."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("One-click unsubscribe requires an https link")
    if parts.username or parts.password:
        raise ValueError("Unsubscribe link contains credentials")
    try:
        addresses = {info[4][0] for info in resolve(parts.hostname, parts.port or 443,
                                                    type=socket.SOCK_STREAM)}
    except OSError as error:
        raise ValueError(f"Cannot resolve {parts.hostname}") from error
    for address in addresses:
        if not ipaddress.ip_address(address.split("%", 1)[0]).is_global:
            raise ValueError(f"{parts.hostname} resolves to a private address")
    return url


def one_click_post(url, http_post=None, resolve=socket.getaddrinfo):
    check_public_https(url, resolve)
    if http_post is None:
        import httpx

        def http_post(target):
            # Redirects are not followed: RFC 8058 forbids them, and following
            # one could turn the request into a GET of another page.
            with httpx.Client(timeout=20, follow_redirects=False,
                              headers={"User-Agent": "EmailSiftingAgent"}) as client:
                return client.post(target, content=ONE_CLICK_BODY, headers={
                    "Content-Type": "application/x-www-form-urlencoded"})
    response = http_post(url)
    if response.status_code >= 400:
        raise ValueError(f"Server answered HTTP {response.status_code}")
    return response.status_code


async def unsubscribe(agent, subscriptions, cancel=None, report=None, *,
                      http_post=None, resolve=socket.getaddrinfo):
    """Unsubscribe each item in place, setting status to done/manual/failed."""
    total = len(subscriptions)
    for index, item in enumerate(subscriptions):
        check_cancelled(cancel)
        if report:
            report(f"Unsubscribing from {item.sender}...", index, total)
        errors = []
        if item.one_click_url:
            try:
                code = one_click_post(item.one_click_url, http_post, resolve)
            except Exception as error:
                errors.append(f"one-click: {error}")
            else:
                item.status, item.detail = "done", f"One-click accepted (HTTP {code})"
        if item.status != "done" and item.mailto:
            try:
                address, subject, body = parse_mailto(item.mailto)
                await agent.send_unsubscribe_email(address, subject, body)
            except Exception as error:
                errors.append(f"email: {error}")
            else:
                item.status, item.detail = "done", f"Unsubscribe email sent to {address}"
        if item.status != "done":
            if item.web_url:
                item.status = "manual"
                item.detail = "Open the unsubscribe page to finish" + (
                    f" ({'; '.join(errors)})" if errors else "")
            else:
                item.status, item.detail = "failed", "; ".join(errors) or "No usable method"
    if report:
        report("Unsubscribe finished.", total, total)
    return subscriptions


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
