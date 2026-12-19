from rest_framework.pagination import PageNumberPagination


class AdminPagination(PageNumberPagination):
    """Listas do admin: 25 por página, ?page_size= até 100."""
    page_size = 25
    page_size_query_param = 'page_size'
    max_page_size = 100


def paginated(request, view, queryset, serializer_class, **serializer_kwargs):
    """Pagina um queryset numa APIView/ViewSet simples e devolve a Response
    no formato habitual do DRF: {count, next, previous, results}."""
    paginator = AdminPagination()
    page = paginator.paginate_queryset(queryset, request, view=view)
    data = serializer_class(page, many=True, **serializer_kwargs).data
    return paginator.get_paginated_response(data)
