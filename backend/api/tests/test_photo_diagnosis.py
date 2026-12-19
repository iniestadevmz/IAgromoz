"""Diagnóstico por foto no Chat IA (POST/GET /api/chat/diagnose/)."""
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from api.models.users import User
from api.models.chat import ChatMessage, ChatSession

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']
MEMORY_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
URL = '/api/chat/diagnose/'
GEMINI = 'api.views.chat.generate_diagnosis_google'


def photo(size=(2400, 1800), fmt='JPEG', name='folha.jpg'):
    from PIL import Image
    buf = BytesIO()
    Image.new('RGB', size, (40, 140, 40)).save(buf, format=fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg')


@override_settings(PASSWORD_HASHERS=FAST_HASH, STORAGES=MEMORY_STORAGE,
                   PHOTO_DIAGNOSIS_LIMITS={'NORMAL': 2, 'PRODUCER': 15, 'SELLER': 5, 'ADMIN': None})
class PhotoDiagnosisTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='n@t.test', password='x', first_name='Ana', last_name='Silva', role='NORMAL')
        self.client.force_authenticate(self.user)

    def post(self, **extra):
        data = {'image': photo()}
        data.update(extra)
        return self.client.post(URL, data, format='multipart')

    def test_requires_login(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(URL).status_code, 401)

    @patch(GEMINI, return_value=('**O que vejo:** folha de milho', True))
    def test_diagnosis_is_saved_as_conversation(self, gemini):
        r = self.post(note='Manchas amarelas nas folhas')
        self.assertEqual(r.status_code, 201, r.data)
        user_msg, bot_msg = r.data['messages']
        self.assertTrue(user_msg['image'])
        self.assertEqual(user_msg['message'], 'Manchas amarelas nas folhas')
        self.assertIn('folha de milho', bot_msg['message'])
        self.assertEqual(r.data['quota']['used'], 1)
        self.assertEqual(r.data['quota']['remaining'], 1)
        # A nota do agricultor vai no pedido ao Gemini; a foto é reduzida.
        prompt, data, mime = gemini.call_args.args
        self.assertIn('Manchas amarelas', prompt)
        self.assertEqual(mime, 'image/jpeg')
        from PIL import Image
        self.assertLessEqual(max(Image.open(BytesIO(data)).size), 1280)
        # Fica no Chat IA: pode continuar a conversa nessa sessão.
        self.assertEqual(ChatSession.objects.filter(user=self.user).count(), 1)
        self.assertEqual(ChatSession.objects.get(user=self.user).title, 'Manchas amarelas nas folhas')

    @patch(GEMINI, return_value=('ok', True))
    def test_untitled_session_gets_a_title(self, _):
        s = ChatSession.objects.create(user=self.user, title='Nova conversa')
        self.assertEqual(self.post(session_id=s.id).status_code, 201)
        s.refresh_from_db()
        self.assertEqual(s.title, 'Diagnóstico por foto')

    @patch(GEMINI, return_value=('ok', True))
    def test_monthly_limit_by_role(self, _):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post().status_code, 201)
        r = self.post()
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.data['quota']['remaining'], 0)
        # Texto normal no Chat IA não conta para o limite.
        self.assertEqual(self.client.get(URL).data['used'], 2)

    @patch(GEMINI, return_value=('ok', True))
    def test_admin_has_no_limit(self, _):
        admin = User.objects.create_user(
            email='a@t.test', password='x', first_name='Ad', last_name='Min', role='ADMIN')
        self.client.force_authenticate(admin)
        for _ in range(3):
            self.assertEqual(self.post().status_code, 201)
        self.assertIsNone(self.client.get(URL).data['limit'])

    @patch(GEMINI, return_value=('', False))
    def test_gemini_failure_is_not_saved_nor_counted(self, _):
        r = self.post()
        self.assertEqual(r.status_code, 502)
        self.assertEqual(ChatMessage.objects.count(), 0)
        self.assertEqual(self.client.get(URL).data['used'], 0)

    @patch(GEMINI, return_value=('ok', True))
    def test_rejects_non_images_and_long_notes(self, gemini):
        fake = SimpleUploadedFile('x.jpg', b'nao sou uma imagem', content_type='image/jpeg')
        self.assertEqual(self.client.post(URL, {'image': fake}, format='multipart').status_code, 400)
        self.assertEqual(self.client.post(URL, {}, format='multipart').status_code, 400)
        self.assertEqual(self.post(note='x' * 501).status_code, 400)
        gemini.assert_not_called()

    @patch(GEMINI, return_value=('ok', True))
    def test_cannot_use_someone_elses_session(self, _):
        other = User.objects.create_user(
            email='o@t.test', password='x', first_name='Ou', last_name='Tro', role='NORMAL')
        s = ChatSession.objects.create(user=other, title='dele')
        self.assertEqual(self.post(session_id=s.id).status_code, 404)
