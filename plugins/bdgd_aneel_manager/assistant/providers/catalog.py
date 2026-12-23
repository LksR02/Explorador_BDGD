"""AI services offered to the user and how each one is connected."""
from __future__ import annotations

from dataclasses import dataclass

from ..sign_in import ChatGPTAccount
from .anthropic import AnthropicProvider
from .base import EFFORTS, effort_traits
from .chat_completions import ChatCompletionsProvider
from .openai_responses import OpenAIProvider

GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/openai'
OPENROUTER_URL = 'https://openrouter.ai/api/v1'
LOCAL_URL = 'http://localhost:11434/v1'


@dataclass(frozen=True)
class ProviderSpec:
    key: str
    label: str
    access: str  # account, key, login or address
    summary: str
    link: str = ''
    link_label: str = ''
    destination: str = ''  # Who receives the questions; shown before connecting.


PROVIDERS = {spec.key: spec for spec in (
    ProviderSpec('chatgpt', 'ChatGPT', 'account',
                 'Entre com sua conta. As perguntas usam o seu plano ChatGPT, sem chave de API.',
                 destination='OpenAI'),
    ProviderSpec('claude', 'Claude', 'key',
                 'Use uma chave de API da Anthropic, cobrada por uso. A Anthropic não permite que complementos usem o login do '
                 'plano Claude; se você assina o Claude, conecte o Claude Code ou o Claude Desktop pela aba “Usar em outra IA”.',
                 'https://platform.claude.com/keys/api-keys', 'Criar chave na Anthropic', 'Anthropic'),
    ProviderSpec('gemini', 'Gemini', 'key',
                 'Use uma chave do Google AI Studio.',
                 'https://aistudio.google.com/apikey', 'Criar chave no Google', 'Google'),
    ProviderSpec('openai', 'OpenAI (API)', 'key',
                 'Use uma chave de API da OpenAI, cobrada por uso.',
                 'https://platform.openai.com/api-keys', 'Criar chave na OpenAI', 'OpenAI'),
    ProviderSpec('openrouter', 'OpenRouter', 'login',
                 'Entre com sua conta e escolha entre modelos de vários fornecedores. Usa os créditos da sua conta OpenRouter.',
                 'https://openrouter.ai/settings/credits', 'Ver créditos',
                 'OpenRouter e ao fornecedor do modelo escolhido'),
    ProviderSpec('local', 'Modelo local ou outro serviço', 'address',
                 'Conecte o Ollama, o LM Studio ou outro serviço compatível com a API da OpenAI. Com um modelo no seu '
                 'computador, nada sai dele. Escolha um modelo que aceite ferramentas.',
                 'https://ollama.com/search?c=tools', 'Modelos compatíveis do Ollama', 'endereço informado'),
)}


def create(key, store, http):
    """Build the provider with the saved credential."""
    saved = store.get(f'ia_{key}') or {}
    if key == 'chatgpt':
        return OpenAIProvider(ChatGPTAccount(store, http).access_token, http, plan=True)
    if key == 'claude':
        return AnthropicProvider(saved.get('key', ''), http)
    if key == 'openai':
        return OpenAIProvider(lambda: saved.get('key', ''), http)
    if key == 'gemini':
        return ChatCompletionsProvider(GEMINI_URL, saved.get('key', ''), http, model_filter=_gemini_chat, traits=_gemini_traits)
    if key == 'openrouter':
        return ChatCompletionsProvider(OPENROUTER_URL, saved.get('key', ''), http,
                                       listing=f'{OPENROUTER_URL}/models?supported_parameters=tools',
                                       model_filter=lambda item: ':batch' not in item['id'], traits=_openrouter_traits, nested=True)
    return ChatCompletionsProvider(saved.get('address') or LOCAL_URL, saved.get('key', ''), http)


def _gemini_chat(item):
    name = item['id'].rsplit('/', 1)[-1]
    return name.startswith('gemini') and not any(word in name for word in (
        'embedding', 'image', 'tts', 'live', 'audio', 'banana', 'robotics', 'computer'))


def _gemini_traits(item):
    """Levels the compatible address translates; ``xhigh`` only exists in these models."""
    deepest = ('xhigh',) if any(name in item['id'] for name in ('neon', 'helium', 'hydrogen')) else ()
    return {**effort_traits(('low', 'medium', 'high', *deepest)), 'vision': True}


def _openrouter_traits(item):
    reasoning, traits = item.get('reasoning') or {}, {}
    if 'supported_efforts' in reasoning:
        levels = reasoning['supported_efforts'] or EFFORTS  # None means that every level is accepted.
        if reasoning.get('mandatory'):
            levels = [level for level in levels if level != 'none']
        traits = effort_traits(levels, reasoning.get('default_effort'))
    return {**traits, 'vision': 'image' in ((item.get('architecture') or {}).get('input_modalities') or ())}


def connected(key, store):
    """True when a credential (or an address) is already saved."""
    if key == 'chatgpt':
        return ChatGPTAccount(store).signed_in
    saved = store.get(f'ia_{key}') or {}
    return bool(saved.get('address') if key == 'local' else saved.get('key'))
