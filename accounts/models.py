import uuid
from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Custom platform user supporting strict Student and Administrator roles."""

    class Role(models.TextChoices):
        STUDENT = 'student', 'Student'
        ADMIN = 'admin', 'Administrator'

    class AvatarTheme(models.TextChoices):
        NAVY = 'navy', 'Executive Navy'
        INDIGO = 'indigo', 'Royal Indigo'
        EMERALD = 'emerald', 'Emerald Teal'
        AMBER = 'amber', 'Warm Gold'
        ROSE = 'rose', 'Crimson Rose'
        SLATE = 'slate', 'Graphite Slate'

    email = models.EmailField(unique=True, db_index=True)
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.STUDENT,
        db_index=True,
    )
    phone = models.CharField(max_length=20, blank=True)
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)
    avatar_theme = models.CharField(
        max_length=20,
        choices=AvatarTheme.choices,
        default=AvatarTheme.NAVY,
    )
    bio = models.CharField(max_length=240, blank=True)
    is_email_verified = models.BooleanField(default=False, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['role', 'is_active']),
        ]

    @property
    def is_student(self) -> bool:
        return self.role == self.Role.STUDENT and not self.is_superuser

    @property
    def is_admin_user(self) -> bool:
        return self.role == self.Role.ADMIN or self.is_superuser

    @property
    def initials(self) -> str:
        first = (self.first_name or '').strip()[:1]
        last = (self.last_name or '').strip()[:1]
        combined = f"{first}{last}".upper()
        return combined or (self.username[:2].upper() if self.username else 'U')

    @property
    def display_subtitle(self) -> str:
        if self.is_admin_user:
            prof = getattr(self, 'admin_profile', None)
            return prof.designation if prof else 'Examination Controller'
        prof = getattr(self, 'student_profile', None)
        return prof.roll_number if prof else 'Candidate'

    @property
    def avatar_gradient_class(self) -> str:
        mapping = {
            self.AvatarTheme.NAVY: 'from-navy-900 to-navy-700',
            self.AvatarTheme.INDIGO: 'from-indigo-700 to-blue-600',
            self.AvatarTheme.EMERALD: 'from-emerald-700 to-teal-600',
            self.AvatarTheme.AMBER: 'from-amber-600 to-orange-500',
            self.AvatarTheme.ROSE: 'from-rose-700 to-pink-600',
            self.AvatarTheme.SLATE: 'from-slate-800 to-slate-600',
        }
        return mapping.get(self.avatar_theme, 'from-navy-900 to-navy-700')

    def save(self, *args, **kwargs):
        if self.is_superuser:
            self.role = self.Role.ADMIN
            self.is_staff = True
            self.is_email_verified = True
        elif self.role == self.Role.STUDENT:
            self.is_staff = False
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        full_name = self.get_full_name().strip()
        return f"{full_name or self.username} ({self.get_role_display()})"


class StudentProfile(models.Model):
    """Extended academic profile for registered JEE candidates."""

    class TargetExam(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        BOTH = 'BOTH', 'JEE Main & Advanced'
        NEET = 'NEET', 'NEET UG'
        ALL = 'ALL', 'JEE & NEET'

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='student_profile',
    )
    roll_number = models.CharField(max_length=32, unique=True, db_index=True, blank=True)
    target_exam = models.CharField(
        max_length=20,
        choices=TargetExam.choices,
        default=TargetExam.BOTH,
    )
    target_year = models.PositiveIntegerField(default=2027)
    batch_name = models.CharField(max_length=80, blank=True)
    daily_study_goal_minutes = models.PositiveIntegerField(default=120)
    institution = models.CharField(max_length=150, blank=True)
    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['roll_number']

    def save(self, *args, **kwargs):
        if not self.roll_number:
            short_code = uuid.uuid4().hex[:6].upper()
            self.roll_number = f"JEE{self.target_year}-{short_code}"
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.roll_number} - {self.user.get_full_name() or self.user.username}"


class AdminProfile(models.Model):
    """Executive role profile and governance preferences for platform administrators."""

    class DefaultTrack(models.TextChoices):
        JEE_MAIN = 'JEE_MAIN', 'JEE Main'
        JEE_ADVANCED = 'JEE_ADVANCED', 'JEE Advanced'
        NEET = 'NEET', 'NEET UG'

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='admin_profile',
    )
    employee_code = models.CharField(max_length=32, unique=True, db_index=True, blank=True)
    designation = models.CharField(max_length=100, default='Examination Controller')
    department = models.CharField(max_length=120, default='Academic & Assessment Directorate')
    office_location = models.CharField(max_length=100, blank=True)
    default_exam_track = models.CharField(
        max_length=20,
        choices=DefaultTrack.choices,
        default=DefaultTrack.JEE_MAIN,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['employee_code']

    def save(self, *args, **kwargs):
        if not self.employee_code:
            self.employee_code = f"ADM-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.employee_code} - {self.user.get_full_name() or self.user.username}"
