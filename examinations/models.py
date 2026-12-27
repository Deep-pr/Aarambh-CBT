import re
import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

_FULL_DATE_RE = re.compile(r'\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4}\b')
_SHORT_PAREN_DATE_RE = re.compile(r'\((\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))\)\s*$')


def ensure_dated_exam_title(title: str, target_date=None) -> str:
    """Ensure every Examination title includes its creation/cycle date (DD Mon YYYY)."""
    cleaned = (title or '').strip()
    if not cleaned:
        return cleaned
    if _FULL_DATE_RE.search(cleaned):
        return cleaned[:200]

    if target_date is None:
        date_obj = timezone.localdate()
    elif hasattr(target_date, 'astimezone'):
        date_obj = timezone.localtime(target_date).date()
    else:
        date_obj = target_date

    short_match = _SHORT_PAREN_DATE_RE.search(cleaned)
    if short_match:
        dated = _SHORT_PAREN_DATE_RE.sub(f'({short_match.group(1)} {date_obj:%Y})', cleaned)
        return dated[:200]

    suffix = f' ({date_obj:%d %b %Y})'
    max_base = 200 - len(suffix)
    return f'{cleaned[:max_base].rstrip()}{suffix}'


class Examination(models.Model):
    """Configurable JEE Main or JEE Advanced examination definition."""

    class ExamType(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        NEET = 'NEET', 'NEET UG'

    class TestCategory(models.TextChoices):
        FULL_LENGTH = 'FULL_LENGTH', 'Full-Length Mock Test'
        SUBJECT_WISE = 'SUBJECT_WISE', 'Subject-Wise Test'
        CHAPTER_WISE = 'CHAPTER_WISE', 'Chapter-Wise Practice Test'

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        PUBLISHED = 'PUBLISHED', 'Published'
        ARCHIVED = 'ARCHIVED', 'Archived'

    title = models.CharField(max_length=200)
    code = models.CharField(max_length=40, unique=True, db_index=True)
    exam_type = models.CharField(max_length=20, choices=ExamType.choices, default=ExamType.JEE_MAIN, db_index=True)
    test_category = models.CharField(
        max_length=20,
        choices=TestCategory.choices,
        default=TestCategory.FULL_LENGTH,
        db_index=True,
    )
    subject = models.ForeignKey(
        'questions.Subject',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='examinations',
    )
    chapter = models.ForeignKey(
        'questions.Chapter',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='examinations',
    )
    description = models.TextField(blank=True)
    instructions = models.TextField(blank=True)

    duration_minutes = models.PositiveIntegerField(default=180)
    total_marks = models.DecimalField(max_digits=7, decimal_places=2, default=300.00)
    total_questions = models.PositiveIntegerField(default=0)

    allow_resume = models.BooleanField(default=True)
    max_resume_count = models.PositiveIntegerField(default=5)
    shuffle_questions = models.BooleanField(default=False)
    results_published_to_students = models.BooleanField(
        default=False,
        db_index=True,
        help_text='When enabled by an administrator, students can view their scores for this exam.',
    )
    results_published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='published_exam_results',
    )
    show_solutions_to_students = models.BooleanField(
        default=False,
        help_text='When enabled along with result release, students can also view answer keys and explanations.',
    )

    scheduled_start = models.DateTimeField(null=True, blank=True)
    scheduled_end = models.DateTimeField(null=True, blank=True)
    auto_release_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Optional timestamp when results and scoreboard automatically release to students.',
    )

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_examinations',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['exam_type', 'test_category', 'status', 'is_active']),
        ]

    @property
    def is_currently_available(self) -> bool:
        if not self.is_active or self.status != self.Status.PUBLISHED:
            return False
        now = timezone.now()
        if self.scheduled_start and now < self.scheduled_start:
            return False
        if self.scheduled_end and now > self.scheduled_end:
            return False
        return True

    @property
    def is_upcoming(self) -> bool:
        if not self.is_active or self.status != self.Status.PUBLISHED:
            return False
        return bool(self.scheduled_start and timezone.now() < self.scheduled_start)

    def recalculate_totals(self):
        qs = self.exam_questions.all()
        self.total_questions = qs.count()
        # Sum positive marks across questions (respecting section max_attemptable_questions if set)
        total = 0
        sections = self.sections.all()
        if sections.exists():
            for sec in sections:
                sec_qs = list(sec.section_questions.order_by('question_number'))
                if sec.max_attemptable_questions and sec.max_attemptable_questions < len(sec_qs):
                    # Take top max_attemptable_questions marks
                    marks_list = sorted([float(eq.positive_marks) for eq in sec_qs], reverse=True)
                    total += sum(marks_list[: sec.max_attemptable_questions])
                else:
                    total += sum(float(eq.positive_marks) for eq in sec_qs)
        else:
            total = sum(float(eq.positive_marks) for eq in qs)
        self.total_marks = total
        self.save(update_fields=['total_questions', 'total_marks', 'updated_at'])

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if self.title and (update_fields is None or 'title' in update_fields):
            self.title = ensure_dated_exam_title(self.title, self.created_at)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.title} ({self.get_exam_type_display()})"


