import re
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from accounts.models import User


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class EmailVerificationFlowTests(TestCase):
    def test_registration_requires_email_verification_before_login_and_dashboard(self):
        client = Client()
        resp = client.post(reverse('accounts:register'), {
            'username': 'new_aspirant',
            'first_name': 'Riya',
            'last_name': 'Verma',
            'email': 'riya.verma@example.com',
            'phone': '9876543210',
            'target_exam': 'NEET',
            'target_year': 2027,
            'institution': 'Central Academy',
            'city': 'Pune',
            'state': 'Maharashtra',
            'password1': 'StrongPass@2027',
            'password2': 'StrongPass@2027',
        })
        self.assertRedirects(resp, reverse('accounts:verification_pending'))

        user = User.objects.get(username='new_aspirant')
        self.assertFalse(user.is_email_verified)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('riya.verma@example.com', mail.outbox[0].to)

        # Unverified student cannot log in directly
        login_resp = client.post(reverse('accounts:login'), {
            'username': 'new_aspirant',
            'password': 'StrongPass@2027',
        })
        self.assertRedirects(login_resp, reverse('accounts:verification_pending'))
        self.assertNotIn('_auth_user_id', client.session)

        # Extract verification URL from the email body and verify
        match = re.search(r'(/auth/verify/[^\s"<]+)', mail.outbox[0].body)
        self.assertIsNotNone(match)
        verify_path = match.group(1)

        verify_resp = client.get(verify_path)
        self.assertEqual(verify_resp.status_code, 200)
        verify_html = verify_resp.content.decode('utf-8')
        self.assertIn('Email Verified Successfully!', verify_html)
        self.assertNotIn('http-equiv="refresh"', verify_html)
        self.assertNotIn(reverse('students:dashboard'), verify_html)
        self.assertNotIn('_auth_user_id', client.session)

        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertIsNotNone(user.email_verified_at)

        # Waiting session on verification-pending page signs in & goes to dashboard automatically
        status_resp = client.get(reverse('accounts:verification_status')).json()
        self.assertTrue(status_resp['verified'])
        self.assertEqual(status_resp['redirect_url'], reverse('students:dashboard'))
        self.assertIn('_auth_user_id', client.session)

        # Re-using or tampering with token must not succeed as unverified error
        bad_resp = Client().get('/auth/verify/invalid/bad-token/')
        self.assertEqual(bad_resp.status_code, 400)

    def test_cross_device_phone_verify_shows_verified_page_and_redirects_both_devices(self):
        laptop = Client()
        laptop.post(reverse('accounts:register'), {
            'username': 'cross_device_user',
            'first_name': 'Aarav',
            'last_name': 'Sharma',
            'email': 'aarav.cross@example.com',
            'phone': '9876543211',
            'target_exam': 'JEE_MAIN',
            'target_year': 2027,
            'institution': 'National Academy',
            'city': 'Delhi',
            'state': 'Delhi',
            'password1': 'StrongPass@2027',
            'password2': 'StrongPass@2027',
        })
        pending_page = laptop.get(reverse('accounts:verification_pending'))
        self.assertEqual(pending_page.status_code, 200)
        pending_html = pending_page.content.decode('utf-8')
        self.assertIn('pending-sync-banner', pending_html)
        self.assertIn('Verifying...', pending_html)

        # Before phone clicks verify link, polling returns False
        pre_poll = laptop.get(reverse('accounts:verification_status')).json()
        self.assertFalse(pre_poll['verified'])

        # Extract verification path (stripping scheme+host if LAN IP was prepended)
        match = re.search(r'(/auth/verify/[^\s"<]+)', mail.outbox[0].body)
        self.assertIsNotNone(match)
        verify_path = match.group(1)

        # Phone opens the verification link -> ONLY verifies & shows Verified page (does NOT open dashboard on phone)
        phone = Client()
        phone_resp = phone.get(verify_path)
        self.assertEqual(phone_resp.status_code, 200)
        phone_html = phone_resp.content.decode('utf-8')
        self.assertIn('Email Verified Successfully!', phone_html)
        self.assertNotIn('http-equiv="refresh"', phone_html)
        self.assertNotIn(reverse('students:dashboard'), phone_html)
        self.assertNotIn('_auth_user_id', phone.session)

        # Laptop waiting on verification_pending polls status -> auto-logs in & redirects to dashboard
        post_poll = laptop.get(reverse('accounts:verification_status')).json()
        self.assertTrue(post_poll['verified'])
        self.assertEqual(post_poll['redirect_url'], reverse('students:dashboard'))
        self.assertIn('_auth_user_id', laptop.session)

        # Unrelated browser without pending session cannot gain access
        stranger = Client()
        stranger_poll = stranger.get(reverse('accounts:verification_status')).json()
        self.assertFalse(stranger_poll['verified'])
        self.assertNotIn('_auth_user_id', stranger.session)

    def test_resend_verification_cooldown_and_generic_response(self):
        user = User.objects.create_user(
            username='pending_user',
            email='pending@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        client = Client()
        resp1 = client.post(reverse('accounts:resend_verification'), {'email': user.email})
        self.assertRedirects(resp1, reverse('accounts:verification_pending'))
        self.assertEqual(len(mail.outbox), 1)

        # Immediate second request within 30s cooldown does not send duplicate mail
        resp2 = client.post(reverse('accounts:resend_verification'), {'email': user.email})
        self.assertRedirects(resp2, reverse('accounts:verification_pending'))
        self.assertEqual(len(mail.outbox), 1)

    def test_password_reset_complete_flow(self):
        user = User.objects.create_user(
            username='reset_candidate',
            email='reset@example.com',
            password='OldPassword@123',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        client = Client()
        resp = client.post(reverse('accounts:password_reset'), {'email': 'reset@example.com'})
        self.assertRedirects(resp, reverse('accounts:password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)

        match = re.search(r'(/auth/password-reset-confirm/[^\s"<]+)', mail.outbox[0].body)
        self.assertIsNotNone(match)
        confirm_url = match.group(1)

        get_confirm = client.get(confirm_url, follow=True)
        self.assertEqual(get_confirm.status_code, 200)

        post_confirm = client.post(
            get_confirm.redirect_chain[-1][0],
            {'new_password1': 'NewStrongPass@2027', 'new_password2': 'NewStrongPass@2027'},
        )
        self.assertRedirects(post_confirm, reverse('accounts:password_reset_complete'))

        user.refresh_from_db()
        self.assertTrue(user.check_password('NewStrongPass@2027'))
