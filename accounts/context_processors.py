from django.db.models import Q
from questions.models import Question
from students.models import StudentNotification


def platform_nav_context(request):
    """Provide role-safe navigation badges and released-score notifications."""
    user = getattr(request, 'user', None)
    if user and user.is_authenticated and getattr(user, 'is_admin_user', False):
        return {
            'nav_pending_ai_count': Question.objects.filter(
                approval_status=Question.ApprovalStatus.PENDING
            ).count(),
            'nav_student_notifications': [],
            'nav_unread_notifications_count': 0,
        }

    if user and user.is_authenticated:
        visible_notifs_qs = (
            StudentNotification.objects.filter(student=user)
            .filter(
                Q(result__isnull=True)
                | Q(result__is_released_to_student=True)
                | Q(result__examination__results_published_to_students=True)
            )
            .select_related('result', 'examination')
            .order_by('-created_at')
        )
        return {
            'nav_pending_ai_count': 0,
            'nav_student_notifications': list(visible_notifs_qs[:10]),
            'nav_unread_notifications_count': visible_notifs_qs.filter(is_read=False).count(),
        }

    return {
        'nav_pending_ai_count': 0,
        'nav_student_notifications': [],
        'nav_unread_notifications_count': 0,
    }
