"""Find the ways to unsubscribe that a mail offers, the most reliable first."""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import EmailMessage
from enum import StrEnum
from html.parser import HTMLParser
from urllib.parse import urlsplit

# What the link is called, in the languages met so far. Accents are optional: many plain-text
# parts drop them ("Avregistrera dig har").
LABEL = re.compile(
    r"unsubscribe|opt[ -]?out|avregistrera|avprenumerera|abmelden|abbestellen|"
    r"stoppa (?:inbjudnings|nyhets)?(?:mejl|brev)|"
    r"d[ée]sabonner|d[ée]sinscrire|d[ée]sinscription|darse de baja|cancelar suscripci[óo]n|"
    r"afmelden|uitschrijven|disiscri|cancelar (?:a )?inscri[çc][ãa]o",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)


class Kind(StrEnum):
    ONE_CLICK = "one-click"  # RFC 8058: a POST, made for programs
    LINK = "link"  # a web page, from the header or the body
    MAILTO = "mailto"  # a mail to send


@dataclass(frozen=True)
class Method:
    """One way to unsubscribe."""

    kind: Kind
    url: str
    source: str  # "header" or "body"


class Links(HTMLParser):
    """The links of an HTML text, each with its label."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._label = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a":
            self._close()
            self._href = values.get("href")
        elif tag == "img" and self._href:
            self._label += " " + (values.get("alt") or "")

    def handle_data(self, data: str) -> None:
        if self._href:
            self._label += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close()

    def _close(self) -> None:
        if self._href:
            self.links.append((self._href.strip(), self._label))
        self._href, self._label = None, ""


def _is_web(url: str) -> bool:
    return urlsplit(url).scheme.lower() in ("http", "https")


def _from_html(html: str) -> list[str]:
    parser = Links()
    parser.feed(html)
    parser.close()
    parser.handle_endtag("a")
    return [
        url
        for url, label in parser.links
        if _is_web(url) and (LABEL.search(label) or LABEL.search(urlsplit(url).path))
    ]


def _from_plain(text: str) -> list[str]:
    urls = [(m.start(), m.end(), m.group().rstrip(".,;:!?")) for m in _URL.finditer(text)]
    found = [url for _, _, url in urls if LABEL.search(urlsplit(url).path)]
    for label in LABEL.finditer(text):
        if any(start <= label.start() < end for start, end, _ in urls):
            continue
        after = next((u for u in urls if u[0] >= label.end()), None)
        before = next((u for u in reversed(urls) if u[1] <= label.start()), None)
        # "Unsubscribe ( URL )" and "Unsubscribe: URL"; else "URL\nUnsubscribe here".
        if after and re.fullmatch(r"[\s(<\[:]*", text[label.end() : after[0]]):
            found.append(after[2])
        elif before and re.fullmatch(r"[\s)>\]]*", text[before[1] : label.start()]):
            found.append(before[2])
        elif after and re.fullmatch(r"[^\n.]{0,60}[\s(<\[:]+", text[label.end() : after[0]]):
            found.append(after[2])
    return found


def find_methods_in_text(text: str, *, html: bool = False) -> list[Method]:
    """The unsubscribe links of a body, when the headers are not at hand."""
    urls = _from_html(text) if html else _from_plain(text)
    return [Method(Kind.LINK, url, "body") for url in dict.fromkeys(urls)]


def find_methods(message: EmailMessage) -> list[Method]:
    """All ways to unsubscribe that `message` offers: one-click, links, then mails to send."""
    header = re.sub(r"\s+", "", str(message.get("List-Unsubscribe", "")))
    in_header = re.findall(r"<([^<>]+)>", header)
    post = re.sub(r"\s+", "", str(message.get("List-Unsubscribe-Post", ""))).lower()
    one_click = post == "list-unsubscribe=one-click"
    methods: list[Method] = []
    for url in in_header:
        scheme = urlsplit(url).scheme.lower()
        if scheme == "https" and one_click:
            methods.append(Method(Kind.ONE_CLICK, url, "header"))
        elif scheme in ("http", "https"):
            methods.append(Method(Kind.LINK, url, "header"))
        elif scheme == "mailto":
            methods.append(Method(Kind.MAILTO, url, "header"))
    for part in message.walk():
        if part.get_content_type() in ("text/html", "text/plain") and not part.is_attachment():
            text = part.get_content()
            methods += find_methods_in_text(text, html=part.get_content_subtype() == "html")
    order = list(Kind)
    unique = {m.url: m for m in reversed(methods)}  # the header wins over the body
    return sorted(reversed(unique.values()), key=lambda m: order.index(m.kind))
