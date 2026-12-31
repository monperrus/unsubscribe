"""Finding and taking the ways out, on mails and pages shaped like the real ones. No network."""

from __future__ import annotations

import hashlib
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from unsubscribe import (
    Kind,
    Mail,
    Method,
    Status,
    find_methods,
    find_methods_in_text,
    mail_to_send,
    unsubscribe,
)
from unsubscribe._act import Page, _check_public
from unsubscribe._cli import main

LINK = Method(Kind.LINK, "https://list.example/u/1", "body")


def mail(**headers: str) -> EmailMessage:
    message = EmailMessage()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    message.set_content("Bye: Unsubscribe ( https://list.example/x/9 )")
    return message


class Site:
    """Answers from a table, and remembers the requests."""

    def __init__(self, *pages: str, code: int = 200) -> None:
        self.pages, self.code = list(pages), code
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    def __call__(self, url: str, data: dict[str, str] | None) -> Page:
        self.calls.append((url, data))
        return Page(self.code, url, self.pages.pop(0))


def test_one_click_comes_first_and_mailto_last() -> None:
    methods = find_methods(
        mail(
            List_Unsubscribe="<mailto:out@list.example>, <https://list.example/oc>",
            List_Unsubscribe_Post="List-Unsubscribe=One-Click",
        )
    )
    assert [m.kind for m in methods] == [Kind.ONE_CLICK, Kind.LINK, Kind.MAILTO]


def test_without_the_post_header_it_is_a_plain_link() -> None:
    methods = find_methods(mail(List_Unsubscribe="<https://list.example/oc>"))
    assert methods[0].kind is Kind.LINK and methods[0].source == "header"


@pytest.mark.parametrize(
    "text",
    [
        "Unsubscribe ( https://a.example/1 )",
        "x (https://b.example/2) or unsubscribe (https://a.example/1)",
        "https://b.example/2 \nVillkor\n\nhttps://a.example/1 \nAvregistrera dig har om du vill.",
        "To unsubscribe from this list: https://a.example/1.",
    ],
)
def test_label_before_or_after_the_link(text: str) -> None:
    assert [m.url for m in find_methods_in_text(text)] == ["https://a.example/1"]


def test_text_without_a_way_out() -> None:
    assert find_methods_in_text("Read our news https://a.example/news and enjoy") == []


def test_html_link_by_label() -> None:
    html = (
        '<a href="https://a.example/n">News</a>'
        '<a href="https://a.example/1"><b>Se désabonner</b></a>'
    )
    assert [m.url for m in find_methods_in_text(html, html=True)] == ["https://a.example/1"]


def test_one_click_is_one_post() -> None:
    site = Site("")
    result = unsubscribe(Method(Kind.ONE_CLICK, "https://list.example/oc", "header"), fetch=site)
    assert result.status is Status.UNSUBSCRIBED
    assert site.calls == [("https://list.example/oc", {"List-Unsubscribe": "One-Click"})]


def test_confirmation_form_is_submitted_with_its_hidden_fields() -> None:
    site = Site(
        '<form><select name="lang"></select></form><p>You won\'t receive our emails anymore.</p>'
        '<form action="/u/1/en" method="post"><input type="hidden" name="sig" value="s">'
        '<input type="submit" name="submit" value="Unsubscribe"></form>',
        "<p>You have been unsubscribed.</p>",
    )
    assert unsubscribe(LINK, fetch=site).status is Status.UNSUBSCRIBED
    assert site.calls[1] == (
        "https://list.example/u/1/en",
        {"sig": "s", "submit": "Unsubscribe"},
    )


def test_unknown_answer_is_not_called_a_success() -> None:
    form = '<form action="/go" method="post"><button>Unsubscribe</button></form>'
    assert unsubscribe(LINK, fetch=Site(form, "<p>Hello</p>")).status is Status.SUBMITTED


def test_same_form_again_is_not_a_success() -> None:
    form = '<form action="/go" method="post"><button>Unsubscribe</button></form>'
    page = form + "You won't receive our emails anymore."
    assert unsubscribe(LINK, fetch=Site(page, page)).status is Status.SUBMITTED


BREVO = (
    "<div id='success-message'>Votre désinscription est confirmée.</div>"
    "<form method='POST' action='/serveUnsub/x'><p>Se désinscrire</p>"
    "{trap}<button type='submit'><svg></svg> Me désinscrire</button></form>"
)


def test_success_text_beside_a_waiting_form_is_not_a_success() -> None:
    """Brevo ships the success message, hidden, in the page that still waits for the click."""
    page = BREVO.format(trap="<input name='email'>")
    assert unsubscribe(LINK, fetch=Site(page)).status is Status.NEEDS_HUMAN


