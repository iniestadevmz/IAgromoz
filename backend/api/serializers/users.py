from rest_framework import serializers
from api.models.users import User, SellerProfile, ProducerProfile, UpgradeRequest
from api.models.location import District
from .location import DistrictSerializer
from api.models.marketplace import average_seller_rating, total_seller_ratings
from .validators import (
    clean_text, clean_name, clean_phone, clean_address, clean_email, check_password_strength,
)


# ── NUIT ─────────────────────────────────────────────────────────────────────

NUIT_REQUIRED_TYPES = ('COMPANY', 'COOPERATIVE')


def clean_nuit(seller_type, nuit):
    """
    NUIT de 9 dígitos. Obrigatório para Empresa e Cooperativa (decisão de
    19/12/2026); opcional para Individual, mas se vier tem de ser válido.
    Devolve o NUIT sem espaços nem hífens.
    """
    value = ''.join(ch for ch in str(nuit or '') if ch not in ' -.')
    if not value:
        if seller_type in NUIT_REQUIRED_TYPES:
            raise serializers.ValidationError({'nuit': 'O NUIT é obrigatório para empresas e cooperativas.'})
        return ''
    if not (value.isdigit() and len(value) == 9):
        raise serializers.ValidationError({'nuit': 'O NUIT tem de ter 9 dígitos.'})
    return value


# ── Base user fields shared across registration serializers ──────────────────

class BaseRegisterSerializer(serializers.ModelSerializer):
    district_id = serializers.PrimaryKeyRelatedField(
        queryset=District.objects.all(), source='district', required=False, allow_null=True
    )
    password = serializers.CharField(write_only=True, required=True)
    first_name = serializers.CharField(required=True, allow_blank=False)
    last_name = serializers.CharField(required=True, allow_blank=False)
    # Produtor e Vendedor indicam onde estão; o Normal pode deixar em branco.
    district_required = False

    class Meta:
        model = User
        fields = ['email', 'password', 'first_name', 'last_name', 'district_id', 'gender']
        # A unicidade é verificada em validate_email, sem olhar a maiúsculas.
        extra_kwargs = {'email': {'validators': []}}

    def validate_email(self, value):
        return clean_email(value)

    def validate_first_name(self, value):
        return clean_name(value, 'O nome')

    def validate_last_name(self, value):
        return clean_name(value, 'O apelido')

    def validate(self, data):
        data = super().validate(data)
        if self.district_required and not data.get('district'):
            raise serializers.ValidationError({'district_id': 'Selecione o seu distrito.'})
        probe = User(email=data.get('email', ''), first_name=data.get('first_name', ''),
                     last_name=data.get('last_name', ''))
        try:
            check_password_strength(data.get('password', ''), user=probe)
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({'password': exc.detail})
        return data

    def _create_user(self, validated_data, role):
        password = validated_data.pop('password')
        validated_data['role'] = role
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


# ── Registration serializers (one per role) ───────────────────────────────────

class NormalRegisterSerializer(BaseRegisterSerializer):
    def create(self, validated_data):
        return self._create_user(validated_data, role='NORMAL')


class ProducerRegisterSerializer(BaseRegisterSerializer):
    contact = serializers.CharField(write_only=True)
    farm_address = serializers.CharField(write_only=True)
    district_required = True

    class Meta(BaseRegisterSerializer.Meta):
        fields = BaseRegisterSerializer.Meta.fields + ['contact', 'farm_address']

    def validate_contact(self, value):
        return clean_phone(value)

    def validate_farm_address(self, value):
        return clean_address(value, 'O endereço da exploração')

    def create(self, validated_data):
        contact = validated_data.pop('contact')
        farm_address = validated_data.pop('farm_address')
        user = self._create_user(validated_data, role='PRODUCER')
        ProducerProfile.objects.create(user=user, contact=contact, farm_address=farm_address)
        return user


class SellerRegisterSerializer(BaseRegisterSerializer):
    seller_type = serializers.ChoiceField(choices=SellerProfile.SELLER_TYPE_CHOICES, write_only=True)
    store_name = serializers.CharField(write_only=True)
    nuit = serializers.CharField(write_only=True, required=False, allow_blank=True)
    contact = serializers.CharField(write_only=True)
    store_address = serializers.CharField(write_only=True)

    class Meta(BaseRegisterSerializer.Meta):
        fields = BaseRegisterSerializer.Meta.fields + [
            'seller_type', 'store_name', 'nuit', 'contact', 'store_address'
        ]

    district_required = True

    def validate_contact(self, value):
        return clean_phone(value)

    def validate_store_name(self, value):
        return clean_text(value, 'O nome da loja', min_len=2, max_len=200)

    def validate_store_address(self, value):
        return clean_address(value, 'O endereço da loja')

    def validate(self, data):
        data = super().validate(data)
        data['nuit'] = clean_nuit(data.get('seller_type'), data.get('nuit'))
        return data

    def create(self, validated_data):
        profile_data = {
            'seller_type': validated_data.pop('seller_type'),
            'store_name': validated_data.pop('store_name'),
            'nuit': validated_data.pop('nuit', ''),
            'contact': validated_data.pop('contact'),
            'store_address': validated_data.pop('store_address'),
        }
        user = self._create_user(validated_data, role='SELLER')
        SellerProfile.objects.create(user=user, **profile_data)
        return user


