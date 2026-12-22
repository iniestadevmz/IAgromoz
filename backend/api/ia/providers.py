"""
Fornecedor Gemini (Google). Desde a Fase 1 é a reserva do Claude: só é usado
quando o Claude não está configurado ou falha (ver api/ia/gateway.py), ou com
AI_PROVIDER=gemini.
"""
from google import genai
from django.conf import settings
import logging

from .result import AIResult

logger = logging.getLogger(__name__)

client = genai.Client(api_key=settings.GOOGLE_API_KEY)

MODEL = "gemini-3.1-flash-lite"


def is_configured():
    return bool(getattr(settings, 'GOOGLE_API_KEY', ''))


def _usage(response):
    meta = getattr(response, 'usage_metadata', None)
    return dict(
        input_tokens=getattr(meta, 'prompt_token_count', 0) or 0,
        output_tokens=getattr(meta, 'candidates_token_count', 0) or 0,
        cache_read_tokens=getattr(meta, 'cached_content_token_count', 0) or 0,
    )


def chat_gemini(prompt: str) -> AIResult:
    try:
        response = client.models.generate_content(model=MODEL, contents=prompt)
    except Exception as e:
        logger.exception("Erro ao chamar a API do Gemini: %s", str(e))
        return AIResult.failed('gemini', MODEL)
    if not response.text:
        logger.error("Gemini retornou uma resposta sem texto. Response ID: %s",
                     getattr(response, 'response_id', None))
        return AIResult.failed('gemini', MODEL, **_usage(response))
    return AIResult(text=response.text, ok=True, provider='gemini', model=MODEL,
                    **_usage(response))


def generate_response_google(prompt: str) -> str:
    result = chat_gemini(prompt)
    if result.ok:
        return result.text
    return "Desculpe, ocorreu um erro ao processar a sua pergunta. Tente novamente."


def diagnose_gemini(prompt: str, image_bytes: bytes, mime_type: str) -> AIResult:
    """Envia a foto e o pedido ao Gemini. Com ok=False o diagnóstico não é
    gravado nem conta para o limite do utilizador."""
    from google.genai import types
    contents = [types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt]
    # Poupança: a foto em resolução média gasta metade dos tokens da resolução
    # por omissão; o raciocínio fica baixo e a resposta tem um teto.
    cheap = types.GenerateContentConfig(
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        max_output_tokens=1024,
    )
    try:
        try:
            response = client.models.generate_content(
                model=MODEL, contents=contents, config=cheap)
        except Exception as e:
            # Se o modelo recusar estas opções (400), tenta uma vez sem elas.
            if getattr(e, 'code', None) != 400:
                raise
            logger.warning("Gemini recusou a configuração económica: %s", e)
            response = client.models.generate_content(model=MODEL, contents=contents)
        if not response.text:
            logger.error("Gemini sem texto no diagnóstico. Response ID: %s",
                         getattr(response, 'response_id', None))
            return AIResult.failed('gemini', MODEL)
        return AIResult(text=response.text, ok=True, provider='gemini', model=MODEL,
                        **_usage(response))
    except Exception as e:
        logger.exception("Erro ao chamar o Gemini no diagnóstico: %s", str(e))
        return AIResult.failed('gemini', MODEL)


def generate_diagnosis_google(prompt: str, image_bytes: bytes, mime_type: str):
    """Compatibilidade: devolve (texto, ok)."""
    result = diagnose_gemini(prompt, image_bytes, mime_type)
    return result.text, result.ok