def test_trap_for_robots_is_left_empty() -> None:
    trap = "<input type='text' name='email_address_check' value='' class='input--hidden'>"
    site = Site(BREVO.format(trap=trap), "ok")
    assert unsubscribe(LINK, fetch=site).status is Status.SUBMITTED
    assert site.calls[1] == ("https://list.example/serveUnsub/x", {"email_address_check": ""})


def test_button_with_a_value_and_a_label() -> None:
    form = "<form action='/c' method='post'><button name='all' value='true'>Avregistrera</button>"
    site = Site(form + "</form>", "ok")
    assert unsubscribe(LINK, fetch=site).status is Status.SUBMITTED
    assert site.calls[1][1] == {"all": "true"}


@pytest.mark.parametrize(
    "text", ["You've unsubscribed from email.", "You have successfully unsubscribed"]
)
def test_offer_to_subscribe_again_is_a_success(text: str) -> None:
    form = '<form action="/unsubscribe/1" method="post"><input type="submit" value="{}"></form>'
    site = Site(form.format("Unsubscribe"), text + form.format("Subscribe"))
    assert unsubscribe(LINK, fetch=site).status is Status.UNSUBSCRIBED


@pytest.mark.parametrize(
    "text",
    ["You're already unsubscribed from Product Updates", "Du har nu avregistrerat dig."],
)
def test_done_without_a_form(text: str) -> None:
    assert unsubscribe(LINK, fetch=Site(text)).status is Status.UNSUBSCRIBED


def test_plain_http_is_upgraded() -> None:
    site = Site("You have been unsubscribed")
    unsubscribe(Method(Kind.LINK, "http://list.example/u", "body"), fetch=site)
    assert site.calls == [("https://list.example/u", None)]


def test_confirmation_link_is_followed() -> None:
    yes = '<a href="/u?act=y&amp;m=1">Yes, unsubscribe</a>'
    site = Site(yes + '<a href="/u?act=n">No, cancel</a>', "Your request has been processed")
    assert unsubscribe(LINK, fetch=site).status is Status.UNSUBSCRIBED
    assert site.calls[1] == ("https://list.example/u?act=y&m=1", None)


def test_link_that_says_no_or_leaves_the_host_is_not_followed() -> None:
    site = Site(
        '<a href="/keep">No, do not unsubscribe</a>'
        '<a href="https://evil.example/">Unsubscribe</a>'
    )
    assert unsubscribe(LINK, fetch=site).status is Status.NEEDS_HUMAN


def test_expired_link_is_a_failure() -> None:
    site = Site("This link has expired. Please contact the sender.")
    assert unsubscribe(LINK, fetch=site).status is Status.FAILED


def test_frame_is_followed() -> None:
    site = Site('<iframe src=https://forms.example/f></iframe>', "You are unsubscribed")
    assert unsubscribe(LINK, fetch=site).status is Status.UNSUBSCRIBED
    assert site.calls[1][0] == "https://forms.example/f"


@pytest.mark.parametrize(
    "page",
    [
        '<form method="post"><input name="email"><button>Unsubscribe</button></form>',
        '<form action="https://evil.example/" method="post"><button>Unsubscribe</button></form>',
        "<p>Please log in</p>",
    ],
)
def test_what_a_human_must_do(page: str) -> None:
    site = Site(page)
    assert unsubscribe(LINK, fetch=site).status is Status.NEEDS_HUMAN
    assert len(site.calls) == 1


def test_error_page_is_a_failure() -> None:
    assert unsubscribe(LINK, fetch=Site("", code=404)).status is Status.FAILED


@pytest.mark.parametrize("url", ["https://127.0.0.1/", "https://[::1]/", "https://10.0.0.1/", "http://1.1.1.1/"])
def test_private_hosts_and_plain_http_are_refused(url: str) -> None:
    with pytest.raises(ValueError):
        _check_public(url)


def test_cli_shows_without_acting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "m.eml"
    file.write_bytes(mail().as_bytes())
    assert main([str(file)]) == 0
    assert "https://list.example/x/9" in capsys.readouterr().out
    file.write_text("Subject: x\n\nhello")
    assert main([str(file)]) == 1


def test_hidden_success_text_is_not_a_success() -> None:
    """CleverTap: one page holds every message, hidden, and a script shows the right one."""
    page = (
        "<h2>Manage Email Preferences</h2><button>Unsubscribe</button>"
        "<div style='display: none;'><img src='x'><h2>You have unsubscribed from our emails.</h2>"
        "</div><div hidden><p>You have been unsubscribed</p></div>"
    )
    assert unsubscribe(LINK, fetch=Site(page)).status is Status.NEEDS_HUMAN


