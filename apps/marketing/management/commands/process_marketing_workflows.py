from django.core.management.base import BaseCommand, CommandError

from apps.marketing.workflows import run


class Command(BaseCommand):
    help = "Evaluate local lead scoring, attribution and enabled branch workflows."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        if not 1 <= options["limit"] <= 2000:
            raise CommandError("Choose a batch size between 1 and 2000.")
        count = run(options["limit"])
        self.stdout.write(f"Evaluated {count} enquiries.")