# ── Profile view/update serializers ──────────────────────────────────────────

class UserSerializer(serializers.ModelSerializer):
    district = DistrictSerializer(read_only=True)
    district_id = serializers.PrimaryKeyRelatedField(
        queryset=District.objects.all(), source='district', write_only=True, required=False
    )
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    total_ratings = serializers.SerializerMethodField()
    average_rating = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'email', 'first_name', 'last_name', 'district', 'district_id',
                  'role', 'can_sell', 'gender', 'full_name', 'profile_photo',
                  'total_ratings', 'average_rating', 'phone']
        # O email não muda por aqui (sem verificação, abriria a troca de conta).
        read_only_fields = ['id', 'role', 'can_sell', 'email']

    def validate_first_name(self, value):
        return clean_name(value, 'O nome')

    def validate_last_name(self, value):
        return clean_name(value, 'O apelido')

    def validate_phone(self, value):
        return clean_phone(value, required=False) or None

    def get_total_ratings(self, obj):
        return total_seller_ratings(obj) if obj.can_sell else None

    def get_average_rating(self, obj):
        return average_seller_rating(obj) if obj.can_sell else None


from rest_framework import serializers

class PublicProfileSerializer(serializers.Serializer):
    user = serializers.SerializerMethodField()
    producer_profile = serializers.SerializerMethodField()
    seller_profile = serializers.SerializerMethodField()
    profile_photo = serializers.SerializerMethodField()

    def get_profile_photo(self, obj):
        if obj.profile_photo and hasattr(obj.profile_photo, 'url'):
            return obj.profile_photo.url
        return None

    def get_user(self, obj):
        return {
            "id": obj.id,
            "full_name": obj.get_public_name(),
            "first_name": obj.first_name,
            "last_name": obj.last_name,
            # "profile_photo": self.get_profile_photo(obj),
            "district": obj.district.name if obj.district else None,
            "role": obj.role,
        }

    def get_producer_profile(self, obj):
        if obj.role == 'PRODUCER' and hasattr(obj, 'producer_profile'):
            contact = obj.producer_profile.contact
            masked = ('***' + contact[-3:]) if contact and len(contact) > 3 else '***'
            return {
                "contact": masked,
                "farm_address": obj.producer_profile.farm_address,
            }
        return None

    def get_seller_profile(self, obj):
        if obj.role == 'SELLER' and hasattr(obj, 'seller_profile'):
            contact = obj.seller_profile.contact
            masked = ('***' + contact[-3:]) if contact and len(contact) > 3 else '***'
            return {
                "store_name": obj.seller_profile.store_name,
                "seller_type": obj.seller_profile.seller_type,
                "store_address": obj.seller_profile.store_address,
                "contact": masked,
            }
        return None

