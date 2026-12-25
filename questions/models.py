import hashlib
import re
from django.conf import settings
from django.db import models
from django.utils.text import slugify


class Subject(models.Model):
    """Core JEE subjects: Physics, Chemistry, Mathematics."""

    name = models.CharField(max_length=80, unique=True)
    code = models.CharField(max_length=10, unique=True)
    slug = models.SlugField(max_length=90, unique=True, blank=True)
    display_order = models.PositiveSmallIntegerField(default=1)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['display_order', 'name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.name


class Chapter(models.Model):
    """Syllabus chapter belonging to a Subject."""

    class ExamRelevance(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        BOTH = 'BOTH', 'Both JEE Main & Advanced'
        NEET = 'NEET', 'NEET UG'
        ALL = 'ALL', 'JEE & NEET'

    class ClassLevel(models.TextChoices):
        CLASS_11 = '11', 'Class 11'
        CLASS_12 = '12', 'Class 12'
        BOTH = 'BOTH', 'Class 11 & 12'

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='chapters')
    name = models.CharField(max_length=160)
    code = models.CharField(max_length=24, blank=True)
    exam_relevance = models.CharField(
        max_length=20,
        choices=ExamRelevance.choices,
        default=ExamRelevance.BOTH,
    )
    class_level = models.CharField(
        max_length=10,
        choices=ClassLevel.choices,
        default=ClassLevel.CLASS_11,
    )
    display_order = models.PositiveSmallIntegerField(default=1)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['subject__display_order', 'display_order', 'name']
        constraints = [
            models.UniqueConstraint(fields=['subject', 'name'], name='unique_chapter_per_subject'),
        ]
        indexes = [
            models.Index(fields=['subject', 'is_active']),
        ]

    def __str__(self) -> str:
        return f"{self.subject.code}: {self.name}"


class Topic(models.Model):
    """Granular syllabus topic within a Chapter."""

    chapter = models.ForeignKey(Chapter, on_delete=models.CASCADE, related_name='topics')
    name = models.CharField(max_length=160)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['chapter', 'name']
        constraints = [
            models.UniqueConstraint(fields=['chapter', 'name'], name='unique_topic_per_chapter'),
        ]

    def __str__(self) -> str:
        return f"{self.chapter.name} - {self.name}"


class Question(models.Model):
    """
    JEE question bank item.
    SECURITY NOTE: `correct_answer` and `explanation` must NEVER be serialized
    or exposed in student views, templates, or API responses.
    """

    class ExamType(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        BOTH = 'BOTH', 'Both JEE Main & Advanced'
        NEET = 'NEET', 'NEET UG'
        ALL = 'ALL', 'All (JEE & NEET)'

    class QuestionType(models.TextChoices):
        SINGLE_MCQ = 'SINGLE_MCQ', 'Single Correct MCQ'
        MULTI_MCQ = 'MULTI_MCQ', 'Multiple Correct MCQ'
        NUMERICAL = 'NUMERICAL', 'Numerical Value Question'
        INTEGER = 'INTEGER', 'Integer Type Question'
        MATCH = 'MATCH', 'Match the Following'
        ASSERTION_REASON = 'ASSERTION_REASON', 'Assertion and Reason'
        COMPREHENSION = 'COMPREHENSION', 'Comprehension-Based Question'
        PARAGRAPH = 'PARAGRAPH', 'Paragraph-Based Question'

    class Difficulty(models.TextChoices):
        EASY = 'EASY', 'Easy'
        MODERATE = 'MODERATE', 'Moderate'
        DIFFICULT = 'DIFFICULT', 'Difficult'

    class Source(models.TextChoices):
        MANUAL = 'MANUAL', 'Manual Entry'
        AI_GENERATED = 'AI_GENERATED', 'AI Generated'

    class ApprovalStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending Review'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    exam_type = models.CharField(max_length=20, choices=ExamType.choices, default=ExamType.JEE_MAIN, db_index=True)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name='questions')
    chapter = models.ForeignKey(Chapter, on_delete=models.PROTECT, related_name='questions')
    topic = models.ForeignKey(Topic, on_delete=models.SET_NULL, null=True, blank=True, related_name='questions')

    question_type = models.CharField(
        max_length=24,
        choices=QuestionType.choices,
        default=QuestionType.SINGLE_MCQ,
        db_index=True,
    )
    difficulty = models.CharField(
        max_length=16,
        choices=Difficulty.choices,
        default=Difficulty.MODERATE,
        db_index=True,
    )

    comprehension_passage = models.TextField(blank=True)
    statement = models.TextField()
    image = models.ImageField(upload_to='questions/', blank=True, null=True)
    diagram_svg = models.TextField(blank=True)
    match_columns_json = models.JSONField(default=dict, blank=True)

    # Admin-only fields
    correct_answer = models.JSONField(default=dict)
    explanation = models.TextField(blank=True)

    positive_marks = models.DecimalField(max_digits=5, decimal_places=2, default=4.00)
    negative_marks = models.DecimalField(max_digits=5, decimal_places=2, default=1.00)
    partial_marks_rule = models.JSONField(default=dict, blank=True)

    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL, db_index=True)
    approval_status = models.CharField(
        max_length=16,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.APPROVED,
        db_index=True,
    )
    is_active = models.BooleanField(default=True, db_index=True)
    content_hash = models.CharField(max_length=64, db_index=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_questions',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_questions',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    ai_generation = models.ForeignKey(
        'ai_engine.AIQuestionGeneration',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='generated_questions',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['exam_type', 'subject', 'approval_status', 'is_active']),
            models.Index(fields=['chapter', 'question_type', 'difficulty']),
        ]

    @staticmethod
    def compute_content_hash(statement: str, passage: str = '') -> str:
        normalized = re.sub(r'\s+', ' ', f"{passage} {statement}".strip().lower())
        return hashlib.sha256(normalized.encode('utf-8')).hexdigest()

    @property
    def is_objective_options(self) -> bool:
        return self.question_type in {
            self.QuestionType.SINGLE_MCQ,
            self.QuestionType.MULTI_MCQ,
            self.QuestionType.MATCH,
            self.QuestionType.ASSERTION_REASON,
            self.QuestionType.COMPREHENSION,
            self.QuestionType.PARAGRAPH,
        }

    @property
    def is_numerical_input(self) -> bool:
        return self.question_type in {
            self.QuestionType.NUMERICAL,
            self.QuestionType.INTEGER,
        }

    def save(self, *args, **kwargs):
        self.content_hash = self.compute_content_hash(self.statement, self.comprehension_passage)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        snippet = (self.statement or '')[:65].replace('\n', ' ')
        return f"[{self.subject.code} | {self.get_question_type_display()}] {snippet}..."


class QuestionOption(models.Model):
    """
    Answer option for MCQ / Match / Assertion-Reason / Comprehension questions.
    SECURITY NOTE: `is_correct` must NEVER be exposed to students.
    """

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='options')
    label = models.CharField(max_length=8)  # A, B, C, D
    text = models.TextField()
    image = models.ImageField(upload_to='question_options/', blank=True, null=True)
    is_correct = models.BooleanField(default=False)
    display_order = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['display_order', 'label']
        constraints = [
            models.UniqueConstraint(fields=['question', 'label'], name='unique_option_label_per_question'),
        ]

    def __str__(self) -> str:
        return f"Option {self.label}: {self.text[:40]}"


def subjects_for_exam_type(exam_type: str):
    """Return active Subject queryset appropriate for JEE vs NEET."""
    qs = Subject.objects.filter(is_active=True).order_by('display_order')
    if exam_type == 'NEET':
        return qs.exclude(code='MAT')
    return qs.exclude(code__in=['BOT', 'ZOO', 'BIO'])
