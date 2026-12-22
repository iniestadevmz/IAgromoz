"""
Fornecedor Claude (Anthropic) do Chat IA e do diagnóstico por foto.

Poupança de tokens:
- as instruções fixas (e a ferramenta do tempo) vão em `system`/`tools` com
  cache: a partir da segunda pergunta são lidas da cache a 10 % do preço;
- `effort` baixo (settings.CLAUDE_EFFORT): o modelo pensa pouco nas perguntas
  simples, que são a maioria;
- teto de resposta (`max_tokens`) e no máximo MAX_TOOL_ROUNDS chamadas de
  ferramenta por pergunta.
"""
import base64
import logging

import anthropic
from django.conf import settings

from .prompts import REFUSAL_TEXT
from .result import AIResult

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 2

_client = None


def is_configured():
    return bool(getattr(settings, 'ANTHROPIC_API_KEY', ''))


def _get_client():
    global _client
    if _client is None:
        # O SDK já repete os pedidos que falham por motivos temporários.
        _client = anthropic.Anthropic(
            api_key=settings.ANTHROPIC_API_KEY,
            timeout=getattr(settings, 'CLAUDE_TIMEOUT', 30.0),
            max_retries=2,
        )
    return _client


def _model():
    return getattr(settings, 'CLAUDE_MODEL', 'claude-haiku-5-5')


def _create(**kwargs):
    """Um pedido ao Claude; devolve a resposta ou None se falhou."""
    try:
        return _get_client().messages.create(**kwargs)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
            anthropic.NotFoundError) as e:
        # Chave ou modelo errados: é um erro de configuração, não temporário.
        logger.error("Claude mal configurado (%s): %s", type(e).__name__, e)
    except anthropic.RateLimitError as e:
        logger.warning("Claude sem quota (429) depois das repetições: %s", e)
    except anthropic.APIStatusError as e:
        logger.error("Claude respondeu %s: %s", e.status_code, e)
    except anthropic.APIConnectionError as e:
        logger.error("Sem ligação ao Claude: %s", e)
    return None


def _call(system, messages, max_tokens, tools=None, run_tool=None):
    """Faz o pedido (e as rondas de ferramenta) e devolve um AIResult.
    ok=False em qualquer falha, para o gateway tentar o fornecedor de reserva.
    run_tool(name, input) -> (texto, is_error)."""
    model = _model()
    tokens = dict(input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
    kwargs = dict(
        model=model,
        max_tokens=max_tokens,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": getattr(settings, 'CLAUDE_EFFORT', 'low')},
    )
    if tools:
        kwargs['tools'] = tools

    messages = list(messages)
    for round_ in range(MAX_TOOL_ROUNDS + 1):
        response = _create(messages=messages, **kwargs)
        if response is None:
            return AIResult.failed('claude', model, **tokens)
        usage = response.usage
        tokens['input_tokens'] += usage.input_tokens or 0
        tokens['output_tokens'] += usage.output_tokens or 0
        tokens['cache_read_tokens'] += getattr(usage, 'cache_read_input_tokens', 0) or 0
        tokens['cache_write_tokens'] += getattr(usage, 'cache_creation_input_tokens', 0) or 0

        if response.stop_reason == "tool_use" and run_tool and round_ < MAX_TOOL_ROUNDS:
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                text, is_error = run_tool(block.name, block.input or {})
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": text, "is_error": is_error})
            # A resposta vai de volta tal como veio (inclui o raciocínio).
            messages += [{"role": "assistant", "content": response.content},
                         {"role": "user", "content": results}]
            if round_ == MAX_TOOL_ROUNDS - 1:
                # Última ronda: responder já, sem pedir outra ferramenta.
                kwargs['tool_choice'] = {"type": "none"}
            continue
        break

    if response.stop_reason == "refusal":
        logger.warning("Claude recusou o pedido (%s). Request ID: %s",
                       getattr(response.stop_details, 'category', None),
                       response._request_id)
        return AIResult(text=REFUSAL_TEXT, ok=True, provider='claude', model=model, **tokens)

    text = "".join(b.text for b in response.content if b.type == "text").strip()
    if not text:
        logger.error("Claude sem texto (stop_reason=%s). Request ID: %s",
                     response.stop_reason, response._request_id)
        return AIResult.failed('claude', model, **tokens)
    if response.stop_reason == "max_tokens":
        logger.warning("Resposta do Claude cortada no teto de tokens. Request ID: %s",
                       response._request_id)
    return AIResult(text=text, ok=True, provider='claude', model=model, **tokens)


def chat(system, messages, tools=None, run_tool=None):
    return _call(system, messages, getattr(settings, 'CLAUDE_CHAT_MAX_TOKENS', 2048),
                 tools=tools, run_tool=run_tool)


def diagnose(system, note_text, image_bytes, mime_type='image/jpeg'):
    content = [
        {"type": "image", "source": {
            "type": "base64", "media_type": mime_type,
            "data": base64.standard_b64encode(image_bytes).decode('ascii'),
        }},
        {"type": "text", "text": note_text},
    ]
    return _call(system, [{"role": "user", "content": content}],
                 getattr(settings, 'CLAUDE_DIAGNOSIS_MAX_TOKENS', 2048))
