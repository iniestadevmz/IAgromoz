"""
Ponto de entrada único da IA: as views só chamam `answer_chat` e `diagnose`.

- Fornecedor principal em settings.AI_PROVIDER ('claude' ou 'gemini').
- Se falhar (ou não tiver chave), tenta o outro, a não ser que
  AI_FALLBACK=False. Assim uma falha do Claude não deixa o agricultor sem
  resposta.
- O contexto (perfil, província, distrito, data e época do ano) vai numa
  linha no início da pergunta, nunca nas instruções fixas, para não estragar
  a cache. Nunca se envia o nome, o email nem o telefone.
"""
import logging

from django.conf import settings
from django.utils import timezone

from . import claude, diagnosis, providers, weather
from .prompts import SYSTEM_CHAT, WEATHER_TOOL, WEATHER_WORDS
from .result import AIResult

logger = logging.getLogger(__name__)

# Só as últimas mensagens: o histórico inteiro fazia o custo crescer a cada
# pergunta.
HISTORY_LIMIT = 10

ROLE_LABELS = {
    'NORMAL': 'utilizador',
    'PRODUCER': 'produtor',
    'SELLER': 'vendedor',
    'ADMIN': 'administrador',
}
MONTHS = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
          'agosto', 'setembro', 'outubro', 'novembro', 'dezembro']


def _season(month):
    if month in (11, 12, 1, 2, 3):
        return 'época chuvosa'
    if month == 4:
        return 'fim da época chuvosa'
    if month == 10:
        return 'fim da época seca, início das chuvas'
    return 'época seca'


def _context_line(user, now=None):
    now = timezone.localtime(now or timezone.now())
    parts = [f"perfil {ROLE_LABELS.get(getattr(user, 'role', ''), 'utilizador')}"]
    district = getattr(user, 'district', None)
    if district is not None:
        parts.append(f"província de {district.province.name}, distrito de {district.name}")
    else:
        parts.append("localização não indicada (responder para Moçambique em geral)")
    parts.append(f"data {now.day} de {MONTHS[now.month - 1]} de {now.year} ({_season(now.month)})")
    return "[Contexto: " + "; ".join(parts) + "]"


def _history(session):
    if session is None:
        return []
    recent = list(session.messages.order_by('-timestamp')[:HISTORY_LIMIT])
    turns = [{"role": "assistant" if m.is_bot else "user", "content": m.message}
             for m in reversed(recent) if m.message]
    # A conversa enviada ao Claude tem de começar pelo utilizador.
    while turns and turns[0]["role"] == "assistant":
        turns.pop(0)
    return turns


def _order():
    primary = getattr(settings, 'AI_PROVIDER', 'claude')
    order = ['claude', 'gemini'] if primary != 'gemini' else ['gemini', 'claude']
    if not getattr(settings, 'AI_FALLBACK', True):
        order = order[:1]
    configured = {'claude': claude.is_configured(), 'gemini': providers.is_configured()}
    return [p for p in order if configured[p]]


def _run(attempts):
    """attempts: {'claude': fn, 'gemini': fn}. Tenta pela ordem configurada."""
    order = _order()
    if not order:
        logger.error("Nenhum fornecedor de IA configurado (ANTHROPIC_API_KEY / GOOGLE_API_KEY).")
        return AIResult.failed('', '')
    result = None
    for name in order:
        result = attempts[name]()
        if result.ok:
            if name != order[0]:
                logger.warning("IA de reserva usada: %s (o %s falhou).", name, order[0])
            return result
    return result


NO_LOCATION = ("Localização exata não disponível: o utilizador não autorizou a "
               "localização do telemóvel. Responde em termos gerais para a região "
               "do contexto e pede-lhe para tocar em 'Usar a minha localização'.")


def _weather_tool(location, now=None):
    """Executor da ferramenta obter_tempo. location = (lat, lon) ou None."""
    def run(name, tool_input):
        if name != WEATHER_TOOL['name']:
            return f"Ferramenta desconhecida: {name}", True
        if location is None:
            return NO_LOCATION, False
        try:
            return weather.forecast_text(*location, days=tool_input.get('dias', 3), now=now), False
        except weather.WeatherUnavailable:
            return ("O serviço do tempo não respondeu agora. Responde sem dados do "
                    "tempo e diz que não foi possível obter a previsão."), True
    return run


def answer_chat(user, session, message, location=None, now=None):
    """Responde a uma pergunta de texto. `session` é a conversa (sem a
    pergunta atual gravada ainda). `location` = (lat, lon) já arredondados,
    se o utilizador autorizou a localização do telemóvel."""
    history = _history(session)
    question = f"{_context_line(user, now)}\n\n{message}"
    run_tool = _weather_tool(location, now)

    def via_claude():
        return claude.chat(SYSTEM_CHAT, history + [{"role": "user", "content": question}],
                           tools=[WEATHER_TOOL], run_tool=run_tool)

    def via_gemini():
        # O Gemini não usa a ferramenta: se a pergunta parece ser sobre o
        # tempo, a previsão vai já no texto.
        lines = [SYSTEM_CHAT, ""]
        if any(w in message.lower() for w in WEATHER_WORDS):
            forecast, _ = run_tool(WEATHER_TOOL['name'], {'dias': 3})
            lines += [f"Resultado da ferramenta obter_tempo:\n{forecast}", ""]
        for turn in history:
            who = "Assistente" if turn["role"] == "assistant" else "Utilizador"
            lines.append(f"{who}: {turn['content']}")
        lines.append(f"Utilizador: {question}")
        lines.append("Assistente:")
        return providers.chat_gemini("\n".join(lines))

    return _run({'claude': via_claude, 'gemini': via_gemini})


def diagnose(user, note, image_bytes, mime_type='image/jpeg', now=None):
    """Diagnóstico por foto (a foto já reduzida por diagnosis.prepare_image)."""
    context = _context_line(user, now)

    def via_claude():
        text = f'{context}\n\nO agricultor diz: "{note}"' if note else f"{context}\n\nAnalisa esta foto."
        return claude.diagnose(diagnosis.PROMPT, text, image_bytes, mime_type)

    def via_gemini():
        return providers.diagnose_gemini(f"{diagnosis.build_prompt(note)}\n\n{context}",
                                         image_bytes, mime_type)

    return _run({'claude': via_claude, 'gemini': via_gemini})
