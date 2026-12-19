"""
Diagnóstico por foto: o agricultor envia a foto de uma planta (ou animal) e o
Gemini sugere o problema provável e o que fazer.

Cada diagnóstico é uma chamada paga ao Gemini, por isso há um limite mensal
por conta. Enquanto o backend não tiver planos, o limite vem do perfil
(settings.PHOTO_DIAGNOSIS_LIMITS). Quando houver planos, basta trocar
`monthly_limit()` para ler o direito `photo_diagnoses_per_month` do plano.
"""
from datetime import datetime
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone

from api.models.chat import ChatMessage

DEFAULT_LIMITS = {'NORMAL': 3, 'PRODUCER': 15, 'SELLER': 5, 'ADMIN': None}
MAX_SIDE = 1280          # px: chega para o diagnóstico e poupa dados e custo
JPEG_QUALITY = 82
MAX_NOTE_LENGTH = 500

PROMPT = (
    "És o IAgromoz, assistente agrícola para pequenos agricultores de Moçambique. "
    "Analisa a foto. Responde em português de Moçambique, com frases curtas e "
    "palavras simples, neste formato:\n\n"
    "**O que vejo:** (planta ou animal, parte afetada, sinais visíveis)\n"
    "**Problema provável:** (nome comum e, se souberes, o científico; diz se tens "
    "pouca, média ou muita certeza)\n"
    "**Porque acontece:** (causa em 1 ou 2 frases)\n"
    "**O que fazer agora:** (passos práticos; primeiro medidas culturais e "
    "naturais, depois produtos, só se necessário, indicando o tipo de produto "
    "à venda nas lojas agrícolas e o cuidado no uso)\n"
    "**Como evitar:** (prevenção)\n"
    "**Quando pedir ajuda:** (quando falar com o extensionista do SDAE)\n\n"
    "Se a foto não mostrar uma planta, cultura ou animal de criação, ou estiver "
    "demasiado escura ou desfocada para ver, diz isso numa frase e pede outra "
    "foto, mais de perto e com boa luz. Não inventes um diagnóstico."
)


def month_start(now=None):
    now = timezone.localtime(now or timezone.now())
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month_start(now=None):
    start = month_start(now)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return start.replace(year=year, month=month)


def monthly_limit(user):
    """None = sem limite."""
    limits = getattr(settings, 'PHOTO_DIAGNOSIS_LIMITS', DEFAULT_LIMITS)
    role = getattr(user, 'role', 'NORMAL') or 'NORMAL'
    return limits.get(role, limits.get('NORMAL', 0))


def quota(user):
    limit = monthly_limit(user)
    used = ChatMessage.objects.filter(
        user=user, is_bot=False, timestamp__gte=month_start(),
    ).exclude(image='').exclude(image__isnull=True).count()
    return {
        'used': used,
        'limit': limit,
        'remaining': None if limit is None else max(limit - used, 0),
        'resets_at': next_month_start().isoformat(),
    }


def prepare_image(uploaded):
    """Reduz a foto para no máximo MAX_SIDE px e grava-a em JPEG.
    Devolve (bytes, ContentFile) — os mesmos bytes vão ao Gemini e ao arquivo."""
    from PIL import Image, ImageOps
    uploaded.seek(0)
    with Image.open(uploaded) as img:
        img = ImageOps.exif_transpose(img)   # respeita a rotação do telemóvel
        img = img.convert('RGB')
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = BytesIO()
        img.save(buf, format='JPEG', quality=JPEG_QUALITY, optimize=True)
    data = buf.getvalue()
    name = f"diag_{datetime.now():%Y%m%d%H%M%S}.jpg"
    return data, ContentFile(data, name=name)


def build_prompt(note):
    if note:
        return PROMPT + f"\n\nO agricultor diz: \"{note}\""
    return PROMPT
