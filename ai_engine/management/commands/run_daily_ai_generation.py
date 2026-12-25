from django.core.management.base import BaseCommand
from ai_engine.daily_scheduler import ensure_daily_questions_for_today, ensure_periodic_rotations
from ai_engine.models import DailyQuestionRun


class Command(BaseCommand):
    help = 'Run daily (1d), subject-wise (3d), and chapter-wise (7d) AI test rotation jobs.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force regeneration for all periodic cadences even if already current.',
        )

    def handle(self, *args, **options):
        force = bool(options.get('force'))
        run, created = ensure_daily_questions_for_today(
            triggered_by=DailyQuestionRun.TriggerSource.CRON,
            force=force,
        )
        periodic = ensure_periodic_rotations(force=force)
        if not run:
            self.stdout.write(self.style.WARNING('Daily AI schedule is disabled or missing an admin/subject configuration.'))
            return
        if created:
            self.stdout.write(
                self.style.SUCCESS(
                    f'Daily AI sync [{run.run_date}] complete: +{run.questions_generated} question(s) queued ({run.status}).'
                )
            )
        else:
            self.stdout.write(f'Daily AI sync already completed for {run.run_date} ({run.questions_generated} questions).')

        sub_rot = periodic.get('THREE_DAY')
        ch_rot = periodic.get('WEEKLY')
        if sub_rot:
            self.stdout.write(self.style.SUCCESS(f'3-Day Subject Rotation active: {sub_rot.examination.code} (next refresh {sub_rot.next_refresh_at})'))
        if ch_rot:
            self.stdout.write(self.style.SUCCESS(f'Weekly Chapter Rotation active: {ch_rot.examination.code} (next refresh {ch_rot.next_refresh_at})'))
