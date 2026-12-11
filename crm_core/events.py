"""Tiny in-process event bus.

The core emits events (``contact.created``, ``deal.stage_changed`` ...). Modules and
integrations (Odoo sync, notifications, webhooks) subscribe to them, so the core never
has to know they exist.

    from crm_core.events import bus

    def push_to_odoo(event):
        ...

    bus.subscribe("contact.*", push_to_odoo)

Handlers run synchronously, after the DB commit, and a failing handler never breaks the
request, so a handler can miss events (process stopped, external system down). Never use
it to sync with an external system: use crm_core/integrations (outbox + worker, retried).
"""

import fnmatch
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Event:
    name: str
    payload: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._subscriptions: list[tuple[str, Handler]] = []

    def subscribe(self, pattern: str, handler: Handler) -> None:
        """`pattern` supports wildcards: "contact.created", "contact.*", "*"."""
        self._subscriptions.append((pattern, handler))

    def emit(self, name: str, **payload: Any) -> None:
        event = Event(name=name, payload=payload)
        for pattern, handler in list(self._subscriptions):
            if fnmatch.fnmatchcase(name, pattern):
                try:
                    handler(event)
                except Exception:
                    logger.exception("Event handler %r failed for %s", handler, name)

    def clear(self) -> None:
        self._subscriptions.clear()


bus = EventBus()
