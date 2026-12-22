from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, viewsets
from rest_framework.decorators import action
from django.contrib.auth import get_user_model
from django.db.models import Count, Avg, Sum, Q, Exists, OuterRef, F, Value
from django.db.models.functions import  TruncDate, TruncMonth, TruncWeek
from django.utils import timezone
from datetime import timedelta, date

from api.permissions import IsAdmin
from api.pagination import paginated
from api.models.marketplace import Product, Transaction, Rating
from api.models.payment import Payment
from api.models.feed import Post, Comment
from api.models.techniques import Technique
from api.models.notifications import Notification
from api.models.audit import AuditLog
from api.models.visits import PageVisit
from api.models.users import UpgradeRequest
from api.serializers.users import UserSerializer, UpgradeRequestSerializer
from api.serializers.marketplace import ProductSerializer, TransactionSerializer
from api.serializers.feed import PostSerializer
from api.serializers.techniques import TechniqueSerializer
from api.serializers.audit import AuditLogSerializer

User = get_user_model()


def _daily_series(queryset, date_field, days=30):
    """Returns a list of {date, count} for the last N days."""
    now = timezone.now()
    start = now - timedelta(days=days)
    data = (
        queryset.filter(**{f"{date_field}__gte": start})
        .annotate(day=TruncDate(date_field))
        .values('day')
        .annotate(count=Count('id'))
        .order_by('day')
    )
    return [{"date": str(r['day']), "count": r['count']} for r in data]


def _monthly_series(queryset, date_field, months=12):
    """Returns a list of {month, count} for the last N months."""
    now = timezone.now()
    start = now - timedelta(days=months * 30)
    data = (
        queryset.filter(**{f"{date_field}__gte": start})
        .annotate(month=TruncMonth(date_field))
        .values('month')
        .annotate(count=Count('id'))
        .order_by('month')
    )
    return [{"month": r['month'].strftime('%Y-%m'), "count": r['count']} for r in data]


