from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework import status, viewsets, mixins
from rest_framework.decorators import action
from django.db import transaction as db_transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from django.db.models import Q
from django.contrib.auth import get_user_model
from api.models.marketplace import Product, ProductPhoto, ProductUnit, Rating, Transaction
from api.serializers.marketplace import ProductSerializer, ProductPhotoSerializer, ProductUnitSerializer, TransactionSerializer, validate_image_file
from api.permissions import IsAdminOrCanSell, IsAdminOrOwner, IsAdminOrBuyerOrSeller,IsPublic
from api.services.marketplace_chat_service import get_or_create_chat_for_reservation, maybe_close_chat
from api.services.reservations import expire_stale_reservations, check_buyer_limits, release_reservation

User = get_user_model()


class ProductViewSet(viewsets.ModelViewSet):
    queryset = Product.objects.all().order_by('-created_at')
    serializer_class = ProductSerializer
    permission_classes = [IsPublic]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        from django.db.models import Avg, Count, Exists, OuterRef
        from decimal import Decimal, InvalidOperation
        qs = Product.objects.select_related(
            'seller', 'district__province'
        ).prefetch_related('photos', 'units').annotate(
            # Média e total numa só consulta (antes: 3 consultas extra por produto).
            avg_rating=Avg('ratings__score'),
            ratings_count=Count('ratings', distinct=True),
        ).order_by('-created_at')
        user = self.request.user
        if user.is_authenticated:
            qs = qs.annotate(user_has_rated=Exists(
                Rating.objects.filter(product_id=OuterRef('pk'), user_id=user.id)
            ))

        # ?search= procura no nome e na descrição.
        search = (self.request.query_params.get('search') or '').strip()[:100]
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(description__icontains=search))

        # ?min_price= / ?max_price=
        for param, lookup in (('min_price', 'price__gte'), ('max_price', 'price__lte')):
            raw = self.request.query_params.get(param)
            if raw:
                try:
                    qs = qs.filter(**{lookup: Decimal(raw)})
                except (InvalidOperation, ValueError):
                    pass

        seller = self.request.query_params.get('seller')
        if seller:
            qs = qs.filter(seller__id=seller)

        # ?mine=true — retorna apenas os produtos do utilizador autenticado
        if self.request.query_params.get('mine') == 'true' and self.request.user.is_authenticated:
            qs = qs.filter(seller=self.request.user)

        category = self.request.query_params.get('category')
        if category:
            qs = qs.filter(category=category)

        subcategory = self.request.query_params.get('subcategory')
        if subcategory:
            qs = qs.filter(subcategory=subcategory)

        district = self.request.query_params.get('district')
        if district:
            qs = qs.filter(district__id=district)

        # Na lista pública, produtos sem stock ficam escondidos. O dono vê os
        # seus (seller=eu ou mine=true) e ?include_out_of_stock=true mostra todos.
        own = (self.request.query_params.get('mine') == 'true'
               or (seller and user.is_authenticated and str(user.id) == str(seller)))
        if (self.action == 'list' and not own
                and self.request.query_params.get('include_out_of_stock') != 'true'):
            qs = qs.filter(stock_quantity__gt=0)

        return qs

    def get_permissions(self):
        if self.action in ('list', 'retrieve', 'categories', 'base_units'):
            return []
        if self.action == 'create':
            return [IsAuthenticated(), IsAdminOrCanSell()]
        if self.action == 'buy':
            return [IsAuthenticated()]
        if self.action in ('update', 'partial_update', 'destroy',
                           'add_photo', 'remove_photo', 'my_products', 'link_product', 'unlink_product'):
            return [IsAuthenticated(), IsAdminOrOwner()]
        if self.action == 'transactions':
            return [IsAuthenticated(), IsAdminOrCanSell()]
        return [IsAuthenticated()]
        

    def perform_create(self, serializer):
        if not self.request.user.can_sell:
            raise PermissionDenied("Não tem permissão para vender produtos.")
        serializer.save(seller=self.request.user)

    def perform_update(self, serializer):
        product = self.get_object()
        if product.seller != self.request.user:
            raise PermissionDenied("Só pode editar os seus produtos.")
        serializer.save()

    @action(detail=False, methods=['get'], permission_classes=[])
    @method_decorator(cache_page(60 * 60))  # cache 1 hora
    def categories(self, request):
        """GET /marketplace/products/categories/"""
        data = [
            {
                "value": "AGRICULTURE",
                "label": "Agricultura",
                "subcategories": [
                    {"value": v, "label": l}
                    for v, l in Product.AGRICULTURE_SUBCATEGORY_CHOICES
                ]
            },
            {
                "value": "LIVESTOCK",
                "label": "Pecuária",
                "subcategories": [
                    {"value": v, "label": l}
                    for v, l in Product.LIVESTOCK_SUBCATEGORY_CHOICES
                ]
            },
        ]
        return Response(data)

    @action(detail=False, methods=['get'], permission_classes=[])
    @method_decorator(cache_page(60 * 60))  # cache 1 hora
    def base_units(self, request):
        """GET /marketplace/products/base_units/ — lista unidades base do sistema."""
        return Response([
            {"value": v, "label": l}
            for v, l in Product.BASE_UNIT_CHOICES
        ])

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated])
    def buy(self, request, pk=None):
        """
        POST /marketplace/products/{id}/buy/
        Body: {"unit_id": <int>, "quantity": <number>}
        Se unit_id omitido, usa price base do produto (quantidade em unidade base).
        """
        product = self.get_object()

        if product.seller == request.user:
            return Response({"detail": "Não pode reservar o seu próprio produto."}, status=400)

        # Reservas paradas há mais de 48 h devolvem o stock antes de contar.
        expire_stale_reservations()
        limit_error = check_buyer_limits(request.user, product)
        if limit_error:
            return Response({"detail": limit_error}, status=400)

        from decimal import Decimal, InvalidOperation
        unit_id = request.data.get('unit_id')
        try:
            quantity = Decimal(str(request.data.get('quantity', 1)))
            if not quantity.is_finite() or quantity <= 0 or quantity != quantity.quantize(Decimal('0.01')):
                raise ValueError
        except (TypeError, ValueError, InvalidOperation):
            return Response({"detail": "Quantidade inválida (número maior que zero, até 2 casas decimais)."}, status=400)

        unit = None
        if unit_id:
            try:
                unit = ProductUnit.objects.get(id=unit_id, product=product, is_active=True)
            except ProductUnit.DoesNotExist:
                return Response({"detail": "Unidade de venda não encontrada ou inativa."}, status=400)

        # Calcular quantidades e preço
        if unit:
            from decimal import Decimal
            qty = Decimal(str(quantity))
            total_base = qty * unit.multiplier
            total_price = qty * unit.price
        else:
            from decimal import Decimal
            qty = Decimal(str(quantity))
            total_base = qty  # sem unit → 1:1 com unidade base
            total_price = qty * product.price

        with db_transaction.atomic():
            # select_for_update previne race condition em stock concorrente
            product = Product.objects.select_for_update().get(pk=product.pk)

            # Re-validar stock dentro da transação atómica
            if product.stock_quantity < total_base:
                return Response(
                    {"detail": f"Stock insuficiente. Disponível: {product.stock_quantity} {product.base_unit}."},
                    status=400
                )

            # Deduzir stock
            product.stock_quantity -= total_base
            product.save(update_fields=['stock_quantity'])

            txn = Transaction.objects.create(
                buyer=request.user,
                seller=product.seller,
                product=product,
                unit=unit,
                quantity=qty,
                total_base_quantity=total_base,
                amount=total_price,
                status='RESERVED',
            )

            

        return Response({"detail": "Reserva criada.", "id": txn.id}, status=201)

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated],
            parser_classes=[MultiPartParser, FormParser])
    def add_photo(self, request, pk=None):
        """POST /marketplace/products/{id}/add_photo/ — adiciona até 5 fotos."""
        product = self.get_object()
        if product.seller != request.user:
            return Response({"detail": "Não tem permissão."}, status=403)
        if product.photos.count() >= 5:
            return Response({"detail": "Máximo de 5 fotos atingido."}, status=400)
        image = request.FILES.get('image')
        if not image:
            return Response({"detail": "Nenhuma imagem enviada."}, status=400)
        validate_image_file(image)  # antes este caminho aceitava qualquer ficheiro
        photo = ProductPhoto.objects.create(
            product=product,
            image=image,
            order=product.photos.count(),
        )
        return Response(ProductPhotoSerializer(photo).data, status=201)

    @action(detail=True, methods=['delete'], url_path=r'remove_photo/(?P<photo_id>\d+)',
            permission_classes=[IsAuthenticated])
    def remove_photo(self, request, pk=None, photo_id=None):
        """DELETE /marketplace/products/{id}/remove_photo/{photo_id}/"""
        product = self.get_object()
        if product.seller != request.user:
            return Response({"detail": "Não tem permissão."}, status=403)
        try:
            photo = product.photos.get(id=photo_id)
        except ProductPhoto.DoesNotExist:
            return Response({"detail": "Foto não encontrada."}, status=404)
        photo.delete()
        return Response(status=204)

    @action(detail=True, methods=['get'], permission_classes=[IsAdminOrCanSell])
    def transactions(self, request, pk=None):
        product = self.get_object()
        if product.seller != request.user:
            return Response({"detail": "Não tem permissão."}, status=403)
        return Response([
            {
                "id": t.id, "buyer": t.buyer.id, "status": t.status,
                "amount": t.amount, "quantity": t.quantity,
                "unit": t.unit.name if t.unit else None,
                "total_base_quantity": t.total_base_quantity,
            }
            for t in product.transactions.all()
        ])


class ProductUnitViewSet(viewsets.ModelViewSet):
    """
    CRUD de unidades de venda de um produto.
    Apenas o vendedor do produto pode gerir as suas units.
    """
    serializer_class = ProductUnitSerializer
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'], permission_classes=[])
    def sale_unit_choices(self, request):
        """GET /marketplace/product-units/sale_unit_choices/ — lista tipos de unidade de venda."""
        return Response([
            {"value": v, "label": l}
            for v, l in ProductUnit.SALE_UNIT_CHOICES
        ])

    def get_queryset(self):
        return ProductUnit.objects.filter(product__seller=self.request.user)

    def perform_create(self, serializer):
        product_id = self.request.data.get('product_id')
        try:
            product = Product.objects.get(id=product_id, seller=self.request.user)
        except Product.DoesNotExist:
            raise PermissionDenied("Produto não encontrado ou não é seu.")
        serializer.save(product=product)

    def perform_update(self, serializer):
        unit = self.get_object()
        if unit.product.seller != self.request.user:
            raise PermissionDenied("Não pode editar unidades de produtos de outros vendedores.")
        serializer.save()

    def perform_destroy(self, instance):
        if instance.product.seller != self.request.user:
            raise PermissionDenied("Não pode eliminar unidades de produtos de outros vendedores.")
        instance.delete()


class RatingViewSet(viewsets.ViewSet):
    """
    Gestão de avaliações do Marketplace.

    Regras:
    - O utilizador precisa estar autenticado.
    - Só pode avaliar um produto depois de concluir uma compra desse produto.
    - Só pode avaliar um vendedor depois de concluir uma compra com esse vendedor.
    - Não pode avaliar o próprio produto.
    - Não pode avaliar a si próprio.
    - Cada utilizador só pode avaliar uma vez o mesmo produto/vendedor.
    """

    permission_classes = [IsAuthenticated]

    def _has_completed_purchase(self, user, product=None, seller=None):
        """
        Verifica se o utilizador possui pelo menos uma transação
        COMPLETED relacionada ao produto ou vendedor.
        """

        filters = {
            "buyer": user,
            "status": "COMPLETED",
        }

        if product is not None:
            filters["product"] = product

        if seller is not None:
            filters["seller"] = seller

        return Transaction.objects.filter(**filters).exists()

    @action(detail=True, methods=['post'])
    def rate_product(self, request, pk=None):
        """
        POST /marketplace/ratings/{product_id}/rate_product/

        Body:
        {
            "score": 5,
            "comment": "Excelente produto!"
        }
        """

        # Validar Product ID
        if pk is None or not str(pk).isdigit():
            return Response(
                {"detail": "Invalid Product_id."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Procurar produto
        product = Product.objects.filter(pk=int(pk)).first()

        if not product:
            return Response(
                {"detail": "Produto não encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        # Não pode avaliar o próprio produto
        if product.seller == request.user:
            return Response(
                {"detail": "Não pode avaliar o seu próprio produto."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Verificar se realmente comprou o produto
        has_purchased = self._has_completed_purchase(
            user=request.user,
            product=product
        )

        if not has_purchased:
            return Response(
                {
                    "detail":
                    "You can only rate a product after completing a purchase."
                },
                status=status.HTTP_403_FORBIDDEN
            )

        # Criar avaliação
        return self._create_rating(
            request=request,
            user=request.user,
            product=product
        )

    @action(detail=True, methods=['post'])
    def rate_seller(self, request, pk=None):
        """
        POST /marketplace/ratings/{seller_id}/rate_seller/

        Body:
        {
            "score": 5,
            "comment": "Vendedor muito bom!"
        }
        """

        # Validar Seller ID
        if pk is None or not str(pk).isdigit():
            return Response(
                {"detail": "Invalid Seller_Id."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Procurar vendedor
        seller = User.objects.filter(pk=int(pk)).first()

        if not seller:
            return Response(
                {"detail": "Vendedor não encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        # Verificar se é vendedor
        if not seller.can_sell:
            return Response(
                {"detail": "Este utilizador não é vendedor."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Não pode avaliar a si próprio
        if seller == request.user:
            return Response(
                {"detail": "Não pode avaliar-se a si próprio."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Verificar se já comprou alguma coisa desse vendedor
        has_purchased = self._has_completed_purchase(
            user=request.user,
            seller=seller
        )

        if not has_purchased:
            return Response(
                {
                    "detail":
                    "You can only rate a seller after completing a purchase."
                },
                status=status.HTTP_403_FORBIDDEN
            )

        # Criar avaliação
        return self._create_rating(
            request=request,
            user=request.user,
            seller=seller
        )

    def _create_rating(self, request, user, product=None, seller=None):
        """
        Valida e cria a avaliação.
        """

        # Nota inteira de 1 a 5 (antes aceitava 4,37).
        try:
            raw = float(request.data.get('score'))
        except (TypeError, ValueError):
            return Response({"detail": "Nota inválida."}, status=status.HTTP_400_BAD_REQUEST)
        if raw != int(raw) or not 1 <= raw <= 5:
            return Response(
                {"detail": "A nota tem de ser um número inteiro de 1 a 5."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        score = int(raw)

        # Evitar avaliação duplicada
        existing_rating = Rating.objects.filter(
            user=user,
            product=product,
            seller=seller
        ).exists()

        if existing_rating:
            return Response(
                {
                    "detail":
                    "Já avaliou este item."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # Comentário
        comment = str(request.data.get('comment', '') or '').strip()
        if len(comment) > 1000:
            return Response(
                {"detail": "O comentário não pode ter mais de 1000 caracteres."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Criar Rating
        rating = Rating.objects.create(
            user=user,
            product=product,
            seller=seller,
            score=score,
            comment=comment
        )

        return Response(
            {
                "detail": "Avaliação enviada.",
                "id": rating.id,
                "score": rating.score,
                "comment": rating.comment,
            },
            status=status.HTTP_201_CREATED
        )

class TransactionViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    Transações: apenas list e retrieve via API.
    Acções de estado (confirm, cancel, conclude) via endpoints dedicados.
    Não expõe create, update, destroy — evita que utilizadores manipulem transações directamente.
    """
    serializer_class = TransactionSerializer
    permission_classes = [IsAuthenticated, IsAdminOrBuyerOrSeller]

    def get_queryset(self):
        # As reservas expiradas são canceladas antes de as listar ou de agir
        # sobre elas (assim não depende de uma tarefa agendada).
        expire_stale_reservations()
        user = self.request.user
        role_filter = self.request.query_params.get('role')

        if role_filter == 'seller':
            # Apenas pedidos recebidos — onde o utilizador é vendedor
            return (
                Transaction.objects
                .filter(seller=user)
                .select_related('product', 'buyer', 'seller', 'unit')
            )
        elif role_filter == 'buyer':
            # Apenas pedidos feitos — onde o utilizador é comprador
            return (
                Transaction.objects
                .filter(buyer=user)
                .select_related('product', 'buyer', 'seller', 'unit')
            )

        # Sem filtro — retorna ambos (comportamento padrão)
        return (
            Transaction.objects
            .filter(Q(buyer=user) | Q(seller=user))
            .select_related('product', 'buyer', 'seller', 'unit')
        )

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        transaction = self.get_object()
        if transaction.seller != request.user:
            return Response({"detail": "Não tem permissão."}, status=403)
        
        if transaction.status != "RESERVED":
            return Response({"detail": "Só se pode confirmar uma reserva pendente."}, status=400)
        
        with db_transaction.atomic():
            transaction.status = 'AWAITING_PAYMENT'
            transaction.save(update_fields=['status'])
            # Criar ou reutilizar chat de negociação para esta reserva
            get_or_create_chat_for_reservation(transaction)

        return Response({"detail": "Reserva confirmada."}, status=200)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        transaction = self.get_object()

        is_seller = transaction.seller == request.user
        is_buyer = transaction.buyer == request.user

        # Vendedor pode cancelar em qualquer estado não finalizado
        FINAL_STATUSES = {'COMPLETED', 'CANCELLED'}
        if is_seller:
            can_cancel = transaction.status not in FINAL_STATUSES

        # Comprador só pode cancelar enquanto estiver RESERVED
        elif is_buyer:
            can_cancel = transaction.status == 'RESERVED'

        else:
            return Response(
                {"detail": "Não tem permissão."},
                status=403
            )

        if not can_cancel:
            return Response(
                {
                    "detail": (
                        "Só pode cancelar enquanto a reserva estiver pendente."
                        if is_buyer
                        else "Esta transação já não pode ser cancelada."
                    )
                },
                status=400
            )

        # Bloqueia a linha e volta a verificar o estado: antes, dois pedidos
        # de cancelar ao mesmo tempo devolviam o stock duas vezes.
        allowed = {'RESERVED'} if is_buyer else None
        updated = release_reservation(transaction.pk, allowed_from=allowed)
        if updated is None:
            return Response({"detail": "Esta transação já não pode ser cancelada."}, status=400)

        maybe_close_chat(updated)

        return Response({"detail": "Transação cancelada."}, status=200)

    @action(detail=True, methods=['post'])
    def conclude(self, request, pk=None):
        transaction = self.get_object()
        if transaction.seller != request.user:
            return Response({"detail": "Só o vendedor pode concluir a transação."}, status=403)

        # PAID também conclui: antes a transação paga ficava presa, apesar de a
        # notificação dizer "Pode agora concluir".
        if transaction.status not in ('AWAITING_PAYMENT', 'PAID'):
            return Response(
                {"detail": "Só se pode concluir uma reserva confirmada ou paga."},
                status=400
            )

        transaction.status = 'COMPLETED'
        transaction.save()
        maybe_close_chat(transaction)
        return Response({"detail": "Transação concluída."})
