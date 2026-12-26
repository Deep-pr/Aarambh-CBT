from django.core.management.base import BaseCommand
from accounts.cleanup import purge_unverified_accounts


class Command(BaseCommand):
    help = 'Delete unverified student accounts whose email verification has expired (or all with --all).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--all',
            action='store_true',
            help='Delete all unverified student accounts immediately regardless of age.',
        )
        parser.add_argument(
            '--hours',
            type=float,
            default=None,
            help='Override expiry age in hours (defaults to EMAIL_VERIFICATION_TIMEOUT_HOURS).',
        )

    def handle(self, *args, **options):
        hours = 0 if options['all'] else options['hours']
        deleted = purge_unverified_accounts(older_than_hours=hours)
        self.stdout.write(self.style.SUCCESS(f'Deleted {deleted} unverified account(s).'))