class AdminDashboardView(APIView):
    """
    GET /admin-dashboard/
    Returns a full system overview for admins.
    """
    permission_classes = [IsAdmin]

    def get(self, request):
        now = timezone.now()
        last_30 = now - timedelta(days=30)
        last_7 = now - timedelta(days=7)

        users = User.objects.all()
        products = Product.objects.all()
        transactions = Transaction.objects.all()
        posts = Post.objects.all()
        comments = Comment.objects.all()
        techniques = Technique.objects.all()
        upgrade_requests = UpgradeRequest.objects.all()

        revenue_completed = transactions.filter(status='COMPLETED').aggregate(
            total=Sum('amount')
        )['total'] or 0

        return Response({

            # ── Users ──────────────────────────────────────────────────────
            "users": {
                "total": users.count(),
                "active": users.filter(is_active=True).count(),
                "inactive": users.filter(is_active=False).count(),
                "by_role": {
                    role: users.filter(role=role).count()
                    for role in ['NORMAL', 'PRODUCER', 'SELLER', 'ADMIN']
                },
                "new_last_7_days": users.filter(audit_logs__timestamp__gte=last_7).distinct().count(),
                "new_last_30_days": users.filter(audit_logs__timestamp__gte=last_30).distinct().count(),
            },

            # ── Marketplace ────────────────────────────────────────────────
            "marketplace": {
                "total_products": products.count(),
                "products_last_30_days": products.filter(created_at__gte=last_30).count(),
                "total_transactions": transactions.count(),
                "transactions_by_status": {
                    s: transactions.filter(status=s).count()
                    for s, _ in Transaction.STATUS_CHOICES
                },
                "completed_revenue": float(revenue_completed),
                "revenue_last_30_days": float(
                    transactions.filter(status='COMPLETED', created_at__gte=last_30)
                    .aggregate(total=Sum('amount'))['total'] or 0
                ),
                "total_ratings": Rating.objects.count(),
                "average_product_rating": round(
                    Rating.objects.filter(product__isnull=False)
                    .aggregate(avg=Avg('score'))['avg'] or 0, 2
                ),
                "payments": {
                    "total": Payment.objects.count(),
                    "by_status": {
                        s: Payment.objects.filter(status=s).count()
                        for s, _ in Payment.STATUS_CHOICES
                    },
                    "by_method": {
                        m: Payment.objects.filter(method=m, status='SUCCESS').count()
                        for m, _ in Payment.METHOD_CHOICES
                    },
                    "total_paid": float(
                        Payment.objects.filter(status='SUCCESS')
                        .aggregate(total=Sum('amount'))['total'] or 0
                    ),
                    "paid_last_30_days": float(
                        Payment.objects.filter(status='SUCCESS', paid_at__gte=last_30)
                        .aggregate(total=Sum('amount'))['total'] or 0
                    ),
                },
            },

            # ── Feed ───────────────────────────────────────────────────────
            "feed": {
                "total_posts": posts.count(),
                "total_comments": comments.count(),
                "posts_last_7_days": posts.filter(created_at__gte=last_7).count(),
                "posts_last_30_days": posts.filter(created_at__gte=last_30).count(),
                "comments_last_30_days": comments.filter(created_at__gte=last_30).count(),
                "posts_by_category": {
                    cat: posts.filter(category=cat).count()
                    for cat, _ in Post.CATEGORY_CHOICES
                },
            },

            # ── Techniques ─────────────────────────────────────────────────
            "techniques": {
                "total": techniques.count(),
                "by_status": {
                    s: techniques.filter(status=s).count()
                    for s, _ in Technique.STATUS_CHOICES
                },
            },

            # ── Upgrade requests ───────────────────────────────────────────
            "upgrade_requests": {
                "total": upgrade_requests.count(),
                "pending": upgrade_requests.filter(status='PENDING').count(),
                "approved": upgrade_requests.filter(status='APPROVED').count(),
                "rejected": upgrade_requests.filter(status='REJECTED').count(),
            },

            # ── Activity ───────────────────────────────────────────────────
            "activity": {
                "logs_last_7_days": AuditLog.objects.filter(timestamp__gte=last_7).count(),
                "logs_last_30_days": AuditLog.objects.filter(timestamp__gte=last_30).count(),
                "logins_last_30_days": AuditLog.objects.filter(
                    action='LOGIN', timestamp__gte=last_30
                ).count(),
                "unique_visitors_today": PageVisit.objects.filter(
                    date=timezone.now().date()
                ).count(),
                "unique_visitors_last_7_days": PageVisit.objects.filter(
                    date__gte=last_7.date()
                ).count(),
                "unique_visitors_last_30_days": PageVisit.objects.filter(
                    date__gte=last_30.date()
                ).count(),
            },
        })


def _visits_series(days=30, monthly=False):
    """Returns unique visitor counts from PageVisit."""
    now = timezone.now()
    start = now - timedelta(days=days)
    qs = PageVisit.objects.filter(date__gte=start.date())
    if monthly:
        data = (
            qs.annotate(month=TruncMonth('date'))
            .values('month')
            .annotate(count=Count('id'))
            .order_by('month')
        )
        return [{"month": r['month'].strftime('%Y-%m'), "count": r['count']} for r in data]
    data = (
        qs.values('date')
        .annotate(count=Count('id'))
        .order_by('date')
    )
    return [{"date": str(r['date']), "count": r['count']} for r in data]


