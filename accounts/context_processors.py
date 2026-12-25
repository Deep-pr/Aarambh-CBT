from questions.models import Question


def platform_nav_context(request):
    """Provide role-safe navigation badges (admin pending review count only)."""
    user = getattr(request, 'user', None)
    if user and user.is_authenticated and getattr(user, 'is_admin_user', False):
        return {
            'nav_pending_ai_count': Question.objects.filter(
                approval_status=Question.ApprovalStatus.PENDING
            ).count(),
        }
    return {'nav_pending_ai_count': 0}
