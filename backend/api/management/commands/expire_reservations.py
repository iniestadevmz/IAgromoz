from django.core.management.base import BaseCommand

from api.services.reservations import expire_stale_reservations


class Command(BaseCommand):
    help = "Cancela as reservas pendentes há mais de RESERVATION_TTL_HOURS e devolve o stock."

    def handle(self, *args, **options):
        n = expire_stale_reservations()
        self.stdout.write(self.style.SUCCESS(f"{n} reserva(s) expirada(s)."))
