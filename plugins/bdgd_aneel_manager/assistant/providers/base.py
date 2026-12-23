"""Interface shared by the AI services.

A provider keeps the conversation in the service's own format and only appends
to it.  Rewriting earlier messages would lose cached context and, in services
that sign the model's reasoning, make the next request fail.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field

from ..http_client import ApiError, HttpClient


# What the message of a refused request complains about.
ABOUT_EFFORT, ABOUT_IMAGES = re.compile(r'effort|reasoning|think', re.IGNORECASE), re.compile(r'image|vision|multimodal', re.IGNORECASE)
# Levels of reasoning effort the user can choose, from the fastest to the deepest.  Services use these
# same words; the ones a model does not accept are never offered.
EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')


@dataclass(frozen=True)
class ModelInfo:
    """``traits`` may bring ``efforts``, ``effort`` (the model's default) and ``vision``."""
    id: str
    label: str
    traits: dict = field(default_factory=dict)


def effort_traits(levels, default=None):
    """Traits for the accepted levels, in order, ignoring names this plugin does not know."""
    names = [level if isinstance(level, str) else (level or {}).get('effort') for level in levels or ()]
    known = [level for level in EFFORTS if level in names]
    return {'efforts': known, **({'effort': default} if default in known else {})} if known else {}


def data_uri(image):
    content, kind = image
    return f'data:{kind};base64,{base64.b64encode(content).decode("ascii")}'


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
        self.effort, self.vision = None, False  # Level for the next requests, and whether the model sees images.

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
        """``results``: list of ``(ToolCall, text, is_error, image)`` answering the last turn."""
        raise NotImplementedError

    def run(self, model, on_text, cancellation):
        """Ask for the next turn, stream its text and append it to the conversation."""
        raise NotImplementedError

    def forget_images(self):
        """Take the pictures out of the last results, which the service has not accepted yet."""

    def next_turn(self, model, on_text, cancellation):
        """:meth:`run`, again without the effort level or the pictures when the model does not accept them."""
        while True:
            try:
                return self.run(model, on_text, cancellation)
            except ApiError as error:
                reason = f'{error.code} {error.detail}'
                if error.kind == 'invalid' and self.effort and ABOUT_EFFORT.search(reason):
                    self.effort = None
                elif error.kind == 'invalid' and self.vision and ABOUT_IMAGES.search(reason):
                    self.vision = False
                    self.forget_images()
                else:
                    raise


def load_event(data):
    try:
        value = json.loads(data)
    except ValueError:
        raise ApiError('network', 'O serviço de IA enviou uma resposta que não pôde ser lida. Tente novamente.') from None
    return value if isinstance(value, dict) else {}


def interrupted():
    return ApiError('network', 'A resposta foi interrompida antes do fim. Tente novamente.')
