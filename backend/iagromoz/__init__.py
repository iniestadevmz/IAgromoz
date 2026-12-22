# Carrega o Celery com o Django, para @shared_task usar esta app.
from .celery import app as celery_app

__all__ = ('celery_app',)
