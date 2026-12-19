"""
P2 (análise de 19/12/2026): listas do feed e do mercado sem consultas por
linha (N+1), feed sem comentários embutidos, pesquisa e filtros no mercado.
"""
from decimal import Decimal

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from api.models.users import User
from api.models.feed import Post, Comment
from api.models.marketplace import Product, Rating

FAST_HASH = ['django.contrib.auth.hashers.MD5PasswordHasher']


@override_settings(PASSWORD_HASHERS=FAST_HASH)
class Base(APITestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email='v@t.test', password='x', first_name='Ve', last_name='Dor', role='PRODUCER')
        self.buyer = User.objects.create_user(
            email='c@t.test', password='x', first_name='Com', last_name='Prador', role='NORMAL')

    def product(self, name='Milho', price='10', stock='5', description=''):
        return Product.objects.create(
            name=name, price=Decimal(price), seller=self.seller, description=description,
            category=Product.CATEGORY_CHOICES[0][0], subcategory='x',
            stock_quantity=Decimal(stock), base_unit=Product.BASE_UNIT_CHOICES[0][0])

    def count_queries(self, url, params=None):
        # Primeiro pedido de aquecimento: o middleware de visitas faz INSERT na
        # primeira visita e UPDATE nas seguintes, o que mudaria a contagem.
        self.client.get(url, params or {})
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get(url, params or {})
        self.assertEqual(r.status_code, 200)
        return len(ctx.captured_queries), r

    @staticmethod
    def rows(r):
        return r.data['results'] if isinstance(r.data, dict) else r.data


class FeedListTests(Base):
    def make_posts(self, n):
        for i in range(n):
            p = Post.objects.create(title=f'Post {i}', author=self.seller)
            p.likes.add(self.buyer)
            Comment.objects.create(post=p, author=self.buyer, message='Olá')

    def test_query_count_does_not_grow_with_posts(self):
        self.client.force_authenticate(self.buyer)
        self.make_posts(2)
        few, _ = self.count_queries('/api/feed/posts/')
        self.make_posts(8)
        many, _ = self.count_queries('/api/feed/posts/')
        self.assertEqual(few, many)

    def test_list_has_counts_but_no_embedded_comments(self):
        self.client.force_authenticate(self.buyer)
        self.make_posts(1)
        _, r = self.count_queries('/api/feed/posts/')
        row = self.rows(r)[0]
        self.assertNotIn('comments', row)
        self.assertEqual(row['comments_count'], 1)
        self.assertEqual(row['total_likes'], 1)
        self.assertTrue(row['liked'])

    def test_detail_still_has_comments(self):
        self.make_posts(1)
        post = Post.objects.first()
        r = self.client.get(f'/api/feed/posts/{post.id}/')
        self.assertEqual(len(r.data['comments']), 1)


class ProductListTests(Base):
    def test_query_count_does_not_grow_with_products(self):
        self.client.force_authenticate(self.buyer)
        for i in range(2):
            Rating.objects.create(user=self.buyer, product=self.product(f'P{i}'), score=4)
        few, _ = self.count_queries('/api/marketplace/products/')
        for i in range(8):
            Rating.objects.create(user=self.buyer, product=self.product(f'Q{i}'), score=5)
        many, r = self.count_queries('/api/marketplace/products/')
        self.assertEqual(few, many)
        row = self.rows(r)[0]
        self.assertEqual(row['total_ratings'], 1)
        self.assertTrue(row['user_rated'])

    def test_search_and_price_filter(self):
        self.product('Milho branco', price='10')
        self.product('Feijão', price='50', description='feijão manteiga')
        _, r = self.count_queries('/api/marketplace/products/', {'search': 'manteiga'})
        self.assertEqual([p['name'] for p in self.rows(r)], ['Feijão'])
        _, r = self.count_queries('/api/marketplace/products/', {'max_price': '20'})
        self.assertEqual([p['name'] for p in self.rows(r)], ['Milho branco'])

    def test_out_of_stock_hidden_from_public_but_not_owner(self):
        self.product('Esgotado', stock='0')
        self.product('Disponível', stock='3')
        _, r = self.count_queries('/api/marketplace/products/')
        self.assertEqual([p['name'] for p in self.rows(r)], ['Disponível'])
        self.client.force_authenticate(self.seller)
        _, r = self.count_queries('/api/marketplace/products/', {'mine': 'true'})
        self.assertEqual(len(self.rows(r)), 2)
