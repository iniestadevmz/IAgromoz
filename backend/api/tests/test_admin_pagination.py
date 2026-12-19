"""Listas do admin paginadas (análise de 19/12/2026, ponto 8.3)."""
from decimal import Decimal

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from api.models.users import User
from api.models.feed import Post, Comment
from api.models.marketplace import Product

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class AdminPaginationTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='adm@t.test', password='x', first_name='Ad', last_name='Min', role='ADMIN')
        self.seller = User.objects.create_user(
            email='v@t.test', password='x', first_name='Ve', last_name='Dor', role='PRODUCER')
        self.client.force_authenticate(self.admin)

    def product(self, i):
        return Product.objects.create(
            name=f'P{i}', price=Decimal('10'), seller=self.seller,
            category=Product.CATEGORY_CHOICES[0][0], subcategory='x',
            stock_quantity=Decimal('5'), base_unit=Product.BASE_UNIT_CHOICES[0][0])

    def test_users_are_paginated(self):
        for i in range(30):
            User.objects.create_user(email=f'u{i}@t.test', password='x', first_name='U', last_name=str(i))
        r = self.client.get('/api/admin-dashboard/users/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['count'], 32)
        self.assertEqual(len(r.data['results']), 25)
        self.assertIsNotNone(r.data['next'])
        r = self.client.get('/api/admin-dashboard/users/', {'page': 2})
        self.assertEqual(len(r.data['results']), 7)

    def test_page_size_is_capped(self):
        for i in range(3):
            self.product(i)
        r = self.client.get('/api/admin-dashboard/products/', {'page_size': 2})
        self.assertEqual(len(r.data['results']), 2)
        r = self.client.get('/api/admin-dashboard/products/', {'page_size': 10000})
        self.assertEqual(r.status_code, 200)

    def test_all_admin_lists_have_pagination_shape(self):
        for url in ('users', 'products', 'posts', 'techniques', 'transactions'):
            r = self.client.get(f'/api/admin-dashboard/{url}/')
            self.assertEqual(r.status_code, 200, url)
            self.assertIn('results', r.data, url)
        for url in ('/api/audit-logs/', '/api/audit-logs/security/'):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertIn('results', r.data, url)

    def test_admin_posts_without_comments_and_without_n_plus_one(self):
        def make(n):
            for i in range(n):
                p = Post.objects.create(title=f'Post {i}', author=self.seller)
                Comment.objects.create(post=p, author=self.seller, message='x')
        make(2)
        self.client.get('/api/admin-dashboard/posts/')
        with CaptureQueriesContext(connection) as few:
            self.client.get('/api/admin-dashboard/posts/')
        make(8)
        with CaptureQueriesContext(connection) as many:
            r = self.client.get('/api/admin-dashboard/posts/')
        self.assertEqual(len(few.captured_queries), len(many.captured_queries))
        row = r.data['results'][0]
        self.assertNotIn('comments', row)
        self.assertEqual(row['comments_count'], 1)

    def test_admin_products_query_count_is_constant(self):
        for i in range(2):
            self.product(i)
        self.client.get('/api/admin-dashboard/products/')
        with CaptureQueriesContext(connection) as few:
            self.client.get('/api/admin-dashboard/products/')
        for i in range(2, 10):
            self.product(i)
        with CaptureQueriesContext(connection) as many:
            self.client.get('/api/admin-dashboard/products/')
        self.assertEqual(len(few.captured_queries), len(many.captured_queries))

    def test_non_admin_is_refused(self):
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.get('/api/admin-dashboard/users/').status_code, 403)


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class UpgradeRequestAdminTests(APITestCase):
    """O admin consegue ver de quem é o pedido e aprová-lo (antes o
    serializer não devolvia o utilizador e o botão chamava /users/undefined/)."""

    def test_admin_sees_owner_and_approves(self):
        admin = User.objects.create_user(
            email='adm@t.test', password='x', first_name='Ad', last_name='Min', role='ADMIN')
        normal = User.objects.create_user(
            email='n@t.test', password='x', first_name='Ana', last_name='Silva', role='NORMAL')
        self.client.force_authenticate(normal)
        r = self.client.post('/api/users/upgrade-to-producer/',
                             {'contact': '841234567', 'farm_address': 'Bairro Central, Maputo'})
        self.assertIn(r.status_code, (200, 201), r.data)

        self.client.force_authenticate(admin)
        r = self.client.get('/api/admin-dashboard/users/upgrade-requests/')
        row = r.data[0]
        self.assertEqual(row['user_id'], normal.id)
        self.assertEqual(row['user_name'], 'Ana Silva')

        r = self.client.post(f"/api/users/{row['user_id']}/approve-upgrade/", {'decision': 'APPROVED'})
        self.assertEqual(r.status_code, 200, r.data)
        normal.refresh_from_db()
        self.assertEqual(normal.role, 'PRODUCER')

    def test_immediate_upgrade_closes_pending_request(self):
        admin = User.objects.create_user(
            email='adm2@t.test', password='x', first_name='Ad', last_name='Min', role='ADMIN')
        normal = User.objects.create_user(
            email='n2@t.test', password='x', first_name='Rui', last_name='Lopes', role='NORMAL')
        self.client.force_authenticate(normal)
        self.client.post('/api/users/upgrade-to-producer/',
                         {'contact': '841234567', 'farm_address': 'Bairro Central, Maputo'})
        r = self.client.post('/api/users/upgrade-role/',
                             {'role': 'PRODUCER', 'contact': '841234567', 'farm_address': 'Bairro Central, Maputo'})
        self.assertEqual(r.status_code, 200, r.data)
        normal.refresh_from_db()
        self.assertEqual(normal.role, 'PRODUCER')
        self.client.force_authenticate(admin)
        r = self.client.get('/api/admin-dashboard/users/upgrade-requests/')
        self.assertEqual(r.data, [])
