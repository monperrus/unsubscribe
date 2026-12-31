"""Pages that only work with JavaScript, for the two builders met so far: Marketo and AliExpress.

Nothing here touches the network: each function says which request the page's own script would send.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit


def _object_after(pattern: str, text: str) -> dict[str, Any]:
    """The JSON object that a script assigns, {} when there is none."""
    found = re.search(pattern + r"\s*=\s*(?=\{)", text)
    if not found:
        return {}
    try:
        value, _ = json.JSONDecoder().raw_decode(text, found.end())
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def marketo_form(url: str, html: str, address: str) -> tuple[str, dict[str, str]] | None:
    """Where the unsubscribe form of a Marketo page goes, and its fields with `address`.

    None when the page has no such form, or when the form asks for more than an address.
    """
    form = _object_after(r"\bformDescriptor", html)
    fields = [field for row in form.get("rows", []) for field in row]
    hidden = {
        f["Name"]: str(f.get("InputInitialValue", ""))
        for f in fields
        if f.get("Datatype") == "hidden"
    }
    asked = [f.get("Name") for f in fields if f.get("Datatype") not in ("hidden", "htmltext")]
    if hidden.get("Unsubscribed", "").lower() not in ("yes", "true", "1") or asked != ["Email"]:
        return None
    page = _object_after(r"\blpFields", html)
    data: dict[str, str] = {
        name: str(value)
        for name, value in page.items()
        if name in ("lpId", "subId", "munchkinId", "lpurl")
    }
    data |= hidden | {
        "Email": address,
        "formid": str(form.get("Id", "")),
        "formVid": str(form.get("Vid", "")),
        "_mktoReferrer": url,
    }
    # The server refuses a form without the checksum of its first 20 fields.
    summed = list(data)[:20]
    data["checksum"] = hashlib.sha256("|".join(data[n] for n in summed).encode()).hexdigest()
    data["checksumFields"] = ",".join(summed)
    return urljoin(url, form.get("action") or "/index.php/leadCapture/save2"), data


_ALI_API = "mtop.global.ug.edm.crypt.batchunsubscribe"
_ALI_KEY = "24815441"  # the public key of the web site, the same for every visitor
_ALI_ALL = [1000, 1004, 1010, 1020, 100100, 100103, 100105]


def is_aliexpress(url: str) -> bool:
    """Is it the page where AliExpress asks to confirm?"""
    parts = urlsplit(url)
    return (
        parts.hostname == "www.aliexpress.com"
        and "/edm-setting" in parts.path
        and "param" in parse_qs(parts.query)
    )


def aliexpress_request(url: str, token: str, now_ms: int) -> str:
    """The address that the button of the page `url` calls. `token` is the cookie `_m_h5_tk`."""
    query = parse_qs(urlsplit(url).query)
    code = query.get("sub_code", [""])[0]
    codes = [int(code)] if code in ("1002", "1005") else _ALI_ALL
    payload = {"cryptParam": query["param"][0], "codes": json.dumps(codes, separators=(",", ":"))}
    data = json.dumps(payload, separators=(",", ":"))
    signed = "&".join((token.split("_")[0], str(now_ms), _ALI_KEY, data))
    return f"https://acs.aliexpress.com/h5/{_ALI_API}/1.0/?" + urlencode(
        {
            "jsv": "2.7.2",
            "appKey": _ALI_KEY,
            "t": now_ms,
            "sign": hashlib.md5(signed.encode(), usedforsecurity=False).hexdigest(),
            "api": _ALI_API,
            "v": "1.0",
            "type": "originaljson",
            "dataType": "json",
            "data": data,
        }
    )


def aliexpress_answer(text: str) -> tuple[bool, str]:
    """Did AliExpress do it, and what it said."""
    try:
        answer = json.loads(text)
        said = "; ".join(answer["ret"])
        done = said.startswith("SUCCESS") and str(answer["data"].get("data")).lower() in (
            "1",
            "true",
        )
    except ValueError, KeyError, TypeError, AttributeError:
        return False, "an answer that is not understood"
    return done, said
