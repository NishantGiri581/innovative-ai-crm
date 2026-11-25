from django.core.management.base import BaseCommand

from apps.accounts.throttle import purge_old_attempts


class Command(BaseCommand):
    help = "Delete failed-login records older than N days (default 1). Run daily from a systemd timer."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=1)

    def handle(self, *args, **opts):
        deleted = purge_old_attempts(opts["days"])
        self.stdout.write(f"Deleted {deleted} old login attempt records.")
