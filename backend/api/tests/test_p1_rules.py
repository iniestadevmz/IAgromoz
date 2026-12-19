"""
Testes do P1 (análise de 19/12/2026): validação de campos, reservas,
fluxo PAGO → CONCLUÍDO, notificações e técnicas.
"""
import io
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models.users import User
from api.models.location import Province, District
from api.models.feed import Post, Comment
from api.models.marketplace import Product, Transaction
from api.models.techniques import Technique
from api.models.notifications import Notification

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']
STRONG = 'Senha-Forte-2026'


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class Base(APITestCase):
    def setUp(self):
        self.district = District.objects.create(
            name='KaMpfumo', province=Province.objects.create(name='Maputo Cidade'))
        self.seller = User.objects.create_user(
            email='vendedor@t.test', password=STRONG, first_name='Vé', last_name='Dor', role='PRODUCER')
        self.buyer = User.objects.create_user(
            email='comprador@t.test', password=STRONG, first_name='Com', last_name='Prador', role='NORMAL')

    def product(self, stock='50', **kw):
        return Product.objects.create(
            name=kw.get('name', 'Milho'), price=Decimal('10'), seller=self.seller,
            category=Product.CATEGORY_CHOICES[0][0], subcategory='x',
            stock_quantity=Decimal(stock), base_unit=Product.BASE_UNIT_CHOICES[0][0])


# ── Registo e perfil ────────────────────────────────────────────────────────

