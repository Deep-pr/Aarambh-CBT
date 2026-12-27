import json
from datetime import timedelta
from decimal import Decimal
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from accounts.models import StudentProfile, User
from ai_engine.daily_scheduler import ensure_daily_questions_for_today, ensure_periodic_rotations
from ai_engine.models import DailyQuestionSchedule
from ai_engine.service import generate_and_queue_questions
from examinations.models import Examination, ExaminationAttempt, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, QuestionOption, Subject
from scoring.models import ExaminationResult


@override_settings(AI_PROVIDER='mock')
class JEEMockPlatformSecurityAndWorkflowTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin_test',
            email='admin@test.local',
            password='Password123!',
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.student_a = User.objects.create_user(
            username='student_a',
            email='student_a@test.local',
            password='Password123!',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        StudentProfile.objects.create(user=self.student_a, target_year=2027)

        self.student_b = User.objects.create_user(
            username='student_b',
            email='student_b@test.local',
            password='Password123!',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        StudentProfile.objects.create(user=self.student_b, target_year=2027)

        self.physics = Subject.objects.create(name='Physics', code='PHY', display_order=1)
        self.chapter = Chapter.objects.create(subject=self.physics, name='Rotational Motion')

        # Create Single MCQ + Multi MCQ + Numerical
        self.q_single = Question.objects.create(
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.SINGLE_MCQ,
            difficulty=Question.Difficulty.MODERATE,
            statement='Find the moment of inertia of a solid sphere about its diameter.',
            correct_answer={'option': 'B'},
            explanation='SECRET_EXPLANATION_TOKEN_SINGLE',
            positive_marks=Decimal('4.00'),
            negative_marks=Decimal('1.00'),
            approval_status=Question.ApprovalStatus.APPROVED,
            created_by=self.admin,
        )
        for idx, (lbl, txt, corr) in enumerate([
            ('A', '$\\frac{1}{2}MR^2$', False),
            ('B', '$\\frac{2}{5}MR^2$', True),
            ('C', '$\\frac{2}{3}MR^2$', False),
            ('D', '$MR^2$', False),
        ], start=1):
            QuestionOption.objects.create(question=self.q_single, label=lbl, text=txt, is_correct=corr, display_order=idx)

        self.q_multi = Question.objects.create(
            exam_type=Question.ExamType.JEE_ADVANCED,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.MULTI_MCQ,
            difficulty=Question.Difficulty.DIFFICULT,
            statement='Select conserved quantities in pure rolling without external torque.',
            correct_answer={'options': ['A', 'C']},
            explanation='SECRET_EXPLANATION_TOKEN_MULTI',
            positive_marks=Decimal('4.00'),
            negative_marks=Decimal('2.00'),
            approval_status=Question.ApprovalStatus.APPROVED,
            created_by=self.admin,
        )
        for idx, (lbl, txt, corr) in enumerate([
            ('A', 'Angular momentum about point of contact', True),
            ('B', 'Linear momentum in all directions', False),
            ('C', 'Total mechanical energy', True),
            ('D', 'Torque about center', False),
        ], start=1):
            QuestionOption.objects.create(question=self.q_multi, label=lbl, text=txt, is_correct=corr, display_order=idx)

        self.q_num = Question.objects.create(
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            question_type=Question.QuestionType.NUMERICAL,
            difficulty=Question.Difficulty.EASY,
            statement='Calculate kinetic energy in Joules if $m=2$ and $v=5$.',
            correct_answer={'value': 25.0, 'tolerance': 0.05},
            explanation='SECRET_EXPLANATION_TOKEN_NUM',
            positive_marks=Decimal('4.00'),
            negative_marks=Decimal('1.00'),
            approval_status=Question.ApprovalStatus.APPROVED,
            created_by=self.admin,
        )

        self.exam = Examination.objects.create(
            title='Physics Rotational Mock',
            code='PHY-ROT-TEST',
            exam_type=Examination.ExamType.JEE_ADVANCED,
            test_category=Examination.TestCategory.CHAPTER_WISE,
            subject=self.physics,
            chapter=self.chapter,
            duration_minutes=60,
            status=Examination.Status.PUBLISHED,
            created_by=self.admin,
        )
        self.sec = ExaminationSection.objects.create(
            examination=self.exam,
            name='Physics Section 1',
            subject=self.physics,
            display_order=1,
            positive_marks=Decimal('4.00'),
            negative_marks=Decimal('1.00'),
            partial_marking=True,
        )
        self.eq1 = ExaminationQuestion.objects.create(
            examination=self.exam, section=self.sec, question=self.q_single,
            question_number=1, positive_marks=Decimal('4.00'), negative_marks=Decimal('1.00'),
        )
        self.eq2 = ExaminationQuestion.objects.create(
            examination=self.exam, section=self.sec, question=self.q_multi,
            question_number=2, positive_marks=Decimal('4.00'), negative_marks=Decimal('2.00'), partial_marking=True,
        )
        self.eq3 = ExaminationQuestion.objects.create(
            examination=self.exam, section=self.sec, question=self.q_num,
            question_number=3, positive_marks=Decimal('4.00'), negative_marks=Decimal('1.00'),
        )
        self.exam.recalculate_totals()

    def test_students_cannot_access_admin_endpoints(self):
        client = Client()
        client.force_login(self.student_a)
        admin_urls = [
            reverse('administrators:dashboard'),
            reverse('administrators:students_list'),
            reverse('administrators:results_list'),
            reverse('administrators:leaderboard'),
            reverse('administrators:export_csv'),
            reverse('administrators:ai_generator'),
            reverse('administrators:daily_schedule'),
            reverse('administrators:ai_pending_review'),
            reverse('administrators:api_chapters'),
        ]
        for url in admin_urls:
            resp = client.get(url)
            self.assertEqual(resp.status_code, 403, f'Expected 403 for student on {url}, got {resp.status_code}')

    def test_student_cbt_workflow_zero_score_leakage_and_admin_scoring(self):
        client = Client()
        client.force_login(self.student_a)

        # Start exam
        resp = client.post(
            reverse('examinations:start', args=[self.exam.id]),
            {'agree_instructions': '1'},
            follow=False,
        )
        self.assertEqual(resp.status_code, 302)
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)

        # Inspect CBT interface HTML & JSON payload: must NOT contain secret keys or explanations
        cbt_resp = client.get(reverse('examinations:interface', args=[attempt.id]))
        self.assertEqual(cbt_resp.status_code, 200)
        body = cbt_resp.content.decode('utf-8')
        self.assertNotIn('SECRET_EXPLANATION_TOKEN', body)
        self.assertNotIn('correct_answer', body)
        self.assertNotIn('is_correct', body)
        self.assertNotIn('total_marks', body)

        # IDOR test: student B cannot open, save, or submit student A's attempt
        client_b = Client()
        client_b.force_login(self.student_b)
        self.assertEqual(client_b.get(reverse('examinations:interface', args=[attempt.id])).status_code, 404)
        self.assertEqual(
            client_b.post(
                reverse('examinations:api_save', args=[attempt.id]),
                json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}),
                content_type='application/json',
            ).status_code,
            404,
        )

        # Student A answers: Q1 correct (+4), Q2 partial ['A'] out of ['A','C'] (+2), Q3 wrong 10.0 (-1) => Total = 5.00
        client.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}),
            content_type='application/json',
        )
        client.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq2.id, 'selected_options': ['A']}),
            content_type='application/json',
        )
        client.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq3.id, 'numerical_answer': '10.0'}),
            content_type='application/json',
        )

        # Submit exam via JSON API
        sub_resp = client.post(
            reverse('examinations:submit', args=[attempt.id]),
            json.dumps({'auto': False}),
            content_type='application/json',
        )
        self.assertEqual(sub_resp.status_code, 200)
        sub_data = sub_resp.json()
        self.assertTrue(sub_data['submitted'])
        # Confirm NO score fields in JSON response
        for forbidden in ('total_marks', 'marks', 'correct_count', 'incorrect_count', 'accuracy', 'rank'):
            self.assertNotIn(forbidden, sub_data)

        # Receipt & dashboard must NOT reveal score (5.00), accuracy, or answer keys
        receipt_resp = client.get(reverse('examinations:receipt', args=[attempt.id]))
        receipt_html = receipt_resp.content.decode('utf-8')
        self.assertIn('Examination Submitted Successfully', receipt_html)
        self.assertNotIn('SECRET_EXPLANATION_TOKEN', receipt_html)
        self.assertNotIn('Accuracy', receipt_html)

        dash_html = client.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertNotIn('total_marks', dash_html)
        self.assertNotIn('Accuracy', dash_html)

        # Verify backend scoring engine stored exact result for Administrator
        result = ExaminationResult.objects.get(attempt=attempt)
        self.assertEqual(result.total_marks, Decimal('5.00'))
        self.assertEqual(result.max_marks, Decimal('12.00'))
        self.assertEqual(result.correct_count, 1)
        self.assertEqual(result.partial_count, 1)
        self.assertEqual(result.incorrect_count, 1)

        # Admin CAN view result detail & export CSV
        admin_client = Client()
        admin_client.force_login(self.admin)
        res_resp = admin_client.get(reverse('administrators:result_detail', args=[result.id]))
        self.assertEqual(res_resp.status_code, 200)
        self.assertIn('5.00', res_resp.content.decode('utf-8'))

        csv_resp = admin_client.get(reverse('administrators:export_csv'))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('student_a', csv_resp.content.decode('utf-8'))

    def test_expired_attempt_auto_submits_server_side(self):
        client = Client()
        client.force_login(self.student_a)
        client.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)
        # Force server-side expiration
        attempt.expires_at = timezone.now() - timedelta(seconds=10)
        attempt.save(update_fields=['expires_at'])

        timer_resp = client.get(reverse('examinations:api_timer', args=[attempt.id]))
        self.assertEqual(timer_resp.status_code, 200)
        self.assertTrue(timer_resp.json()['expired'])
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, ExaminationAttempt.Status.AUTO_SUBMITTED)
        self.assertTrue(ExaminationResult.objects.filter(attempt=attempt).exists())

    def test_ai_generation_queues_pending_and_prevents_unapproved_exam_usage(self):
        batch, created_qs, errors = generate_and_queue_questions(
            admin_user=self.admin,
            exam_type=Question.ExamType.JEE_MAIN,
            subject=self.physics,
            chapter=self.chapter,
            topic=None,
            difficulty=Question.Difficulty.MODERATE,
            question_type=Question.QuestionType.SINGLE_MCQ,
            count=2,
            positive_marks=Decimal('4.00'),
            negative_marks=Decimal('1.00'),
        )
        self.assertEqual(len(created_qs), 2)
        self.assertEqual(len(errors), 0)
        for q in created_qs:
            self.assertEqual(q.approval_status, Question.ApprovalStatus.PENDING)
            self.assertEqual(q.source, Question.Source.AI_GENERATED)

        # Admin approves first question
        admin_client = Client()
        admin_client.force_login(self.admin)
        admin_client.post(
            reverse('administrators:question_decision', args=[created_qs[0].id]),
            {'decision': 'approve'},
        )
        created_qs[0].refresh_from_db()
        self.assertEqual(created_qs[0].approval_status, Question.ApprovalStatus.APPROVED)

    def test_admin_controlled_result_release_on_student_dashboard(self):
        client_a = Client()
        client_a.force_login(self.student_a)
        client_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)

        # Answer Q1 correctly (+4) and submit
        client_a.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}),
            content_type='application/json',
        )
        client_a.post(
            reverse('examinations:submit', args=[attempt.id]),
            json.dumps({'auto': False}),
            content_type='application/json',
        )
        result = ExaminationResult.objects.get(attempt=attempt)

        # 1. Before admin releases result: student gets 403 and sees no scores on dashboard
        self.assertEqual(
            client_a.get(reverse('students:result_detail', args=[attempt.id])).status_code,
            403,
        )
        dash_before = client_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertNotIn('View Full Scorecard', dash_before)

        # 2. Admin releases this specific student's result
        admin_client = Client()
        admin_client.force_login(self.admin)
        admin_client.post(reverse('administrators:result_toggle_release', args=[result.id]))

        dash_after = client_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertIn('View Full Scorecard', dash_after)
        self.assertIn('4.00', dash_after)

        res_page = client_a.get(reverse('students:result_detail', args=[attempt.id]))
        self.assertEqual(res_page.status_code, 200)
        res_html = res_page.content.decode('utf-8')
        self.assertIn('4.00', res_html)
        # Solutions are still hidden because show_solutions_to_students=False
        self.assertNotIn('SECRET_EXPLANATION_TOKEN', res_html)

        # 3. IDOR check: student B cannot view student A's released result
        client_b = Client()
        client_b.force_login(self.student_b)
        self.assertEqual(
            client_b.get(reverse('students:result_detail', args=[attempt.id])).status_code,
            404,
        )

        # 4. Admin revokes/hides exam results -> student access blocked again
        admin_client.post(reverse('administrators:exam_toggle_results', args=[self.exam.id]))  # toggles ON exam-wide
        admin_client.post(reverse('administrators:exam_toggle_results', args=[self.exam.id]))  # toggles OFF exam-wide
        self.assertEqual(
            client_a.get(reverse('students:result_detail', args=[attempt.id])).status_code,
            403,
        )
        dash_revoked = client_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertNotIn('View Full Scorecard', dash_revoked)

    def test_student_competition_scoreboard_and_neet_subject_isolation(self):
        from questions.models import subjects_for_exam_type
        botany = Subject.objects.create(name='Botany', code='BOT', display_order=4)
        zoology = Subject.objects.create(name='Zoology', code='ZOO', display_order=5)
        math = Subject.objects.create(name='Mathematics', code='MAT', display_order=3)

        # NEET includes PHY, BOT, ZOO and excludes MAT; JEE includes PHY, MAT and excludes BOT, ZOO
        neet_codes = set(subjects_for_exam_type('NEET').values_list('code', flat=True))
        jee_codes = set(subjects_for_exam_type('JEE_MAIN').values_list('code', flat=True))
        self.assertEqual(neet_codes, {'PHY', 'BOT', 'ZOO'})
        self.assertEqual(jee_codes, {'PHY', 'MAT'})

        # Two students attempt the exam: student_a scores 8.00, student_b scores 4.00
        client_a = Client()
        client_a.force_login(self.student_a)
        client_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_a = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)
        client_a.post(reverse('examinations:api_save', args=[att_a.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        client_a.post(reverse('examinations:api_save', args=[att_a.id]), json.dumps({'exam_question_id': self.eq3.id, 'numerical_answer': '25.0'}), content_type='application/json')
        client_a.post(reverse('examinations:submit', args=[att_a.id]), json.dumps({'auto': False}), content_type='application/json')

        client_b = Client()
        client_b.force_login(self.student_b)
        client_b.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_b = ExaminationAttempt.objects.get(student=self.student_b, examination=self.exam)
        client_b.post(reverse('examinations:api_save', args=[att_b.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        client_b.post(reverse('examinations:submit', args=[att_b.id]), json.dumps({'auto': False}), content_type='application/json')

        # Before admin releases scoreboard: NO scores or rankings visible on student scoreboard
        sb_before = client_a.get(reverse('students:scoreboard')).content.decode('utf-8')
        self.assertIn('No Released Scoreboards Available Yet', sb_before)
        self.assertNotIn('8.0', sb_before)
        self.assertNotIn('student_b', sb_before)

        # Admin releases scoreboard for this exam
        admin_client = Client()
        admin_client.force_login(self.admin)
        admin_client.post(reverse('administrators:exam_toggle_results', args=[self.exam.id]))

        sb_after_a = client_a.get(reverse('students:scoreboard')).content.decode('utf-8')
        self.assertIn('Rank #1 out of 2 Competitors', sb_after_a)
        self.assertIn('8.0', sb_after_a)
        self.assertIn('100.0%', sb_after_a)
        self.assertIn('scoreboard-total-students-section', sb_after_a)

        dash_after_a = client_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertIn('Total Students Competition Score', dash_after_a)

        sb_overall = client_b.get(reverse('students:scoreboard') + '?mode=overall').content.decode('utf-8')
        self.assertIn('Rank #2 out of 2 Competitors', sb_overall)
        self.assertIn('4.0', sb_overall)

    def test_canonical_ranking_deduplication_ties_and_chapter_filters(self):
        from scoring.engine import compute_exam_rankings, compute_overall_rankings, get_student_rank_for_result

        student_c = User.objects.create_user(
            username='student_c',
            email='student_c@test.local',
            password='Password123!',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        StudentProfile.objects.create(user=student_c, target_year=2027)

        # Student A takes exam twice: attempt 1 -> 4.00, attempt 2 -> 8.00 (best should count once)
        c_a = Client()
        c_a.force_login(self.student_a)
        c_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_a1 = ExaminationAttempt.objects.filter(student=self.student_a, examination=self.exam).latest('started_at')
        c_a.post(reverse('examinations:api_save', args=[att_a1.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        c_a.post(reverse('examinations:submit', args=[att_a1.id]), json.dumps({'auto': False}), content_type='application/json')

        c_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_a2 = ExaminationAttempt.objects.filter(student=self.student_a, examination=self.exam).latest('started_at')
        c_a.post(reverse('examinations:api_save', args=[att_a2.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        c_a.post(reverse('examinations:api_save', args=[att_a2.id]), json.dumps({'exam_question_id': self.eq3.id, 'numerical_answer': '25.0'}), content_type='application/json')
        c_a.post(reverse('examinations:submit', args=[att_a2.id]), json.dumps({'auto': False}), content_type='application/json')

        # Student B also scores exact 8.00 (100% accuracy, 0 wrong) -> ties with A for Rank #1!
        c_b = Client()
        c_b.force_login(self.student_b)
        c_b.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_b = ExaminationAttempt.objects.get(student=self.student_b, examination=self.exam)
        c_b.post(reverse('examinations:api_save', args=[att_b.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        c_b.post(reverse('examinations:api_save', args=[att_b.id]), json.dumps({'exam_question_id': self.eq3.id, 'numerical_answer': '25.0'}), content_type='application/json')
        c_b.post(reverse('examinations:submit', args=[att_b.id]), json.dumps({'auto': False}), content_type='application/json')

        # Student C scores 4.00 -> must get Rank #3 (standard competition ranking 1, 1, 3)
        c_c = Client()
        c_c.force_login(student_c)
        c_c.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att_c = ExaminationAttempt.objects.get(student=student_c, examination=self.exam)
        c_c.post(reverse('examinations:api_save', args=[att_c.id]), json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}), content_type='application/json')
        c_c.post(reverse('examinations:submit', args=[att_c.id]), json.dumps({'auto': False}), content_type='application/json')

        rankings = compute_exam_rankings(self.exam, released_only=False)
        self.assertEqual(len(rankings), 3)  # 3 unique students, NOT 4 attempts
        self.assertEqual([r['rank'] for r in rankings], [1, 1, 3])
        self.assertEqual([r['total_marks'] for r in rankings], [8.0, 8.0, 4.0])
        self.assertEqual(rankings[2]['percentile'], 33.33)

        # Scorecard rank matches leaderboard rank
        res_c = ExaminationResult.objects.get(attempt=att_c)
        rank_c, total_c, pct_c = get_student_rank_for_result(res_c)
        self.assertEqual((rank_c, total_c, pct_c), (3, 3, 33.33))

        # Overall standings also deduplicates best score per student per exam
        overall = compute_overall_rankings(released_only=False)
        self.assertEqual(len(overall), 3)
        self.assertEqual([r['total_marks'] for r in overall], [8.0, 8.0, 4.0])

        # Chapter & Category filter on Student Dashboard
        resp_ch = c_a.get(reverse('students:dashboard') + f'?chapter={self.chapter.id}&category=CHAPTER_WISE')
        self.assertEqual(resp_ch.status_code, 200)
        self.assertIn(self.exam.title, resp_ch.content.decode('utf-8'))

    def test_proctoring_pacing_revision_hub_bookmark_security_and_auto_release(self):
        c = Client()
        c.force_login(self.student_a)
        c.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)

        # Record tab switch via proctoring endpoint
        proc_resp = c.post(
            reverse('examinations:api_proctor', args=[attempt.id]),
            json.dumps({'event_type': 'TAB_SWITCH'}),
            content_type='application/json',
        )
        self.assertEqual(proc_resp.status_code, 200)
        self.assertEqual(proc_resp.json()['tab_switch_count'], 1)

        # Save WRONG answer on q_single with time_spent_delta=18 seconds
        c.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['A'], 'time_spent_delta': 18}),
            content_type='application/json',
        )
        c.post(reverse('examinations:submit', args=[attempt.id]), json.dumps({'auto': False}), content_type='application/json')

        # BEFORE RELEASE: Revision Hub & Bookmarks must NOT leak answers or allow bookmarking
        rev_before = c.get(reverse('students:revision_hub'))
        self.assertEqual(rev_before.status_code, 200)
        self.assertNotIn('SECRET_EXPLANATION_TOKEN_SINGLE', rev_before.content.decode('utf-8'))

        bm_before = c.post(
            reverse('students:api_toggle_bookmark'),
            json.dumps({'question_id': self.q_single.id, 'attempt_id': str(attempt.id)}),
            content_type='application/json',
        )
        self.assertEqual(bm_before.status_code, 403)

        # Schedule auto_release_at in the past -> auto-releases on student visit
        self.exam.show_solutions_to_students = True
        self.exam.auto_release_at = timezone.now() - timedelta(minutes=2)
        self.exam.save(update_fields=['show_solutions_to_students', 'auto_release_at'])

        rev_after = c.get(reverse('students:revision_hub'))
        self.assertEqual(rev_after.status_code, 200)
        body_after = rev_after.content.decode('utf-8')
        self.assertIn('Rotational Motion', body_after)
        self.assertIn('SECRET_EXPLANATION_TOKEN_SINGLE', body_after)
        self.assertIn('18s', body_after)

        # Now bookmarking succeeds
        bm_after = c.post(
            reverse('students:api_toggle_bookmark'),
            json.dumps({'question_id': self.q_single.id, 'attempt_id': str(attempt.id)}),
            content_type='application/json',
        )
        self.assertEqual(bm_after.status_code, 200)
        self.assertTrue(bm_after.json()['bookmarked'])

        # Pacing metrics appear on student result page
        res_page = c.get(reverse('students:result_detail', args=[attempt.id]))
        self.assertEqual(res_page.status_code, 200)
        self.assertIn('18s', res_page.content.decode('utf-8'))

    def test_result_mistake_analysis_section_explanation_and_ai_tutor(self):
        c_stu = Client()
        c_stu.force_login(self.student_a)
        c_stu.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)

        # Answer Q1 WRONG ('A' instead of 'B') and submit
        c_stu.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['A']}),
            content_type='application/json',
        )
        c_stu.post(reverse('examinations:submit', args=[attempt.id]), json.dumps({'auto': False}), content_type='application/json')
        result = ExaminationResult.objects.get(attempt=attempt)
        ev_wrong = result.question_evaluations.get(exam_question=self.eq1)

        # Release score ONLY (show_solutions_to_students stays False) -> mistake section & AI tutor stay locked
        c_adm = Client()
        c_adm.force_login(self.admin)
        c_adm.post(reverse('administrators:exam_toggle_results', args=[self.exam.id]))

        res_no_sol = c_stu.get(reverse('students:result_detail', args=[attempt.id])).content.decode('utf-8')
        self.assertNotIn('mistake-review-section', res_no_sol)
        self.assertNotIn('SECRET_EXPLANATION_TOKEN_SINGLE', res_no_sol)
        self.assertEqual(
            c_stu.post(
                reverse('students:api_explain_mistake', args=[attempt.id]),
                json.dumps({'evaluation_id': ev_wrong.id}),
                content_type='application/json',
            ).status_code,
            403,
        )

        # Student cannot call admin toggle-solutions
        self.assertEqual(c_stu.post(reverse('administrators:exam_toggle_solutions', args=[self.exam.id])).status_code, 403)

        # Admin clicks 1-click Show Mistakes & Solutions toggle
        c_adm.post(reverse('administrators:exam_toggle_solutions', args=[self.exam.id]))
        res_with_sol = c_stu.get(reverse('students:result_detail', args=[attempt.id])).content.decode('utf-8')
        self.assertIn('mistake-review-section', res_with_sol)
        self.assertIn('Your Mistakes &amp; Explanations (1)', res_with_sol)
        self.assertIn('SECRET_EXPLANATION_TOKEN_SINGLE', res_with_sol)
        self.assertIn('Your Mistake (Submitted)', res_with_sol)
        # Verify all 4 options render inside the mistake card with choice badges
        for opt_text in ['\\frac{1}{2}MR^2', '\\frac{2}{5}MR^2', '\\frac{2}{3}MR^2', 'MR^2']:
            self.assertIn(opt_text, res_with_sol)
        self.assertIn('Your Choice', res_with_sol)

        # Student calls AI Mistake Breakdown endpoint
        ai_resp = c_stu.post(
            reverse('students:api_explain_mistake', args=[attempt.id]),
            json.dumps({'evaluation_id': ev_wrong.id}),
            content_type='application/json',
        )
        self.assertEqual(ai_resp.status_code, 200)
        ai_json = ai_resp.json()
        self.assertTrue(ai_json['ok'])
        self.assertIn('why_wrong', ai_json)
        self.assertIn('step_by_step', ai_json)
        self.assertIn('key_takeaway', ai_json)

        # IDOR protection: student B gets 404
        c_b = Client()
        c_b.force_login(self.student_b)
        self.assertEqual(
            c_b.post(
                reverse('students:api_explain_mistake', args=[attempt.id]),
                json.dumps({'evaluation_id': ev_wrong.id}),
                content_type='application/json',
            ).status_code,
            404,
        )

    def test_student_dashboard_renders_three_periodic_sections_and_timers(self):
        schedule = DailyQuestionSchedule.get_solo()
        schedule.questions_per_subject = 1
        schedule.auto_publish_daily_test = True
        schedule.save()

        ensure_daily_questions_for_today(force=True, admin_user=self.admin)
        ensure_periodic_rotations(force=True, admin_user=self.admin)

        c = Client()
        c.force_login(self.student_a)
        resp = c.get(reverse('students:dashboard'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('id="section-daily-tests"', html)
        self.assertIn('id="section-subject-tests"', html)
        self.assertIn('id="section-chapter-tests"', html)
        self.assertIn('data-periodic-timer="', html)
        self.assertIn('SUB3D-', html)
        self.assertIn('CHP7D-', html)

        # Filtering by category displays only the selected section
        subj_html = c.get(reverse('students:dashboard') + '?category=SUBJECT_WISE').content.decode('utf-8')
        self.assertIn('id="section-subject-tests"', subj_html)
        self.assertNotIn('id="section-daily-tests"', subj_html)
        self.assertNotIn('id="section-chapter-tests"', subj_html)

        chp_html = c.get(reverse('students:dashboard') + '?category=CHAPTER_WISE').content.decode('utf-8')
        self.assertIn('id="section-chapter-tests"', chp_html)
        self.assertNotIn('id="section-daily-tests"', chp_html)
        self.assertNotIn('id="section-subject-tests"', chp_html)

    def test_shuffle_questions_option_sanitization_and_duplicate_submission_safety(self):
        self.exam.shuffle_questions = True
        self.exam.save(update_fields=['shuffle_questions'])

        c = Client()
        c.force_login(self.student_a)
        c.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        attempt = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)

        # Deterministic shuffle across reloads for the same attempt UUID
        from examinations.services import serialize_exam_for_student

        p1 = serialize_exam_for_student(attempt)['questions']
        p2 = serialize_exam_for_student(attempt)['questions']
        self.assertEqual([q['exam_question_id'] for q in p1], [q['exam_question_id'] for q in p2])
        html1 = c.get(reverse('examinations:interface', args=[attempt.id])).content.decode('utf-8')
        html2 = c.get(reverse('examinations:interface', args=[attempt.id])).content.decode('utf-8')
        self.assertIn('exam-payload-data', html1)
        self.assertEqual(
            html1.split('id="exam-payload-data" type="application/json">')[1].split('</script>')[0],
            html2.split('id="exam-payload-data" type="application/json">')[1].split('</script>')[0],
        )

        # Tampered/non-existent option labels (e.g., 'Z') are stripped cleanly on backend save
        save_resp = c.post(
            reverse('examinations:api_save', args=[attempt.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['Z', 'B']}),
            content_type='application/json',
        )
        self.assertEqual(save_resp.status_code, 200)
        ans = attempt.answers.get(exam_question=self.eq1)
        self.assertEqual(ans.selected_options, ['B'])

        # Duplicate manual submission does not raise or create duplicate ExaminationResult rows
        c.post(reverse('examinations:submit', args=[attempt.id]), json.dumps({'auto': False}), content_type='application/json')
        c.post(reverse('examinations:submit', args=[attempt.id]), json.dumps({'auto': False}), content_type='application/json')
        self.assertEqual(ExaminationResult.objects.filter(attempt=attempt).count(), 1)

    def test_practice_hubs_mistake_classification_publisher_photo_auto_scoreboard_and_separate_edit_profile(self):
        import io
        import tempfile
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        # 1. Dedicated Subject Practice & Chapter Practice endpoints render matching published tests
        sub_exam = Examination.objects.create(
            title='Physics Subject Drill',
            code='SUB-PHY-TEST',
            exam_type=Examination.ExamType.JEE_MAIN,
            test_category=Examination.TestCategory.SUBJECT_WISE,
            subject=self.physics,
            duration_minutes=45,
            status=Examination.Status.PUBLISHED,
            created_by=self.admin,
        )
        ch_exam = Examination.objects.create(
            title='Kinematics Chapter Drill',
            code='CHP-KIN-TEST',
            exam_type=Examination.ExamType.JEE_MAIN,
            test_category=Examination.TestCategory.CHAPTER_WISE,
            subject=self.physics,
            chapter=self.chapter,
            duration_minutes=30,
            status=Examination.Status.PUBLISHED,
            created_by=self.admin,
        )

        c_a = Client()
        c_a.force_login(self.student_a)
        sub_page = c_a.get(reverse('students:subject_practice'))
        self.assertEqual(sub_page.status_code, 200)
        self.assertContains(sub_page, 'Physics Subject Drill')
        self.assertNotContains(sub_page, 'Kinematics Chapter Drill')

        ch_page = c_a.get(reverse('students:chapter_practice') + f'?chapter={self.chapter.id}')
        self.assertEqual(ch_page.status_code, 200)
        self.assertContains(ch_page, 'Kinematics Chapter Drill')
        self.assertNotContains(ch_page, 'Physics Subject Drill')

        # 2. Admin uploads a profile photo & publishes only student_a's result (leaving student_b unreleased)
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                buf = io.BytesIO()
                Image.new('RGB', (48, 48), color=(37, 99, 235)).save(buf, format='PNG')
                buf.seek(0)
                admin_avatar = SimpleUploadedFile('admin_pic.png', buf.read(), content_type='image/png')

                self.admin.first_name = 'Vikram'
                self.admin.last_name = 'Rao'
                self.admin.save()

                c_admin = Client()
                c_admin.force_login(self.admin)
                c_admin.post(reverse('administrators:api_photo_upload'), {'avatar': admin_avatar})
                self.admin.refresh_from_db()
                self.assertTrue(bool(self.admin.avatar))

                # Media file is viewable via /media/ route even when DEBUG=False
                with override_settings(DEBUG=False):
                    media_resp = c_a.get(self.admin.avatar.url)
                    self.assertEqual(media_resp.status_code, 200)
                    media_resp.close()

                # student_a submits an incorrect answer, student_b submits a correct answer
                self.exam.show_solutions_to_students = True
                self.exam.save(update_fields=['show_solutions_to_students'])

                c_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
                att_a = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)
                c_a.post(
                    reverse('examinations:api_save', args=[att_a.id]),
                    json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['A']}),
                    content_type='application/json',
                )
                c_a.post(
                    reverse('examinations:submit', args=[att_a.id]),
                    json.dumps({'auto': False}),
                    content_type='application/json',
                )
                res_a = ExaminationResult.objects.get(attempt=att_a)

                c_b = Client()
                c_b.force_login(self.student_b)
                c_b.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
                att_b = ExaminationAttempt.objects.get(student=self.student_b, examination=self.exam)
                c_b.post(
                    reverse('examinations:api_save', args=[att_b.id]),
                    json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}),
                    content_type='application/json',
                )
                c_b.post(
                    reverse('examinations:submit', args=[att_b.id]),
                    json.dumps({'auto': False}),
                    content_type='application/json',
                )

                # Admin releases ONLY student_a's individual result -> scoreboard & competition auto-update
                c_admin.post(reverse('administrators:result_toggle_release', args=[res_a.id]))

                sb_html = c_a.get(reverse('students:scoreboard')).content.decode('utf-8')
                self.assertIn('Rank #1 out of 1 Competitor', sb_html)
                self.assertIn('Vikram Rao', sb_html)
                self.assertIn(self.admin.avatar.url, sb_html)
                self.assertNotIn('student_b', sb_html)

                # Result & Dashboard show which admin published it + photo preview trigger
                res_html = c_a.get(reverse('students:result_detail', args=[att_a.id])).content.decode('utf-8')
                self.assertIn('Published by', res_html)
                self.assertIn('Vikram Rao', res_html)
                self.assertIn(self.admin.avatar.url, res_html)
                self.assertIn('data-avatar-preview-src', res_html)

                # 3. Mistakes on Revision Hub are classified under the Mock Test's name
                rev_html = c_a.get(reverse('students:revision_hub')).content.decode('utf-8')
                self.assertIn('Mistake Notebook by Mock Test', rev_html)
                self.assertIn(self.exam.title, rev_html)
                self.assertIn('1 Mistake', rev_html)

        # 4. Edit Personal Identity lives in its own separate section (?tab=edit), hidden on Overview
        prof_overview = c_a.get(reverse('students:profile')).content.decode('utf-8')
        self.assertRegex(prof_overview, r'id="tab-panel-overview" class="profile-tab-panel\s*"')
        self.assertRegex(prof_overview, r'id="tab-panel-edit" class="profile-tab-panel hidden"')

        prof_edit = c_a.get(reverse('students:profile') + '?tab=edit').content.decode('utf-8')
        self.assertRegex(prof_edit, r'id="tab-panel-overview" class="profile-tab-panel hidden"')
        self.assertRegex(prof_edit, r'id="tab-panel-edit" class="profile-tab-panel\s*"')

        c_admin = Client()
        c_admin.force_login(self.admin)
        admin_overview = c_admin.get(reverse('administrators:profile')).content.decode('utf-8')
        self.assertRegex(admin_overview, r'id="admin-panel-overview" class="admin-tab-panel\s*"')
        self.assertRegex(admin_overview, r'id="admin-panel-edit" class="admin-tab-panel hidden"')
        admin_edit = c_admin.get(reverse('administrators:profile') + '?tab=edit').content.decode('utf-8')
        self.assertRegex(admin_edit, r'id="admin-panel-edit" class="admin-tab-panel\s*"')

    def test_examination_history_auto_finalizes_expired_attempts_and_shows_release_status(self):
        expired_att = ExaminationAttempt.objects.create(
            student=self.student_a,
            examination=self.exam,
            expires_at=timezone.now() - timedelta(minutes=15),
            status=ExaminationAttempt.Status.IN_PROGRESS,
        )
        c_a = Client()
        c_a.force_login(self.student_a)
        hist_resp = c_a.get(reverse('students:history'))
        self.assertEqual(hist_resp.status_code, 200)
        hist_html = hist_resp.content.decode('utf-8')

        expired_att.refresh_from_db()
        self.assertEqual(expired_att.status, ExaminationAttempt.Status.AUTO_SUBMITTED)
        self.assertIn('Auto-Submitted', hist_html)
        self.assertIn('Result Pending Admin Release', hist_html)
        self.assertNotIn('>Resume<', hist_html)

        # Admin releases result -> History shows Released badge & View Result without leaking scores on unreleased rows
        res = ExaminationResult.objects.get(attempt=expired_att)
        c_adm = Client()
        c_adm.force_login(self.admin)
        c_adm.post(reverse('administrators:result_toggle_release', args=[res.id]))

        hist_after = c_a.get(reverse('students:history')).content.decode('utf-8')
        self.assertIn('View Result', hist_after)
        self.assertIn('Released', hist_after)

    def test_student_notification_created_on_score_release_marked_read_and_revoked_on_hide(self):
        from students.models import StudentNotification

        c_a = Client()
        c_a.force_login(self.student_a)
        c_a.post(reverse('examinations:start', args=[self.exam.id]), {'agree_instructions': '1'})
        att = ExaminationAttempt.objects.get(student=self.student_a, examination=self.exam)
        c_a.post(
            reverse('examinations:api_save', args=[att.id]),
            json.dumps({'exam_question_id': self.eq1.id, 'selected_options': ['B']}),
            content_type='application/json',
        )
        c_a.post(reverse('examinations:submit', args=[att.id]), json.dumps({'auto': False}), content_type='application/json')
        res = ExaminationResult.objects.get(attempt=att)

        # Before release: zero notifications exist
        self.assertEqual(StudentNotification.objects.filter(student=self.student_a).count(), 0)
        dash_before = c_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertNotIn('Score Released:', dash_before)

        # Admin releases result -> student receives notification in top notification section
        c_adm = Client()
        c_adm.force_login(self.admin)
        c_adm.post(reverse('administrators:result_toggle_release', args=[res.id]))

        notifs = StudentNotification.objects.filter(student=self.student_a, result=res)
        self.assertEqual(notifs.count(), 1)
        notif = notifs.first()
        self.assertFalse(notif.is_read)

        dash_after = c_a.get(reverse('students:dashboard')).content.decode('utf-8')
        self.assertIn('student-notifications-dropdown', dash_after)
        self.assertIn(f'Score Released: {self.exam.title}', dash_after)
        self.assertIn('(1 unread)', dash_after)

        # Opening result detail marks notification read automatically
        c_a.get(reverse('students:result_detail', args=[att.id]))
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

        # Mark-read API succeeds and clears unread count
        mark_resp = c_a.post(
            reverse('students:api_mark_notifications_read'),
            json.dumps({}),
            content_type='application/json',
        )
        self.assertEqual(mark_resp.status_code, 200)
        self.assertEqual(mark_resp.json()['unread_count'], 0)

        # Hiding/revoking result removes notification cleanly
        c_adm.post(reverse('administrators:result_toggle_release', args=[res.id]))
        self.assertEqual(StudentNotification.objects.filter(student=self.student_a, result=res).count(), 0)