class AdminMetricsView(APIView):
    """
    GET /admin-dashboard/metrics/
    Returns time-series growth data for charts.

    Query params:
      ?period=daily|monthly   (default: daily)
      ?days=7|30|90           (for daily, default: 30)
      ?months=3|6|12          (for monthly, default: 12)
    """
    permission_classes = [IsAdmin]

    def get(self, request):
        period = request.query_params.get('period', 'daily')
        days = int(request.query_params.get('days', 30))
        months = int(request.query_params.get('months', 12))

        if period == 'monthly':
            fn = lambda qs, field: _monthly_series(qs, field, months)
        else:
            fn = lambda qs, field: _daily_series(qs, field, days)

        return Response({
            "period": period,
            "new_users":        fn(User.objects.all(),        'date_joined') if hasattr(User, 'date_joined') else [],
            "new_products":     fn(Product.objects.all(),     'created_at'),
            "new_posts":        fn(Post.objects.all(),        'created_at'),
            "new_comments":     fn(Comment.objects.all(),     'created_at'),
            "new_transactions": fn(Transaction.objects.all(), 'created_at'),
            "new_techniques":   fn(Technique.objects.all(),   'created_at'),
            "daily_accesses":   fn(AuditLog.objects.all(), 'timestamp'),
            "logins":           fn(AuditLog.objects.filter(action='LOGIN'), 'timestamp'),
            "unique_visitors":  _visits_series(days if period == 'daily' else months * 30, period == 'monthly'),
        })


class AdminUserManagementViewSet(viewsets.ViewSet):
    """
    Admin-only user management endpoints.
    GET    /admin-dashboard/users/              — list all users
    GET    /admin-dashboard/users/{id}/         — user detail
    POST   /admin-dashboard/users/{id}/deactivate/ — deactivate user
    POST   /admin-dashboard/users/{id}/activate/   — activate user
    DELETE /admin-dashboard/users/{id}/delete/     — delete user
    GET    /admin-dashboard/users/upgrade-requests/ — list pending upgrade requests
    """
    permission_classes = [IsAdmin]

    def list(self, request):
        role = request.query_params.get('role')
        is_active = request.query_params.get('is_active')
        qs = User.objects.all().order_by('-id')
        if role:
            qs = qs.filter(role=role.upper())
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() == 'true')
        return paginated(request, self, qs, UserSerializer)

    def retrieve(self, request, pk=None):
        try:
            user = User.objects.get(pk=pk)
        except User.DoesNotExist:
            return Response({"detail": "Utilizador não encontrado."}, status=404)
        return Response(UserSerializer(user).data)

    @action(detail=True, methods=['post'], url_path='deactivate')
    def deactivate(self, request, pk=None):
        try:
            user = User.objects.get(pk=pk)
        except User.DoesNotExist:
            return Response({"detail": "Utilizador não encontrado."}, status=404)
        if user.role == 'ADMIN':
            return Response({"detail": "Não pode desativar outro administrador."}, status=400)
        user.is_active = False
        user.save()
        return Response({"detail": f"User '{user.email}' deactivated."})

    @action(detail=True, methods=['post'], url_path='activate')
    def activate(self, request, pk=None):
        try:
            user = User.objects.get(pk=pk)
        except User.DoesNotExist:
            return Response({"detail": "Utilizador não encontrado."}, status=404)
        user.is_active = True
        user.save()
        return Response({"detail": f"User '{user.email}' activated."})

    @action(detail=True, methods=['delete'], url_path='delete')
    def delete_user(self, request, pk=None):
        try:
            user = User.objects.get(pk=pk)
        except User.DoesNotExist:
            return Response({"detail": "Utilizador não encontrado."}, status=404)
        if user.role == 'ADMIN':
            return Response({"detail": "Não pode apagar outro administrador."}, status=400)
        user.delete()
        return Response({"detail": "Utilizador apagado."}, status=204)

    @action(detail=False, methods=['get'], url_path='upgrade-requests')
    def upgrade_requests(self, request):
        status_filter = request.query_params.get('status', 'PENDING')
        qs = UpgradeRequest.objects.filter(
            status=status_filter.upper()
        ).select_related('user').order_by('-created_at')
        return Response(UpgradeRequestSerializer(qs, many=True).data)


