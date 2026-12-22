"""Fase 1: Claude no Chat IA, Gemini de reserva, tempo real e custo."""
from datetime import datetime, timedelta, timezone as dt_tz
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from api.ia import claude, gateway, weather
from api.ia.prompts import REFUSAL_TEXT
from api.ia.result import AIResult
from api.models.chat import ChatMessage, ChatSession
from api.models.location import District, Province
from api.models.users import User

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']
MAPUTO = ZoneInfo('Africa/Maputo')
KEYS = dict(ANTHROPIC_API_KEY='k', GOOGLE_API_KEY='g', AI_PROVIDER='claude', AI_FALLBACK=True)


def make_user(email='a@t.test', role='PRODUCER', district=None):
    return User.objects.create_user(email=email, password='x', first_name='Ana',
                                    last_name='Silva', role=role, district=district)


# ─── Respostas falsas do Claude ──────────────────────────────────────────────

def usage(i=100, o=50, cr=0, cw=0):
    return SimpleNamespace(input_tokens=i, output_tokens=o,
                           cache_read_input_tokens=cr, cache_creation_input_tokens=cw)


def text_response(text, stop='end_turn', **u):
    return SimpleNamespace(content=[SimpleNamespace(type='text', text=text)],
                           stop_reason=stop, usage=usage(**u), stop_details=None,
                           _request_id='req_1')


def tool_response(dias=3):
    block = SimpleNamespace(type='tool_use', id='tu_1', name='obter_tempo', input={'dias': dias})
    return SimpleNamespace(content=[block], stop_reason='tool_use', usage=usage(),
                           stop_details=None, _request_id='req_0')


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def fake_client(*responses):
    return SimpleNamespace(messages=FakeMessages(responses))


# ─── Dados falsos do MET Norway ──────────────────────────────────────────────

