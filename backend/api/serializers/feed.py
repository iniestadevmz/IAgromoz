from rest_framework import serializers
from api.models.feed import Post, PostPhoto, PostProduct, Comment
from api.models.location import District

# Uma só validação de imagens para o feed e o mercado (verifica o conteúdo real).
from api.serializers.marketplace import validate_image_file  # noqa: E402
from .validators import clean_text


class PostPhotoSerializer(serializers.ModelSerializer):
    class Meta:
        model = PostPhoto
        fields = ['id', 'image', 'order']

    def validate_image(self, value):
        return validate_image_file(value)


class PostProductSerializer(serializers.ModelSerializer):
    product_id = serializers.IntegerField(source='product.id', read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_price = serializers.DecimalField(
        source='product.price', max_digits=10, decimal_places=2, read_only=True
    )
    product_district = serializers.SerializerMethodField()
    product_province = serializers.SerializerMethodField()

    class Meta:
        model = PostProduct
        fields = ['id', 'product_id', 'product_name', 'product_price',
                  'product_district', 'product_province', 'label']

    def get_product_district(self, obj):
        return obj.product.district.name if obj.product.district else None

    def get_product_province(self, obj):
        if obj.product.district:
            return obj.product.district.province.name
        return None


def build_comment_tree(comments):
    tree = []
    lookup = {}
    for c in comments:
        c.replies_list = []
        lookup[c.id] = c
    for c in comments:
        if c.parent_id:
            parent = lookup.get(c.parent_id)
            if parent:
                parent.replies_list.append(c)
        else:
            tree.append(c)
    return tree


class CommentSerializer(serializers.ModelSerializer):
    replies = serializers.SerializerMethodField()
    full_name = serializers.CharField(source='author.get_public_name', read_only=True)

    class Meta:
        model = Comment
        fields = ['id', 'post', 'author', 'message', 'parent', 'created_at', 'updated_at', 'replies', 'full_name']
        read_only_fields = ['author']

    def get_replies(self, obj):
        return CommentSerializer(getattr(obj, 'replies_list', []), many=True, context=self.context).data

    def validate_message(self, value):
        return clean_text(value, 'O comentário', max_len=1000)

    def validate(self, data):
        # Uma resposta tem de pertencer à mesma publicação que o comentário pai.
        parent = data.get('parent')
        post = data.get('post') or getattr(self.instance, 'post', None)
        if parent and post and parent.post_id != post.id:
            raise serializers.ValidationError({'parent': 'O comentário respondido é de outra publicação.'})
        return data

    def create(self, validated_data):
        validated_data['author'] = self.context['request'].user
        return super().create(validated_data)


class PostSerializer(serializers.ModelSerializer):
    comments = serializers.SerializerMethodField(read_only=True)
    full_name = serializers.CharField(source='author.get_public_name', read_only=True)
    total_likes = serializers.SerializerMethodField()
    liked = serializers.SerializerMethodField()
    photos = PostPhotoSerializer(many=True, read_only=True)
    district = serializers.PrimaryKeyRelatedField(
        queryset=District.objects.all(), allow_null=True, required=False
    )
    province = serializers.SerializerMethodField()
    district_name = serializers.SerializerMethodField()
    linked_products = serializers.SerializerMethodField()
    comments_count = serializers.SerializerMethodField()

    class Meta:
        model = Post
        fields = [
            'id', 'title', 'content', 'photos', 'author', 'full_name',
            'created_at', 'updated_at', 'category',
            'district', 'district_name', 'province',
            'linked_products',
            'comments', 'comments_count', 'total_likes', 'liked',
        ]
        read_only_fields = ['author', 'photos', 'province', 'district_name', 'linked_products']

    def validate_title(self, value):
        return clean_text(value, 'O título', min_len=3, max_len=200)

    def validate_content(self, value):
        return clean_text(value, 'O texto', max_len=5000, required=False) or value

    def get_province(self, obj):
        if obj.district:
            return obj.district.province.name
        return None

    def get_district_name(self, obj):
        return obj.district.name if obj.district else None

    # Os valores anotados no queryset evitam uma consulta por publicação;
    # sem anotação (ex.: depois de criar) conta-se como antes.
    def get_comments_count(self, obj):
        n = getattr(obj, 'comments_count', None)
        return n if n is not None else obj.comments.count()

    def get_total_likes(self, obj):
        n = getattr(obj, 'likes_count', None)
        return n if n is not None else obj.likes.count()

    def get_liked(self, obj):
        request = self.context.get('request')
        if not (request and request.user.is_authenticated):
            return False
        liked = getattr(obj, 'user_liked', None)
        return liked if liked is not None else obj.likes.filter(id=request.user.id).exists()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Retirar o campo (e não só a chave no fim) evita calcular os comentários.
        if not self.context.get('include_comments', True):
            self.fields.pop('comments', None)

    def get_comments(self, obj):
        all_comments = obj.comments.select_related('author').all().order_by('created_at')
        tree = build_comment_tree(list(all_comments))
        return CommentSerializer(tree, many=True, context=self.context).data

    def get_linked_products(self, obj):
        # .all() usa o prefetch do queryset; um select_related aqui fazia uma
        # consulta nova por publicação.
        return PostProductSerializer(obj.post_products.all(), many=True).data

    def create(self, validated_data):
        validated_data['author'] = self.context['request'].user
        return super().create(validated_data)
