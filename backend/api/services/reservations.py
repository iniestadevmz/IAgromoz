"""
Regras das reservas do mercado (P1 da análise de 19/12/2026).

- Uma reserva que fica RESERVED mais de RESERVATION_TTL_HOURS sem o vendedor
  confirmar é cancelada e o stock volta ao produto. Antes as reservas nunca
  expiravam e um comprador podia prender todo o stock.
- Cada comprador tem um limite de reservas pendentes, por produto e no total.
"""
from datetime import timedelta

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import F
from django.utils import timezone

from api.models.marketplace import Product, Transaction


def ttl():
    return timedelta(hours=getattr(settings, 'RESERVATION_TTL_HOURS', 48))


def release_reservation(txn_id, new_status='CANCELLED', allowed_from=None):
    """
    Cancela uma transação e devolve o stock, uma só vez mesmo com pedidos em
    simultâneo (a linha fica bloqueada e o estado é verificado outra vez).
    Devolve a transação atualizada, ou None se o estado já não o permitia.
    """
    with db_transaction.atomic():
        txn = Transaction.objects.select_for_update().get(pk=txn_id)
        if txn.status in ('COMPLETED', 'CANCELLED'):
            return None
        if allowed_from is not None and txn.status not in allowed_from:
            return None
        if txn.total_base_quantity:
            Product.objects.filter(pk=txn.product_id).update(
                stock_quantity=F('stock_quantity') + txn.total_base_quantity
            )
        txn.status = new_status
        txn.save(update_fields=['status', 'updated_at'])
    return txn


def expire_stale_reservations(now=None):
    """Cancela as reservas RESERVED mais antigas que o prazo. Devolve quantas."""
    from api.services.marketplace_chat_service import maybe_close_chat

    cutoff = (now or timezone.now()) - ttl()
    stale_ids = list(
        Transaction.objects.filter(status='RESERVED', created_at__lt=cutoff).values_list('id', flat=True)
    )
    expired = 0
    for txn_id in stale_ids:
        txn = release_reservation(txn_id, allowed_from={'RESERVED'})
        if txn is not None:
            expired += 1
            maybe_close_chat(txn)
    return expired


def check_buyer_limits(buyer, product):
    """Devolve uma mensagem de erro se o comprador já passou o limite, ou None."""
    per_product = getattr(settings, 'MAX_PENDING_RESERVATIONS_PER_PRODUCT', 3)
    total = getattr(settings, 'MAX_PENDING_RESERVATIONS_PER_BUYER', 10)
    pending = Transaction.objects.filter(buyer=buyer, status='RESERVED')
    if pending.filter(product=product).count() >= per_product:
        return (f"Já tem {per_product} reservas pendentes deste produto. "
                "Espere que o vendedor confirme ou cancele uma delas.")
    if pending.count() >= total:
        return (f"Já tem {total} reservas pendentes. "
                "Espere que os vendedores confirmem ou cancele alguma.")
    return None
