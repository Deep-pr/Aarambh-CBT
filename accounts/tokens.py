from email.utils import make_msgid
import socket
from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


def _detect_lan_ip() -> str | None:
    """Best-effort LAN IP lookup so verification links sent during local dev work from a phone."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('10.255.255.255', 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith('127.'):
                return ip
    except OSError:
        return None
    return None


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    """Single-use expiring token invalidated automatically upon verification or email change."""

    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{user.email}{user.is_email_verified}{timestamp}"


email_verification_token = EmailVerificationTokenGenerator()


def build_verification_url(request, user) -> str:
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    token = email_verification_token.make_token(user)
    path = reverse('accounts:verify_email', kwargs={'uidb64': uidb64, 'token': token})

    site_base = getattr(settings, 'SITE_BASE_URL', '').strip().rstrip('/')
    if site_base:
        return f'{site_base}{path}'

    return request.build_absolute_uri(path)


def build_mobile_lan_verification_url(request, user) -> str | None:
    """Optional LAN Wi-Fi verification URL for local testing from a phone."""
    if getattr(settings, 'SITE_BASE_URL', '').strip():
        return None
    raw_host = request.get_host()
    host_only = raw_host.split(':')[0].lower()
    if settings.DEBUG and host_only in ('localhost', '127.0.0.1'):
        lan_ip = _detect_lan_ip()
        if lan_ip:
            port = raw_host.split(':', 1)[1] if ':' in raw_host else ''
            scheme = 'https' if request.is_secure() else 'http'
            host_with_port = f'{lan_ip}:{port}' if port else lan_ip
            uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
            token = email_verification_token.make_token(user)
            path = reverse('accounts:verify_email', kwargs={'uidb64': uidb64, 'token': token})
            return f'{scheme}://{host_with_port}{path}'
    return None


def send_verification_email(request, user) -> None:
    """Send HTML + plain-text account verification email to the candidate."""
    verify_url = build_verification_url(request, user)
    mobile_verify_url = build_mobile_lan_verification_url(request, user)
    context = {
        'user': user,
        'verify_url': verify_url,
        'mobile_verify_url': mobile_verify_url,
        'expiry_hours': getattr(settings, 'EMAIL_VERIFICATION_TIMEOUT_HOURS', 24),
    }
    subject = 'Verify your Aarambh CBT Candidate Email'
    text_body = render_to_string('authentication/emails/verify_email.txt', context)
    html_body = render_to_string('authentication/emails/verify_email.html', context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
        reply_to=[settings.EMAIL_HOST_USER] if getattr(settings, 'EMAIL_HOST_USER', '') else None,
        headers={'Message-ID': make_msgid(domain='gmail.com')},
    )
    msg.attach_alternative(html_body, 'text/html')
    msg.send(fail_silently=False)
