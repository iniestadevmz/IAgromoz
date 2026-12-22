"""
Celery: tarefas em segundo plano (expirar reservas, limpar auditoria e, nas
próximas fases, recolher o clima e enviar alertas).

Em produção correm dois processos além do gunicorn:
    celery -A iagromoz worker -l info
    celery -A iagromoz beat -l info
O agendamento está em settings.CELERY_BEAT_SCHEDULE.
"""
import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'iagromoz.settings')

app = Celery('iagromoz')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
