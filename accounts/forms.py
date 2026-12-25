from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from .models import StudentProfile, User


class StudentRegistrationForm(UserCreationForm):
    """Registration form for JEE aspirants (always forces role=student)."""

    first_name = forms.CharField(max_length=80, required=True)
    last_name = forms.CharField(max_length=80, required=True)
    email = forms.EmailField(required=True)
    phone = forms.CharField(max_length=20, required=False)
    target_exam = forms.ChoiceField(choices=StudentProfile.TargetExam.choices, initial=StudentProfile.TargetExam.BOTH)
    target_year = forms.IntegerField(min_value=2026, max_value=2032, initial=2027)
    institution = forms.CharField(max_length=150, required=False)
    city = forms.CharField(max_length=80, required=False)
    state = forms.CharField(max_length=80, required=False)

    class Meta:
        model = User
        fields = ('username', 'first_name', 'last_name', 'email', 'phone', 'password1', 'password2')

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email already exists.')
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email'].strip().lower()
        user.first_name = self.cleaned_data['first_name'].strip()
        user.last_name = self.cleaned_data['last_name'].strip()
        user.phone = self.cleaned_data.get('phone', '').strip()
        # Security: Public registration can ONLY create Student accounts.
        user.role = User.Role.STUDENT
        user.is_staff = False
        user.is_superuser = False
        if commit:
            user.save()
            StudentProfile.objects.create(
                user=user,
                target_exam=self.cleaned_data['target_exam'],
                target_year=self.cleaned_data['target_year'],
                institution=self.cleaned_data.get('institution', '').strip(),
                city=self.cleaned_data.get('city', '').strip(),
                state=self.cleaned_data.get('state', '').strip(),
            )
        return user


class PlatformLoginForm(AuthenticationForm):
    """Standard username/password login form."""
    username = forms.CharField(max_length=150)
    password = forms.CharField(widget=forms.PasswordInput)
