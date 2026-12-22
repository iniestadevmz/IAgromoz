"""
Diagnóstico por foto: o agricultor envia a foto de uma planta (ou animal) e o
Gemini sugere o problema provável e o que fazer.

Cada diagnóstico é uma chamada paga ao Gemini, por isso há dois limites por
conta, que dependem do perfil (settings.PHOTO_DIAGNOSIS_LIMITS):

- por período: o período começa no primeiro diagnóstico e dura
  PHOTO_DIAGNOSIS_PERIOD_HOURS (10 h). Quando acaba, o contador volta a zero.
- por dia: dia de calendário em Maputo (00:00 às 23:59).

Com períodos de 10 h cabem no máximo 3 num dia (00h, 10h, 20h): por isso o
Produtor (5 por período, 15 por dia) pode gastar os 5, esperar, e voltar a
usar mais tarde no mesmo dia.

Quando houver planos, basta trocar `limits_for()` para ler do plano.
"""
import hashlib
from datetime import datetime, timedelta
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import Q
from django.utils import timezone

from api.models.chat import ChatMessage

# None = sem limite
DEFAULT_LIMITS = {
    'NORMAL':   {'per_period': 3, 'per_day': 6},
    'PRODUCER': {'per_period': 5, 'per_day': 15},
    'SELLER':   {'per_period': 4, 'per_day': 10},
    'ADMIN':    None,
}
DEFAULT_PERIOD_HOURS = 10

# Perguntas de texto ao Chat IA: muito mais baratas do que uma foto (cerca de
# $0,0004 cada com o Claude Haiku), mas também com teto, para um só utilizador
# não fazer disparar a conta. Mesmo período de 10 h. settings.CHAT_TEXT_LIMITS.
DEFAULT_TEXT_LIMITS = {
    'NORMAL':   {'per_period': 15, 'per_day': 30},
    'PRODUCER': {'per_period': 40, 'per_day': 100},
    'SELLER':   {'per_period': 25, 'per_day': 60},
    'ADMIN':    None,
}

# Custo: o Gemini cobra a foto por "tokens". 1024 px chega para ver manchas,
# fungos e pragas nas folhas, e grava-se um ficheiro pequeno.
MAX_SIDE = 1024
JPEG_QUALITY = 80
MIN_SIDE = 200           # px: mais pequena do que isto não dá para diagnosticar
MIN_BRIGHTNESS = 25      # 0-255: abaixo disto a foto está praticamente preta
MAX_NOTE_LENGTH = 500

PROMPT = (
    "És o IAgromoz, assistente agrícola para pequenos agricultores de Moçambique. "
    "Analisa a foto. Responde em português de Moçambique, com frases curtas e "
    "palavras simples, no máximo 180 palavras, neste formato:\n\n"
    "**O que vejo:** (planta ou animal, parte afetada, sinais visíveis)\n"
    "**Problema provável:** (nome comum; diz se tens pouca, média ou muita certeza)\n"
    "**O que fazer agora:** (2 a 4 passos práticos; primeiro medidas naturais, "
    "depois o tipo de produto à venda nas lojas agrícolas, só se necessário)\n"
    "**Como evitar:** (1 ou 2 frases)\n"
    "**Quando pedir ajuda:** (quando falar com o extensionista do SDAE)\n\n"
    "Se a foto não mostrar uma planta, cultura ou animal de criação, ou estiver "
    "desfocada demais para ver, diz isso numa frase e pede outra foto, mais de "
    "perto e com boa luz. Não inventes um diagnóstico."
)


class BadPhoto(Exception):
    """Foto que nem vale a pena enviar ao Gemini (poupa a chamada)."""


# ─── Limites ──────────────────────────────────────────────────────────────────

def period_hours():
    return getattr(settings, 'PHOTO_DIAGNOSIS_PERIOD_HOURS', DEFAULT_PERIOD_HOURS)


def limits_for(user, kind='photo'):
    """{'per_period': n, 'per_day': n} ou None (sem limite).
    kind: 'photo' (diagnóstico por foto) ou 'text' (pergunta escrita)."""
    if kind == 'text':
        limits = getattr(settings, 'CHAT_TEXT_LIMITS', DEFAULT_TEXT_LIMITS)
    else:
        limits = getattr(settings, 'PHOTO_DIAGNOSIS_LIMITS', DEFAULT_LIMITS)
    role = getattr(user, 'role', 'NORMAL') or 'NORMAL'
    return limits.get(role, limits.get('NORMAL'))


def _diagnoses(user):
    return ChatMessage.objects.filter(user=user, is_bot=False) \
        .exclude(image='').exclude(image__isnull=True)


def _questions(user):
    """Perguntas de texto (mensagens do utilizador sem foto)."""
    return ChatMessage.objects.filter(user=user, is_bot=False) \
        .filter(Q(image='') | Q(image__isnull=True))


def _used(user, kind):
    return _questions(user) if kind == 'text' else _diagnoses(user)


def _day_start(now):
    return timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)


