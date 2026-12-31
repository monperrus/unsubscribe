"""Take one way to unsubscribe, and say honestly whether it worked."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from html.parser import HTMLParser
from http.client import HTTPMessage
from http.cookiejar import CookieJar
from typing import IO
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

from unsubscribe._find import LABEL, Kind, Links, Method
from unsubscribe._sites import aliexpress_answer, aliexpress_request, is_aliexpress, marketo_form

USER_AGENT = "Mozilla/5.0 (compatible; unsubscribe)"
_MAX_BYTES = 2_000_000
_HOPS = 4  # pages, frames and forms to go through

_DONE = re.compile(
    r"(?:been|have|you(?:'|’)[rv]e|you are|successfully|already|now)\s+(?:successfully\s+)?"
    r"unsubscribed|"
    r"unsubscribed? success|request has been processed|"
    r"has been removed|du (?:är|ar) nu avregistrerad|(?:är|ar) avregistrerad|"
    r"du har (?:nu )?avregistrerat dig|"
    r"avregistreringen (?:är|ar) klar|erfolgreich abgemeldet|d[ée]sinscription (?:est )?confirm|"
    r"kommer inte l(?:ä|a)ngre att f(?:å|a) (?:n(?:å|a)gra )?"
    r"(?:nyhetsbrev|(?:inbjudnings)?mejl|e-post|utskick)|"
    r"(?:été|ete) d[ée]sinscrit|bent (?:nu )?uitgeschreven",
    re.IGNORECASE,
)

_NO = re.compile(r"\b(?:no|not|don(?:'|’)t|never|cancel|keep|nej|inte|non|nein|nicht)\b", re.I)
_EXPIRED = re.compile(r"link (?:has|is) (?:now )?expired|lien a expir", re.IGNORECASE)


class Status(StrEnum):
    UNSUBSCRIBED = "unsubscribed"  # the site confirmed it
    SUBMITTED = "submitted"  # the site took the request, without a confirmation we recognize
    NEEDS_HUMAN = "needs-human"  # a choice, a login, a captcha or a mail to send
    FAILED = "failed"


@dataclass(frozen=True)
class Result:
    """What came out of one try."""

    status: Status
    method: Method
    detail: str


@dataclass(frozen=True)
class Page:
    """An answer of a site."""

    code: int
    url: str
    text: str
    cookies: dict[str, str] = field(default_factory=dict)


# (url, form data or None for a GET) -> the page
Fetch = Callable[[str, dict[str, str] | None], Page]


def _check_public(url: str) -> None:
    """Refuse what is not HTTPS on a public host: the URL was written by a stranger."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"not an https address: {parts.scheme}://{parts.hostname}")
    for info in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError(f"{parts.hostname} is not a public host")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        _check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, data: dict[str, str] | None = None, jar: CookieJar | None = None) -> Page:
    """GET `url`, or POST `data` to it, with the cookies of `jar` only."""
    jar = CookieJar() if jar is None else jar
    _check_public(url)
    body = None if data is None else urlencode(data).encode()
    request = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_CheckedRedirects, urllib.request.HTTPCookieProcessor(jar))
    try:
        with opener.open(request, timeout=20) as answer:
            raw = answer.read(_MAX_BYTES)
            charset = answer.headers.get_content_charset() or "utf-8"
            cookies = {cookie.name: cookie.value or "" for cookie in jar}
            return Page(answer.status, answer.url, raw.decode(charset, "replace"), cookies)
    except urllib.error.HTTPError as error:
        return Page(error.code, url, "")


def _session() -> Fetch:
    """A `fetch` that keeps the cookies of one visit: many forms are refused without them."""
    jar = CookieJar()
    return lambda url, data: fetch(url, data, jar)


# Fields that a human never sees: a robot that fills them in is refused, so they stay empty.
_TRAPS = {"email_address_check"}  # Brevo


@dataclass
class _Submit:
    name: str
    value: str
    label: str


@dataclass
class _Form:
    action: str
    method: str
    hidden: dict[str, str] = field(default_factory=dict)
    submits: list[_Submit] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)  # fields for the address
    asks: bool = False  # has another field that a human must fill in


# Tags without an end tag.
_VOID = set("area base br col embed hr img input link meta source track wbr".split())
_INVISIBLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)


