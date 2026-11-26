from django.core.management.base import BaseCommand

from apps.imports.services import purge_stale_previews


class Command(BaseCommand):
    help = "Discard import previews older than N days (default 7) and delete their uploaded rows. Run daily."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=7)

    def handle(self, *args, **opts):
        n = purge_stale_previews(opts["days"])
        self.stdout.write(f"Cleared {n} stale import previews.")
