from django.db import models
from django.conf import settings

User = settings.AUTH_USER_MODEL


class ChatSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    title = models.CharField(max_length=200, default="Nova conversa")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.title} ({self.user})"


class ChatMessage(models.Model):
    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name='messages')
    message = models.TextField()
    is_bot = models.BooleanField(default=False)
    timestamp = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    # Foto enviada para diagnóstico (só nas mensagens do utilizador).
    image = models.ImageField(upload_to='iagromoz/diagnoses/', null=True, blank=True)
    # sha256 da foto reduzida: a mesma foto enviada outra vez não volta ao Gemini
    image_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    # Só nas respostas da IA: quem respondeu e quantos tokens gastou, para o
    # painel de administração mostrar o custo por dia e por perfil.
    provider = models.CharField(max_length=20, blank=True, default='')
    model = models.CharField(max_length=60, blank=True, default='')
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    cache_write_tokens = models.PositiveIntegerField(default=0)

    def __str__(self):
        author = "Bot" if self.is_bot else (self.user or self.session.user)
        return f"{author}: {self.message[:50]}"