class SellerProfileSerializer(serializers.ModelSerializer):
    nuit = serializers.SerializerMethodField()
    contact = serializers.SerializerMethodField()

    class Meta:
        model = SellerProfile
        fields = ['id', 'seller_type', 'store_name', 'nuit', 'contact', 'store_address']

    def validate_store_name(self, value):
        return clean_text(value, 'O nome da loja', min_len=2, max_len=200)

    def validate_store_address(self, value):
        return clean_address(value, 'O endereço da loja')

    def to_internal_value(self, data):
        # contact e nuit são mascarados ao ler (SerializerMethodField), por isso
        # antes eram ignorados ao gravar: o vendedor nunca os conseguia mudar.
        ret = super().to_internal_value(data)
        errors = {}
        if 'contact' in data:
            try:
                ret['contact'] = clean_phone(data.get('contact'))
            except serializers.ValidationError as exc:
                errors['contact'] = exc.detail
        if 'nuit' in data:
            seller_type = ret.get('seller_type') or getattr(self.instance, 'seller_type', None)
            try:
                ret['nuit'] = clean_nuit(seller_type, data.get('nuit'))
            except serializers.ValidationError as exc:
                errors.update(exc.detail)
        if errors:
            raise serializers.ValidationError(errors)
        return ret

    def _is_owner_or_admin(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        return (
            request.user == obj.user
            or getattr(request.user, 'role', '') == 'ADMIN'
            or request.user.is_staff
        )

    def get_nuit(self, obj):
        if self._is_owner_or_admin(obj):
            return obj.nuit
        # Mascarar: mostra apenas os últimos 3 dígitos
        if obj.nuit and len(obj.nuit) > 3:
            return '***' + obj.nuit[-3:]
        return '***' if obj.nuit else None

    def get_contact(self, obj):
        if self._is_owner_or_admin(obj):
            return obj.contact
        # Mascarar contacto: mostra apenas os últimos 3 dígitos
        if obj.contact and len(obj.contact) > 3:
            return '***' + obj.contact[-3:]
        return '***' if obj.contact else None


class ProducerProfileSerializer(serializers.ModelSerializer):
    contact = serializers.SerializerMethodField()

    class Meta:
        model = ProducerProfile
        fields = ['id', 'contact', 'farm_address']

    def validate_farm_address(self, value):
        return clean_address(value, 'O endereço da exploração')

    def to_internal_value(self, data):
        # contact é mascarado ao ler; sem isto a edição era ignorada.
        ret = super().to_internal_value(data)
        if 'contact' in data:
            try:
                ret['contact'] = clean_phone(data.get('contact'))
            except serializers.ValidationError as exc:
                raise serializers.ValidationError({'contact': exc.detail})
        return ret

    def _is_owner_or_admin(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        return (
            request.user == obj.user
            or getattr(request.user, 'role', '') == 'ADMIN'
            or request.user.is_staff
        )

    def get_contact(self, obj):
        if self._is_owner_or_admin(obj):
            return obj.contact
        if obj.contact and len(obj.contact) > 3:
            return '***' + obj.contact[-3:]
        return '***' if obj.contact else None


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True)
    new_password = serializers.CharField(required=True)

    def validate_old_password(self, value):
        if not self.context['request'].user.check_password(value):
            raise serializers.ValidationError("A palavra-passe atual está errada.")
        return value

    def validate_new_password(self, value):
        return check_password_strength(value, user=self.context['request'].user)


class UpgradeRequestSerializer(serializers.ModelSerializer):
    # O admin precisa de saber de quem é o pedido para o aprovar
    # (POST /users/{user_id}/approve-upgrade/).
    user_id = serializers.IntegerField(source='user.id', read_only=True)
    user_name = serializers.SerializerMethodField()
    user_email = serializers.EmailField(source='user.email', read_only=True)

    class Meta:
        model = UpgradeRequest
        fields = ['id', 'user_id', 'user_name', 'user_email', 'contact', 'farm_address',
                  'status', 'created_at', 'reviewed_at']
        read_only_fields = ['id', 'status', 'created_at', 'reviewed_at']

    def get_user_name(self, obj):
        return obj.user.get_public_name()


class UpgradeRoleSerializer(serializers.Serializer):
    """Serializer para upgrade automático de role (NORMAL → PRODUCER ou SELLER)."""
    role = serializers.ChoiceField(choices=['PRODUCER', 'SELLER'])

    # Campos para PRODUCER
    contact = serializers.CharField(required=False, allow_blank=False)
    farm_address = serializers.CharField(required=False, allow_blank=False)

    # Campos para SELLER
    seller_type = serializers.ChoiceField(
        choices=SellerProfile.SELLER_TYPE_CHOICES, required=False
    )
    store_name = serializers.CharField(required=False, allow_blank=False)
    nuit = serializers.CharField(required=False, allow_blank=True, default='')
    store_address = serializers.CharField(required=False, allow_blank=False)

    def validate(self, data):
        role = data.get('role')

        def check(field, fn):
            try:
                data[field] = fn(data.get(field))
            except serializers.ValidationError as exc:
                raise serializers.ValidationError({field: exc.detail})

        if role == 'PRODUCER':
            if not data.get('contact'):
                raise serializers.ValidationError({'contact': 'Obrigatório para Produtor.'})
            if not data.get('farm_address'):
                raise serializers.ValidationError({'farm_address': 'Obrigatório para Produtor.'})
            check('contact', clean_phone)
            check('farm_address', lambda v: clean_address(v, 'O endereço da exploração'))
        elif role == 'SELLER':
            if not data.get('seller_type'):
                raise serializers.ValidationError({'seller_type': 'Obrigatório para Vendedor.'})
            if not data.get('store_name'):
                raise serializers.ValidationError({'store_name': 'Obrigatório para Vendedor.'})
            if not data.get('contact'):
                raise serializers.ValidationError({'contact': 'Obrigatório para Vendedor.'})
            if not data.get('store_address'):
                raise serializers.ValidationError({'store_address': 'Obrigatório para Vendedor.'})
            check('contact', clean_phone)
            check('store_name', lambda v: clean_text(v, 'O nome da loja', min_len=2, max_len=200))
            check('store_address', lambda v: clean_address(v, 'O endereço da loja'))
            data['nuit'] = clean_nuit(data.get('seller_type'), data.get('nuit'))
        return data
