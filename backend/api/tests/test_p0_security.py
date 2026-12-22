"""
Testes de regressão do P0 (análise de 19/12/2026).

Cada teste reproduz uma falha que foi explorada contra o servidor local
e confirma que já não acontece.
"""
from decimal import Decimal
from unittest.mock import patch

from django.test import override_settings
from django.urls import NoReverseMatch, reverse
from rest_framework.test import APITestCase

from api.models.users import User
from api.models.techniques import Technique
from api.models.feed import Post
from api.models.marketplace import Product, Transaction
from api.models.marketplace_chat import MarketplaceChat, MarketplaceChatReservation

# O hash normal (PBKDF2) é lento demais para testes.
FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class P0Base(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='admin@t.test', password='x', first_name='Ad', last_name='Min',
            role='ADMIN', is_staff=True,
        )
        self.victim = User.objects.create_user(
            email='vitima@t.test', password='x', first_name='Vi', last_name='Tima',
            role='PRODUCER',
        )
        self.attacker = User.objects.create_user(
            email='atacante@t.test', password='x', first_name='At', last_name='Acante',
            role='NORMAL',
        )

    def login(self, user):
        self.client.force_authenticate(user=user)


class UserViewSetTests(P0Base):
    def test_cannot_delete_other_account(self):
        self.login(self.attacker)
        r = self.client.delete(f'/api/users/{self.admin.id}/')
        self.assertEqual(r.status_code, 405)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_cannot_list_users(self):
        self.login(self.attacker)
        r = self.client.get('/api/users/')
        self.assertIn(r.status_code, (404, 405))

    def test_cannot_create_user_without_password(self):
        self.login(self.attacker)
        r = self.client.post('/api/users/', {'email': 'criado@t.test'})
        self.assertIn(r.status_code, (404, 405))
        self.assertFalse(User.objects.filter(email='criado@t.test').exists())

    def test_retrieve_other_user_hides_email(self):
        self.login(self.attacker)
        r = self.client.get(f'/api/users/{self.victim.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('email', r.data)
        self.assertEqual(r.data['first_name'], 'Vi')

    def test_retrieve_self_shows_email(self):
        self.login(self.victim)
        r = self.client.get(f'/api/users/{self.victim.id}/')
        self.assertEqual(r.data['email'], 'vitima@t.test')

    def test_registration_still_public(self):
        r = self.client.post('/api/users/register/normal/', {
            'email': 'novo@t.test', 'password': 'Senha-Forte-2026',
            'first_name': 'No', 'last_name': 'Vo',
        })
        self.assertEqual(r.status_code, 201, r.data)


class FeedCommentsTests(P0Base):
    def test_comments_endpoint_no_longer_500(self):
        post = Post.objects.create(title='Milho', content='x', author=self.victim)
        self.login(self.attacker)
        r = self.client.get('/api/feed/comments/', {'post': post.id})
        self.assertLess(r.status_code, 500)
        r = self.client.post('/api/feed/comments/', {'post': post.id, 'message': 'Bom'})
        self.assertLess(r.status_code, 500)


class TechniqueOwnershipTests(P0Base):
    def setUp(self):
        super().setUp()
        self.tech = Technique.objects.create(
            title='Rotação de culturas', description='Original', created_by=self.victim,
        )

    def test_other_user_cannot_edit(self):
        self.login(self.attacker)
        r = self.client.patch(f'/api/techniques/{self.tech.id}/', {'description': 'ALTERADO pelo atacante para enganar todos'})
        self.assertEqual(r.status_code, 403)
        self.tech.refresh_from_db()
        self.assertEqual(self.tech.description, 'Original')

    def test_other_user_cannot_delete(self):
        self.login(self.attacker)
        r = self.client.delete(f'/api/techniques/{self.tech.id}/')
        self.assertEqual(r.status_code, 403)
        self.assertTrue(Technique.objects.filter(pk=self.tech.pk).exists())

    def test_owner_can_edit_and_delete(self):
        self.login(self.victim)
        r = self.client.patch(f'/api/techniques/{self.tech.id}/', {'description': 'Nova descrição com detalhe suficiente'})
        self.assertEqual(r.status_code, 200)
        r = self.client.delete(f'/api/techniques/{self.tech.id}/')
        self.assertEqual(r.status_code, 204)
        self.assertFalse(Technique.objects.filter(pk=self.tech.pk).exists())

    def test_admin_can_delete(self):
        self.login(self.admin)
        r = self.client.delete(f'/api/techniques/{self.tech.id}/')
        self.assertEqual(r.status_code, 204)
        self.assertFalse(Technique.objects.filter(pk=self.tech.pk).exists())

    def test_vote_increments(self):
        self.login(self.attacker)
        r = self.client.post(f'/api/techniques/{self.tech.id}/vote/', {'vote': 'APPROVE'})
        self.assertEqual(r.status_code, 200)
        self.tech.refresh_from_db()
        self.assertEqual(self.tech.approval_votes, 1)


class PaymentsDisabledTests(P0Base):
    def test_payment_routes_absent_by_default(self):
        self.login(self.attacker)
        self.assertEqual(self.client.post('/api/payments/initiate/', {}).status_code, 404)
        self.assertEqual(self.client.post('/api/payments/webhook/', {}).status_code, 404)
        with self.assertRaises(NoReverseMatch):
            reverse('payment_initiate')

    @override_settings(DEBUG=False, PAYMENT_MODE='MOCK')
    def test_mock_gateway_refused_in_production(self):
        from api.services.payment_gateways import PaymentGatewayFactory
        with self.assertRaises(NotImplementedError):
            PaymentGatewayFactory.get_gateway()


class ReservationChatTests(P0Base):
    def setUp(self):
        super().setUp()
        self.product = Product.objects.create(
            name='Milho', price=Decimal('10'), seller=self.victim,
            category=Product.CATEGORY_CHOICES[0][0], subcategory='x',
            stock_quantity=Decimal('50'), base_unit=Product.BASE_UNIT_CHOICES[0][0],
        )
        self.txn = Transaction.objects.create(
            buyer=self.attacker, seller=self.victim, product=self.product,
            amount=Decimal('10'), quantity=1, total_base_quantity=1,
        )
        self.chat = MarketplaceChat.objects.create(buyer=self.attacker, seller=self.victim)
        MarketplaceChatReservation.objects.create(chat=self.chat, transaction=self.txn)

    def test_frontend_chat_route_works(self):
        self.login(self.attacker)
        r = self.client.get(f'/api/marketplace/reservations/{self.txn.id}/chat/')
        self.assertEqual(r.status_code, 200, getattr(r, 'data', r))
        self.assertEqual(r.data['id'], self.chat.id)

    def test_outsider_cannot_open_chat(self):
        outsider = User.objects.create_user(
            email='outro@t.test', password='x', first_name='Ou', last_name='Tro', role='NORMAL',
        )
        self.login(outsider)
        r = self.client.get(f'/api/marketplace/reservations/{self.txn.id}/chat/')
        self.assertEqual(r.status_code, 403)

    def test_transaction_carries_ids(self):
        from api.serializers.marketplace import TransactionSerializer
        data = TransactionSerializer(self.txn).data
        self.assertEqual(data['product_id'], self.product.id)
        self.assertEqual(data['buyer_id'], self.attacker.id)
        self.assertEqual(data['seller_id'], self.victim.id)
        self.assertEqual(data['chat_id'], self.chat.id)


class ChatAITests(P0Base):
    def test_anonymous_cannot_use_ai(self):
        with patch('api.views.chat.gateway.answer_chat') as ai:
            r = self.client.post('/api/chat/messages/', {'message': 'Como plantar milho?'})
        self.assertEqual(r.status_code, 401)
        ai.assert_not_called()

    def test_message_too_long_rejected(self):
        self.login(self.attacker)
        with patch('api.views.chat.gateway.answer_chat') as ai:
            r = self.client.post('/api/chat/messages/', {'message': 'a' * 2001})
        self.assertEqual(r.status_code, 400)
        ai.assert_not_called()

    @override_settings(AI_PROVIDER='gemini', AI_FALLBACK=False, GOOGLE_API_KEY='x')
    def test_question_not_sent_twice(self):
        from api.ia.result import AIResult
        self.login(self.attacker)
        with patch('api.ia.providers.chat_gemini',
                   return_value=AIResult('Resposta', True, 'gemini', 'g')) as gen:
            r = self.client.post('/api/chat/messages/', {'message': 'PERGUNTA-UNICA'})
        self.assertEqual(r.status_code, 201)
        prompt = gen.call_args[0][0]
        self.assertEqual(prompt.count('PERGUNTA-UNICA'), 1)


class SafeDefaultsTests(P0Base):
    def test_public_endpoints_still_open(self):
        for url in ['/api/marketplace/products/', '/api/provinces/', '/api/feed/posts/']:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)


