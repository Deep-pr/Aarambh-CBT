import io
import tempfile
from datetime import timedelta
from decimal import Decimal
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from accounts.models import StudentProfile, User
from examinations.models import Examination, ExaminationAttempt, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, QuestionOption, Subject
from scoring.models import ExaminationResult


@override_settings(AI_PROVIDER='mock')
class AdminAndStudentTemplateSmokeTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='smoke_admin',
            email='smoke_admin@test.local',
            password='Password123!',
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.student = User.objects.create_user(
            username='smoke_student',
            email='smoke_student@test.local',
            password='Password123!',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        StudentProfile.objects.create(user=self.student, target_year=2027)
        self.physics = Subject.objects.create(name='Physics', code='PHY', display_order=1)
        self.chapter = Chapter.objects.create(subject=self.physics, name='Optics')
        self.q = Question.objects.create(
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.SINGLE_MCQ,
            difficulty=Question.Difficulty.EASY,
            statement='Speed of light in vacuum is approximately:',
            correct_answer={'option': 'A'},
            explanation='Standard constant.',
            approval_status=Question.ApprovalStatus.APPROVED,
            created_by=self.admin,
        )
        for idx, (lbl, txt, corr) in enumerate([
            ('A', '$3\\times 10^8\\text{ m/s}$', True),
            ('B', '$3\\times 10^6\\text{ m/s}$', False),
            ('C', '$3\\times 10^5\\text{ m/s}$', False),
            ('D', '$3\\times 10^{10}\\text{ m/s}$', False),
        ], start=1):
            QuestionOption.objects.create(question=self.q, label=lbl, text=txt, is_correct=corr, display_order=idx)

        self.exam = Examination.objects.create(
            title='Smoke Physics Exam',
            code='SMOKE-01',
            exam_type=Examination.ExamType.JEE_MAIN,
            test_category=Examination.TestCategory.SUBJECT_WISE,
            subject=self.physics,
            duration_minutes=60,
            status=Examination.Status.PUBLISHED,
            created_by=self.admin,
        )
        self.sec = ExaminationSection.objects.create(
            examination=self.exam, name='Physics Sec', subject=self.physics, display_order=1
        )
        ExaminationQuestion.objects.create(
            examination=self.exam, section=self.sec, question=self.q, question_number=1
        )
        self.exam.recalculate_totals()

    def test_public_and_student_pages_render_200(self):
        c = Client()
        for url in [
            reverse('home'),
            reverse('accounts:login'),
            reverse('accounts:register'),
            reverse('accounts:password_reset'),
        ]:
            self.assertEqual(c.get(url).status_code, 200)

        c.force_login(self.student)
        student_pages = [
            (reverse('students:dashboard'), 'Candidate Overview'),
            (reverse('students:jee_main'), 'JEE Main Mock Examinations'),
            (reverse('students:jee_advanced'), 'JEE Advanced Mock Examinations'),
            (reverse('students:neet'), 'NEET UG Mock Examinations'),
            (reverse('students:mock_tests'), 'Daily &amp; Full-Length Mock Tests'),
            (reverse('students:subject_practice'), 'Subject-Wise Mock Tests'),
            (reverse('students:chapter_practice'), 'Chapter-Wise Practice Drills'),
            (reverse('students:history'), 'Examination History'),
            (reverse('students:scoreboard'), 'Competition Scoreboard'),
            (reverse('students:revision_hub'), 'Revision Hub'),
            (reverse('students:profile'), 'Profile &amp; Settings'),
            (reverse('students:profile') + '?tab=edit', 'Edit Personal Identity'),
            (reverse('students:profile') + '?tab=security', 'Profile &amp; Settings'),
            (reverse('examinations:instructions', args=[self.exam.id]), self.exam.title),
        ]
        for url, expected_text in student_pages:
            resp = c.get(url)
            self.assertEqual(resp.status_code, 200, f'Student page {url} returned {resp.status_code}')
            self.assertIn(expected_text, resp.content.decode('utf-8'))

    def test_all_admin_pages_render_200(self):
        c = Client()
        c.force_login(self.admin)
        admin_pages = [
            reverse('administrators:dashboard'),
            reverse('administrators:profile'),
            reverse('administrators:students_list'),
            reverse('administrators:student_detail', args=[self.student.id]),
            reverse('administrators:syllabus'),
            reverse('administrators:question_bank'),
            reverse('administrators:question_create'),
            reverse('administrators:question_edit', args=[self.q.id]),
            reverse('administrators:ai_generator'),
            reverse('administrators:daily_schedule'),
            reverse('administrators:ai_pending_review'),
            reverse('administrators:exam_list'),
            reverse('administrators:exam_create'),
            reverse('administrators:ai_exam_builder'),
            reverse('administrators:exam_edit', args=[self.exam.id]),
            reverse('administrators:exam_builder', args=[self.exam.id]),
            reverse('administrators:results_list'),
            reverse('administrators:leaderboard'),
        ]
        for url in admin_pages:
            resp = c.get(url)
            self.assertEqual(resp.status_code, 200, f'Admin page {url} returned {resp.status_code}')

    def test_bulk_ai_approve_bulk_results_release_and_pagination(self):
        c = Client()
        c.force_login(self.admin)

        p1 = Question.objects.create(
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.INTEGER,
            difficulty=Question.Difficulty.EASY,
            statement='Pending Q1 for bulk test',
            correct_answer={'value': 5},
            explanation='Ans 5',
            approval_status=Question.ApprovalStatus.PENDING,
            created_by=self.admin,
        )
        p2 = Question.objects.create(
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.INTEGER,
            difficulty=Question.Difficulty.EASY,
            statement='Pending Q2 for bulk test',
            correct_answer={'value': 7},
            explanation='Ans 7',
            approval_status=Question.ApprovalStatus.PENDING,
            created_by=self.admin,
        )

        resp_bulk_ai = c.post(reverse('administrators:ai_bulk_decision'), {
            'question_ids': [p1.id, p2.id],
            'decision': 'approve',
        })
        self.assertRedirects(resp_bulk_ai, reverse('administrators:ai_pending_review'))
        p1.refresh_from_db()
        p2.refresh_from_db()
        self.assertEqual(p1.approval_status, Question.ApprovalStatus.APPROVED)
        self.assertEqual(p2.approval_status, Question.ApprovalStatus.APPROVED)

        attempt = ExaminationAttempt.objects.create(
            student=self.student,
            examination=self.exam,
            expires_at=timezone.now() + timedelta(hours=1),
            status=ExaminationAttempt.Status.SUBMITTED,
        )
        res = ExaminationResult.objects.create(
            attempt=attempt,
            student=self.student,
            examination=self.exam,
            total_marks=Decimal('4.00'),
            max_marks=Decimal('4.00'),
        )
        self.assertFalse(res.is_released_to_student)

        resp_bulk_res = c.post(reverse('administrators:results_bulk_release'), {
            'result_ids': [res.id],
            'bulk_action': 'release',
        })
        self.assertEqual(resp_bulk_res.status_code, 302)
        res.refresh_from_db()
        self.assertTrue(res.is_released_to_student)

        # Pagination works cleanly
        resp_page = c.get(reverse('administrators:question_bank') + '?page=2')
        self.assertEqual(resp_page.status_code, 200)

    def test_modern_student_and_admin_profile_updates_password_and_security(self):
        # 1. Student cannot access Admin profile
        c_stu = Client()
        c_stu.force_login(self.student)
        self.assertEqual(c_stu.get(reverse('administrators:profile')).status_code, 403)

        # Create an UNRELEASED result to confirm Student Profile NEVER leaks unreleased scores
        att = ExaminationAttempt.objects.create(
            student=self.student,
            examination=self.exam,
            expires_at=timezone.now() + timedelta(hours=1),
            status=ExaminationAttempt.Status.SUBMITTED,
        )
        ExaminationResult.objects.create(
            attempt=att,
            student=self.student,
            examination=self.exam,
            total_marks=Decimal('3.25'),
            max_marks=Decimal('4.00'),
            accuracy_percentage=Decimal('91.70'),
            is_released_to_student=False,
        )

        # 2. Student updates profile + changes password cleanly
        resp_stu_upd = c_stu.post(reverse('students:profile'), {
            'form_action': 'update_profile',
            'first_name': 'Aarav',
            'last_name': 'Mehta',
            'phone': '9988776655',
            'bio': 'Aiming for IIT Bombay CSE',
            'avatar_theme': 'emerald',
            'target_exam': 'JEE_ADVANCED',
            'target_year': 2027,
            'daily_study_goal_minutes': 240,
            'institution': 'Apex Science Academy',
            'batch_name': 'Rankers Alpha',
            'city': 'Kota',
            'state': 'Rajasthan',
        })
        self.assertRedirects(resp_stu_upd, reverse('students:profile'))
        self.student.refresh_from_db()
        self.assertEqual(self.student.avatar_theme, 'emerald')
        self.assertEqual(self.student.bio, 'Aiming for IIT Bombay CSE')
        self.assertEqual(self.student.student_profile.batch_name, 'Rankers Alpha')
        self.assertEqual(self.student.student_profile.daily_study_goal_minutes, 240)

        profile_html = c_stu.get(reverse('students:profile')).content.decode('utf-8')
        self.assertIn('Apex Science Academy', profile_html)
        self.assertNotIn('3.25', profile_html)
        self.assertNotIn('91.7', profile_html)

        resp_stu_pw = c_stu.post(reverse('students:profile'), {
            'form_action': 'change_password',
            'old_password': 'Password123!',
            'new_password1': 'UpdatedPass@2027',
            'new_password2': 'UpdatedPass@2027',
        })
        self.assertEqual(resp_stu_pw.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password('UpdatedPass@2027'))

        # 3. Admin updates self-profile + changes password cleanly
        c_adm = Client()
        c_adm.force_login(self.admin)
        resp_adm_upd = c_adm.post(reverse('administrators:profile'), {
            'form_action': 'update_profile',
            'first_name': 'Vikram',
            'last_name': 'Rao',
            'phone': '9112233445',
            'bio': 'National Test Governance Chair',
            'avatar_theme': 'indigo',
            'designation': 'Chief Exam Director',
            'department': 'JEE & NEET Board',
            'office_location': 'New Delhi HQ',
            'default_exam_track': 'NEET',
        })
        self.assertRedirects(resp_adm_upd, reverse('administrators:profile'))
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.avatar_theme, 'indigo')
        self.assertEqual(self.admin.admin_profile.designation, 'Chief Exam Director')
        self.assertEqual(self.admin.admin_profile.department, 'JEE & NEET Board')

        adm_html = c_adm.get(reverse('administrators:profile')).content.decode('utf-8')
        self.assertIn('Chief Exam Director', adm_html)
        self.assertIn('UPDATE_ADMIN_PROFILE', adm_html)

        resp_adm_pw = c_adm.post(reverse('administrators:profile'), {
            'form_action': 'change_password',
            'old_password': 'Password123!',
            'new_password1': 'AdminUpdated@2027',
            'new_password2': 'AdminUpdated@2027',
        })
        self.assertEqual(resp_adm_pw.status_code, 302)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password('AdminUpdated@2027'))

    def test_student_photo_upload_validation_and_removal(self):
        c_stu = Client()
        c_stu.force_login(self.student)

        with tempfile.TemporaryDirectory() as tmp_media:
            with self.settings(MEDIA_ROOT=tmp_media):
                # 1. Valid PNG image upload via instant endpoint
                buf = io.BytesIO()
                Image.new('RGB', (48, 48), color=(11, 31, 58)).save(buf, format='PNG')
                buf.seek(0)
                valid_png = SimpleUploadedFile('student_photo.png', buf.read(), content_type='image/png')

                resp_ok = c_stu.post(reverse('students:api_photo_upload'), {'avatar': valid_png})
                self.assertEqual(resp_ok.status_code, 200)
                payload_ok = resp_ok.json()
                self.assertTrue(payload_ok['ok'])
                self.assertTrue(payload_ok['avatar_url'])
                self.student.refresh_from_db()
                self.assertTrue(bool(self.student.avatar.name))

                # 2. Corrupt / spoofed non-image file is rejected cleanly
                fake_img = SimpleUploadedFile('evil.png', b'not-really-an-image', content_type='image/png')
                resp_bad = c_stu.post(reverse('students:api_photo_upload'), {'avatar': fake_img})
                self.assertEqual(resp_bad.status_code, 400)
                self.assertFalse(resp_bad.json()['ok'])

                # 3. Oversized (> 2 MB) file is rejected cleanly
                huge_file = SimpleUploadedFile('huge.png', b'0' * (2 * 1024 * 1024 + 64), content_type='image/png')
                resp_big = c_stu.post(reverse('students:api_photo_upload'), {'avatar': huge_file})
                self.assertEqual(resp_big.status_code, 400)
                self.assertFalse(resp_big.json()['ok'])

                # 4. Instant removal clears avatar cleanly
                resp_rm = c_stu.post(reverse('students:api_photo_upload'), {'remove_avatar': '1'})
                self.assertEqual(resp_rm.status_code, 200)
                self.assertEqual(resp_rm.json()['avatar_url'], '')
                self.student.refresh_from_db()
                self.assertFalse(bool(self.student.avatar))

    def test_student_rank_section_gating_and_photo_on_scoreboard(self):
        c_stu = Client()
        c_stu.force_login(self.student)
        c_adm = Client()
        c_adm.force_login(self.admin)

        # Student cannot call admin photo endpoint
        self.assertEqual(c_stu.post(reverse('administrators:api_photo_upload'), {'remove_avatar': '1'}).status_code, 403)

        with tempfile.TemporaryDirectory() as tmp_media:
            with self.settings(MEDIA_ROOT=tmp_media):
                # Upload student photo + admin photo
                buf = io.BytesIO()
                Image.new('RGB', (40, 40), color=(22, 163, 74)).save(buf, format='PNG')
                buf.seek(0)
                stu_png = SimpleUploadedFile('rank_stu.png', buf.read(), content_type='image/png')
                self.assertEqual(c_stu.post(reverse('students:api_photo_upload'), {'avatar': stu_png}).status_code, 200)
                self.student.refresh_from_db()
                stu_avatar_url = self.student.avatar.url

                buf.seek(0)
                adm_png = SimpleUploadedFile('adm_photo.png', buf.read(), content_type='image/png')
                resp_adm_photo = c_adm.post(reverse('administrators:api_photo_upload'), {'avatar': adm_png})
                self.assertEqual(resp_adm_photo.status_code, 200)
                self.assertTrue(resp_adm_photo.json()['ok'])

                # Create UNRELEASED result -> Student dashboard & profile rank section stay locked
                att = ExaminationAttempt.objects.create(
                    student=self.student,
                    examination=self.exam,
                    expires_at=timezone.now() + timedelta(hours=1),
                    status=ExaminationAttempt.Status.SUBMITTED,
                )
                ExaminationResult.objects.create(
                    attempt=att,
                    student=self.student,
                    examination=self.exam,
                    total_marks=Decimal('4.00'),
                    max_marks=Decimal('4.00'),
                    correct_count=1,
                    accuracy_percentage=Decimal('100.00'),
                    is_released_to_student=False,
                )

                dash_locked = c_stu.get(reverse('students:dashboard')).content.decode('utf-8')
                self.assertIn('student-rank-section', dash_locked)
                self.assertNotIn('Overall Released Rank', dash_locked)
                self.assertNotIn('Rank #1', dash_locked)
                self.assertIn(stu_avatar_url, dash_locked)

                prof_locked = c_stu.get(reverse('students:profile')).content.decode('utf-8')
                self.assertIn('No released examination rankings yet', prof_locked)

                # Admin releases exam results -> Rank section + Scoreboard show Rank #1 and uploaded photo
                self.exam.results_published_to_students = True
                self.exam.save(update_fields=['results_published_to_students'])

                dash_open = c_stu.get(reverse('students:dashboard')).content.decode('utf-8')
                self.assertIn('Overall Released Rank', dash_open)
                self.assertIn('#1', dash_open)
                self.assertIn('100.0%', dash_open)

                prof_open = c_stu.get(reverse('students:profile')).content.decode('utf-8')
                self.assertIn('Overall Released Rank', prof_open)
                self.assertIn('#1 / 1', prof_open)
                self.assertIn(stu_avatar_url, prof_open)

                sb_html = c_stu.get(reverse('students:scoreboard')).content.decode('utf-8')
                self.assertIn(stu_avatar_url, sb_html)
                self.assertIn('Rank #1', sb_html)

    def test_admin_cascade_apis_handle_empty_and_invalid_ids_gracefully(self):
        c_adm = Client()
        c_adm.force_login(self.admin)
        for url in [
            reverse('administrators:api_chapters'),
            reverse('administrators:api_chapters') + '?subject_id=',
            reverse('administrators:api_chapters') + '?subject_id=abc',
            reverse('administrators:api_topics'),
            reverse('administrators:api_topics') + '?chapter_id=',
            reverse('administrators:api_topics') + '?chapter_id=invalid',
        ]:
            resp = c_adm.get(url)
            self.assertEqual(resp.status_code, 200, f'Expected 200 for {url}')

    def test_question_edit_csv_import_publish_validation_and_safe_exam_archive(self):
        c_adm = Client()
        c_adm.force_login(self.admin)

        # 1. Editing an existing question via POST succeeds without NameError and saves updated answer
        edit_resp = c_adm.post(reverse('administrators:question_edit', args=[self.q.id]), {
            'exam_type': self.q.exam_type,
            'subject': self.physics.id,
            'chapter': self.chapter.id,
            'question_type': 'SINGLE_MCQ',
            'difficulty': 'DIFFICULT',
            'statement': 'Updated statement for Gauss law verification in mock test.',
            'option_a': 'Zero flux',
            'option_b': 'q/eps0',
            'option_c': '2q/eps0',
            'option_d': '4q/eps0',
            'correct_single_option': 'B',
            'explanation': 'Updated derivation explanation.',
            'positive_marks': '4.00',
            'negative_marks': '1.00',
            'approval_status': 'APPROVED',
            'is_active': 'on',
        })
        self.assertRedirects(edit_resp, reverse('administrators:question_bank'))
        self.q.refresh_from_db()
        self.assertEqual(self.q.difficulty, 'DIFFICULT')
        self.assertEqual(self.q.correct_answer, {'option': 'B'})

        # 2. Sample CSV template download returns valid CSV
        sample_resp = c_adm.get(reverse('administrators:question_import_csv') + '?sample=1')
        self.assertEqual(sample_resp.status_code, 200)
        self.assertIn('exam_type,subject_code,chapter_name', sample_resp.content.decode('utf-8'))

        # 3. Bulk CSV import creates valid question, skips duplicate/invalid rows
        csv_body = (
            'exam_type,subject_code,chapter_name,question_type,difficulty,statement,'
            'option_a,option_b,option_c,option_d,correct_answer,explanation,positive_marks,negative_marks\n'
            'JEE_MAIN,PHY,Optics,SINGLE_MCQ,EASY,'
            'CSV test problem: find work done moving unit charge on an equipotential surface.,'
            'Zero,Positive,Negative,Infinite,A,Potential difference is zero.,4,1\n'
            'JEE_MAIN,UNKNOWN_SUB,Optics,SINGLE_MCQ,EASY,Bad subject row should skip.,A,B,C,D,A,Skip,4,1\n'
        )
        csv_upload = SimpleUploadedFile('batch.csv', csv_body.encode('utf-8'), content_type='text/csv')
        imp_resp = c_adm.post(
            reverse('administrators:question_import_csv'),
            {'csv_file': csv_upload, 'approve_immediately': '1'},
            follow=True,
        )
        self.assertContains(imp_resp, 'Imported 1 question(s) from CSV (1 skipped)')
        self.assertTrue(
            Question.objects.filter(statement__icontains='equipotential surface', approval_status='APPROVED').exists()
        )

        # 4. Publishing an exam containing an unapproved question is blocked cleanly
        unapproved_q = Question.objects.create(
            exam_type='JEE_MAIN',
            subject=self.physics,
            chapter=self.chapter,
            question_type='INTEGER',
            statement='Pending integer question that must block exam publication.',
            correct_answer={'value': 5},
            explanation='Integer answer is 5.',
            approval_status='PENDING',
            is_active=True,
        )
        ExaminationQuestion.objects.create(examination=self.exam, section=self.sec, question=unapproved_q, question_number=2)
        self.exam.status = 'DRAFT'
        self.exam.save(update_fields=['status'])

        pub_resp = c_adm.post(reverse('administrators:exam_toggle_publish', args=[self.exam.id]), follow=True)
        self.assertContains(pub_resp, 'unapproved or inactive')
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.status, 'DRAFT')

        # 5. Safe Archive vs Delete: exam with attempts is archived; exam without attempts is deleted
        temp_exam = Examination.objects.create(
            title='Unused Draft Exam',
            code='UNUSED-001',
            exam_type='JEE_MAIN',
            status='DRAFT',
            created_by=self.admin,
        )
        c_adm.post(reverse('administrators:exam_archive', args=[temp_exam.id]))
        self.assertFalse(Examination.objects.filter(pk=temp_exam.id).exists())

        ExaminationAttempt.objects.create(
            student=self.student,
            examination=self.exam,
            expires_at=timezone.now() + timedelta(hours=1),
            status=ExaminationAttempt.Status.SUBMITTED,
        )
        c_adm.post(reverse('administrators:exam_archive', args=[self.exam.id]))
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.status, Examination.Status.ARCHIVED)
        self.assertFalse(self.exam.is_active)

    def test_exam_builder_add_quantity_safe_remove_datetime_edit_and_ai_form_clean(self):
        from administrators.forms import AIGenerationForm

        c_adm = Client()
        c_adm.force_login(self.admin)

        for idx in range(1, 5):
            Question.objects.create(
                exam_type='JEE_MAIN',
                subject=self.physics,
                chapter=self.chapter,
                question_type=Question.QuestionType.INTEGER,
                statement=f'Approved bulk add question #{idx}',
                correct_answer={'value': idx},
                explanation=f'Explanation {idx}',
                approval_status=Question.ApprovalStatus.APPROVED,
                is_active=True,
                created_by=self.admin,
            )

        # Quick-add 3 approved questions to section via Exam Builder
        add_resp = c_adm.post(reverse('administrators:exam_builder', args=[self.exam.id]), {
            'action': 'add_quantity',
            'section_id': self.sec.id,
            'quantity': '3',
        }, follow=True)
        self.assertEqual(add_resp.status_code, 200)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.total_questions, 4)

        # Safe remove renumbering leaves contiguous 1..3
        mid_eq = self.exam.exam_questions.order_by('question_number')[1]
        rem_resp = c_adm.post(reverse('administrators:exam_builder', args=[self.exam.id]), {
            'action': 'remove_question',
            'exam_question_id': mid_eq.id,
        }, follow=True)
        self.assertEqual(rem_resp.status_code, 200)
        self.exam.refresh_from_db()
        self.assertEqual(list(self.exam.exam_questions.order_by('question_number').values_list('question_number', flat=True)), [1, 2, 3])

        # Edit examination datetime-local rendering preserves scheduled_end ISO T format
        self.exam.scheduled_end = timezone.now() + timedelta(days=1)
        self.exam.save(update_fields=['scheduled_end'])
        edit_html = c_adm.get(reverse('administrators:exam_edit', args=[self.exam.id])).content.decode('utf-8')
        expected_iso = timezone.localtime(self.exam.scheduled_end).strftime('%Y-%m-%dT%H:%M')
        self.assertIn(expected_iso, edit_html)

        # AIGenerationForm rejects mismatched subject/chapter
        chem = Subject.objects.create(name='Chemistry', code='CHM', display_order=2)
        bad_ai_form = AIGenerationForm({
            'exam_type': 'JEE_MAIN',
            'subject': chem.id,
            'chapter': self.chapter.id,
            'difficulty': 'MODERATE',
            'question_type': 'SINGLE_MCQ',
            'count': 3,
            'positive_marks': '4.00',
            'negative_marks': '1.00',
        })
        self.assertFalse(bad_ai_form.is_valid())
        self.assertIn('chapter', bad_ai_form.errors)

    def test_syllabus_governance_create_edit_toggle_and_safe_delete(self):
        c_adm = Client()
        c_adm.force_login(self.admin)

        url = reverse('administrators:syllabus')
        r_get = c_adm.get(url)
        self.assertEqual(r_get.status_code, 200)
        self.assertContains(r_get, 'Subjects, Chapters &amp; Syllabus Governance')

        # Create a chapter & topic
        c_adm.post(url, {
            'form_action': 'create_chapter',
            'subject': self.physics.id,
            'name': 'Wave Optics',
            'code': 'PHY-WOPT',
            'exam_relevance': Chapter.ExamRelevance.BOTH,
            'class_level': Chapter.ClassLevel.CLASS_12,
            'display_order': 2,
            'is_active': 'on',
        })
        new_ch = Chapter.objects.get(subject=self.physics, name='Wave Optics')

        c_adm.post(url, {
            'form_action': 'create_topic',
            'chapter': new_ch.id,
            'name': 'Young Double Slit Experiment',
            'is_active': 'on',
        })
        self.assertTrue(new_ch.topics.filter(name='Young Double Slit Experiment').exists())

        # Edit chapter
        c_adm.post(url, {
            'form_action': 'edit_chapter',
            'chapter_id': new_ch.id,
            'subject': self.physics.id,
            'name': 'Wave Optics & Interference',
            'code': 'PHY-WOPT2',
            'exam_relevance': Chapter.ExamRelevance.ALL,
            'class_level': Chapter.ClassLevel.BOTH,
            'display_order': 3,
            'is_active': 'on',
        })
        new_ch.refresh_from_db()
        self.assertEqual(new_ch.name, 'Wave Optics & Interference')
        self.assertEqual(new_ch.exam_relevance, Chapter.ExamRelevance.ALL)

        # Toggle chapter active status
        c_adm.post(url, {'form_action': 'toggle_chapter', 'chapter_id': new_ch.id})
        new_ch.refresh_from_db()
        self.assertFalse(new_ch.is_active)

        # Linked chapter (self.chapter has self.q) cannot be deleted; unused chapter can be deleted
        c_adm.post(url, {'form_action': 'delete_chapter', 'chapter_id': self.chapter.id})
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.id).exists())

        c_adm.post(url, {'form_action': 'delete_chapter', 'chapter_id': new_ch.id})
        self.assertFalse(Chapter.objects.filter(pk=new_ch.id).exists())
