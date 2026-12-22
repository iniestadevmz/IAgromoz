"""
GET /health/ — para o balanceador de carga e o monitor de disponibilidade.
200 quando a base de dados e a cache respondem; 503 quando alguma falha.
Não revela versões nem detalhes do erro.
"""
import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def health(request):
    checks = {}
    try:
        with connection.cursor() as cur:
            cur.execute('SELECT 1')
        checks['database'] = 'ok'
    except Exception:
        logger.exception("Health check: base de dados")
        checks['database'] = 'erro'
    try:
        cache.set('health-check', '1', 10)
        checks['cache'] = 'ok' if cache.get('health-check') == '1' else 'erro'
    except Exception:
        logger.exception("Health check: cache")
        checks['cache'] = 'erro'
    ok = all(v == 'ok' for v in checks.values())
    return JsonResponse({'status': 'ok' if ok else 'erro', **checks}, status=200 if ok else 503)
