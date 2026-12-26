import logging
import time
from datetime import timedelta
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.http import require_GET, require_POST
from django.views.csrf import csrf_failure as default_csrf_failure
from .cleanup import delete_unverified_user, purge_unverified_accounts
from .forms import PlatformLoginForm, StudentRegistrationForm
from .models import User
from .tokens import email_verification_token, send_verification_email

logger = logging.getLogger(__name__)


def home_redirect_view(request):
    """Landing / root router directing users to their role-specific workspace."""
    if request.user.is_authenticated:
        if request.user.is_admin_user:
            return redirect('administrators:dashboard')
        if not request.user.is_email_verified:
            request.session['pending_verify_email'] = request.user.email
            return redirect('accounts:verification_pending')
        return redirect('students:dashboard')
    return render(request, 'authentication/landing.html')


def login_view(request):
    if request.user.is_authenticated:
        return home_redirect_view(request)

    if request.method == 'POST':
        purge_unverified_accounts()

    form = PlatformLoginForm(request, data=request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.get_user()
        if user.is_student and not user.is_email_verified:
            request.session['pending_verify_email'] = user.email
            request.session['pending_verify_uid'] = user.pk
            messages.warning(
                request,
                'Your email address is not verified yet. Please check your inbox or resend the verification link below.',
            )
            return redirect('accounts:verification_pending')

        login(request, user)
        next_url = request.GET.get('next') or request.POST.get('next')
        if next_url and next_url.startswith('/'):
            return redirect(next_url)
        if user.is_admin_user:
            return redirect('administrators:dashboard')
        return redirect('students:dashboard')

    return render(request, 'authentication/login.html', {'form': form})


def register_view(request):
    if request.user.is_authenticated:
        return home_redirect_view(request)

    form = StudentRegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        try:
            send_verification_email(request, user)
            request.session['last_verify_sent_ts'] = time.time()
            messages.success(
                request,
                f'Account created! We sent a verification link to {user.email}. Please verify your email to sign in.',
            )
        except Exception:
            logger.exception('Failed to send registration verification email to %s', user.email)
            messages.warning(
                request,
                'Account created, but sending the verification email failed. You can request a new verification link below.',
            )
        request.session['pending_verify_email'] = user.email
        request.session['pending_verify_uid'] = user.pk
        return redirect('accounts:verification_pending')

    return render(request, 'authentication/register.html', {'form': form})


def verification_pending_view(request):
    if request.user.is_authenticated and (request.user.is_admin_user or request.user.is_email_verified):
        return home_redirect_view(request)

    purge_unverified_accounts()
    pending_uid = request.session.get('pending_verify_uid')
    pending_user = User.objects.filter(pk=pending_uid, is_active=True).first() if pending_uid else None
    if pending_user and pending_user.is_student and not pending_user.is_email_verified:
        request.session['pending_verify_email'] = pending_user.email
    elif pending_uid and not pending_user:
        request.session.pop('pending_verify_uid', None)
        request.session.pop('pending_verify_email', None)

    pending_email = request.session.get('pending_verify_email', '')
    pending_can_auto_redirect = bool(pending_user)
    pending_can_edit_email = bool(pending_user and pending_user.is_student and not pending_user.is_email_verified)
    return render(request, 'authentication/verification_pending.html', {
        'pending_email': pending_email,
        'pending_can_auto_redirect': pending_can_auto_redirect,
        'pending_can_edit_email': pending_can_edit_email,
    })


@require_GET
def verification_status_view(request):
    """Allow the waiting browser session to detect verification done on another device (e.g. phone)."""
    uid = request.session.get('pending_verify_uid')
    if not uid:
        return JsonResponse({'verified': False})

    user = User.objects.filter(pk=uid, is_active=True).first()
    if user and user.is_email_verified:
        login(request, user)
        request.session.pop('pending_verify_uid', None)
        request.session.pop('pending_verify_email', None)
        redirect_url = reverse('administrators:dashboard' if user.is_admin_user else 'students:dashboard')
        messages.success(
            request,
            f'Email verified! Welcome to Aarambh CBT, {user.get_full_name() or user.username}.',
        )
        return JsonResponse({'verified': True, 'redirect_url': redirect_url})

    return JsonResponse({'verified': False})


@require_POST
def resend_verification_view(request):
    email = request.POST.get('email', '').strip().lower() or request.session.get('pending_verify_email', '').strip().lower()
    if not email:
        messages.error(request, 'Please enter your registered email address.')
        return redirect('accounts:verification_pending')

    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, 'Please enter a valid email address.')
        return redirect('accounts:verification_pending')

    pending_uid = request.session.get('pending_verify_uid')
    pending_user = None
    if pending_uid:
        pending_user = User.objects.filter(
            pk=pending_uid,
            is_active=True,
            role=User.Role.STUDENT,
            is_email_verified=False,
        ).first()

    # If the current unverified session edited their email address, update it and send to the new address
    if pending_user and email != pending_user.email.strip().lower():
        if User.objects.filter(email__iexact=email).exclude(pk=pending_user.pk).exists():
            messages.error(request, f'An account with {email} already exists. Please enter a different email address.')
            return redirect('accounts:verification_pending')

        pending_user.email = email
        pending_user.save(update_fields=['email', 'updated_at'])
        request.session['pending_verify_email'] = email
        try:
            send_verification_email(request, pending_user)
            request.session['last_verify_sent_ts'] = time.time()
            messages.success(
                request,
                f'Email updated to {email}. A new verification link has been sent to your inbox.',
            )
        except Exception:
            logger.exception('Failed to send verification email to updated address %s', pending_user.email)
            messages.error(
                request,
                f'Email updated to {email}, but sending the verification email failed. Please click Resend below.',
            )
        return redirect('accounts:verification_pending')

    last_sent = float(request.session.get('last_verify_sent_ts', 0) or 0)
    if time.time() - last_sent < 30:
        messages.warning(request, 'Please wait at least 30 seconds before requesting another verification email.')
        return redirect('accounts:verification_pending')

    request.session['pending_verify_email'] = email
    user = pending_user or User.objects.filter(email__iexact=email, is_active=True).first()
    if user and user.is_student and not user.is_email_verified:
        try:
            send_verification_email(request, user)
            request.session['last_verify_sent_ts'] = time.time()
        except Exception:
            logger.exception('Failed to resend verification email to %s', user.email)
            messages.error(request, 'Email delivery failed. Please check SMTP configuration or try again later.')
            return redirect('accounts:verification_pending')

    # Generic confirmation prevents account enumeration
    messages.success(
        request,
        'If an unverified candidate account exists for that email, a fresh verification link has been sent.',
    )
    return redirect('accounts:verification_pending')


