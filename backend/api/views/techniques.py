from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from django.db.models import F
from api.models.techniques import Technique
from api.models.votes import TechniqueVote
from api.serializers.techniques import TechniqueSerializer
from api.permissions import IsTechniquesAuthenticated, IsNotSeller


class TechniqueViewSet(ModelViewSet):
    queryset = Technique.objects.all()
    serializer_class = TechniqueSerializer

    def get_permissions(self):
        return [IsNotSeller(), IsTechniquesAuthenticated()]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    @staticmethod
    def _is_admin(user):
        return getattr(user, 'role', '') == 'ADMIN' or user.is_staff

    def perform_update(self, serializer):
        # Só o autor edita a sua técnica (nem o admin edita o texto de outro).
        if serializer.instance.created_by_id != self.request.user.id:
            raise PermissionDenied("Só o autor pode editar esta técnica.")
        serializer.save()

    def perform_destroy(self, instance):
        # Antes devolvia um Response que o DRF ignorava: respondia 204 sem apagar.
        user = self.request.user
        if instance.created_by_id != user.id and not self._is_admin(user):
            raise PermissionDenied("Não tem permissão para apagar esta técnica.")
        instance.delete()


class TechniqueVoteView(APIView):
    permission_classes = [IsAuthenticated, IsNotSeller]

    def post(self, request, technique_id):
        vote = request.data.get('vote')

        if vote not in ['APPROVE', 'REJECT']:
            return Response({"error": "Invalid vote. Use 'APPROVE' or 'REJECT'."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            technique = Technique.objects.get(id=technique_id)
        except Technique.DoesNotExist:
            return Response({"error": "Technique not found."}, status=status.HTTP_404_NOT_FOUND)

        if TechniqueVote.objects.filter(user=request.user, technique=technique).exists():
            return Response({"error": "You have already voted on this technique."}, status=status.HTTP_400_BAD_REQUEST)

        TechniqueVote.objects.create(user=request.user, technique=technique, vote=vote)

        # Incremento atómico: com "+= 1" e save() votos simultâneos perdiam-se.
        field = 'approval_votes' if vote == 'APPROVE' else 'rejection_votes'
        Technique.objects.filter(pk=technique.pk).update(**{field: F(field) + 1})
        technique.refresh_from_db()
        technique.evaluate()

        return Response({"technique_status": technique.status}, status=status.HTTP_200_OK)
