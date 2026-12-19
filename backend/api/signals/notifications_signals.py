"""
Signals
=======
1. Notifications — business events (purchase, upgrade request/decision)
2. Audit trail   — automatic CREATE/UPDATE/DELETE via post_save / pre_delete

Why signals for audit (not middleware):
  - post_save fires AFTER save → instance.pk is always set → resource_id never empty
  - pre_delete fires BEFORE deletion → instance.pk still available
  - Middleware cannot get pk for CREATE (object doesn't exist at request time)

Import convention:
    from api.services.audit_logger import log_action
"""

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver



@receiver(post_save, sender='api.Transaction')
def notify_seller_on_purchase(sender, instance, created, **kwargs):
    """Notify seller when a buyer reserves a product."""
    if created and instance.status == 'RESERVED':
        try:
            from api.models.notifications import Notification
            buyer_name = instance.buyer.get_public_name()
            Notification.objects.create(
                recipient=instance.seller,
                message=f"{buyer_name} reservou '{instance.product.name}'. Confirme se tem o produto disponível."
            )
        except Exception:
            pass


@receiver(post_save, sender='api.Transaction')
def notify_buyer_on_confirmation(sender, instance, created, **kwargs):
    """Notify buyer when seller confirms the reservation (AWAITING_PAYMENT)."""
    if not created and instance.status == 'AWAITING_PAYMENT':
        try:
            from api.models.notifications import Notification
            seller_name = instance.seller.get_public_name()
            Notification.objects.create(
                recipient=instance.buyer,
                message=(
                    f"{seller_name} confirmou a sua reserva de '{instance.product.name}'. "
                    f"Combine a entrega no chat da reserva."
                )
            )
        except Exception:
            pass


@receiver(post_save, sender='api.Transaction')
def notify_seller_on_payment(sender, instance, created, **kwargs):
    """Notify seller when payment is confirmed (PAID)."""
    if not created and instance.status == 'PAID':
        try:
            from api.models.notifications import Notification
            buyer_name = instance.buyer.get_public_name()
            Notification.objects.create(
                recipient=instance.seller,
                message=(
                    f"Pagamento recebido de {buyer_name} para '{instance.product.name}'. "
                    f"Pode agora concluir a transação."
                )
            )
        except Exception:
            pass


@receiver(post_save, sender='api.Transaction')
def notify_on_cancellation(sender, instance, created, **kwargs):
    """Avisa comprador e vendedor quando a reserva é cancelada (ou expira)."""
    if not created and instance.status == 'CANCELLED':
        try:
            from api.models.notifications import Notification
            name = instance.product.name
            Notification.objects.bulk_create([
                Notification(recipient=instance.buyer,
                             message=f"A sua reserva de '{name}' foi cancelada."),
                Notification(recipient=instance.seller,
                             message=f"A reserva de '{name}' feita por {instance.buyer.get_public_name()} foi cancelada."),
            ])
        except Exception:
            pass


@receiver(post_save, sender='api.UpgradeRequest')
def handle_upgrade_request(sender, instance, created, **kwargs):
    """Notify admins on new request; notify user on decision."""
    try:
        from api.models.notifications import Notification
        from django.contrib.auth import get_user_model
        User = get_user_model()

        if created and instance.status == 'PENDING':
            user_name = instance.user.get_public_name()
            admins = User.objects.filter(role='ADMIN')
            Notification.objects.bulk_create([
                Notification(
                    recipient=admin,
                    message=(
                        f"{user_name} pediu para passar a Produtor. "
                        f"Reveja o pedido no painel de administração."
                    )
                )
                for admin in admins
            ])

        elif not created and instance.status in ('APPROVED', 'REJECTED'):
            message = (
                "O seu pedido para passar a Produtor foi aprovado. "
                "Já pode publicar produtos no Mercado."
                if instance.status == 'APPROVED'
                else
                "O seu pedido para passar a Produtor foi recusado. "
                "Pode enviar um novo pedido se quiser."
            )
            Notification.objects.create(recipient=instance.user, message=message)
    except Exception:
        pass
