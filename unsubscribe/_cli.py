"""The command `unsubscribe`: shows what a mail offers, and takes it with --yes."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from email import message_from_bytes, policy
from pathlib import Path

from unsubscribe._act import Status, mail_to_send, unsubscribe
from unsubscribe._find import Kind, find_methods, find_methods_in_text

_EPILOG = """examples:
  unsubscribe newsletter.eml            # what the mail offers; nothing is sent
  unsubscribe --yes newsletter.eml      # take the best way out
  unsubscribe --yes --text body.txt     # a body without headers
  unsubscribe --yes --address me@example.org newsletter.eml   # for a site that asks for it

exit codes: 0 unsubscribed (or, without --yes, a way was found), 1 no way found, 2 bad arguments,
3 a human must finish, 4 the site failed"""


def main(argv: list[str] | None = None) -> int:
    """Run the command and return its exit code."""
    parser = argparse.ArgumentParser(
        prog="unsubscribe",
        description="Unsubscribe from the mailing list that sent a mail.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", type=Path, help="the mail (.eml), or - for stdin")
    parser.add_argument("--yes", action="store_true", help="do it; without it, only show the ways")
    parser.add_argument("--text", action="store_true", help="the file is a plain-text body")
    parser.add_argument("--address", help="your address, for a site that asks to type it")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read() if str(args.file) == "-" else args.file.read_bytes()
    except OSError as error:
        print(f"unsubscribe: {error}", file=sys.stderr)
        return 2
    if args.text:
        methods = find_methods_in_text(raw.decode("utf-8", "replace"))
    else:
        methods = find_methods(message_from_bytes(raw, policy=policy.default))
    if not methods:
        print("unsubscribe: no way to unsubscribe in this mail", file=sys.stderr)
        return 1
    if not args.yes:
        ways = [{"kind": m.kind, "source": m.source, "url": m.url} for m in methods]
        if args.json:
            print(json.dumps({"methods": ways}))
        else:
            print("\n".join(f"{m.kind} ({m.source}): {m.url}" for m in methods))
        return 0
    result = unsubscribe(methods[0], address=args.address)
    for method in methods[1:]:
        if result.status is not Status.FAILED:
            break
        result = unsubscribe(method, address=args.address)
    if args.json:
        shown: dict[str, object] = {
            "status": result.status,
            "detail": result.detail,
            "url": result.method.url,
        }
        if result.method.kind is Kind.MAILTO:
            shown["mail"] = asdict(mail_to_send(result.method))
        print(json.dumps(shown))
    else:
        print(f"{result.status}: {result.detail}")
    if result.status is Status.NEEDS_HUMAN:
        return 3
    return 4 if result.status is Status.FAILED else 0
