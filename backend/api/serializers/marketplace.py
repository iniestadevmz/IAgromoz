from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.db.models import Avg
from api.models.marketplace import Product, ProductPhoto, ProductUnit, Rating, Transaction
from api.models.location import District
from .validators import clean_text, clean_positive_decimal

MAX_PRICE = 10_000_000          # MZN — limite de sanidade
MAX_STOCK = 1_000_000

User = get_user_model()

ALLOWED_IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/webp'}
MAX_IMAGE_SIZE_MB = 5


def validate_image_file(image):
    """
    Valida tamanho e o conteúdo real da imagem (JPG, PNG ou WebP).
    O content-type vem do cliente e pode mentir, por isso o ficheiro é aberto
    com o Pillow.
    """
    if image.size > MAX_IMAGE_SIZE_MB * 1024 * 1024:
        raise serializers.ValidationError(
            f"A imagem não pode exceder {MAX_IMAGE_SIZE_MB}MB."
        )
    if hasattr(image, 'content_type') and image.content_type not in ALLOWED_IMAGE_TYPES:
        raise serializers.ValidationError("Tipo de ficheiro não suportado. Use JPG, PNG ou WebP.")
    from PIL import Image, UnidentifiedImageError
    try:
        pos = image.tell() if hasattr(image, 'tell') else 0
        with Image.open(image) as img:
            fmt = img.format
            img.verify()
        image.seek(pos)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise serializers.ValidationError("O ficheiro não é uma imagem válida.")
    if fmt not in ('JPEG', 'PNG', 'WEBP'):
        raise serializers.ValidationError("Tipo de ficheiro não suportado. Use JPG, PNG ou WebP.")
    return image


class ProductPhotoSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductPhoto
        fields = ['id', 'image', 'order']

    def validate_image(self, value):
        return validate_image_file(value)


class ProductUnitSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()

    class Meta:
        model = ProductUnit
        fields = ['id', 'unit_type', 'custom_unit_name', 'name', 'multiplier', 'price', 'is_active']

    def get_name(self, obj):
        return obj.name

    def validate(self, data):
        unit_type = data.get('unit_type', getattr(self.instance, 'unit_type', 'UNIT'))
        custom = data.get('custom_unit_name', getattr(self.instance, 'custom_unit_name', None))
        if unit_type == 'OTHER' and not custom:
            raise serializers.ValidationError(
                {"custom_unit_name": "Este campo é obrigatório quando unit_type é OTHER."}
            )
        return data

    def validate_multiplier(self, value):
        if value <= 0:
            raise serializers.ValidationError("O multiplicador deve ser maior que zero.")
        return value

    def validate_price(self, value):
        return clean_positive_decimal(value, 'O preço', MAX_PRICE)


class ProductSerializer(serializers.ModelSerializer):
    seller = serializers.CharField(source='seller.get_public_name', read_only=True)
    seller_id=serializers.IntegerField(source='seller.id', read_only=True)
    average_rating = serializers.SerializerMethodField()
    total_ratings = serializers.SerializerMethodField()
    user_rated = serializers.SerializerMethodField()
    province = serializers.SerializerMethodField()
    district = serializers.PrimaryKeyRelatedField(
        queryset=District.objects.all(), allow_null=True, required=False
    )
    units = ProductUnitSerializer(many=True, read_only=True)
    photos = ProductPhotoSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            'id', 'seller', 'name', 'description', 'price', 'created_at',
            'category', 'subcategory', 'subcategory_description',
            'district', 'province',
            'stock_quantity', 'base_unit',
            'units', 'photos',
            'average_rating', 'total_ratings', 'user_rated','seller_id'
        ]
        read_only_fields = [
            'seller', 'created_at', 'average_rating', 'total_ratings',
            'user_rated', 'province', 'units', 'photos',
        ]

    def get_province(self, obj):
        if obj.district:
            return obj.district.province.name
        return None

    # Os valores anotados no queryset evitam consultas por produto;
    # sem anotação (ex.: depois de criar) calcula-se como antes.
    def get_average_rating(self, obj):
        if hasattr(obj, 'avg_rating'):
            avg = obj.avg_rating or 0
        else:
            avg = obj.ratings.aggregate(avg=Avg('score'))['avg'] or 0
        return round(avg, 1)

    def get_total_ratings(self, obj):
        n = getattr(obj, 'ratings_count', None)
        return n if n is not None else obj.ratings.count()

    def get_user_rated(self, obj):
        request = self.context.get('request')
        if not (request and request.user.is_authenticated):
            return False
        rated = getattr(obj, 'user_has_rated', None)
        return rated if rated is not None else obj.ratings.filter(user=request.user).exists()

    def validate_name(self, value):
        return clean_text(value, 'O nome do produto', min_len=2, max_len=200)

    def validate_description(self, value):
        return clean_text(value, 'A descrição', max_len=5000, required=False)

    def validate_price(self, value):
        return clean_positive_decimal(value, 'O preço', MAX_PRICE)

    def validate_stock_quantity(self, value):
        return clean_positive_decimal(value, 'O stock', MAX_STOCK, allow_zero=True)

    def validate(self, data):
        category = data.get('category') or (self.instance.category if self.instance else '')
        subcategory = data.get('subcategory') or (self.instance.subcategory if self.instance else '')
        subcategory_description = data.get('subcategory_description') or (self.instance.subcategory_description if self.instance else '')

        LIVESTOCK = ['POULTRY', 'EGGS', 'SWINE', 'FISH', 'CATTLE', 'GOATS', 'SHEEP', 'BEEKEEPING', 'OTHER']
        AGRICULTURE = ['CITRUS', 'TUBERS', 'FRUITS', 'CEREALS', 'LEGUMES', 'VEGETABLES', 'OTHER']

        if category == 'LIVESTOCK' and subcategory and subcategory not in LIVESTOCK:
            raise serializers.ValidationError(
                {"subcategory": f"Subcategoria inválida para Pecuária. Use uma de: {', '.join(LIVESTOCK)}"}
            )
        if category == 'AGRICULTURE' and subcategory and subcategory not in AGRICULTURE:
            raise serializers.ValidationError(
                {"subcategory": f"Subcategoria inválida para Agricultura. Use uma de: {', '.join(AGRICULTURE)}"}
            )
        if subcategory == 'OTHER' and not subcategory_description:
            raise serializers.ValidationError(
                {"subcategory_description": "Descreva a subcategoria quando escolhe Outro."}
            )
        return data


class TransactionSerializer(serializers.ModelSerializer):
    buyer_name = serializers.CharField(source='buyer.get_public_name', read_only=True)
    seller_name = serializers.CharField(source='seller.get_public_name', read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True)
    unit_name = serializers.CharField(source='unit.name', read_only=True, default=None)
    # IDs para o frontend ligar ao produto e abrir o chat sem pedidos extra.
    product_id = serializers.IntegerField(read_only=True)
    buyer_id = serializers.IntegerField(read_only=True)
    seller_id = serializers.IntegerField(read_only=True)
    chat_id = serializers.SerializerMethodField()

    class Meta:
        model = Transaction
        fields = [
            'id', 'buyer_name', 'seller_name', 'product_name',
            'unit_name', 'quantity', 'total_base_quantity',
            'amount', 'status', 'created_at',
            'product_id', 'buyer_id', 'seller_id', 'chat_id',
        ]
        read_only_fields = [
            'amount', 'status', 'created_at',
            'total_base_quantity', 'unit_name',
        ]

    def get_chat_id(self, obj):
        link = getattr(obj, 'chat_reservation', None) if hasattr(obj, 'chat_reservation') else None
        return link.chat_id if link else None
