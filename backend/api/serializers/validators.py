"""
Validações partilhadas pelos serializers (P1 da análise de 19/12/2026).

Regra: todas as validações vivem no serializer e as mensagens estão em
português. Sem isto, valores grandes demais davam erro 500 na base de dados.
"""
import re
from decimal import Decimal

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

# Letras (com acentos), espaços, hífen e apóstrofo.
NAME_RE = re.compile(r"^[^\W\d_]+(?:[ '\-][^\W\d_]+)*$", re.UNICODE)
# Telemóvel moçambicano: 82–87 seguido de 7 dígitos, com ou sem +258.
PHONE_RE = re.compile(r"^(?:\+?258)?(8[2-7]\d{7})$")


def clean_text(value, field, min_len=None, max_len=None, required=True):
    """Tira espaços nas pontas e valida o tamanho."""
    text = (value or '').strip() if isinstance(value, str) or value is None else str(value).strip()
    if not text:
        if required:
            raise serializers.ValidationError('Este campo é obrigatório.')
        return ''
    if min_len and len(text) < min_len:
        raise serializers.ValidationError(f'{field} tem de ter pelo menos {min_len} caracteres.')
    if max_len and len(text) > max_len:
        raise serializers.ValidationError(f'{field} não pode ter mais de {max_len} caracteres.')
    return text


def clean_name(value, field='O nome'):
    text = clean_text(value, field, min_len=2, max_len=30)
    text = re.sub(r'\s+', ' ', text)
    if not NAME_RE.match(text):
        raise serializers.ValidationError(f'{field} só pode ter letras, espaços e hífen.')
    return text


def clean_phone(value, required=True):
    """Devolve o número no formato +2588XXXXXXXX."""
    raw = re.sub(r'[\s\-().]', '', str(value or ''))
    if not raw:
        if required:
            raise serializers.ValidationError('O contacto é obrigatório.')
        return ''
    m = PHONE_RE.match(raw)
    if not m:
        raise serializers.ValidationError('Contacto inválido. Use um número moçambicano, ex.: +258 84 123 4567.')
    return '+258' + m.group(1)


def clean_address(value, field='O endereço'):
    return clean_text(value, field, min_len=5, max_len=300)


def clean_email(value, instance=None):
    """Email em minúsculas e único sem olhar a maiúsculas."""
    from api.models.users import User
    email = (value or '').strip().lower()
    qs = User.objects.filter(email__iexact=email)
    if instance is not None:
        qs = qs.exclude(pk=instance.pk)
    if qs.exists():
        raise serializers.ValidationError('Já existe uma conta com este email.')
    return email


def check_password_strength(password, user=None):
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages))
    return password


def clean_positive_decimal(value, field, max_value, allow_zero=False):
    if value is None:
        raise serializers.ValidationError('Este campo é obrigatório.')
    value = Decimal(value)
    if value < 0 or (value == 0 and not allow_zero):
        raise serializers.ValidationError(
            f'{field} tem de ser maior ou igual a zero.' if allow_zero else f'{field} tem de ser maior que zero.'
        )
    if value > max_value:
        raise serializers.ValidationError(f'{field} não pode passar de {max_value}.')
    return value
