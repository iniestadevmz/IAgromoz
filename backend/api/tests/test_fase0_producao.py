"""Fase 0: IP real atrás de proxy, rate limit, /health/ e tarefas Celery."""
from unittest.mock import patch

from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from rest_framework.test import APITestCase

from api.middleware import get_client_ip


class ClientIpTests(TestCase):
    def req(self, xff=None, remote='10.0.0.5'):
        meta = {'REMOTE_ADDR': remote}
        if xff is not None:
            meta['HTTP_X_FORWARDED_FOR'] = xff
        return RequestFactory().get('/', **meta)

    @override_settings(TRUSTED_PROXY_COUNT=0)
    def test_without_proxy_headers_are_ignored(self):
        # Sem proxy, qualquer pessoa pode mandar X-Forwarded-For.
        self.assertEqual(get_client_ip(self.req('1.2.3.4')), '10.0.0.5')

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_one_proxy_uses_the_ip_it_added(self):
        # O cliente inventou "6.6.6.6"; o proxy acrescentou o IP real no fim.
        self.assertEqual(get_client_ip(self.req('6.6.6.6, 41.220.1.9')), '41.220.1.9')
        self.assertEqual(get_client_ip(self.req('41.220.1.9')), '41.220.1.9')

    @override_settings(TRUSTED_PROXY_COUNT=2)
    def test_two_proxies(self):
        self.assertEqual(get_client_ip(self.req('6.6.6.6, 41.220.1.9, 172.16.0.2')), '41.220.1.9')
        # Cabeçalho mais curto do que o número de proxies: não confia.
        self.assertEqual(get_client_ip(self.req('41.220.1.9')), '10.0.0.5')

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_garbage_falls_back_to_remote_addr(self):
        self.assertEqual(get_client_ip(self.req('nao-e-um-ip')), '10.0.0.5')
        self.assertEqual(get_client_ip(self.req()), '10.0.0.5')


@override_settings(TRUSTED_PROXY_COUNT=1)
class LoginRateLimitBehindProxyTests(APITestCase):
    def setUp(self):
        cache.clear()

    def login(self, xff):
        return self.client.post('/api/token/', {'email': 'x@t.test', 'password': 'errada'},
                                format='json', HTTP_X_FORWARDED_FOR=xff)

    def test_spoofed_header_does_not_reset_the_limit(self):
        # Mudar a primeira parte do X-Forwarded-For não dá tentativas novas.
        codes = [self.login(f'9.9.9.{i}, 41.220.1.9').status_code for i in range(7)]
        self.assertEqual(codes[-1], 429, codes)

    def test_different_clients_have_separate_limits(self):
        for _ in range(6):
            self.login('41.220.1.9')
        self.assertNotEqual(self.login('41.220.1.10').status_code, 429)


class HealthTests(TestCase):
    def test_ok(self):
        r = self.client.get('/health/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'status': 'ok', 'database': 'ok', 'cache': 'ok'})

    def test_cache_down_returns_503(self):
        with patch('api.views.health.cache.set', side_effect=ConnectionError('redis em baixo')):
            r = self.client.get('/health/')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['cache'], 'erro')
        self.assertNotIn('redis', r.content.decode())   # não revela detalhes

    def test_health_is_not_counted_as_a_visit(self):
        from api.models.visits import PageVisit
        self.client.get('/health/')
        self.assertEqual(PageVisit.objects.count(), 0)


class CeleryTasksTests(TestCase):
    def test_tasks_are_registered_and_scheduled(self):
        from django.conf import settings
        from iagromoz.celery import app
        app.loader.import_default_modules()
        for entry in settings.CELERY_BEAT_SCHEDULE.values():
            self.assertIn(entry['task'], app.tasks)

    @patch('api.services.reservations.expire_stale_reservations', return_value=3)
    def test_expire_reservations_task(self, expire):
        from api.tasks import expire_reservations
        self.assertEqual(expire_reservations.delay().get(), 3)
        expire.assert_called_once()


@override_settings(TRUSTED_PROXY_COUNT=0)
class LoginRateLimitWithoutProxyTests(APITestCase):
    def setUp(self):
        cache.clear()

    def test_rotating_forwarded_header_does_not_bypass(self):
        codes = [self.client.post('/api/token/', {'email': 'x@t.test', 'password': 'errada'},
                                  format='json', HTTP_X_FORWARDED_FOR=f'9.9.9.{i}').status_code
                 for i in range(7)]
        self.assertEqual(codes[-1], 429, codes)
