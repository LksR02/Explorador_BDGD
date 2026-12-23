"""Interface shared by the AI services.

A provider keeps the conversation in the service's own format and only appends
to it.  Rewriting earlier messages would lose cached context and, in services
that sign the model's reasoning, make the next request fail.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..http_client import ApiError, HttpClient


@dataclass(frozen=True)
class ModelInfo:
    id: str
    label: str
    traits: dict = field(default_factory=dict)


@dataclass
class ToolCall:
    id: str
    name: str
    raw: str

    @property
    def arguments(self):
        """Parsed arguments, or None when the model wrote invalid JSON."""
        try:
            value = json.loads(self.raw or '{}')
        except ValueError:
            return None
        return value if isinstance(value, dict) else None


@dataclass
class Turn:
    text: str
    calls: list
    stop: str  # end, tools, length, refusal or resume
    usage: dict = field(default_factory=dict)
    model: str = ''


class Provider:
    """One conversation with one AI service."""

    def __init__(self, http=None):
        self.http = http or HttpClient()
        self.instructions, self.tools, self.messages = '', (), []

    def start(self, instructions, tools, transcript=()):
        """Begin a conversation, optionally with earlier questions and answers as text."""
        self.instructions, self.tools, self.messages = instructions, tuple(tools), []
        for question, answer in transcript:
            self.add_user(question)
            self._add_assistant_text(answer)

    # A failed or cancelled question is undone as a whole.
    def checkpoint(self):
        return len(self.messages)

    def rewind(self, checkpoint):
        del self.messages[checkpoint:]

    def models(self):
        raise NotImplementedError

    def add_user(self, text):
        raise NotImplementedError

    def _add_assistant_text(self, text):
        raise NotImplementedError

    def add_results(self, results):
        """``results``: list of ``(ToolCall, text, is_error)`` answering the last turn."""
        raise NotImplementedError

    def run(self, model, on_text, cancellation):
        """Ask for the next turn, stream its text and append it to the conversation."""
        raise NotImplementedError


def load_event(data):
    try:
        value = json.loads(data)
    except ValueError:
        raise ApiError('network', 'O serviço de IA enviou uma resposta que não pôde ser lida. Tente novamente.') from None
    return value if isinstance(value, dict) else {}


def interrupted():
    return ApiError('network', 'A resposta foi interrompida antes do fim. Tente novamente.')