def test_text_after_a_hidden_part_is_read() -> None:
    page = "<div hidden><br><p>x</div><p>You have been unsubscribed</p>"
    assert unsubscribe(LINK, fetch=Site(page)).status is Status.UNSUBSCRIBED


def test_myclub_says_it_in_swedish() -> None:
    form = '<form method="post"><button type="submit">Avprenumerera</button></form>'
    done = "Den här e-postadressen kommer inte längre att få nyhetsbrev från X."
    site = Site(form, done)
    assert unsubscribe(LINK, fetch=site).status is Status.UNSUBSCRIBED


def test_the_address_is_typed_only_when_given() -> None:
    form = '<form method="post"><input type="email" name="e"><button>Unsubscribe</button></form>'
    assert unsubscribe(LINK, fetch=Site(form)).status is Status.NEEDS_HUMAN
    site = Site(form, "You have been unsubscribed")
    assert unsubscribe(LINK, fetch=site, address="me@x.example").status is Status.UNSUBSCRIBED
    assert site.calls[1][1] == {"e": "me@x.example"}


MARKETO = """<script>var formDescriptor = {"Id":1,"Vid":2,"rows":[
[{"Name":"Email","Datatype":"email"}%s],
[{"Name":"Unsubscribed","Datatype":"hidden","InputInitialValue":"Yes"}]],
"action":"/index.php/leadCapture/save2"};
var lpFields = {"lpId":7,"subId":3,"munchkinId":"1-A-2"};</script>
<form></form><noscript><form class='mktoNoJS'><input type="hidden" name="formid"></form></noscript>
"""


def test_marketo_form() -> None:
    page = MARKETO % ""
    assert unsubscribe(LINK, fetch=Site(page)).status is Status.NEEDS_HUMAN
    site = Site(page, '{"formId":"1","followUpUrl":"/bye"}', "You have been unsubscribed")
    assert unsubscribe(LINK, fetch=site, address="me@x.example").status is Status.UNSUBSCRIBED
    url, data = site.calls[1]
    assert url == "https://list.example/index.php/leadCapture/save2" and data is not None
    assert data["Email"] == "me@x.example" and data["Unsubscribed"] == "Yes"
    assert data["formid"] == "1" and data["munchkinId"] == "1-A-2"
    summed = "|".join(data[name] for name in data["checksumFields"].split(","))
    assert "me@x.example" in summed
    assert data["checksum"] == hashlib.sha256(summed.encode()).hexdigest()
    refused = Site(page, '{"error":true}')
    assert unsubscribe(LINK, fetch=refused, address="me@x.example").status is Status.FAILED


def test_marketo_form_with_another_question_is_for_a_human() -> None:
    site = Site(MARKETO % ',{"Name":"Reason","Datatype":"picklist"}')
    assert unsubscribe(LINK, fetch=site, address="me@x.example").status is Status.NEEDS_HUMAN


def test_aliexpress_signs_with_the_token_of_the_first_answer() -> None:
    url = "https://www.aliexpress.com/p/edm-setting/form.html?sub_code=1002&param=a%2Fb%2Bc%3D"
    calls: list[str] = []

    def site(url: str, data: dict[str, str] | None) -> Page:
        calls.append(url)
        if len(calls) == 1:
            return Page(200, url, "<html></html>")
        if len(calls) == 2:
            refused = '{"ret":["FAIL_SYS_TOKEN_EMPTY::x"],"data":{}}'
            return Page(200, url, refused, {"_m_h5_tk": "tok_123"})
        return Page(200, url, '{"ret":["SUCCESS::ok"],"data":{"data":"1"}}')

    result = unsubscribe(Method(Kind.LINK, url, "body"), fetch=site)
    assert result.status is Status.UNSUBSCRIBED
    query = parse_qs(urlsplit(calls[2]).query)
    data = '{"cryptParam":"a/b+c=","codes":"[1002]"}'
    assert query["data"] == [data]
    signed = f"tok&{query['t'][0]}&24815441&{data}"
    assert query["sign"] == [hashlib.md5(signed.encode()).hexdigest()]


def test_mail_to_send() -> None:
    method = Method(Kind.MAILTO, "mailto:sympa@l.example?subject=SIG%20a+b&body=x", "header")
    assert mail_to_send(method) == Mail("sympa@l.example", "SIG a+b", "x")
    result = unsubscribe(method)
    assert result.status is Status.NEEDS_HUMAN and "sympa@l.example" in result.detail


def test_myclub_stops_the_invitations() -> None:
    form = '<form method="post"><button type="submit">Stoppa inbjudningsmejl</button></form>'
    done = "me@x.example kommer inte längre att få några inbjudningsmejl för aktiviteter."
    assert unsubscribe(LINK, fetch=Site(form, done)).status is Status.UNSUBSCRIBED