class RegistrationValidationTests(Base):
    def register(self, **kw):
        data = {'email': 'novo@t.test', 'password': STRONG, 'first_name': 'Ana', 'last_name': 'Tembe'}
        data.update(kw)
        return self.client.post('/api/users/register/normal/', data)

    def test_weak_password_rejected(self):
        r = self.register(password='1')
        self.assertEqual(r.status_code, 400)
        self.assertIn('password', r.data)

    def test_names_required(self):
        r = self.register(first_name='', last_name='')
        self.assertEqual(r.status_code, 400)
        self.assertIn('first_name', r.data)

    def test_name_with_digits_rejected(self):
        self.assertEqual(self.register(first_name='Ana2').status_code, 400)

    def test_email_lowercased_and_unique_ignoring_case(self):
        r = self.register(email='Nova@T.test')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(User.objects.filter(email='nova@t.test').exists())
        r = self.register(email='NOVA@t.test')
        self.assertEqual(r.status_code, 400)
        self.assertIn('email', r.data)

    def test_login_ignores_case(self):
        r = self.client.post('/api/token/', {'email': 'COMPRADOR@t.test', 'password': STRONG})
        self.assertEqual(r.status_code, 200, getattr(r, 'data', None))

    def test_producer_contact_validated_and_normalized(self):
        base = {'email': 'prod@t.test', 'password': STRONG, 'first_name': 'Pro', 'last_name': 'Dutor',
                'district_id': self.district.id, 'farm_address': 'Machamba de Boane'}
        r = self.client.post('/api/users/register/producer/', {**base, 'contact': '9' * 80})
        self.assertEqual(r.status_code, 400)  # antes: erro 500
        self.assertIn('contact', r.data)
        r = self.client.post('/api/users/register/producer/', {**base, 'contact': '84 123 4567'})
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(User.objects.get(email='prod@t.test').producer_profile.contact, '+258841234567')

    def test_producer_requires_district(self):
        r = self.client.post('/api/users/register/producer/', {
            'email': 'p2@t.test', 'password': STRONG, 'first_name': 'Pro', 'last_name': 'Dutor',
            'contact': '841234567', 'farm_address': 'Machamba de Boane'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('district_id', r.data)


class ProfileTests(Base):
    def test_producer_can_change_contact(self):
        from api.models.users import ProducerProfile
        ProducerProfile.objects.create(user=self.seller, contact='+258841111111', farm_address='Boane centro')
        self.client.force_authenticate(self.seller)
        r = self.client.patch('/api/users/me/producer-profile/update/', {'contact': '86 222 3333'})
        self.assertEqual(r.status_code, 200, r.data)
        self.seller.producer_profile.refresh_from_db()
        self.assertEqual(self.seller.producer_profile.contact, '+258862223333')

    def test_phone_editable_and_validated(self):
        self.client.force_authenticate(self.buyer)
        r = self.client.patch('/api/users/me/update/', {'phone': '123'})
        self.assertEqual(r.status_code, 400)
        r = self.client.patch('/api/users/me/update/', {'phone': '+258 87 123 4567'})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['phone'], '+258871234567')

    def test_email_not_changed_by_profile_update(self):
        self.client.force_authenticate(self.buyer)
        self.client.patch('/api/users/me/update/', {'email': 'outro@t.test'})
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.email, 'comprador@t.test')

    def test_change_password_checks_strength_and_returns_tokens(self):
        self.client.force_authenticate(self.buyer)
        r = self.client.post('/api/users/change-password/', {'old_password': STRONG, 'new_password': '12345678'})
        self.assertEqual(r.status_code, 400)
        r = self.client.post('/api/users/change-password/', {'old_password': STRONG, 'new_password': 'Outra-Senha-99'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('access', r.data)
        self.assertIn('refresh', r.data)


class GoogleLinkTests(Base):
    def test_linking_google_drops_unverified_password(self):
        from api.authentication.services.google_auth import GoogleAuthService
        squatter = User.objects.create_user(email='dono@t.test', password=STRONG, first_name='X', last_name='Y')
        GoogleAuthService._get_or_create_user({'sub': 'g-1', 'email': 'dono@t.test', 'name': 'Dono Real'})
        squatter.refresh_from_db()
        self.assertFalse(squatter.has_usable_password())
        self.assertTrue(squatter.email_verified)


# ── Mercado ─────────────────────────────────────────────────────────────────

def png_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (2, 2), 'green').save(buf, 'PNG')
    return buf.getvalue()


class ProductValidationTests(Base):
    def create(self, **kw):
        self.client.force_authenticate(self.seller)
        data = {'name': 'Milho', 'price': '10', 'stock_quantity': '5', 'category': 'AGRICULTURE',
                'subcategory': 'CEREALS', 'base_unit': Product.BASE_UNIT_CHOICES[0][0]}
        data.update(kw)
        return self.client.post('/api/marketplace/products/', data)

    def test_negative_price_rejected(self):
        r = self.create(price='-50')
        self.assertEqual(r.status_code, 400)
        self.assertIn('price', r.data)

    def test_zero_price_rejected(self):
        self.assertEqual(self.create(price='0').status_code, 400)

    def test_negative_stock_rejected(self):
        r = self.create(stock_quantity='-10')
        self.assertEqual(r.status_code, 400)
        self.assertIn('stock_quantity', r.data)

    def test_valid_product_accepted(self):
        self.assertEqual(self.create().status_code, 201)

    def test_add_photo_rejects_fake_image(self):
        p = self.product()
        self.client.force_authenticate(self.seller)
        fake = SimpleUploadedFile('x.png', b'not an image', content_type='image/png')
        r = self.client.post(f'/api/marketplace/products/{p.id}/add_photo/', {'image': fake}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(p.photos.count(), 0)


class RatingTests(Base):
    def test_fractional_score_rejected(self):
        p = self.product()
        Transaction.objects.create(buyer=self.buyer, seller=self.seller, product=p, amount=10,
                                   quantity=1, total_base_quantity=1, status='COMPLETED')
        self.client.force_authenticate(self.buyer)
        r = self.client.post(f'/api/marketplace/ratings/{p.id}/rate_product/', {'score': 4.37})
        self.assertEqual(r.status_code, 400, getattr(r, 'data', None))


class ReservationTests(Base):
    def reserve(self, product, qty='10'):
        self.client.force_authenticate(self.buyer)
        return self.client.post(f'/api/marketplace/products/{product.id}/buy/', {'quantity': qty})

    def test_stale_reservation_expires_and_returns_stock(self):
        p = self.product(stock='50')
        r = self.reserve(p, '50')
        self.assertEqual(r.status_code, 201, r.data)
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 0)
        Transaction.objects.filter(pk=r.data['id']).update(created_at=timezone.now() - timedelta(hours=49))
        self.client.get('/api/marketplace/transactions/')
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 50)
        self.assertEqual(Transaction.objects.get(pk=r.data['id']).status, 'CANCELLED')

    def test_recent_reservation_kept(self):
        p = self.product()
        r = self.reserve(p)
        self.client.get('/api/marketplace/transactions/')
        self.assertEqual(Transaction.objects.get(pk=r.data['id']).status, 'RESERVED')

    def test_limit_per_product(self):
        p = self.product(stock='100')
        for _ in range(3):
            self.assertEqual(self.reserve(p, '1').status_code, 201)
        r = self.reserve(p, '1')
        self.assertEqual(r.status_code, 400)

    def test_quantity_with_three_decimals_rejected(self):
        self.assertEqual(self.reserve(self.product(), '1.234').status_code, 400)

    def test_double_cancel_returns_stock_once(self):
        p = self.product(stock='50')
        txn_id = self.reserve(p, '10').data['id']
        r1 = self.client.post(f'/api/marketplace/transactions/{txn_id}/cancel/')
        r2 = self.client.post(f'/api/marketplace/transactions/{txn_id}/cancel/')
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 400)
        p.refresh_from_db()
        self.assertEqual(p.stock_quantity, 50)

    def test_paid_transaction_can_be_concluded(self):
        p = self.product()
        txn = Transaction.objects.create(buyer=self.buyer, seller=self.seller, product=p, amount=10,
                                         quantity=1, total_base_quantity=1, status='PAID')
        self.client.force_authenticate(self.seller)
        r = self.client.post(f'/api/marketplace/transactions/{txn.id}/conclude/')
        self.assertEqual(r.status_code, 200, r.data)
        txn.refresh_from_db()
        self.assertEqual(txn.status, 'COMPLETED')

    def test_notifications_in_portuguese_without_email(self):
        p = self.product()
        self.reserve(p, '1')
        n = Notification.objects.filter(recipient=self.seller).latest('created_at')
        self.assertIn('reservou', n.message)
        self.assertNotIn('@', n.message)