class ExaminationSection(models.Model):
    """Configurable section within an Examination (e.g., Physics Section A/B)."""

    examination = models.ForeignKey(Examination, on_delete=models.CASCADE, related_name='sections')
    name = models.CharField(max_length=120)
    subject = models.ForeignKey('questions.Subject', on_delete=models.PROTECT, related_name='exam_sections')
    question_type = models.CharField(max_length=24, blank=True)
    display_order = models.PositiveSmallIntegerField(default=1)
    positive_marks = models.DecimalField(max_digits=5, decimal_places=2, default=4.00)
    negative_marks = models.DecimalField(max_digits=5, decimal_places=2, default=1.00)
    partial_marking = models.BooleanField(default=False)
    max_attemptable_questions = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Leave blank if all questions in this section can be attempted.',
    )
    instructions = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['display_order']
        constraints = [
            models.UniqueConstraint(fields=['examination', 'display_order'], name='unique_section_order_per_exam'),
        ]

    def __str__(self) -> str:
        return f"{self.examination.code} - {self.name}"


class ExaminationQuestion(models.Model):
    """Mapping between an approved Question and an ExaminationSection."""

    examination = models.ForeignKey(Examination, on_delete=models.CASCADE, related_name='exam_questions')
    section = models.ForeignKey(ExaminationSection, on_delete=models.CASCADE, related_name='section_questions')
    question = models.ForeignKey('questions.Question', on_delete=models.PROTECT, related_name='exam_usages')
    question_number = models.PositiveIntegerField()
    positive_marks = models.DecimalField(max_digits=5, decimal_places=2, default=4.00)
    negative_marks = models.DecimalField(max_digits=5, decimal_places=2, default=1.00)
    partial_marking = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['question_number']
        constraints = [
            models.UniqueConstraint(fields=['examination', 'question'], name='unique_question_per_exam'),
            models.UniqueConstraint(fields=['examination', 'question_number'], name='unique_qnum_per_exam'),
        ]
        indexes = [
            models.Index(fields=['examination', 'section', 'question_number']),
        ]

    def clean(self):
        if self.question.approval_status != 'APPROVED':
            raise ValidationError('Only approved questions can be added to an examination.')

    def __str__(self) -> str:
        return f"{self.examination.code} Q{self.question_number}"


class ExaminationAttempt(models.Model):
    """
    A student's examination attempt. Uses UUID primary key to prevent IDOR enumeration.
    Server-side `expires_at` enforces countdown timer integrity.
    """

    class Status(models.TextChoices):
        IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
        SUBMITTED = 'SUBMITTED', 'Submitted'
        AUTO_SUBMITTED = 'AUTO_SUBMITTED', 'Auto-Submitted (Time Expired)'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='exam_attempts',
    )
    examination = models.ForeignKey(
        Examination,
        on_delete=models.CASCADE,
        related_name='attempts',
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS, db_index=True)
    started_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField(auto_now=True)
    resume_count = models.PositiveIntegerField(default=0)
    current_question_number = models.PositiveIntegerField(default=1)
    tab_switch_count = models.PositiveIntegerField(default=0)
    proctoring_events = models.JSONField(default=list, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-started_at']
        indexes = [
            models.Index(fields=['student', 'examination', 'status']),
            models.Index(fields=['student', '-started_at']),
        ]

    @property
    def remaining_seconds(self) -> int:
        if self.status != self.Status.IN_PROGRESS:
            return 0
        delta = (self.expires_at - timezone.now()).total_seconds()
        return max(0, int(delta))

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    def __str__(self) -> str:
        return f"Attempt {str(self.id)[:8]} - {self.student.username} - {self.examination.code}"


class StudentAnswer(models.Model):
    """
    Stores a student's response and NTA palette state per question in an attempt.
    SECURITY NOTE: Contains zero correctness or mark fields.
    """

    class PaletteStatus(models.TextChoices):
        NOT_VISITED = 'NOT_VISITED', 'Not Visited'
        NOT_ANSWERED = 'NOT_ANSWERED', 'Not Answered'
        ANSWERED = 'ANSWERED', 'Answered'
        MARKED_FOR_REVIEW = 'MARKED_FOR_REVIEW', 'Marked for Review'
        ANSWERED_AND_MARKED = 'ANSWERED_AND_MARKED', 'Answered & Marked for Review'

    attempt = models.ForeignKey(ExaminationAttempt, on_delete=models.CASCADE, related_name='answers')
    exam_question = models.ForeignKey(ExaminationQuestion, on_delete=models.CASCADE, related_name='student_answers')
    selected_options = models.JSONField(default=list, blank=True)
    numerical_answer = models.CharField(max_length=64, blank=True)
    palette_status = models.CharField(
        max_length=24,
        choices=PaletteStatus.choices,
        default=PaletteStatus.NOT_VISITED,
    )
    is_marked_for_review = models.BooleanField(default=False)
    time_spent_seconds = models.PositiveIntegerField(default=0)
    answered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['exam_question__question_number']
        constraints = [
            models.UniqueConstraint(fields=['attempt', 'exam_question'], name='unique_answer_per_attempt_question'),
        ]

    @property
    def has_response(self) -> bool:
        return bool(self.selected_options) or bool(self.numerical_answer.strip())

    def __str__(self) -> str:
        return f"Attempt {str(self.attempt_id)[:8]} Q{self.exam_question.question_number} ({self.palette_status})"
