"""Configuração comum do pytest (o CI corre `pytest`)."""
import pytest


@pytest.fixture(autouse=True)
def _clear_cache():
    # Os limites de pedidos (login, Chat IA) vivem na cache: sem limpar, um
    # teste herdava as tentativas do anterior e o resultado dependia da ordem.
    from django.core.cache import cache
    cache.clear()
    yield