@require_POST
def cancel_pending_registration_view(request):
    """Allow an unverified registrant to immediately delete their unverified account data."""
    pending_uid = request.session.pop('pending_verify_uid', None)
    request.session.pop('pending_verify_email', None)
    request.session.pop('last_verify_sent_ts', None)
    if pending_uid:
        pending_user = User.objects.filter(
            pk=pending_uid,
            role=User.Role.STUDENT,
            is_email_verified=False,
        ).first()
        if pending_user and delete_unverified_user(pending_user):
            messages.info(request, 'Your unverified registration data has been deleted.')
    return redirect('accounts:register')


def verify_email_view(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user and user.is_email_verified and '-' in token:
        return render(request, 'authentication/verify_result.html', {
            'verified': True,
            'already_verified': True,
        })

    if user and email_verification_token.check_token(user, token):
        user.is_email_verified = True
        user.email_verified_at = timezone.now()
        user.save(update_fields=['is_email_verified', 'email_verified_at', 'updated_at'])
        return render(request, 'authentication/verify_result.html', {
            'verified': True,
            'already_verified': False,
            'verified_user': user,
        })

    expired_deleted = False
    if user and user.is_student and not user.is_email_verified:
        expiry_hours = float(getattr(settings, 'EMAIL_VERIFICATION_TIMEOUT_HOURS', 24) or 24)
        if user.date_joined < timezone.now() - timedelta(hours=expiry_hours):
            expired_deleted = delete_unverified_user(user)

    return render(
        request,
        'authentication/verify_result.html',
        {'verified': False, 'expired_deleted': expired_deleted},
        status=400,
    )


@login_required
@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, 'You have been securely logged out.')
    return redirect('accounts:login')


def csrf_failure_view(request, reason=''):
    """Handle stale-tab or bfcache CSRF mismatches gracefully on auth routes."""
    if request.path == reverse('accounts:logout'):
        if not request.user.is_authenticated:
            messages.info(request, 'Your session has already ended. Please sign in again.')
            return redirect('accounts:login')
        messages.warning(request, 'Your page security token refreshed. Please click Sign Out again.')
        return redirect('home')
    if request.path == reverse('accounts:login') and request.user.is_authenticated:
        return redirect('home')
    return default_csrf_failure(request, reason=reason)
