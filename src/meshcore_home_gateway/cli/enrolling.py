"""`enrolling`: open, extend or close the window of Enrolling, in which the radio advertises every
10 minutes so that a new device in range can add this home, through the gateway's request on the
bus (ADR 0038); without an action, show the window. The service holds the radio's only link and
Enrolling's state: the command only asks it, as `advert` does."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from typing import Any

from meshcore_home_gateway.cli import broker
from meshcore_home_gateway.cli.common import EX_FAILURE, EX_OK, PREFIX, _json_text, _safe_text, tr
from meshcore_home_gateway.config import Config, load_config
from meshcore_home_gateway.mqtt.topics import Topics

DOCUMENT_SINCE = "2.3.0a4"  # the first version that publishes the `enrolling` document


class _Answer:
    """What ends the command (paho thread): the `enrolling` document, with the request's id when
    there is one (`request_id`), or the `advert` event that refused the request."""

    def __init__(self, topics: Topics, request_id: str | None) -> None:
        self._document, self._event = topics.enrolling, topics.advert_event
        self.request_id = request_id
        self.result: dict[str, Any] | None = None
        self.refused = False
        self.done = threading.Event()

    def on_message(self, message: Any) -> None:
        if self.done.is_set() or message.topic not in (self._document, self._event):
            return
        try:
            value = json.loads(message.payload)
        except (ValueError, RecursionError):  # also a cleared document; nested too deeply
            return
        if not isinstance(value, dict):
            return
        refused = message.topic == self._event
        if refused and (self.request_id is None or value.get("event_type") != "refused"):
            return
        if self.request_id is not None and value.get("id") != self.request_id:
            return  # the document retained before the request, or another request's
        self.result, self.refused = value, refused
        self.done.set()


class _EnrollingSession(broker.GatewaySession):
    """A broker connection for `enrolling`: the gateway's availability and its `enrolling`
    document, retained or published while the command waits."""

    def __init__(self, config: Config, request_id: str | None) -> None:
        super().__init__(config, ("enrolling",), suffix="enrolling")
        self.answer = _Answer(self.topics, request_id)

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        super()._on_message(client, userdata, message)
        self.answer.on_message(message)


def _enrolling(args: argparse.Namespace) -> int:
    """Exit 0 once the document came (with an action and `--wait 0`, once the broker took the
    request); 1 when the request was refused, the gateway is offline or nothing came within
    `--wait`."""
    config = load_config(args.config)
    request_id = None if args.action is None else f"cli-{os.urandom(4).hex()}"
    session = _EnrollingSession(config, request_id)
    try:
        error = session.open()
        if error is None and not session.online:
            error = tr("the gateway is offline")
        if error is None and args.action is not None:
            error = _request(session, args.action, args.wait)
        if error is not None:
            print(PREFIX + error, file=sys.stderr)
            return EX_FAILURE
        if args.action is not None and args.wait <= 0:
            return EX_OK
        return _answered(session.answer, args.wait)
    finally:
        session.close()


def _request(session: _EnrollingSession, action: str, wait_s: float) -> str | None:
    """Publish the request, after the subscription to the event that may refuse it; an error
    text."""
    topics = session.topics
    error = broker.subscribe(session.client, topics.advert_event) if wait_s > 0 else None
    body = json.dumps({"enrolling": action, "id": session.answer.request_id}).encode("utf-8")
    return error or broker.publish(session.client, topics.advert_request, body)


def _answered(answer: _Answer, wait_s: float) -> int:
    if not answer.done.wait(wait_s) or answer.result is None:
        if answer.request_id is None:
            missing = tr(
                "the gateway published no document of Enrolling in time; a version before "
                "{version} has none",
                version=DOCUMENT_SINCE,
            )
        else:
            missing = tr(
                "no result in time (request {request}; it may still be handled: {command})",
                request=answer.request_id,
                command="meshcore-home-gateway enrolling",
            )
        print(PREFIX + missing, file=sys.stderr)
        return EX_FAILURE
    print(_json_text(answer.result))
    if not answer.refused:
        return EX_OK
    # Translators: reason is a code such as rate_limited, which stays; document is a path
    refused = tr(
        "the request for Enrolling was refused ({reason}); {document} says why",
        reason=str(answer.result.get("reason")),
        document="docs/mqtt-api.md",
    )
    print(PREFIX + _safe_text(refused), file=sys.stderr)
    return EX_FAILURE
