from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .models import User


def delete_unverified_user(user: User | None) -> bool:
    """
    Safely delete an unverified candidate account and its profile data.
    Verified accounts, administrators, staff, and accounts with exam attempts are never removed.
    """
    if not user or user.is_email_verified or user.role != User.Role.STUDENT or user.is_superuser or user.is_staff:
        return False
    if user.exam_attempts.exists():
        return False

    if user.avatar:
        user.avatar.delete(save=False)
    user.delete()
    return True


def purge_unverified_accounts(*, older_than_hours: float | int | None = None) -> int:
    """
    Delete unverified student accounts (along with StudentProfile via CASCADE).
    - When `older_than_hours` is None, uses `settings.EMAIL_VERIFICATION_TIMEOUT_HOURS` (default 24h).
    - When `older_than_hours == 0`, deletes all eligible unverified student accounts immediately.
    """
    if older_than_hours is None:
        older_than_hours = getattr(settings, 'EMAIL_VERIFICATION_TIMEOUT_HOURS', 24)

    qs = User.objects.filter(
        role=User.Role.STUDENT,
        is_email_verified=False,
        is_superuser=False,
        is_staff=False,
        exam_attempts__isnull=True,
    )
    if older_than_hours and older_than_hours > 0:
        cutoff = timezone.now() - timedelta(hours=float(older_than_hours))
        qs = qs.filter(date_joined__lt=cutoff)

    users = list(qs)
    if not users:
        return 0

    deleted = 0
    with transaction.atomic():
        for user in users:
            if delete_unverified_user(user):
                deleted += 1
    return deleted
