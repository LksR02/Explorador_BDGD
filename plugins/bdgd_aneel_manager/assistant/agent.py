"""Turns a question into tool calls and a grounded answer."""
from __future__ import annotations

from dataclasses import dataclass, field

from .http_client import ApiError
from .local_base import Cancelled
from .prompt import INSTRUCTIONS, context
from .tool_definitions import DEFINITIONS
from .tools import Outcome

MAX_STEPS = 40  # A didactic map takes several rounds: explore, draw, look, correct.
LAST_STEP = '\n[Limite de etapas desta pergunta atingido: responda agora com o que já foi obtido, sem novas consultas.]'


@dataclass
class Exchange:
    """A question, its answer and the evidence behind it."""
    question: str
    answer: str = ''
    sources: tuple = ()
    results: list = field(default_factory=list)
    model: str = ''
    usage: dict = field(default_factory=dict)
    charts: list = field(default_factory=list)
    mapped: bool = False  # The answer drew or changed the map.
    files: list = field(default_factory=list)  # Exported maps: ``{'path', 'layout'}``.


class Conversation:
    """Memory of one chat; the AI service may be changed along the way."""

    def __init__(self, workspace, toolbox):
        self.workspace, self.toolbox, self.exchanges = workspace, toolbox, []
        self._provider, self._context = None, None

    def use(self, provider):
        """Continue with ``provider``, handing over the text of the conversation."""
        if provider is self._provider:
            return
        provider.start(INSTRUCTIONS, DEFINITIONS, [(item.question, item.answer) for item in self.exchanges])
        self._provider, self._context = provider, None

    def ask(self, question, model, mode, emit, cancellation, effort=lambda: None):
        """Answer one question; ``emit(kind, value)`` reports progress.

        ``effort()`` is read before each step, so a change made while the
        assistant works is already used by the next one.

        On failure or cancellation the question leaves no trace in the memory
        sent to the model, so it can simply be asked again.
        """
        provider, exchange = self._provider, Exchange(question)
        checkpoint, previous_context = provider.checkpoint(), self._context
        marker = (self.workspace.revision, mode)
        prefix = '' if marker == previous_context else context(self.workspace, mode) + '\n\n'
        provider.add_user(prefix + question)
        self._context = marker
        try:
            self._loop(provider, model, exchange, emit, cancellation, effort)
        except BaseException as error:
            provider.rewind(checkpoint)
            self._context = previous_context
            if isinstance(error, Cancelled):
                raise ApiError('cancelled', 'Interrompido.') from None
            raise
        self.exchanges.append(exchange)
        return exchange

    def _loop(self, provider, model, exchange, emit, cancellation, effort):
        sources = {}
        usage = {'input': 0, 'output': 0}
        for step in range(1, MAX_STEPS + 1):
            provider.effort = effort() or None
            turn = provider.next_turn(model, lambda text: emit('text', text), cancellation)
            for key in usage:
                usage[key] += turn.usage.get(key, 0)
            if turn.stop == 'refusal':
                raise ApiError('refusal', 'O serviço de IA recusou esta pergunta. Tente reformulá-la.')
            if turn.stop == 'length':
                raise ApiError('context', 'A resposta ficou longa demais. Divida a pergunta em partes menores.')
            if turn.stop == 'resume':
                continue
            if not turn.calls:
                if not turn.text.strip():
                    raise ApiError('network', 'O serviço de IA devolveu uma resposta vazia. Tente novamente.')
                exchange.answer, exchange.model, exchange.usage = turn.text.strip(), turn.model, usage
                exchange.sources = tuple(sources)
                return
            if step == MAX_STEPS:
                break
            emit('progress', turn.text.strip())
            answers = []
            for call in turn.calls:
                if cancellation():
                    raise ApiError('cancelled', 'Interrompido.')
                emit('tool_start', {'id': call.id, 'name': call.name, 'arguments': call.arguments or {}})
                outcome = self._run(call, cancellation)
                emit('tool_end', {'id': call.id, 'name': call.name, 'outcome': outcome})
                event, kind = outcome.event, outcome.event.get('kind')
                if kind == 'query':
                    exchange.results.append(event['result'])
                    sources.update(dict.fromkeys(event['result'].data.sources))
                elif kind == 'chart':
                    exchange.charts.append(event['chart'])
                elif kind in ('map', 'composition'):
                    exchange.mapped = True
                    sources.update(dict.fromkeys(event.get('sources', ())))
                elif kind == 'file':
                    exchange.files.append({'path': event['path'], 'layout': event['layout']})
                answers.append((call, outcome.text, outcome.error, outcome.image))
            if step == MAX_STEPS - 1:
                call, text, error, image = answers[-1]
                answers[-1] = (call, text + LAST_STEP, error, image)
            provider.add_results(answers)
        raise ApiError('invalid', 'A pergunta exigiu etapas demais. Tente torná-la mais específica.')

    def _run(self, call, cancellation):
        if call.arguments is None:
            return Outcome('Os argumentos não são um JSON válido. Envie a chamada novamente.', True,
                           {'kind': 'error', 'message': 'A IA enviou um pedido incompleto e vai tentar de novo.'})
        try:
            return self.toolbox.call(call.name, call.arguments, cancellation)
        except Cancelled:
            raise
        except Exception as error:  # A defect in one tool must not end the conversation.
            message = f'A ferramenta falhou: {type(error).__name__}.'
            return Outcome(message, True, {'kind': 'error', 'message': message})
