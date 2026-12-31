"""Unsubscribe from mailing lists: find the way out of a mail and take it."""

from __future__ import annotations

from unsubscribe._act import Mail, Result, Status, mail_to_send, unsubscribe
from unsubscribe._find import Kind, Method, find_methods, find_methods_in_text

__all__ = [
    "Kind",
    "Mail",
    "Method",
    "Result",
    "Status",
    "find_methods",
    "find_methods_in_text",
    "mail_to_send",
    "unsubscribe",
]