class AdminProductManagementViewSet(viewsets.ViewSet):
    """
    Admin-only product management.
    GET    /admin-dashboard/products/       — list all products
    DELETE /admin-dashboard/products/{id}/  — delete a product
    """
    permission_classes = [IsAdmin]

    def list(self, request):
        category = request.query_params.get('category')
        seller_id = request.query_params.get('seller')
        qs = (Product.objects.select_related('seller', 'district__province')
              .prefetch_related('photos', 'units')
              .annotate(avg_rating=Avg('ratings__score'),
                        ratings_count=Count('ratings', distinct=True),
                        user_has_rated=Exists(Rating.objects.filter(
                            product_id=OuterRef('pk'), user_id=request.user.id)))
              .order_by('-created_at'))
        if category:
            qs = qs.filter(category=category.upper())
        if seller_id:
            qs = qs.filter(seller_id=seller_id)
        return paginated(request, self, qs, ProductSerializer, context={'request': request})

    def destroy(self, request, pk=None):
        try:
            product = Product.objects.get(pk=pk)
        except Product.DoesNotExist:
            return Response({"detail": "Produto não encontrado."}, status=404)
        product.delete()
        return Response({"detail": "Produto apagado."}, status=204)


class AdminPostManagementViewSet(viewsets.ViewSet):
    """
    Admin-only post management.
    GET    /admin-dashboard/posts/       — list all posts
    DELETE /admin-dashboard/posts/{id}/  — delete a post
    """
    permission_classes = [IsAdmin]

    def list(self, request):
        category = request.query_params.get('category')
        qs = (Post.objects.select_related('author', 'district__province')
              .prefetch_related('photos', 'post_products__product__district__province')
              .annotate(comments_count=Count('comments', distinct=True),
                        likes_count=Count('likes', distinct=True),
                        user_liked=Exists(Post.likes.through.objects.filter(
                            post_id=OuterRef('pk'), user_id=request.user.id)))
              .order_by('-created_at'))
        if category:
            qs = qs.filter(category=category.upper())
        # Sem comentários embutidos, como na lista do feed.
        return paginated(request, self, qs, PostSerializer,
                         context={'request': request, 'include_comments': False})

    def destroy(self, request, pk=None):
        try:
            post = Post.objects.get(pk=pk)
        except Post.DoesNotExist:
            return Response({"detail": "Publicação não encontrada."}, status=404)
        post.delete()
        return Response({"detail": "Publicação apagada."}, status=204)


class AdminTechniqueManagementViewSet(viewsets.ViewSet):
    """
    Admin-only technique management.
    GET    /admin-dashboard/techniques/              — list all techniques
    POST   /admin-dashboard/techniques/{id}/validate/ — force validate
    POST   /admin-dashboard/techniques/{id}/discard/  — force discard
    DELETE /admin-dashboard/techniques/{id}/          — delete
    """
    permission_classes = [IsAdmin]

    def list(self, request):
        status_filter = request.query_params.get('status')
        qs = Technique.objects.select_related('created_by').order_by('-created_at')
        if status_filter:
            qs = qs.filter(status=status_filter.upper())
        return paginated(request, self, qs, TechniqueSerializer, context={'request': request})

    def destroy(self, request, pk=None):
        try:
            technique = Technique.objects.get(pk=pk)
        except Technique.DoesNotExist:
            return Response({"detail": "Técnica não encontrada."}, status=404)
        technique.delete()
        return Response({"detail": "Técnica apagada."}, status=204)

    @action(detail=True, methods=['post'], url_path='validate')
    def validate_technique(self, request, pk=None):
        try:
            technique = Technique.objects.get(pk=pk)
        except Technique.DoesNotExist:
            return Response({"detail": "Técnica não encontrada."}, status=404)
        technique.status = 'VALIDATED'
        technique.save()
        return Response({"detail": "Técnica validada."})

    @action(detail=True, methods=['post'], url_path='discard')
    def discard_technique(self, request, pk=None):
        try:
            technique = Technique.objects.get(pk=pk)
        except Technique.DoesNotExist:
            return Response({"detail": "Técnica não encontrada."}, status=404)
        technique.status = 'DISCARDED'
        technique.save()
        return Response({"detail": "Técnica descartada."})


