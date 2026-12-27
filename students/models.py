from django.conf import settings
from django.db import models


class BookmarkedQuestion(models.Model):
    """Student revision bookmark for targeted practice after released exams."""

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='bookmarked_questions',
    )
    question = models.ForeignKey(
        'questions.Question',
        on_delete=models.CASCADE,
        related_name='student_bookmarks',
    )
    attempt = models.ForeignKey(
        'examinations.ExaminationAttempt',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='bookmarks',
    )
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['student', 'question'], name='unique_bookmark_per_student_question'),
        ]

    def __str__(self) -> str:
        return f"{self.student.username} -> Q#{self.question_id}"


class StudentNotification(models.Model):
    """Notification delivered to a student when an administrator releases their score."""

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    result = models.ForeignKey(
        'scoring.ExaminationResult',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
    )
    examination = models.ForeignKey(
        'examinations.Examination',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='student_notifications',
    )
    title = models.CharField(max_length=200)
    message = models.TextField()
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'result'],
                condition=models.Q(result__isnull=False),
                name='unique_notification_per_student_result',
            ),
        ]

    def __str__(self) -> str:
        return f"{self.student.username}: {self.title}"
