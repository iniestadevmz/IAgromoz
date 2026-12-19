from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from api.models.chat import ChatSession, ChatMessage
from api.serializers.chat import ChatSessionSerializer, ChatMessageSerializer, ChatSessionTitleSerializer
from api.ia.service import processar_chat
from api.throttles import chat_ai_rate_limit

DEFAULT_TITLE = "Nova conversa"
# Cada pergunta custa uma chamada ao Gemini: limitar o tamanho evita abusos.
MAX_MESSAGE_LENGTH = 2000


class ChatSessionListCreateView(generics.ListCreateAPIView):
    serializer_class = ChatSessionSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.request.method == 'GET':
            return ChatSessionTitleSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        return ChatSession.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        session = ChatSession.objects.create(user=request.user, title=DEFAULT_TITLE)
        serializer = self.get_serializer(session)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ChatMessageListCreateView(generics.ListCreateAPIView):
    serializer_class = ChatMessageSerializer
    # Só com conta: antes um visitante usava o Gemini sem limite de custo.
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        session_id = self.request.query_params.get("session_id")
        if session_id and self.request.user.is_authenticated:
            return ChatMessage.objects.filter(
                session_id=session_id,
                session__user=self.request.user,
            ).order_by("timestamp")
        return ChatMessage.objects.none()

    def list(self, request, *args, **kwargs):
        session_id = request.query_params.get("session_id")
        if session_id:
            return super().list(request, *args, **kwargs)
        if request.user.is_authenticated:
            sessions = ChatSession.objects.filter(user=request.user)
            serializer = ChatSessionSerializer(sessions, many=True)
            return Response(serializer.data)
        return Response([], status=status.HTTP_200_OK)

    @chat_ai_rate_limit
    def create(self, request, *args, **kwargs):
        session_id = request.data.get("session_id")
        user_message = request.data.get("message")

        if not user_message or not str(user_message).strip():
            return Response({"error": "A mensagem não pode estar vazia."}, status=status.HTTP_400_BAD_REQUEST)

        user_message = str(user_message).strip()
        if len(user_message) > MAX_MESSAGE_LENGTH:
            return Response(
                {"error": f"A mensagem não pode ter mais de {MAX_MESSAGE_LENGTH} caracteres."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if request.user.is_authenticated:
            if not session_id:
                words = str(user_message).strip().split()[:6]
                session = ChatSession.objects.create(user=request.user, title=" ".join(words))
            else:
                try:
                    session = ChatSession.objects.get(id=session_id, user=request.user)
                except ChatSession.DoesNotExist:
                    return Response({"error": "Conversa não encontrada."}, status=status.HTTP_404_NOT_FOUND)

                if session.title == DEFAULT_TITLE:
                    words = str(user_message).strip().split()[:6]
                    session.title = " ".join(words)
                    session.save(update_fields=['title'])

            # A resposta é pedida antes de gravar a pergunta: assim o histórico
            # enviado ao Gemini não leva a pergunta atual duas vezes.
            bot_response = processar_chat(user_message, user=session.user, session=session)
            msg_user = ChatMessage.objects.create(
                session=session, message=user_message, is_bot=False, user=request.user
            )
            msg_bot = ChatMessage.objects.create(
                session=session, message=bot_response, is_bot=True, user=session.user
            )
            serializer = self.get_serializer([msg_user, msg_bot], many=True)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