class _PageParser(HTMLParser):
    """The forms, frames and visible text of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[_Form] = []
        self.frames: list[str] = []
        self.text = ""
        self._form: _Form | None = None
        self._button: _Submit | None = None
        self._hidden: list[str] = []  # the open tags, from the first one that is not shown

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name: value or "" for name, value in attrs}
        unseen = "hidden" in a or _INVISIBLE.search(a.get("style", "")) is not None
        unseen = unseen or tag in ("script", "style")
        if tag not in _VOID and (self._hidden or unseen):
            self._hidden.append(tag)
        if tag == "form":
            self._form = _Form(a.get("action", ""), a.get("method", "get").lower())
            self.forms.append(self._form)
        elif tag == "iframe" and a.get("src"):
            self.frames.append(a["src"])
        elif self._form is None:
            return
        elif tag == "input":
            kind = a.get("type", "text").lower()
            if kind == "hidden" or a.get("name") in _TRAPS:
                self._form.hidden[a.get("name", "")] = a.get("value", "")
            elif kind == "submit":
                value = a.get("value", "")
                self._form.submits.append(_Submit(a.get("name", ""), value, value))
            elif kind == "email" or (kind == "text" and "email" in a.get("name", "").lower()):
                self._form.emails.append(a.get("name", ""))
            elif kind not in ("button", "reset"):
                self._form.asks = True
        elif tag == "button" and a.get("type", "submit").lower() == "submit":
            self._button = _Submit(a.get("name", ""), a.get("value", ""), "")
            self._form.submits.append(self._button)
        elif tag in ("select", "textarea"):
            self._form.asks = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self._hidden:
            while self._hidden.pop() != tag:
                pass
        if tag == "form":
            self._form = None
        elif tag == "button":
            self._button = None

    def handle_data(self, data: str) -> None:
        if "script" in self._hidden or "style" in self._hidden:
            return
        if not self._hidden:
            self.text += data
        if self._form is not None:
            if self._button is not None:
                self._button.label += data


def _way_out(page: _PageParser, address: str | None) -> _Form | None:
    """The form that only asks to confirm, or for the address when we have it.

    One with choices is left to a human.
    """
    for form in page.forms:
        if form.asks or (form.emails and (address is None or len(form.emails) > 1)):
            continue
        if any(LABEL.search(submit.label) for submit in form.submits):
            return form
    return None


def _marketo(method: Method, answer: Page, address: str | None, fetch: Fetch) -> Result | None:
    """Send the form of a Marketo page. None when the page is not one."""
    form = marketo_form(answer.url, answer.text, address or "")
    if form is None:
        return None
    host = urlsplit(answer.url).hostname
    if address is None:
        return Result(Status.NEEDS_HUMAN, method, f"{host} asks for the address")
    target, data = form
    if urlsplit(target).hostname != host:
        return Result(Status.NEEDS_HUMAN, method, f"the form of {host} goes elsewhere")
    taken = fetch(target, data)
    try:
        said = json.loads(taken.text)
    except ValueError:
        said = {}
    if not 200 <= taken.code < 300 or "formId" not in said:
        return Result(Status.FAILED, method, f"{host} refused the form ({taken.code})")
    after = urljoin(answer.url, str(said.get("followUpUrl") or ""))
    if said.get("followUpUrl") and urlsplit(after).hostname == host:
        page = _PageParser()
        page.feed(fetch(after, None).text)
        if done := _DONE.search(re.sub(r"\s+", " ", page.text)):
            return Result(Status.UNSUBSCRIBED, method, f"{host}: “{done.group()}”")
    return Result(Status.SUBMITTED, method, f"{host} took the form")


def _aliexpress(method: Method, answer: Page, fetch: Fetch) -> Result:
    """Do what the button of the AliExpress page does: a first call gives the token to sign with."""
    token, said = "", ""
    for _ in range(2):
        reply = fetch(aliexpress_request(answer.url, token, int(time.time() * 1000)), None)
        done, said = aliexpress_answer(reply.text)
        if done:
            return Result(Status.UNSUBSCRIBED, method, f"AliExpress: {said}")
        token = reply.cookies.get("_m_h5_tk", "")
    return Result(Status.FAILED, method, f"AliExpress: {said}")


def _confirm_link(answer: Page) -> str | None:
    """The only link of the page, on the same host, that says yes to unsubscribing."""
    links = Links()
    links.feed(answer.text)
    host = urlsplit(answer.url).hostname
    found = {
        target
        for href, label in links.links
        if LABEL.search(label)
        and not _NO.search(label)
        and urlsplit(target := urljoin(answer.url, href)).hostname == host
        and target != answer.url
    }
    return found.pop() if len(found) == 1 else None


def _follow(method: Method, fetch: Fetch, address: str | None) -> Result:
    url = re.sub(r"^http:", "https:", method.url, flags=re.IGNORECASE)
    data: dict[str, str] | None = None
    posted = False
    for _ in range(_HOPS):
        answer = fetch(url, data)
        host = urlsplit(answer.url).hostname or ""
        if not 200 <= answer.code < 300:
            return Result(Status.FAILED, method, f"{host} answered {answer.code}")
        page = _PageParser()
        page.feed(answer.text)
        text = re.sub(r"\s+", " ", page.text)
        if is_aliexpress(answer.url):
            return _aliexpress(method, answer, fetch)
        if result := _marketo(method, answer, address, fetch):
            return result
        form = _way_out(page, address)
        if form and not posted:
            target = urljoin(answer.url, form.action)
            if urlsplit(target).hostname != host:
                return Result(Status.NEEDS_HUMAN, method, f"the form of {host} goes elsewhere")
            data = form.hidden | dict.fromkeys(form.emails, address or "")
            submit = next(s for s in form.submits if LABEL.search(s.label))
            data[submit.name] = submit.value
            data.pop("", None)
            if form.method != "post":
                target, data = target + ("&" if "?" in target else "?") + urlencode(data), None
            url, posted = target, True
            continue
        # A page that still waits for a click may already hold the success message, hidden.
        waits = any(LABEL.search(s.label) for f in page.forms for s in f.submits)
        if not waits and (done := _DONE.search(text)):
            return Result(Status.UNSUBSCRIBED, method, f"{host}: “{done.group()}”")
        if _EXPIRED.search(text):
            return Result(Status.FAILED, method, f"{host}: the link has expired")
        if posted:
            return Result(Status.SUBMITTED, method, f"{host} took the form")
        if not page.forms and (link := _confirm_link(answer)):
            url, posted = link, True
            continue
        if page.frames and not page.forms:
            url = urljoin(answer.url, page.frames[0])
            continue
        return Result(Status.NEEDS_HUMAN, method, f"{host} wants more than a confirmation")
    return Result(Status.NEEDS_HUMAN, method, "too many pages")


@dataclass(frozen=True)
class Mail:
    """A mail that unsubscribes, once sent from the address that is on the list."""

    to: str
    subject: str
    body: str


def mail_to_send(method: Method) -> Mail:
    """What a `mailto:` address asks to send (RFC 6068)."""
    parts = urlsplit(method.url)
    if parts.scheme.lower() != "mailto":
        raise ValueError("not a mailto address")
    # "+" is a plus sign here, not a space.
    query = parse_qs(parts.query.replace("+", "%2B"))
    fields = {name.lower(): values[0] for name, values in query.items()}
    return Mail(unquote(parts.path), fields.get("subject", ""), fields.get("body", ""))


def unsubscribe(
    method: Method, *, fetch: Fetch | None = None, address: str | None = None
) -> Result:
    """Take `method`. Only for senders that you recognize: in spam it confirms your address.

    `address` is typed in a form that asks for it, and nowhere else.
    """
    if method.kind is Kind.MAILTO:
        mail = mail_to_send(method)
        detail = f"a mail to send to {mail.to}, subject “{mail.subject}”"
        return Result(Status.NEEDS_HUMAN, method, detail)
    fetch = fetch or _session()
    try:
        if method.kind is Kind.ONE_CLICK:
            answer = fetch(method.url, {"List-Unsubscribe": "One-Click"})
            host = urlsplit(method.url).hostname
            if 200 <= answer.code < 300:
                return Result(Status.UNSUBSCRIBED, method, f"{host} accepted the one-click request")
            return Result(Status.FAILED, method, f"{host} answered {answer.code}")
        return _follow(method, fetch, address)
    except (OSError, ValueError) as error:
        return Result(Status.FAILED, method, str(error))
