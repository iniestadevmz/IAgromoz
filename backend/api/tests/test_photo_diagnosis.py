"""Diagnóstico por foto no Chat IA (POST/GET /api/chat/diagnose/)."""
from datetime import datetime
from io import BytesIO
from itertools import count
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from api.ia import diagnosis
from api.ia.result import AIResult
from api.models.users import User
from api.models.chat import ChatMessage, ChatSession

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']
MEMORY_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
LIMITS = {
    'NORMAL':   {'per_period': 3, 'per_day': 6},
    'PRODUCER': {'per_period': 5, 'per_day': 15},
    'SELLER':   {'per_period': 4, 'per_day': 10},
    'ADMIN':    None,
}
URL = '/api/chat/diagnose/'
GEMINI = 'api.views.chat.gateway.diagnose'


def ai(text, ok=True):
    return AIResult(text=text, ok=ok, provider='claude', model='claude-haiku-5-5',
                    input_tokens=1200, output_tokens=300)
MAPUTO = ZoneInfo('Africa/Maputo')
_shade = count(0, 9)


def photo(size=(2000, 1500), color=None, name='folha.jpg'):
    """Cada chamada dá uma foto diferente (senão contava como repetida)."""
    from PIL import Image
    buf = BytesIO()
    Image.new('RGB', size, color or (40, next(_shade) % 198 + 50, 40)).save(buf, format='JPEG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg')


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=MAPUTO)


def user(email, role):
    return User.objects.create_user(email=email, password='x', first_name='Ana',
                                    last_name='Silva', role=role)


@override_settings(PASSWORD_HASHERS=FAST_HASH, PHOTO_DIAGNOSIS_LIMITS=LIMITS,
                   PHOTO_DIAGNOSIS_PERIOD_HOURS=10)
class PeriodAndDayLimitTests(TestCase):
    """Os limites com horas fixas: período de 10 h + dia de calendário."""

    def add(self, u, when, n=1):
        s, _ = ChatSession.objects.get_or_create(user=u, title='t')
        for _ in range(n):
            m = ChatMessage.objects.create(session=s, user=u, is_bot=False,
                                           message='x', image='iagromoz/diagnoses/x.jpg')
            ChatMessage.objects.filter(pk=m.pk).update(timestamp=when)

    def test_producer_gets_three_periods_of_five_in_a_day(self):
        u = user('p@t.test', 'PRODUCER')
        self.assertEqual(diagnosis.quota(u, now=at(10, 0))['remaining'], 5)
        self.add(u, at(10, 0, 5), 5)
        q = diagnosis.quota(u, now=at(10, 9))
        self.assertEqual(q['remaining'], 0)
        self.assertEqual(q['available_at'], at(10, 10, 5).isoformat())
        # 10 horas depois do primeiro, o período volta a zero.
        self.assertEqual(diagnosis.quota(u, now=at(10, 10, 6))['remaining'], 5)
        self.add(u, at(10, 10, 6), 5)
        self.add(u, at(10, 20, 10), 5)
        q = diagnosis.quota(u, now=at(10, 20, 30))
        self.assertEqual((q['remaining'], q['day']['used']), (0, 15))
        # Dia e período esgotados: só depois do fim do período (06:10).
        self.assertEqual(q['available_at'], at(11, 6, 10).isoformat())
        self.assertIn('15 diagnósticos por foto de hoje', diagnosis.limit_message(q, now=at(10, 20, 30)))
        self.assertIn('amanhã às 06:10', diagnosis.limit_message(q, now=at(10, 20, 30)))

    def test_normal_daily_limit_stops_the_third_period(self):
        u = user('n@t.test', 'NORMAL')
        self.add(u, at(10, 8), 3)
        q = diagnosis.quota(u, now=at(10, 9))
        self.assertEqual(q['remaining'], 0)
        self.assertIn('período de 10 horas', diagnosis.limit_message(q, now=at(10, 9)))
        self.assertIn('às 18:00', diagnosis.limit_message(q, now=at(10, 9)))
        self.add(u, at(10, 18), 3)
        q = diagnosis.quota(u, now=at(10, 23))
        self.assertEqual((q['remaining'], q['day']['used']), (0, 6))
        # No dia seguinte o período das 18:00 ainda corre até às 04:00.
        self.assertEqual(diagnosis.quota(u, now=at(11, 3))['remaining'], 0)
        self.assertEqual(diagnosis.quota(u, now=at(11, 4, 1))['remaining'], 3)

    def test_seller_and_admin(self):
        s = user('s@t.test', 'SELLER')
        self.add(s, at(10, 0), 4)
        self.add(s, at(10, 10), 4)
        q = diagnosis.quota(s, now=at(10, 20))
        self.assertEqual(q['remaining'], 2)   # novo período, mas o dia só deixa 10
        a = user('a@t.test', 'ADMIN')
        self.add(a, at(10, 0), 30)
        self.assertTrue(diagnosis.quota(a, now=at(10, 1))['unlimited'])

    def test_text_messages_do_not_count(self):
        u = user('t@t.test', 'NORMAL')
        s = ChatSession.objects.create(user=u, title='t')
        ChatMessage.objects.create(session=s, user=u, is_bot=False, message='pergunta')
        self.assertEqual(diagnosis.quota(u)['remaining'], 3)


@override_settings(PASSWORD_HASHERS=FAST_HASH, STORAGES=MEMORY_STORAGE,
                   PHOTO_DIAGNOSIS_LIMITS=LIMITS, PHOTO_DIAGNOSIS_PERIOD_HOURS=10)
