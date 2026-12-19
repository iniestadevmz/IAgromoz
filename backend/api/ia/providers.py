from google import genai
from django.conf import settings
import logging

logger = logging.getLogger(__name__)

client = genai.Client(api_key=settings.GOOGLE_API_KEY)


def generate_response_google(prompt: str) -> str:
    try:
        response = client.models.generate_content(
            model="gemini-3.1-flash-lite",
            contents=prompt,
        )

        # Verifica se a API realmente retornou texto
        if not response.text:
            logger.error(
                "Gemini retornou uma resposta sem texto. "
                f"Response ID: {getattr(response, 'response_id', None)}"
            )

            return "Desculpe, não consegui gerar uma resposta neste momento."

        logger.info(
            "Gemini respondeu com sucesso. "
            f"Response ID: {getattr(response, 'response_id', None)}"
        )

        return response.text

    except Exception as e:
        logger.exception("Erro ao chamar a API do Gemini: %s", str(e))

        return "Desculpe, ocorreu um erro ao processar a sua pergunta. Tente novamente."


def generate_diagnosis_google(prompt: str, image_bytes: bytes, mime_type: str):
    """Envia a foto e o pedido ao Gemini. Devolve (texto, ok): com ok=False o
    diagnóstico não é gravado nem conta para o limite do utilizador."""
    from google.genai import types
    try:
        response = client.models.generate_content(
            model="gemini-3.1-flash-lite",
            contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt],
        )
        if not response.text:
            logger.error("Gemini sem texto no diagnóstico. Response ID: %s",
                         getattr(response, 'response_id', None))
            return "", False
        return response.text, True
    except Exception as e:
        logger.exception("Erro ao chamar o Gemini no diagnóstico: %s", str(e))
        return "", False