from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from api.models.chat import ChatSession, ChatMessage
from api.serializers.chat import ChatSessionSerializer, ChatMessageSerializer, ChatSessionTitleSerializer
from api.throttles import chat_ai_rate_limit
from api.ia import diagnosis, gateway, weather
from api.serializers.marketplace import validate_image_file

DEFAULT_TITLE = "Nova conversa"
# Cada pergunta custa uma chamada à IA: limitar o tamanho evita abusos.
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

        q = diagnosis.quota(request.user, kind='text')
        if q['remaining'] == 0:
            return Response({"error": diagnosis.limit_message(q, kind='text'), "quota": q},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)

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
            # enviado à IA não leva a pergunta atual duas vezes.
            # Localização do telemóvel (só se a pessoa autorizou). Não é gravada:
            # serve só para a previsão do tempo desta pergunta.
            location = None
            if request.data.get("lat") not in (None, "") and request.data.get("lon") not in (None, ""):
                try:
                    location = weather.round_coords(request.data["lat"], request.data["lon"])
                except (TypeError, ValueError):
                    location = None
            result = gateway.answer_chat(request.user, session, user_message, location=location)
            if not result.ok:
                # Falha da IA: nada é gravado e não conta para o limite.
                return Response(
                    {"error": "Não foi possível obter resposta agora. Tente novamente daqui a pouco."},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            msg_user = ChatMessage.objects.create(
                session=session, message=user_message, is_bot=False, user=request.user
            )
            msg_bot = ChatMessage.objects.create(
                session=session, message=result.text, is_bot=True, user=session.user,
                **result.usage_fields(),
            )
            serializer = self.get_serializer([msg_user, msg_bot], many=True)
            return Response(serializer.data, status=status.HTTP_201_CREATED)


class ChatQuotaView(APIView):
    """GET /api/chat/quota/ -> {"text": limites das perguntas, "photo": limites
    das fotos}, no mesmo formato de /api/chat/diagnose/."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            "text": diagnosis.quota(request.user, kind='text'),
            "photo": diagnosis.quota(request.user),
        })


class PhotoDiagnosisView(APIView):
    """
    GET  /api/chat/diagnose/  -> limites {remaining, period:{limit,used,resets_at},
         day:{limit,used,resets_at}, available_at, unlimited, period_hours}
    POST /api/chat/diagnose/  -> multipart: image (obrigatória), note (opcional,
         até 500), session_id (opcional; sem ele cria uma conversa nova).
         Grava a foto e a resposta no Chat IA, para o agricultor poder
         continuar a conversa com perguntas de texto.
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        return Response(diagnosis.quota(request.user))

    @chat_ai_rate_limit
    def post(self, request):
        image = request.FILES.get('image')
        if not image:
            return Response({"error": "Envie uma foto."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_image_file(image)
        except ValidationError as e:
            detail = e.detail[0] if isinstance(e.detail, list) else e.detail
            return Response({"error": str(detail)}, status=status.HTTP_400_BAD_REQUEST)

        note = str(request.data.get('note') or '').strip()
        if len(note) > diagnosis.MAX_NOTE_LENGTH:
            return Response(
                {"error": f"A descrição não pode ter mais de {diagnosis.MAX_NOTE_LENGTH} caracteres."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        q = diagnosis.quota(request.user)
        if q['remaining'] == 0:
            return Response({"error": diagnosis.limit_message(q), "quota": q},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)

        session_id = request.data.get('session_id')
        if session_id:
            try:
                session = ChatSession.objects.get(id=session_id, user=request.user)
            except (ChatSession.DoesNotExist, ValueError):
                return Response({"error": "Conversa não encontrada."}, status=status.HTTP_404_NOT_FOUND)
        else:
            session = None

        try:
            data, stored, image_hash = diagnosis.prepare_image(image)
        except diagnosis.BadPhoto as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # A mesma foto outra vez (ex.: enviou duas vezes): mostra a resposta
        # que já tinha, sem nova chamada ao Gemini e sem contar para o limite.
        repeated = diagnosis.find_repeated(request.user, image_hash)
        if repeated:
            return Response({
                "messages": ChatMessageSerializer(list(repeated), many=True,
                                                  context={'request': request}).data,
                "repeated": True,
                "quota": q,
            }, status=status.HTTP_200_OK)

        result = gateway.diagnose(request.user, note, data, 'image/jpeg')
        if not result.ok:
            # Falha da IA: nada é gravado e não conta para o limite.
            return Response(
                {"error": "Não foi possível analisar a foto agora. Tente novamente daqui a pouco."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        title = " ".join(note.split()[:6]) if note else "Diagnóstico por foto"
        if session is None:
            session = ChatSession.objects.create(user=request.user, title=title)
        elif session.title == DEFAULT_TITLE:
            session.title = title
            session.save(update_fields=['title'])
        msg_user = ChatMessage.objects.create(
            session=session, message=note or "Diagnóstico por foto",
            is_bot=False, user=request.user, image=stored, image_hash=image_hash,
        )
        msg_bot = ChatMessage.objects.create(
            session=session, message=result.text, is_bot=True, user=request.user,
            **result.usage_fields(),
        )
        return Response({
            "messages": ChatMessageSerializer([msg_user, msg_bot], many=True,
                                              context={'request': request}).data,
            "quota": diagnosis.quota(request.user),
        }, status=status.HTTP_201_CREATED)