def metno(start, hours=48, temp=lambda h: 25 + (h % 24) / 3, rain=0.5):
    series = []
    for h in range(hours):
        t = start + timedelta(hours=h)
        series.append({
            'time': t.astimezone(dt_tz.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'data': {
                'instant': {'details': {
                    'air_temperature': temp(h), 'relative_humidity': 70,
                    'wind_speed': 5, 'cloud_area_fraction': 40,
                    'ultraviolet_index_clear_sky': 8 if 9 <= t.astimezone(MAPUTO).hour <= 15 else 0,
                }},
                'next_1_hours': {'summary': {'symbol_code': 'lightrain_day'},
                                 'details': {'precipitation_amount': rain}},
                'next_6_hours': {'summary': {'symbol_code': 'rain'},
                                 'details': {'precipitation_amount': rain * 6}},
            },
        })
    return {'properties': {'timeseries': series}}


# ─── Testes ──────────────────────────────────────────────────────────────────

@override_settings(PASSWORD_HASHERS=FAST_HASH, **KEYS)
class GatewayTests(TestCase):
    def setUp(self):
        prov = Province.objects.create(name='Gaza')
        self.district = District.objects.create(name='Chókwè', province=prov)
        self.user = make_user(district=self.district)
        self.session = ChatSession.objects.create(user=self.user, title='t')
        self.now = datetime(2026, 12, 22, 9, 0, tzinfo=MAPUTO)

    def test_context_has_region_and_season_but_no_personal_data(self):
        line = gateway._context_line(self.user, self.now)
        self.assertIn('distrito de Chókwè', line)
        self.assertIn('província de Gaza', line)
        self.assertIn('época chuvosa', line)
        self.assertIn('perfil produtor', line)
        for private in ('Ana', 'Silva', 'a@t.test'):
            self.assertNotIn(private, line)

    def test_history_starts_with_user_and_is_capped(self):
        ChatMessage.objects.create(session=self.session, message='olá', is_bot=True)
        for i in range(12):
            ChatMessage.objects.create(session=self.session, message=f'p{i}', is_bot=i % 2 == 1)
        turns = gateway._history(self.session)
        self.assertEqual(turns[0]['role'], 'user')
        self.assertLessEqual(len(turns), gateway.HISTORY_LIMIT)

    def test_claude_answers_with_cached_system_and_low_effort(self):
        client = fake_client(text_response('Semeie em novembro.', cr=900))
        with patch.object(claude, '_get_client', return_value=client):
            r = gateway.answer_chat(self.user, self.session, 'Quando semear milho?', now=self.now)
        self.assertTrue(r.ok)
        self.assertEqual((r.provider, r.text, r.cache_read_tokens), ('claude', 'Semeie em novembro.', 900))
        call = client.messages.calls[0]
        self.assertEqual(call['system'][0]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(call['output_config'], {'effort': 'low'})
        self.assertEqual(call['tools'][0]['name'], 'obter_tempo')
        self.assertIn('Quando semear milho?', call['messages'][-1]['content'])

    def test_falls_back_to_gemini_when_claude_fails(self):
        with patch.object(claude, '_create', return_value=None), \
             patch('api.ia.providers.chat_gemini',
                   return_value=AIResult('resposta gemini', True, 'gemini', 'g')) as gem:
            r = gateway.answer_chat(self.user, self.session, 'Pragas do feijão?', now=self.now)
        self.assertEqual((r.ok, r.provider), (True, 'gemini'))
        gem.assert_called_once()

    @override_settings(AI_FALLBACK=False)
    def test_no_fallback_when_disabled(self):
        with patch.object(claude, '_create', return_value=None), \
             patch('api.ia.providers.chat_gemini') as gem:
            r = gateway.answer_chat(self.user, self.session, 'x', now=self.now)
        self.assertFalse(r.ok)
        gem.assert_not_called()

    @override_settings(ANTHROPIC_API_KEY='', GOOGLE_API_KEY='')
    def test_no_provider_configured(self):
        self.assertFalse(gateway.answer_chat(self.user, self.session, 'x', now=self.now).ok)

    def test_refusal_gets_fixed_text(self):
        client = fake_client(text_response('', stop='refusal'))
        with patch.object(claude, '_get_client', return_value=client):
            r = gateway.answer_chat(self.user, self.session, 'x', now=self.now)
        self.assertEqual((r.ok, r.text), (True, REFUSAL_TEXT))

    def test_weather_tool_uses_location_and_sums_tokens(self):
        client = fake_client(tool_response(), text_response('Amanhã chove pouco.'))
        with patch.object(claude, '_get_client', return_value=client), \
             patch.object(weather, 'forecast_text', return_value='Agora: 30 °C') as fc:
            r = gateway.answer_chat(self.user, self.session, 'Vai chover?',
                                    location=(-24.53, 33.0), now=self.now)
        self.assertEqual(r.text, 'Amanhã chove pouco.')
        self.assertEqual((r.input_tokens, r.output_tokens), (200, 100))
        self.assertEqual(fc.call_args.args, (-24.53, 33.0))
        result = client.messages.calls[1]['messages'][-1]['content'][0]
        self.assertEqual((result['type'], result['content']), ('tool_result', 'Agora: 30 °C'))

    def test_weather_tool_without_location_asks_for_it(self):
        client = fake_client(tool_response(), text_response('Toque em Usar a minha localização.'))
        with patch.object(claude, '_get_client', return_value=client), \
             patch.object(weather, 'forecast_text') as fc:
            gateway.answer_chat(self.user, self.session, 'Vai chover?', now=self.now)
        fc.assert_not_called()
        result = client.messages.calls[1]['messages'][-1]['content'][0]
        self.assertIn('Usar a minha localização', result['content'])

    def test_tool_rounds_are_capped(self):
        client = fake_client(tool_response(), tool_response(), text_response('fim'))
        with patch.object(claude, '_get_client', return_value=client), \
             patch.object(weather, 'forecast_text', return_value='x'):
            r = gateway.answer_chat(self.user, self.session, 'Vai chover?',
                                    location=(1.0, 2.0), now=self.now)
        self.assertEqual(r.text, 'fim')
        self.assertEqual(len(client.messages.calls), 3)
        self.assertEqual(client.messages.calls[2]['tool_choice'], {'type': 'none'})


@override_settings(METNO_USER_AGENT='IAgroMoz-teste/1.0 teste@exemplo.test')
class WeatherTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = datetime(2026, 12, 22, 0, 0, tzinfo=MAPUTO)

    def test_round_coords(self):
        self.assertEqual(weather.round_coords('-25.96631', '32.58321'), (-25.97, 32.58))
        with self.assertRaises(ValueError):
            weather.round_coords(200, 0)

    def test_summary_counts_rain_once_and_gives_day_ranges(self):
        text = weather.summarize(metno(self.now), days=2, now=self.now)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith('Agora: 25 °C'))
        self.assertIn('UV', lines[0])
        # 24 entradas de 1 h com 0,5 mm = 12 mm por dia (o next_6_hours não conta).
        self.assertIn('chuva 12.0 mm', lines[1])
        self.assertIn('25–33 °C', lines[1])
        self.assertIn('UV máx. 8', lines[1])
        self.assertEqual(len(lines), 4)           # agora + 2 dias + fonte
        self.assertIn('MET Norway', lines[-1])

    def test_fetch_is_cached_and_identifies_the_app(self):
        resp = SimpleNamespace(raise_for_status=lambda: None, json=lambda: metno(self.now))
        with patch('api.ia.weather.requests.get', return_value=resp) as get:
            weather.forecast_text(-25.97, 32.58, now=self.now)
            weather.forecast_text(-25.97, 32.58, now=self.now)
        get.assert_called_once()
        self.assertIn('IAgroMoz', get.call_args.kwargs['headers']['User-Agent'])

    @override_settings(METNO_USER_AGENT='')
    def test_no_user_agent_no_call(self):
        with patch('api.ia.weather.requests.get') as get, self.assertRaises(weather.WeatherUnavailable):
            weather.forecast_text(-25.97, 32.58)
        get.assert_not_called()


@override_settings(PASSWORD_HASHERS=FAST_HASH,
                   CHAT_TEXT_LIMITS={'NORMAL': {'per_period': 2, 'per_day': 4},
                                     'PRODUCER': None, 'SELLER': None, 'ADMIN': None})
class ChatViewTests(APITestCase):
    URL = '/api/chat/messages/'

    def setUp(self):
        cache.clear()
        self.user = make_user(role='NORMAL')
        self.client.force_authenticate(self.user)

    def ok(self, *a, **k):
        return AIResult('resposta', True, 'claude', 'claude-haiku-5-5',
                        input_tokens=1000, output_tokens=200, cache_read_tokens=800)

    def test_text_limit_and_usage_saved(self):
        with patch('api.views.chat.gateway.answer_chat', side_effect=self.ok):
            for _ in range(2):
                self.assertEqual(self.client.post(self.URL, {'message': 'milho?'}).status_code, 201)
            r = self.client.post(self.URL, {'message': 'milho?'})
        self.assertEqual(r.status_code, 429)
        self.assertIn('perguntas', r.data['error'])
        bot = ChatMessage.objects.filter(is_bot=True).first()
        self.assertEqual((bot.provider, bot.input_tokens, bot.cache_read_tokens), ('claude', 1000, 800))
        q = self.client.get('/api/chat/quota/').data
        self.assertEqual(q['text']['remaining'], 0)
        self.assertIn('photo', q)

    def test_ai_failure_is_502_and_not_counted(self):
        with patch('api.views.chat.gateway.answer_chat',
                   return_value=AIResult.failed('claude', 'm')):
            r = self.client.post(self.URL, {'message': 'milho?'})
        self.assertEqual(r.status_code, 502)
        self.assertFalse(ChatMessage.objects.exists())

    def test_location_is_rounded_and_passed(self):
        with patch('api.views.chat.gateway.answer_chat', side_effect=self.ok) as ans:
            self.client.post(self.URL, {'message': 'vai chover?', 'lat': '-25.96631', 'lon': '32.58321'})
            self.client.post(self.URL, {'message': 'vai chover?', 'lat': 'abc', 'lon': '1'})
        self.assertEqual(ans.call_args_list[0].kwargs['location'], (-25.97, 32.58))
        self.assertIsNone(ans.call_args_list[1].kwargs['location'])


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class AIUsageAdminTests(APITestCase):
    def test_cost_by_role_and_model(self):
        admin = make_user('admin@t.test', 'ADMIN')
        farmer = make_user('f@t.test', 'PRODUCER')
        s = ChatSession.objects.create(user=farmer, title='t')
        ChatMessage.objects.create(session=s, user=farmer, is_bot=True, message='r',
                                   provider='claude', model='claude-haiku-5-5',
                                   input_tokens=1_000_000, output_tokens=1_000_000)
        ChatMessage.objects.create(session=s, user=farmer, is_bot=True, message='r',
                                   provider='gemini', model='sem-preco', input_tokens=10)
        self.client.force_authenticate(farmer)
        self.assertEqual(self.client.get('/api/admin-dashboard/ai-usage/').status_code, 403)
        self.client.force_authenticate(admin)
        r = self.client.get('/api/admin-dashboard/ai-usage/?days=7')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['total']['answers'], 2)
        self.assertAlmostEqual(r.data['total']['cost_usd'], 0.60)
        self.assertFalse(r.data['total']['cost_complete'])
        self.assertEqual(r.data['by_role'][0]['role'], 'PRODUCER')
        self.assertEqual(r.data['top_users'][0]['user_email'], 'f@t.test')