class PhotoDiagnosisApiTests(APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()   # o Chat IA também limita pedidos por minuto
        self.user = user('n@t.test', 'NORMAL')
        self.client.force_authenticate(self.user)

    def post(self, image=None, **extra):
        data = {'image': image or photo()}
        data.update(extra)
        return self.client.post(URL, data, format='multipart')

    def test_requires_login(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(URL).status_code, 401)

    @patch(GEMINI, return_value=ai('**O que vejo:** folha de milho', ok=True))
    def test_diagnosis_is_saved_as_conversation(self, gemini):
        r = self.post(note='Manchas amarelas nas folhas')
        self.assertEqual(r.status_code, 201, r.data)
        user_msg, bot_msg = r.data['messages']
        self.assertTrue(user_msg['image'])
        self.assertEqual(user_msg['message'], 'Manchas amarelas nas folhas')
        self.assertIn('folha de milho', bot_msg['message'])
        self.assertEqual(r.data['quota']['remaining'], 2)
        self.assertEqual(r.data['quota']['period']['used'], 1)
        _user, note, data, mime = gemini.call_args.args
        self.assertIn('Manchas amarelas', note)
        self.assertEqual(mime, 'image/jpeg')
        from PIL import Image
        self.assertLessEqual(max(Image.open(BytesIO(data)).size), diagnosis.MAX_SIDE)
        self.assertEqual(ChatSession.objects.get(user=self.user).title, 'Manchas amarelas nas folhas')

    @patch(GEMINI, return_value=ai('ok', ok=True))
    def test_period_limit_returns_429_with_when(self, _):
        for _ in range(3):
            self.assertEqual(self.post().status_code, 201)
        r = self.post()
        self.assertEqual(r.status_code, 429)
        self.assertIn('Pode voltar a enviar fotos', r.data['error'])
        self.assertTrue(r.data['quota']['available_at'])

    @patch(GEMINI, return_value=ai('ok', ok=True))
    def test_same_photo_again_is_not_sent_nor_counted(self, gemini):
        img = photo(color=(30, 120, 30))
        self.assertEqual(self.post(image=img).status_code, 201)
        img.seek(0)
        r = self.post(image=img)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['repeated'])
        self.assertEqual(r.data['messages'][1]['message'], 'ok')
        self.assertEqual(gemini.call_count, 1)
        self.assertEqual(self.client.get(URL).data['remaining'], 2)

    @patch(GEMINI, return_value=ai('ok', ok=True))
    def test_unusable_photos_never_reach_gemini(self, gemini):
        dark = self.post(image=photo(color=(5, 5, 5)))
        self.assertEqual(dark.status_code, 400)
        self.assertIn('escura', dark.data['error'])
        tiny = self.post(image=photo(size=(120, 90)))
        self.assertEqual(tiny.status_code, 400)
        fake = SimpleUploadedFile('x.jpg', b'nao sou uma imagem', content_type='image/jpeg')
        self.assertEqual(self.post(image=fake).status_code, 400)
        self.assertEqual(self.client.post(URL, {}, format='multipart').status_code, 400)
        from django.core.cache import cache
        cache.clear()
        self.assertEqual(self.post(note='x' * 501).status_code, 400)
        gemini.assert_not_called()

    @patch(GEMINI, return_value=ai('', ok=False))
    def test_gemini_failure_is_not_saved_nor_counted(self, _):
        self.assertEqual(self.post().status_code, 502)
        self.assertEqual(ChatMessage.objects.count(), 0)
        self.assertEqual(self.client.get(URL).data['remaining'], 3)

    @patch(GEMINI, return_value=ai('ok', ok=True))
    def test_admin_has_no_limit(self, _):
        self.client.force_authenticate(user('a@t.test', 'ADMIN'))
        for _ in range(4):
            self.assertEqual(self.post().status_code, 201)
        self.assertTrue(self.client.get(URL).data['unlimited'])

    @patch(GEMINI, return_value=ai('ok', ok=True))
    def test_sessions(self, _):
        other = user('o@t.test', 'NORMAL')
        s = ChatSession.objects.create(user=other, title='dele')
        self.assertEqual(self.post(session_id=s.id).status_code, 404)
        mine = ChatSession.objects.create(user=self.user, title='Nova conversa')
        self.assertEqual(self.post(session_id=mine.id).status_code, 201)
        mine.refresh_from_db()
        self.assertEqual(mine.title, 'Diagnóstico por foto')


class GeminiCallTests(TestCase):
    """O pedido ao Gemini usa a configuração económica e não parte se o
    modelo a recusar."""

    def test_cheap_config_and_fallback(self):
        from types import SimpleNamespace
        from api.ia import providers

        class Refused(Exception):
            code = 400

        ok = SimpleNamespace(text='diagnóstico', response_id='r1')
        with patch.object(providers.client.models, 'generate_content',
                          side_effect=[Refused('bad config'), ok]) as call:
            self.assertEqual(providers.generate_diagnosis_google('p', b'x', 'image/jpeg'),
                             ('diagnóstico', True))
        first, second = call.call_args_list
        cfg = first.kwargs['config']
        self.assertEqual(cfg.media_resolution.name, 'MEDIA_RESOLUTION_MEDIUM')
        self.assertEqual(cfg.max_output_tokens, 1024)
        self.assertNotIn('config', second.kwargs)

        with patch.object(providers.client.models, 'generate_content',
                          side_effect=RuntimeError('rede')):
            self.assertEqual(providers.generate_diagnosis_google('p', b'x', 'image/jpeg'), ('', False))