class NoEmailLeakTests(P0Base):
    def test_nameless_buyer_shows_placeholder_not_email(self):
        from api.serializers.marketplace import TransactionSerializer
        from api.models.notifications import Notification
        nameless = User.objects.create_user(email='semnome@t.test', password='x', role='NORMAL')
        product = Product.objects.create(
            name='Feijao', price=Decimal('5'), seller=self.victim,
            category=Product.CATEGORY_CHOICES[0][0], subcategory='x',
            stock_quantity=Decimal('10'), base_unit=Product.BASE_UNIT_CHOICES[0][0],
        )
        txn = Transaction.objects.create(
            buyer=nameless, seller=self.victim, product=product,
            amount=Decimal('5'), quantity=1, total_base_quantity=1,
        )
        data = TransactionSerializer(txn).data
        self.assertEqual(data['buyer_name'], 'Utilizador')
        for n in Notification.objects.filter(recipient=self.victim):
            self.assertNotIn('semnome@t.test', n.message)

        self.login(self.victim)
        r = self.client.get('/api/seller-dashboard/')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('semnome@t.test', r.content.decode())


class NuitRulesTests(P0Base):
    """Decisão de 19/12/2026: NUIT de 9 dígitos obrigatório para empresa e cooperativa."""

    def setUp(self):
        super().setUp()
        from api.models.location import Province, District
        self.district = District.objects.create(name='KaMpfumo', province=Province.objects.create(name='Maputo Cidade'))

    def _seller(self, **extra):
        data = {
            'district_id': self.district.id,
            'email': 'loja@t.test', 'password': 'Senha-Forte-2026',
            'first_name': 'Lo', 'last_name': 'Ja', 'store_name': 'Loja',
            'contact': '841234567', 'store_address': 'Maputo',
        }
        data.update(extra)
        return self.client.post('/api/users/register/seller/', data)

    def test_company_without_nuit_rejected(self):
        r = self._seller(seller_type='COMPANY')
        self.assertEqual(r.status_code, 400)
        self.assertIn('nuit', r.data)

    def test_cooperative_with_bad_nuit_rejected(self):
        r = self._seller(seller_type='COOPERATIVE', nuit='12345')
        self.assertEqual(r.status_code, 400)

    def test_company_with_valid_nuit_accepted(self):
        r = self._seller(seller_type='COMPANY', nuit='123 456 789')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(User.objects.get(email='loja@t.test').seller_profile.nuit, '123456789')

    def test_individual_without_nuit_accepted(self):
        r = self._seller(seller_type='INDIVIDUAL')
        self.assertEqual(r.status_code, 201, r.data)

    def test_upgrade_to_company_requires_nuit(self):
        self.login(self.attacker)
        body = {'role': 'SELLER', 'seller_type': 'COMPANY', 'store_name': 'Loja',
                'contact': '841234567', 'store_address': 'Maputo'}
        r = self.client.post('/api/users/upgrade-role/', body)
        self.assertEqual(r.status_code, 400)
        self.attacker.refresh_from_db()
        self.assertEqual(self.attacker.role, 'NORMAL')
        r = self.client.post('/api/users/upgrade-role/', {**body, 'nuit': '123456789'})
        self.assertEqual(r.status_code, 200, r.data)
