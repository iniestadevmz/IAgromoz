"""Tarefas Celery. Ver iagromoz/celery.py e settings.CELERY_BEAT_SCHEDULE."""
import logging

from celery import shared_task
from django.core.management import call_command

logger = logging.getLogger(__name__)


@shared_task
def expire_reservations():
    from api.services.reservations import expire_stale_reservations
    n = expire_stale_reservations()
    logger.info("Reservas expiradas: %s", n)
    return n


@shared_task
def cleanup_audit():
    call_command('cleanup_audit')
