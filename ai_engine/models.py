from django.conf import settings
from django.db import models


class AIQuestionGeneration(models.Model):
    """Audit and tracking record for AI-powered JEE question generation batches."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        SUCCESS = 'SUCCESS', 'Success'
        PARTIAL = 'PARTIAL', 'Partial Success'
        FAILED = 'FAILED', 'Failed'

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='ai_generations',
    )
    provider = models.CharField(max_length=40, default='mock')
    model_name = models.CharField(max_length=80, blank=True)
    exam_type = models.CharField(max_length=20)
    subject = models.ForeignKey('questions.Subject', on_delete=models.PROTECT, related_name='ai_generations')
    chapter = models.ForeignKey('questions.Chapter', on_delete=models.PROTECT, related_name='ai_generations')
    topic = models.ForeignKey(
        'questions.Topic',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ai_generations',
    )
    difficulty = models.CharField(max_length=16)
    question_type = models.CharField(max_length=24)
    requested_count = models.PositiveIntegerField(default=1)
    generated_count = models.PositiveIntegerField(default=0)
    positive_marks = models.DecimalField(max_digits=5, decimal_places=2, default=4.00)
    negative_marks = models.DecimalField(max_digits=5, decimal_places=2, default=1.00)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    raw_response = models.TextField(blank=True)
    validation_errors = models.JSONField(default=list, blank=True)
    prompt_summary = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self) -> str:
        return (
            f"AI Batch #{self.pk} ({self.exam_type} | {self.subject.code} | "
            f"{self.generated_count}/{self.requested_count})"
        )


class DailyQuestionSchedule(models.Model):
    """Configuration for automated daily AI question replenishment."""

    class ExamRotation(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        NEET = 'NEET', 'NEET UG'
        BOTH = 'BOTH', 'Rotate Daily (JEE Main / Advanced)'
        ALL = 'ALL', 'Rotate Daily (JEE Main / Advanced / NEET)'

    is_enabled = models.BooleanField(default=True)
    exam_rotation = models.CharField(
        max_length=20,
        choices=ExamRotation.choices,
        default=ExamRotation.BOTH,
    )
    questions_per_subject = models.PositiveSmallIntegerField(default=3)
    daily_exam_questions = models.PositiveSmallIntegerField(
        default=15,
        help_text='Total questions per Daily Long Mock Test (uniform across JEE Main, JEE Advanced & NEET).',
    )
    subject_exam_questions = models.PositiveSmallIntegerField(
        default=10,
        help_text='Total questions per Subject-Wise Mock Test (uniform across JEE Main, JEE Advanced & NEET).',
    )
    chapter_exam_questions = models.PositiveSmallIntegerField(
        default=5,
        help_text='Total questions per Chapter-Wise Practice Test (uniform across JEE Main, JEE Advanced & NEET).',
    )
    auto_create_daily_draft_exam = models.BooleanField(default=True)
    auto_publish_daily_test = models.BooleanField(
        default=True,
        help_text='Automatically attach daily generated questions and publish today’s test to students.',
    )
    last_run_date = models.DateField(null=True, blank=True)
    last_subject_run_date = models.DateField(null=True, blank=True)
    last_chapter_run_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_solo(cls) -> 'DailyQuestionSchedule':
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self) -> str:
        return f"Daily AI Schedule ({'Active' if self.is_enabled else 'Paused'} | {self.questions_per_subject}/subject/day)"


class DailyQuestionRun(models.Model):
    """Per-day execution record ensuring new AI questions are added once per calendar day."""

    class TriggerSource(models.TextChoices):
        AUTO = 'AUTO', 'Automatic Platform Check'
        CRON = 'CRON', 'Scheduled Cron Job'
        ADMIN_MANUAL = 'ADMIN_MANUAL', 'Administrator Manual Trigger'

    class RunStatus(models.TextChoices):
        SUCCESS = 'SUCCESS', 'Success'
        PARTIAL = 'PARTIAL', 'Partial Success'
        FAILED = 'FAILED', 'Failed'

    run_date = models.DateField(unique=True, db_index=True)
    questions_generated = models.PositiveIntegerField(default=0)
    exam_type_used = models.CharField(max_length=20)
    daily_exam = models.ForeignKey(
        'examinations.Examination',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='daily_runs',
    )
    status = models.CharField(max_length=16, choices=RunStatus.choices, default=RunStatus.SUCCESS)
    triggered_by = models.CharField(max_length=20, choices=TriggerSource.choices, default=TriggerSource.AUTO)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-run_date']

    def __str__(self) -> str:
        return f"Daily Run {self.run_date} ({self.questions_generated} Qs - {self.status})"


class PeriodicTestRotation(models.Model):
    """
    Tracks active periodic tests for Daily (1d), Subject-Wise (3d), and Chapter-Wise (7d) cycles
    alongside their exact scheduled refresh deadline (`next_refresh_at`).
    """

    class Cadence(models.TextChoices):
        DAILY = 'DAILY', 'Daily (Every 24 Hours)'
        THREE_DAY = 'THREE_DAY', 'Every 3 Days (Subject-Wise)'
        WEEKLY = 'WEEKLY', 'Weekly (Every 7 Days)'

    cadence = models.CharField(max_length=16, choices=Cadence.choices, db_index=True)
    cycle_date = models.DateField(db_index=True)
    next_refresh_at = models.DateTimeField(db_index=True)
    examination = models.ForeignKey(
        'examinations.Examination',
        on_delete=models.CASCADE,
        related_name='periodic_rotations',
    )
    is_current = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-cycle_date', '-created_at']
        indexes = [
            models.Index(fields=['cadence', 'is_current']),
        ]

    def __str__(self) -> str:
        return f"{self.cadence} ({self.cycle_date}) -> {self.examination.code}"
