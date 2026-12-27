from django.utils import timezone
from students.models import StudentNotification


def notify_results_released(results, publisher=None) -> int:
    """
    Create score-release notifications for students whose results are now visible.
    Skips results that are not released or already notified.
    """
    created_count = 0
    for res in results:
        if not res.is_visible_to_student:
            continue
        exam = res.examination
        actor = publisher or res.released_by or exam.results_published_by or exam.created_by
        actor_name = (actor.get_full_name() or actor.username) if actor else 'Administrator'
        title = f'Score Released: {exam.title}'
        message = (
            f'Your score ({res.total_marks} / {res.max_marks}, Accuracy {res.accuracy_percentage}%) '
            f'has been published by {actor_name}.'
        )
        _, created = StudentNotification.objects.get_or_create(
            student=res.student,
            result=res,
            defaults={
                'examination': exam,
                'title': title[:200],
                'message': message,
            },
        )
        if created:
            created_count += 1
    return created_count


def revoke_results_notifications(results=None, examination=None) -> int:
    """Remove score notifications whenever an administrator hides/revokes results."""
    qs = StudentNotification.objects.all()
    if results is not None:
        qs = qs.filter(result__in=results)
    elif examination is not None:
        qs = qs.filter(examination=examination)
    else:
        return 0
    deleted, _ = qs.delete()
    return deleted


def mark_result_notification_read(student, result) -> None:
    if not student or not result:
        return
    StudentNotification.objects.filter(
        student=student,
        result=result,
        is_read=False,
    ).update(is_read=True, read_at=timezone.now())