class AdminTransactionManagementViewSet(viewsets.ViewSet):
    """
    Admin-only transaction overview.
    GET /admin-dashboard/transactions/       — list all transactions
    GET /admin-dashboard/transactions/{id}/  — detail
    """
    permission_classes = [IsAdmin]

    def list(self, request):
        status_filter = request.query_params.get('status')
        qs = Transaction.objects.select_related('buyer', 'seller', 'product').order_by('-created_at')
        if status_filter:
            qs = qs.filter(status=status_filter.upper())
        return paginated(request, self, qs, TransactionSerializer)

    def retrieve(self, request, pk=None):
        try:
            tx = Transaction.objects.get(pk=pk)
        except Transaction.DoesNotExist:
            return Response({"detail": "Transação não encontrada."}, status=404)
        return Response(TransactionSerializer(tx).data)


# ─── Custo da IA ──────────────────────────────────────────────────────────────

_TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens')


def _ai_cost(row, model):
    """Custo em dólares de uma linha com somas de tokens; None se o modelo não
    tem preço em settings.AI_PRICES."""
    from django.conf import settings
    price = getattr(settings, 'AI_PRICES', {}).get(model)
    if not price:
        return None
    return (row['input_tokens'] * price['input'] + row['output_tokens'] * price['output']
            + row['cache_read_tokens'] * price['cache_read']
            + row['cache_write_tokens'] * price['cache_write']) / 1_000_000


def _ai_group(qs, *keys):
    """Agrupa por `keys` (+ modelo, por causa do preço) e soma tokens e custo."""
    sums = {f: Sum(f) for f in _TOKEN_FIELDS}
    out = {}
    for row in qs.values(*keys, 'model').annotate(answers=Count('id'), **sums):
        key = tuple(row[k] for k in keys)
        acc = out.setdefault(key, {**{k: row[k] for k in keys}, 'answers': 0,
                                   **{f: 0 for f in _TOKEN_FIELDS},
                                   'cost_usd': 0.0, 'cost_complete': True})
        acc['answers'] += row['answers']
        for f in _TOKEN_FIELDS:
            acc[f] += row[f] or 0
        cost = _ai_cost({f: row[f] or 0 for f in _TOKEN_FIELDS}, row['model'])
        if cost is None:
            acc['cost_complete'] = False
        else:
            acc['cost_usd'] += cost
    for acc in out.values():
        acc['cost_usd'] = round(acc['cost_usd'], 4)
    return list(out.values())


class AdminAIUsageView(APIView):
    """
    GET /admin-dashboard/ai-usage/?days=30
    Respostas da IA (Chat IA e diagnóstico por foto) e o seu custo:
    total, por dia, por perfil, por fornecedor/modelo e os 10 utilizadores
    que mais gastam. cost_complete=False quando há respostas de um modelo
    sem preço em settings.AI_PRICES (aí só os tokens contam).
    """
    permission_classes = [IsAdmin]

    def get(self, request):
        from api.models.chat import ChatMessage
        try:
            days = min(max(int(request.query_params.get('days', 30)), 1), 365)
        except ValueError:
            days = 30
        since = timezone.now() - timedelta(days=days)
        qs = ChatMessage.objects.filter(is_bot=True, timestamp__gte=since).exclude(provider='')

        total = _ai_group(qs.annotate(all=Value(1)), 'all')
        total = total[0] if total else {'answers': 0, **{f: 0 for f in _TOKEN_FIELDS},
                                        'cost_usd': 0.0, 'cost_complete': True}
        total.pop('all', None)

        by_day = _ai_group(qs.annotate(day=TruncDate('timestamp')), 'day')
        by_day.sort(key=lambda r: r['day'])
        by_role = _ai_group(qs.annotate(role=F('user__role')), 'role')
        by_provider = _ai_group(qs, 'provider', 'model')
        top = _ai_group(qs.annotate(user_email=F('user__email'), role=F('user__role')),
                        'user_id', 'user_email', 'role')
        top.sort(key=lambda r: (r['cost_usd'], r['output_tokens']), reverse=True)

        return Response({
            'days': days,
            'total': total,
            'by_day': [{**r, 'day': r['day'].isoformat()} for r in by_day],
            'by_role': sorted(by_role, key=lambda r: r['cost_usd'], reverse=True),
            'by_provider': by_provider,
            'top_users': top[:10],
        })