def _period_start(user, now, kind='photo'):
    """Início do período ativo, ou None se não há nenhum.
    Um período começa no primeiro diagnóstico feito fora de outro período."""
    length = timedelta(hours=period_hours())
    times = _used(user, kind).filter(timestamp__gte=now - 5 * length) \
        .order_by('timestamp').values_list('timestamp', flat=True)
    start = None
    for t in times:
        if start is None or t >= start + length:
            start = t
    if start is not None and now < start + length:
        return start
    return None


def quota(user, now=None, kind='photo'):
    now = now or timezone.now()
    limits = limits_for(user, kind)
    if limits is None:
        return {'unlimited': True, 'remaining': None, 'period_hours': period_hours(),
                'period': None, 'day': None, 'available_at': None}

    length = timedelta(hours=period_hours())
    used = _used(user, kind)
    p_start = _period_start(user, now, kind)
    p_used = used.filter(timestamp__gte=p_start).count() if p_start else 0
    p_resets = (p_start + length) if p_start else None

    d_start = _day_start(now)
    d_used = used.filter(timestamp__gte=d_start).count()
    d_resets = d_start + timedelta(days=1)

    p_left = max(limits['per_period'] - p_used, 0)
    d_left = max(limits['per_day'] - d_used, 0)
    remaining = min(p_left, d_left)

    # Quando volta a poder enviar: depois de acabarem os limites esgotados.
    available_at = None
    if remaining == 0:
        blocked = [t for t, left in ((p_resets, p_left), (d_resets, d_left))
                   if left == 0 and t is not None]
        available_at = max(blocked)

    iso = lambda t: timezone.localtime(t).isoformat() if t else None
    return {
        'unlimited': False,
        'remaining': remaining,
        'period_hours': period_hours(),
        'period': {'limit': limits['per_period'], 'used': p_used, 'resets_at': iso(p_resets)},
        'day': {'limit': limits['per_day'], 'used': d_used, 'resets_at': iso(d_resets)},
        'available_at': iso(available_at),
    }


def limit_message(q, now=None, kind='photo'):
    now = timezone.localtime(now or timezone.now())
    when = timezone.localtime(datetime.fromisoformat(q['available_at']))
    hour = when.strftime('%H:%M')
    if when.date() == now.date():
        quando = f"às {hour}"
    elif when.date() == now.date() + timedelta(days=1):
        quando = f"amanhã às {hour}"
    else:
        quando = f"no dia {when:%d/%m} às {hour}"
    if kind == 'text':
        if q['day']['used'] >= q['day']['limit']:
            usou = f"as {q['day']['limit']} perguntas de hoje"
        else:
            usou = f"as {q['period']['limit']} perguntas deste período de {q['period_hours']} horas"
        return f"Já usou {usou}. Pode voltar a perguntar {quando}."
    if q['day']['used'] >= q['day']['limit']:
        usou = f"os {q['day']['limit']} diagnósticos por foto de hoje"
    else:
        usou = f"os {q['period']['limit']} diagnósticos por foto deste período de {q['period_hours']} horas"
    return f"Já usou {usou}. Pode voltar a enviar fotos {quando}. Até lá pode perguntar por texto."


# ─── Foto ─────────────────────────────────────────────────────────────────────

def prepare_image(uploaded):
    """Reduz a foto para no máximo MAX_SIDE px e grava-a em JPEG.
    Devolve (bytes, ContentFile, hash). Os mesmos bytes vão ao Gemini e ao
    arquivo. Levanta BadPhoto se a foto não serve, sem gastar uma chamada."""
    from PIL import Image, ImageOps, ImageStat
    uploaded.seek(0)
    with Image.open(uploaded) as img:
        img = ImageOps.exif_transpose(img)   # respeita a rotação do telemóvel
        img = img.convert('RGB')
        if min(img.size) < MIN_SIDE:
            raise BadPhoto("A foto é muito pequena. Tire outra mais de perto.")
        if ImageStat.Stat(img.convert('L')).mean[0] < MIN_BRIGHTNESS:
            raise BadPhoto("A foto está muito escura. Tire outra com mais luz.")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = BytesIO()
        img.save(buf, format='JPEG', quality=JPEG_QUALITY, optimize=True)
    data = buf.getvalue()
    name = f"diag_{datetime.now():%Y%m%d%H%M%S}.jpg"
    return data, ContentFile(data, name=name), hashlib.sha256(data).hexdigest()


def find_repeated(user, image_hash, now=None):
    """A mesma foto já analisada nas últimas horas: devolve (pergunta, resposta)
    para mostrar outra vez, sem nova chamada ao Gemini."""
    now = now or timezone.now()
    since = now - timedelta(hours=period_hours())
    asked = _diagnoses(user).filter(image_hash=image_hash, timestamp__gte=since) \
        .order_by('-timestamp').first()
    if not asked:
        return None
    answer = ChatMessage.objects.filter(
        session=asked.session, is_bot=True, timestamp__gte=asked.timestamp,
    ).order_by('timestamp').first()
    return (asked, answer) if answer else None


def build_prompt(note):
    if note:
        return PROMPT + f"\n\nO agricultor diz: \"{note}\""
    return PROMPT
