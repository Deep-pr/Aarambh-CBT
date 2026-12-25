from django.conf import settings
from django.db import models


class AdminActivityLog(models.Model):
    """Audit trail for administrative actions (approvals, AI generation, scoring, exports)."""

    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='admin_logs',
    )
    action = models.CharField(max_length=120, db_index=True)
    target_model = models.CharField(max_length=80, blank=True)
    target_id = models.CharField(max_length=80, blank=True)
    details = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        actor = self.admin_user.username if self.admin_user else 'System'
        return f"[{self.created_at:%Y-%m-%d %H:%M}] {actor}: {self.action}"
