from functools import wraps
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect


def student_required(view_func):
    """Allow only authenticated, active, email-verified Student accounts."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_active or not request.user.is_student:
            raise PermissionDenied('Student role required.')
        if not request.user.is_email_verified:
            request.session['pending_verify_email'] = request.user.email
            messages.warning(request, 'Please verify your email address before accessing tests.')
            return redirect('accounts:verification_pending')
        return view_func(request, *args, **kwargs)
    return _wrapped


def admin_required(view_func):
    """Allow only authenticated active Administrator accounts."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_active or not request.user.is_admin_user:
            raise PermissionDenied('Administrator role required.')
        return view_func(request, *args, **kwargs)
    return _wrapped


def student_api_required(view_func):
    """JSON API guard for verified Student endpoints."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Authentication required.'}, status=401)
        if not request.user.is_active or not request.user.is_student:
            return JsonResponse({'error': 'Forbidden: Student access required.'}, status=403)
        if not request.user.is_email_verified:
            return JsonResponse({'error': 'Email verification required.'}, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped


def admin_api_required(view_func):
    """JSON API guard for Administrator endpoints."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Authentication required.'}, status=401)
        if not request.user.is_active or not request.user.is_admin_user:
            return JsonResponse({'error': 'Forbidden: Administrator access required.'}, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped
