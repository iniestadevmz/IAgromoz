from rest_framework.viewsets import GenericViewSet
from rest_framework import mixins
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework import status
from rest_framework_simplejwt.tokens import RefreshToken

from api.models.users import User, SellerProfile, ProducerProfile, UpgradeRequest
from api.serializers.users import (
    UserSerializer,
    NormalRegisterSerializer,
    ProducerRegisterSerializer,
    SellerRegisterSerializer,
    SellerProfileSerializer,
    ProducerProfileSerializer,
    ChangePasswordSerializer,
    UpgradeRequestSerializer,
    UpgradeRoleSerializer,
    PublicProfileSerializer,
)


class UserViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, GenericViewSet):
    """
    Central user viewset. All registration and profile management lives here.

    Registration (public):
      POST /users/register/normal/
      POST /users/register/producer/
      POST /users/register/seller/

    Profile (authenticated):
      GET  /users/me/
      PUT  /users/me/update/
      GET  /users/me/producer-profile/
      PUT  /users/me/producer-profile/update/
      GET  /users/me/seller-profile/
      PUT  /users/me/seller-profile/update/

    Other:
      POST /users/change-password/
      POST /users/upgrade-to-producer/
      POST /users/logout/
    """
    # Sem list/create/destroy: listar, criar e apagar contas era possível a
    # qualquer utilizador autenticado. A gestão de contas é feita em
    # /admin-dashboard/users/ e o registo nas ações register_*.
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def retrieve(self, request, *args, **kwargs):
        """O próprio vê tudo; os outros só veem nome, foto e papel (sem email)."""
        target = self.get_object()
        if target == request.user:
            return Response(UserSerializer(target).data)
        photo = target.profile_photo.url if getattr(target, 'profile_photo', None) and hasattr(target.profile_photo, 'url') else None
        return Response({
            "id": target.id,
            "first_name": target.first_name,
            "last_name": target.last_name,
            "full_name": target.get_public_name(),
            "profile_photo": photo,
            "role": target.role,
        })

    def get_permissions(self):
        public_actions = ['register_normal', 'register_producer', 'register_seller']
        if self.action in public_actions:
            return [AllowAny()]
        return [IsAuthenticated()]

    def update(self, request, *args, **kwargs):
        """Only the user themselves can update their own account. Admins cannot."""
        target = self.get_object()
        if target != request.user:
            return Response(
                {"detail": "Não pode editar a conta de outra pessoa."},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        target = self.get_object()
        if target != request.user:
            return Response(
                {"detail": "Não pode editar a conta de outra pessoa."},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().partial_update(request, *args, **kwargs)

    # ── Registration ──────────────────────────────────────────────────────────

    @action(detail=False, methods=['post'], url_path='register/normal', permission_classes=[AllowAny])
    def register_normal(self, request):
        serializer = NormalRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='register/producer', permission_classes=[AllowAny])
    def register_producer(self, request):
        serializer = ProducerRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='register/seller', permission_classes=[AllowAny])
    def register_seller(self, request):
        serializer = SellerRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)

    # ── My profile ────────────────────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='me')
    def me(self, request):
        return Response(UserSerializer(request.user).data)

    @action(detail=False, methods=['put', 'patch'], url_path='me/update')
    def me_update(self, request):
        serializer = UserSerializer(
            request.user, data=request.data,
            partial=request.method == 'PATCH'
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    # ── Producer profile ──────────────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='me/producer-profile')
    def producer_profile(self, request):
        if request.user.role != 'PRODUCER':
            return Response({"detail": "Só os produtores têm perfil de produtor."}, status=403)
        try:
            profile = request.user.producer_profile
        except ProducerProfile.DoesNotExist:
            return Response({"detail": "Perfil não encontrado."}, status=404)
        return Response(ProducerProfileSerializer(profile, context={'request': request}).data)

    @action(detail=False, methods=['put', 'patch'], url_path='me/producer-profile/update')
    def producer_profile_update(self, request):
        if request.user.role != 'PRODUCER':
            return Response({"detail": "Só os produtores podem alterar o perfil de produtor."}, status=403)
        try:
            profile = request.user.producer_profile
        except ProducerProfile.DoesNotExist:
            return Response({"detail": "Perfil não encontrado."}, status=404)
        serializer = ProducerProfileSerializer(
            profile, data=request.data, partial=request.method == 'PATCH',
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    # ── Seller profile ────────────────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='me/seller-profile')
    def seller_profile(self, request):
        if request.user.role != 'SELLER':
            return Response({"detail": "Só os vendedores têm perfil de vendedor."}, status=403)
        try:
            profile = request.user.seller_profile
        except SellerProfile.DoesNotExist:
            return Response({"detail": "Perfil não encontrado."}, status=404)
        return Response(SellerProfileSerializer(profile, context={'request': request}).data)

    @action(detail=False, methods=['put', 'patch'], url_path='me/seller-profile/update')
    def seller_profile_update(self, request):
        if request.user.role != 'SELLER':
            return Response({"detail": "Só os vendedores podem alterar o perfil de vendedor."}, status=403)
        try:
            profile = request.user.seller_profile
        except SellerProfile.DoesNotExist:
            return Response({"detail": "Perfil não encontrado."}, status=404)
        serializer = SellerProfileSerializer(
            profile, data=request.data, partial=request.method == 'PATCH',
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    
    #── Full Profile───────────────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='me/full-profile')
    def full_profile(self, request):
        user = request.user

    
        user_data = UserSerializer(user).data

    
        producer_data = None
        seller_data = None

        # Producer profile
        if user.role == 'PRODUCER':
            try:
                producer_data = ProducerProfileSerializer(user.producer_profile, context={'request': request}).data
            except ProducerProfile.DoesNotExist:
                producer_data = None

        # Seller profile
        if user.role == 'SELLER':
            try:
                seller_data = SellerProfileSerializer(user.seller_profile, context={'request': request}).data
            except SellerProfile.DoesNotExist:
                seller_data = None

        return Response({
            "user": user_data,
            "producer_profile": producer_data,
            "seller_profile": seller_data
        })

    #Show profile

    @action(detail=True, methods=['get'], url_path='public-profile', permission_classes=[AllowAny])
    def public_profile(self, request, pk=None):
        user = self.get_object()
        serializer = PublicProfileSerializer(user)
        return Response(serializer.data)

    # ── Upgrade automático de role (NORMAL → PRODUCER ou SELLER) ─────────────

    @action(detail=False, methods=['post'], url_path='upgrade-role')
    def upgrade_role(self, request):
        """
        POST /api/users/upgrade-role/
        Muda o role do utilizador autenticado de NORMAL para PRODUCER ou SELLER.
        A mudança é imediata — sem aprovação do admin.

        Para PRODUCER: { "role": "PRODUCER", "contact": "...", "farm_address": "..." }
        Para SELLER:   { "role": "SELLER", "seller_type": "...", "store_name": "...",
                         "contact": "...", "store_address": "...", "nuit": "..." }
        """
        user = request.user

        if user.role != 'NORMAL':
            return Response(
                {"detail": f"Apenas utilizadores NORMAL podem fazer upgrade. O seu role actual é {user.role}."},
                status=400
            )

        serializer = UpgradeRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        new_role = data['role']

        from django.db import transaction as db_transaction
        with db_transaction.atomic():
            user.role = new_role
            user.save()
            # Um pedido antigo à espera do admin deixa de fazer sentido: fecha-o
            # aqui (com .update(), sem disparar a notificação de aprovação).
            from django.utils import timezone
            UpgradeRequest.objects.filter(user=user, status='PENDING').update(
                status='APPROVED', reviewed_at=timezone.now())

            if new_role == 'PRODUCER':
                ProducerProfile.objects.update_or_create(
                    user=user,
                    defaults={
                        'contact': data['contact'],
                        'farm_address': data['farm_address'],
                    }
                )
            elif new_role == 'SELLER':
                SellerProfile.objects.update_or_create(
                    user=user,
                    defaults={
                        'seller_type': data['seller_type'],
                        'store_name': data['store_name'],
                        'nuit': data.get('nuit', ''),
                        'contact': data['contact'],
                        'store_address': data['store_address'],
                    }
                )

        return Response({
            "detail": f"Role actualizado para {new_role} com sucesso.",
            "role": new_role,
            "can_sell": user.can_sell,
        }, status=200)

    # ── Upgrade NORMAL → PRODUCER (legado — mantido para compatibilidade) ────

    @action(detail=False, methods=['post'], url_path='upgrade-to-producer')
    def upgrade_to_producer(self, request):
        """
        NORMAL user submits an upgrade request.
        Creates an UpgradeRequest with status=PENDING and notifies all admins.
        The role is NOT changed yet — admin must approve first.
        """
        if request.user.role != 'NORMAL':
            return Response({"detail": "Só utilizadores normais podem pedir a mudança."}, status=400)

        if hasattr(request.user, 'upgrade_request'):
            existing = request.user.upgrade_request
            if existing.status == 'PENDING':
                return Response({"detail": "Já tem um pedido pendente."}, status=400)
            if existing.status == 'APPROVED':
                return Response({"detail": "O seu pedido já foi aprovado."}, status=400)
            # If REJECTED, allow re-submission by deleting old request
            existing.delete()

        serializer = UpgradeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(user=request.user)
        # Signal fires automatically and notifies all admins

        return Response(
            {"detail": "Pedido enviado. Aguarde a aprovação do administrador."},
            status=status.HTTP_201_CREATED
        )

    @action(detail=False, methods=['get'], url_path='upgrade-to-producer/status')
    def upgrade_request_status(self, request):
        """Check the status of the current user's upgrade request."""
        try:
            req = request.user.upgrade_request
        except UpgradeRequest.DoesNotExist:
            return Response({"detail": "Não há nenhum pedido."}, status=404)
        return Response(UpgradeRequestSerializer(req).data)

    @action(detail=True, methods=['post'], url_path='approve-upgrade')
    def approve_upgrade(self, request, pk=None):
        """
        Admin approves or rejects an upgrade request.
        POST /users/{user_id}/approve-upgrade/
        Body: {"decision": "APPROVED"} or {"decision": "REJECTED"}
        """
        from api.permissions import IsAdmin
        if not IsAdmin().has_permission(request, self):
            return Response({"detail": "Só os administradores podem aprovar pedidos."}, status=403)

        target_user = self.get_object()
        try:
            upgrade_req = target_user.upgrade_request
        except UpgradeRequest.DoesNotExist:
            return Response({"detail": "Este utilizador não tem nenhum pedido."}, status=404)

        if upgrade_req.status != 'PENDING':
            return Response({"detail": f"O pedido já foi {upgrade_req.get_status_display().lower()}."}, status=400)

        decision = request.data.get('decision')
        if decision not in ['APPROVED', 'REJECTED']:
            return Response({"detail": "Use 'APPROVED' ou 'REJECTED'."}, status=400)

        from django.utils import timezone
        upgrade_req.status = decision
        upgrade_req.reviewed_at = timezone.now()
        upgrade_req.save()  # signal fires here and notifies the user

        if decision == 'APPROVED':
            target_user.role = 'PRODUCER'
            target_user.save()
            ProducerProfile.objects.get_or_create(
                user=target_user,
                defaults={
                    'contact': upgrade_req.contact,
                    'farm_address': upgrade_req.farm_address,
                }
            )

        return Response({"detail": "Pedido aprovado." if decision == 'APPROVED' else "Pedido recusado."})


    # ── Complete profile (Google users) ──────────────────────────────────────

    @action(detail=False, methods=['patch'], url_path='me/complete-profile')
    def complete_profile(self, request):
        """
        PATCH /api/users/me/complete-profile/
        Permite ao utilizador Google completar o perfil após o primeiro login.
        Não permite alterar: email, google_id, provider, email_verified.
        """
        from api.authentication.services.profile_completion import ProfileCompletionService

        READONLY_FIELDS = {'email', 'google_id', 'provider', 'email_verified'}
        data = {k: v for k, v in request.data.items() if k not in READONLY_FIELDS}

        serializer = UserSerializer(request.user, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        completion = ProfileCompletionService.check(request.user)

        return Response({
            'user': serializer.data,
            'profile_completed': completion['profile_completed'],
            'missing_fields': completion['missing_fields'],
            'required_profile': completion['required_profile'],
        })

    # ── Change password ───────────────────────────────────────────────────────

    @action(detail=False, methods=['post'], url_path='change-password')
    def change_password(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data['new_password'])
        request.user.save()
        # Sessões antigas (outros aparelhos) deixam de valer; este aparelho
        # recebe tokens novos para não ter de entrar outra vez.
        from api.authentication.services.google_auth import _revoke_sessions
        _revoke_sessions(request.user)
        refresh = RefreshToken.for_user(request.user)
        return Response({
            "detail": "Palavra-passe alterada com sucesso.",
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        })

    # ── Logout ────────────────────────────────────────────────────────────────

    @action(detail=False, methods=['post'], url_path='logout')
    def logout(self, request):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response({"detail": "Falta o refresh token."}, status=400)
        try:
            RefreshToken(refresh_token).blacklist()
            try:
                from api.services.audit_logger import log_action
                from api.models.audit import AuditLog
                log_action(
                    user=request.user,
                    action=AuditLog.Action.LOGOUT,
                    resource="Auth",
                    resource_id=str(request.user.pk),
                    status=AuditLog.Status.SUCCESS,
                    detail=f"User '{request.user.email}' logged out.",
                    request=request,
                )
            except Exception:
                pass
            return Response({"detail": "Sessão terminada."})
        except Exception:
            return Response({"detail": "Token inválido ou expirado."}, status=400)
