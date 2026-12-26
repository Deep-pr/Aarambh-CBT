import re
from datetime import timedelta
from django.core import mail
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from accounts.cleanup import purge_unverified_accounts
from accounts.models import StudentProfile, User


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

    def test_logout_csrf_sync_and_graceful_stale_csrf_handling(self):
        user = User.objects.create_user(
            username='logout_tester',
            email='logout.tester@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        client.get(reverse('students:dashboard'))
        cookie_token = client.cookies['csrftoken'].value

        # Submitting with a stale CSRF token does not crash with a raw 403 and does NOT log out via CSRF
        stale_resp = client.post(reverse('accounts:logout'), {'csrfmiddlewaretoken': 'A' * 64})
        self.assertRedirects(stale_resp, reverse('home'), fetch_redirect_response=False)
        self.assertIn('_auth_user_id', client.session)

        # Submitting with the live csrftoken cookie logs out cleanly
        ok_resp = client.post(reverse('accounts:logout'), {'csrfmiddlewaretoken': cookie_token})
        self.assertRedirects(ok_resp, reverse('accounts:login'))
        self.assertNotIn('_auth_user_id', client.session)

        # Already-logged-out stale tab clicking logout redirects cleanly to login
        anon_stale = client.post(reverse('accounts:logout'), {'csrfmiddlewaretoken': 'B' * 64})
        self.assertRedirects(anon_stale, reverse('accounts:login'))

    def test_edit_email_while_verifying_updates_account_invalidates_old_link_and_sends_new(self):
        existing = User.objects.create_user(
            username='taken_owner',
            email='already.taken@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.assertTrue(existing.is_email_verified)

        client = Client()
        client.post(reverse('accounts:register'), {
            'username': 'typo_student',
            'first_name': 'Karan',
            'last_name': 'Patel',
            'email': 'karan.typo@example.com',
            'phone': '9876543299',
            'target_exam': 'JEE_MAIN',
            'target_year': 2027,
            'institution': 'Apex',
            'city': 'Surat',
            'state': 'Gujarat',
            'password1': 'StrongPass@2027',
            'password2': 'StrongPass@2027',
        })
        self.assertEqual(len(mail.outbox), 1)
        old_match = re.search(r'(/auth/verify/[^\s"<]+)', mail.outbox[0].body)
        self.assertIsNotNone(old_match)
        old_verify_url = old_match.group(1)

        # Pending page exposes Edit Email capability
        pending_html = client.get(reverse('accounts:verification_pending')).content.decode('utf-8')
        self.assertIn('Edit Email', pending_html)

        # Attempting to switch to an email already owned by another account is rejected
        dup_resp = client.post(
            reverse('accounts:resend_verification'),
            {'email': 'already.taken@example.com'},
            follow=True,
        )
        self.assertContains(dup_resp, 'already exists')
        user = User.objects.get(username='typo_student')
        self.assertEqual(user.email, 'karan.typo@example.com')

        # Updating to a valid unused email immediately updates DB, invalidates old link, and mails new link
        ok_resp = client.post(
            reverse('accounts:resend_verification'),
            {'email': 'karan.fixed@example.com'},
            follow=True,
        )
        self.assertContains(ok_resp, 'Email updated to karan.fixed@example.com')
        user.refresh_from_db()
        self.assertEqual(user.email, 'karan.fixed@example.com')
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['karan.fixed@example.com'])

        # Old link sent to typo email must no longer verify
        self.assertEqual(Client().get(old_verify_url).status_code, 400)

        # New link verifies cleanly and auto-logs in the waiting browser session
        new_match = re.search(r'(/auth/verify/[^\s"<]+)', mail.outbox[1].body)
        self.assertIsNotNone(new_match)
        self.assertEqual(Client().get(new_match.group(1)).status_code, 200)
        status_json = client.get(reverse('accounts:verification_status')).json()
        self.assertTrue(status_json['verified'])
        self.assertEqual(status_json['redirect_url'], reverse('students:dashboard'))

    def test_unverified_email_data_is_deleted_on_expiry_cancel_reregister_and_admin_purge(self):
        admin = User.objects.create_user(
            username='cleanup_admin',
            email='cleanup.admin@example.com',
            password='StrongPass@2027',
            role=User.Role.ADMIN,
            is_staff=True,
        )
        verified_student = User.objects.create_user(
            username='verified_keep',
            email='verified.keep@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        StudentProfile.objects.create(user=verified_student, target_year=2027)

        expired_unverified = User.objects.create_user(
            username='expired_ghost',
            email='expired.ghost@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        StudentProfile.objects.create(user=expired_unverified, target_year=2027)
        User.objects.filter(pk=expired_unverified.pk).update(
            date_joined=timezone.now() - timedelta(hours=30),
        )

        fresh_unverified = User.objects.create_user(
            username='fresh_pending',
            email='fresh.pending@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        StudentProfile.objects.create(user=fresh_unverified, target_year=2027)

        # 1. Default expiry cleanup deletes expired (>24h) account + StudentProfile, keeps fresh & verified/admin
        deleted_count = purge_unverified_accounts()
        self.assertEqual(deleted_count, 1)
        self.assertFalse(User.objects.filter(username='expired_ghost').exists())
        self.assertFalse(StudentProfile.objects.filter(user_id=expired_unverified.pk).exists())
        self.assertTrue(User.objects.filter(pk=fresh_unverified.pk).exists())
        self.assertTrue(User.objects.filter(pk=verified_student.pk).exists())
        self.assertTrue(User.objects.filter(pk=admin.pk).exists())

        # 2. Re-registering with an unverified email replaces & deletes stale unverified account
        client = Client()
        reg_resp = client.post(reverse('accounts:register'), {
            'username': 'fresh_pending_v2',
            'first_name': 'Fresh',
            'last_name': 'User',
            'email': 'fresh.pending@example.com',
            'phone': '9876500001',
            'target_exam': 'JEE_MAIN',
            'target_year': 2027,
            'institution': 'Test',
            'city': 'Delhi',
            'state': 'Delhi',
            'password1': 'StrongPass@2027',
            'password2': 'StrongPass@2027',
        })
        self.assertRedirects(reg_resp, reverse('accounts:verification_pending'))
        self.assertFalse(User.objects.filter(username='fresh_pending').exists())
        self.assertTrue(User.objects.filter(username='fresh_pending_v2', is_email_verified=False).exists())

        # 3. Cancel pending registration deletes unverified user immediately from DB
        cancel_resp = client.post(reverse('accounts:cancel_pending_registration'))
        self.assertRedirects(cancel_resp, reverse('accounts:register'))
        self.assertFalse(User.objects.filter(email='fresh.pending@example.com').exists())

        # 4. Admin single delete & bulk purge remove unverified accounts while protecting verified accounts
        u_one = User.objects.create_user(
            username='admin_del_1',
            email='admindel1@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        u_two = User.objects.create_user(
            username='admin_del_2',
            email='admindel2@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        admin_client = Client()
        admin_client.force_login(admin)
        admin_client.post(reverse('administrators:student_delete_unverified', args=[u_one.pk]))
        self.assertFalse(User.objects.filter(pk=u_one.pk).exists())

        # Verified student is protected even if hit directly
        admin_client.post(reverse('administrators:student_delete_unverified', args=[verified_student.pk]))
        self.assertTrue(User.objects.filter(pk=verified_student.pk).exists())

        admin_client.post(reverse('administrators:students_purge_unverified'))
        self.assertFalse(User.objects.filter(pk=u_two.pk).exists())
        self.assertTrue(User.objects.filter(pk=verified_student.pk).exists())

        # 5. Management command with --all clears remaining unverified accounts cleanly
        u_cli = User.objects.create_user(
            username='cli_unverified',
            email='cliunverified@example.com',
            password='StrongPass@2027',
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        call_command('purge_unverified_accounts', '--all')
        self.assertFalse(User.objects.filter(pk=u_cli.pk).exists())
        self.assertTrue(User.objects.filter(pk=verified_student.pk).exists())
