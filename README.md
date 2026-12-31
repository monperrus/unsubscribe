# unsubscribe

Find the way out of a mailing list in a mail, take it, and say honestly whether it worked.
Python standard library only.

```
$ unsubscribe newsletter.eml          # shows the ways out; sends nothing
one-click (header): https://list.example/oc?u=1
link (body): https://list.example/unsubscribe/1

$ unsubscribe --yes newsletter.eml    # takes the best one
unsubscribed: list.example accepted the one-click request
```

`--json` prints JSON, `--text` reads a plain-text body without headers, `-` reads stdin.

```python
from email import message_from_bytes, policy
from unsubscribe import find_methods, unsubscribe

message = message_from_bytes(open("newsletter.eml", "rb").read(), policy=policy.default)
result = unsubscribe(find_methods(message)[0])
print(result.status, result.detail)
```

## What it handles

- One-click requests (RFC 8058: `List-Unsubscribe` with `List-Unsubscribe-Post`).
- Links in the header, in HTML and in plain text, with labels in English, Swedish, German, French, Spanish, Dutch,
  Italian and Portuguese.
- Pages that ask to confirm: it submits a form that has only hidden fields and an unsubscribe button (Customer.io,
  Mailchimp, Salesforce), also inside a frame (Brevo), or follows the only link that says yes (Mailjet).
- Forms that ask for your address and nothing else, with `--address me@example.org`.
- Two kinds of pages that need JavaScript: Marketo forms (Cloudflare; needs `--address`) and AliExpress.
- Mails to send (`mailto:`): it does not send them, but `--json` gives `mail` with `to`, `subject` and `body`.

## What the answers mean

- `unsubscribed`: the site confirmed it.
- `submitted`: the site took the request, but the page has no confirmation that this library recognizes.
- `needs-human`: a choice, an address to type (without `--address`), a login, another page that needs JavaScript, or a mail to send (`mailto:`).
- `failed`: the site gave an error, or the link has expired. Some sites (Brevo) also answer 404 once you are out.

## Safety

- **Use it for senders that you recognize.** In spam, the link tells the sender that your address is read.
- It does not check DKIM, although RFC 8058 asks for a valid signature that covers the headers: check it first when the
  mail comes from a source that you do not trust.
- The addresses come from strangers: only HTTPS on public hosts, also after a redirect, and no form that goes to
  another host. The host is resolved once for the check and again for the request, so a hostile DNS server can still
  get around that check.

## Develop

```
uv venv && uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/mypy unsubscribe && .venv/bin/pytest -q
```

A sender that fails is worth a test: add its page, without your address and tokens, to `tests/`.
