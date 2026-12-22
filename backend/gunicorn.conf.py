"""
Configuração do gunicorn em produção:  gunicorn iagromoz.wsgi

Threads (gthread): uma pergunta ao Chat IA espera 3 a 15 s pela resposta da
IA. Com processos simples, cada espera prendia um processo inteiro e 4
perguntas ao mesmo tempo bloqueavam o site. Com threads, cada processo atende
vários pedidos enquanto espera.
"""
import multiprocessing
import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
worker_class = 'gthread'
workers = int(os.getenv('WEB_CONCURRENCY', min(multiprocessing.cpu_count() * 2 + 1, 5)))
threads = int(os.getenv('GUNICORN_THREADS', '8'))
timeout = int(os.getenv('GUNICORN_TIMEOUT', '60'))    # a IA pode demorar
graceful_timeout = 30
keepalive = 5
max_requests = 1000            # recicla processos (evita fugas de memória)
max_requests_jitter = 100
accesslog = '-'                # logs para stdout
errorlog = '-'
# Aceita X-Forwarded-* do proxy à frente (o Django decide em quem confia
# através de TRUSTED_PROXY_COUNT).
forwarded_allow_ips = os.getenv('FORWARDED_ALLOW_IPS', '127.0.0.1')
