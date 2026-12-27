from django.conf import settings
from django.db import models


class ExaminationResult(models.Model):
    """
    Backend-computed scoring summary for a submitted attempt.
    SECURITY CRITICAL: Accessible ONLY to authorized Administrator views/APIs.
    """

    attempt = models.OneToOneField(
        'examinations.ExaminationAttempt',
        on_delete=models.CASCADE,
        related_name='result',
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='exam_results',
    )
    examination = models.ForeignKey(
        'examinations.Examination',
        on_delete=models.CASCADE,
        related_name='results',
    )
    total_marks = models.DecimalField(max_digits=7, decimal_places=2, default=0.00)
    max_marks = models.DecimalField(max_digits=7, decimal_places=2, default=0.00)
    subject_wise_marks = models.JSONField(default=dict, blank=True)
    correct_count = models.PositiveIntegerField(default=0)
    incorrect_count = models.PositiveIntegerField(default=0)
    partial_count = models.PositiveIntegerField(default=0)
    unattempted_count = models.PositiveIntegerField(default=0)
    accuracy_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    is_released_to_student = models.BooleanField(default=False, db_index=True)
    released_at = models.DateTimeField(null=True, blank=True)
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='released_exam_results',
    )
    evaluated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_visible_to_student(self) -> bool:
        return bool(self.is_released_to_student or self.examination.results_published_to_students)

    @property
    def publisher_admin(self):
        return self.released_by or self.examination.results_published_by or self.examination.created_by

    class Meta:
        ordering = ['-total_marks', '-accuracy_percentage', 'evaluated_at']
        indexes = [
            models.Index(fields=['examination', '-total_marks']),
            models.Index(fields=['student', '-evaluated_at']),
        ]

    def __str__(self) -> str:
        return f"Result: {self.student.username} | {self.examination.code} | {self.total_marks}/{self.max_marks}"


class QuestionEvaluation(models.Model):
    """
    Question-wise scoring breakdown for an ExaminationResult.
    SECURITY CRITICAL: Strictly Administrator-only.
    """

    class EvalStatus(models.TextChoices):
        CORRECT = 'CORRECT', 'Correct'
        INCORRECT = 'INCORRECT', 'Incorrect'
        PARTIAL = 'PARTIAL', 'Partially Correct'
        UNATTEMPTED = 'UNATTEMPTED', 'Unattempted'

    result = models.ForeignKey(ExaminationResult, on_delete=models.CASCADE, related_name='question_evaluations')
    exam_question = models.ForeignKey(
        'examinations.ExaminationQuestion',
        on_delete=models.CASCADE,
        related_name='evaluations',
    )
    status = models.CharField(max_length=16, choices=EvalStatus.choices, default=EvalStatus.UNATTEMPTED)
    marks_awarded = models.DecimalField(max_digits=6, decimal_places=2, default=0.00)
    time_spent_seconds = models.PositiveIntegerField(default=0)
    student_response_summary = models.CharField(max_length=255, blank=True)
    correct_answer_summary = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['exam_question__question_number']
        constraints = [
            models.UniqueConstraint(fields=['result', 'exam_question'], name='unique_eval_per_result_question'),
        ]

    def __str__(self) -> str:
        return f"Q{self.exam_question.question_number}: {self.status} ({self.marks_awarded})"