# ── Feed e técnicas ─────────────────────────────────────────────────────────

class FeedValidationTests(Base):
    def test_reply_to_comment_of_other_post_rejected(self):
        a = Post.objects.create(title='Post A', author=self.seller)
        b = Post.objects.create(title='Post B', author=self.seller)
        c = Comment.objects.create(post=a, author=self.seller, message='Olá')
        self.client.force_authenticate(self.buyer)
        r = self.client.post('/api/feed/comments/', {'post': b.id, 'message': 'Resposta', 'parent': c.id})
        self.assertEqual(r.status_code, 400)
        self.assertIn('parent', r.data)

    def test_comment_too_long_rejected(self):
        a = Post.objects.create(title='Post A', author=self.seller)
        self.client.force_authenticate(self.buyer)
        r = self.client.post('/api/feed/comments/', {'post': a.id, 'message': 'x' * 1001})
        self.assertEqual(r.status_code, 400)


class TechniqueListTests(Base):
    def test_discarded_hidden_from_others(self):
        Technique.objects.create(title='Boa técnica', description='d' * 30, created_by=self.seller, status='VALIDATED')
        Technique.objects.create(title='Má técnica', description='d' * 30, created_by=self.seller, status='DISCARDED')
        self.client.force_authenticate(self.buyer)
        r = self.client.get('/api/techniques/')
        titles = [t['title'] for t in (r.data['results'] if isinstance(r.data, dict) else r.data)]
        self.assertIn('Boa técnica', titles)
        self.assertNotIn('Má técnica', titles)
        r = self.client.get('/api/techniques/', {'status': 'VALIDATED'})
        rows = r.data['results'] if isinstance(r.data, dict) else r.data
        self.assertTrue(all(t['status'] == 'VALIDATED' for t in rows))

    def test_short_description_rejected(self):
        self.client.force_authenticate(self.buyer)
        r = self.client.post('/api/techniques/', {'title': 'Rega gota a gota', 'description': 'curta'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('description', r.data)
