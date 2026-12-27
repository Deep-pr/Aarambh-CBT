from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.utils import timezone
from accounts.models import User
from ai_engine.daily_scheduler import (
    ensure_daily_questions_for_today,
    ensure_periodic_rotations,
    get_periodic_refresh_context,
)
from ai_engine.models import DailyQuestionRun, DailyQuestionSchedule, PeriodicTestRotation
from examinations.models import Examination, ExaminationAttempt
from ai_engine.providers import AIProviderError, invoke_ai_provider
from ai_engine.service import RateLimitExceededError, generate_and_queue_questions
from ai_engine.validator import sanitize_svg, validate_generated_question
from questions.models import Chapter, Question, QuestionOption, Subject


@override_settings(AI_PROVIDER='mock')
class AIEngineValidationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='ai_admin',
            email='ai_admin@test.local',
            password='Password123!',
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.math = Subject.objects.create(name='Mathematics', code='MAT', display_order=3)
        self.chapter = Chapter.objects.create(subject=self.math, name='Calculus')

    def test_all_eight_question_types_generate_and_validate(self):
        for q_type, _ in Question.QuestionType.choices:
            batch, created_qs, errors = generate_and_queue_questions(
                admin_user=self.admin,
                exam_type=Question.ExamType.JEE_ADVANCED,
                subject=self.math,
                chapter=self.chapter,
                topic=None,
                difficulty=Question.Difficulty.MODERATE,
                question_type=q_type,
                count=1,
                positive_marks=Decimal('4.00'),
                negative_marks=Decimal('1.00'),
            )
            self.assertEqual(len(created_qs), 1, f'Failed for {q_type}: {errors}')
            self.assertEqual(created_qs[0].approval_status, Question.ApprovalStatus.PENDING)

    def test_duplicate_and_malformed_questions_rejected(self):
        seen = set()
        valid_payload = {
            'comprehension_passage': '',
            'statement': 'Unique integral problem $\\int_0^1 x^2 dx = ?$',
            'options': [
                {'label': 'A', 'text': '1/2'},
                {'label': 'B', 'text': '1/3'},
                {'label': 'C', 'text': '1/4'},
                {'label': 'D', 'text': '1'},
            ],
            'correct_answer': {'option': 'B'},
            'explanation': 'Integrating $x^2$ from 0 to 1 gives $1/3$.',
        }
        ok1, _, err1 = validate_generated_question(valid_payload, Question.QuestionType.SINGLE_MCQ, seen)
        self.assertTrue(ok1, err1)
        # Same question repeated in same batch -> rejected as duplicate
        ok2, _, err2 = validate_generated_question(valid_payload, Question.QuestionType.SINGLE_MCQ, seen)
        self.assertFalse(ok2)
        self.assertIn('Duplicate', err2)

        # Malformed integer question
        ok3, _, err3 = validate_generated_question(
            {
                'statement': 'Compute the integer value of $2.5 + 1$.',
                'correct_answer': {'value': 3.5},
                'explanation': 'Must fail integer check.',
            },
            Question.QuestionType.INTEGER,
            seen,
        )
        self.assertFalse(ok3)
        self.assertIn('integer', err3.lower())

    def test_rate_limit_enforced(self):
        with self.settings(AI_RATE_LIMIT_PER_MINUTE=2):
            for _ in range(2):
                generate_and_queue_questions(
                    admin_user=self.admin,
                    exam_type=Question.ExamType.JEE_MAIN,
                    subject=self.math,
                    chapter=self.chapter,
                    topic=None,
                    difficulty=Question.Difficulty.EASY,
                    question_type=Question.QuestionType.INTEGER,
                    count=1,
                    positive_marks=Decimal('4.00'),
                    negative_marks=Decimal('0.00'),
                )
            with self.assertRaises(RateLimitExceededError):
                generate_and_queue_questions(
                    admin_user=self.admin,
                    exam_type=Question.ExamType.JEE_MAIN,
                    subject=self.math,
                    chapter=self.chapter,
                    topic=None,
                    difficulty=Question.Difficulty.EASY,
                    question_type=Question.QuestionType.INTEGER,
                    count=1,
                    positive_marks=Decimal('4.00'),
                    negative_marks=Decimal('0.00'),
                )

    def test_daily_question_replenishment_runs_once_per_day_and_adds_new_questions_next_day(self):
        schedule = DailyQuestionSchedule.get_solo()
        schedule.questions_per_subject = 2
        schedule.is_enabled = True
        schedule.auto_publish_daily_test = False
        schedule.save()

        day1 = timezone.localdate()
        day2 = day1 + timedelta(days=1)

        run1, created1 = ensure_daily_questions_for_today(target_date=day1)
        self.assertTrue(created1)
        self.assertEqual(run1.questions_generated, 2)
        self.assertEqual(Question.objects.filter(approval_status=Question.ApprovalStatus.PENDING).count(), 2)
        self.assertEqual(run1.daily_exam.status, 'DRAFT')

        # Same day again without force -> idempotent, no duplicates
        run1_again, created1_again = ensure_daily_questions_for_today(target_date=day1)
        self.assertFalse(created1_again)
        self.assertEqual(run1_again.pk, run1.pk)

        # Enable auto-publish for day 2 -> exam is automatically published with its questions
        schedule.auto_publish_daily_test = True
        schedule.save()

        run2, created2 = ensure_daily_questions_for_today(target_date=day2)
        self.assertTrue(created2)
        self.assertEqual(run2.questions_generated, 2)
        self.assertEqual(DailyQuestionRun.objects.count(), 2)
        run2.daily_exam.refresh_from_db()
        self.assertEqual(run2.daily_exam.status, 'PUBLISHED')
        self.assertEqual(run2.daily_exam.total_questions, 2)
        # Companion daily test for the other configured track (JEE_MAIN & JEE_ADVANCED) is also published
        self.assertEqual(
            Examination.objects.filter(code__startswith=f'DAILY-{day2:%Y%m%d}', status='PUBLISHED').count(),
            2,
        )

    def test_sanitize_svg_strips_dangerous_tags_and_handlers(self):
        dirty = (
            '<svg viewBox="0 0 200 100" onload="alert(1)">'
            '<script>alert("xss")</script>'
            '<foreignObject><div>bad</div></foreignObject>'
            '<a href="javascript:alert(2)"><circle cx="50" cy="50" r="20" onclick="evil()"/></a>'
            '</svg>'
        )
        cleaned = sanitize_svg(dirty)
        self.assertTrue(cleaned.startswith('<svg'))
        self.assertNotIn('<script', cleaned.lower())
        self.assertNotIn('onload', cleaned.lower())
        self.assertNotIn('onclick', cleaned.lower())
        self.assertNotIn('foreignobject', cleaned.lower())
        self.assertNotIn('javascript:', cleaned.lower())
        self.assertIn('<circle', cleaned)

        self.assertEqual(sanitize_svg('<div onclick="x()">Not an SVG</div>'), '')

    @override_settings(
        AI_PROVIDER='gemini',
        AI_API_KEY='fake-key-for-test',
        AI_MODEL='primary-model',
        AI_FALLBACK_MODELS=['backup-model'],
        AI_FALLBACK_PROVIDER='',
        AI_FALLBACK_API_KEY='',
    )
    def test_ai_provider_fallback_to_secondary_model(self):
        calls = []

        def fake_invoke(provider, api_key, model, base_url, timeout, prompt):
            calls.append((provider, model))
            if model == 'primary-model':
                raise AIProviderError('Primary 429 rate limited')
            return {'questions': [{'statement': 'Backup succeeded'}]}, '{}', provider, model

        with patch('ai_engine.providers._invoke_single_provider', side_effect=fake_invoke):
            parsed, raw, prov_used, model_used = invoke_ai_provider(prompt='prompt', meta={})

        self.assertEqual(calls, [('gemini', 'primary-model'), ('gemini', 'backup-model')])
        self.assertEqual(model_used, 'backup-model')
        self.assertEqual(parsed['questions'][0]['statement'], 'Backup succeeded')

    def test_periodic_subject_3day_and_chapter_weekly_rotation_and_archive(self):
        schedule = DailyQuestionSchedule.get_solo()
        schedule.questions_per_subject = 2
        schedule.is_enabled = True
        schedule.save()

        day0 = timezone.localdate()
        rot1 = ensure_periodic_rotations(target_date=day0, admin_user=self.admin)
        sub_rot1 = rot1['THREE_DAY']
        chp_rot1 = rot1['WEEKLY']
        self.assertIsNotNone(sub_rot1)
        self.assertIsNotNone(chp_rot1)
        self.assertTrue(sub_rot1.is_current)
        self.assertTrue(chp_rot1.is_current)
        self.assertEqual(sub_rot1.examination.test_category, Examination.TestCategory.SUBJECT_WISE)
        self.assertEqual(chp_rot1.examination.test_category, Examination.TestCategory.CHAPTER_WISE)
        self.assertEqual(sub_rot1.examination.status, Examination.Status.PUBLISHED)
        self.assertEqual(chp_rot1.examination.status, Examination.Status.PUBLISHED)

        # Create a student attempt on the initial subject exam to confirm archiving preserves history
        student = User.objects.create_user(
            username='rot_stu',
            email='rot_stu@test.local',
            password='Password123!',
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        attempt = ExaminationAttempt.objects.create(
            student=student,
            examination=sub_rot1.examination,
            expires_at=timezone.now() + timedelta(hours=1),
            status=ExaminationAttempt.Status.SUBMITTED,
        )

        # Within window (+2 days): neither 3-day subject nor 7-day weekly chapter rotates
        rot_day2 = ensure_periodic_rotations(target_date=day0 + timedelta(days=2), admin_user=self.admin)
        self.assertEqual(rot_day2['THREE_DAY'].pk, sub_rot1.pk)
        self.assertEqual(rot_day2['WEEKLY'].pk, chp_rot1.pk)

        # At +3 days: Subject-wise rotates & archives old one, Weekly chapter stays unchanged
        rot_day3 = ensure_periodic_rotations(target_date=day0 + timedelta(days=3), admin_user=self.admin)
        sub_rot2 = rot_day3['THREE_DAY']
        self.assertNotEqual(sub_rot2.pk, sub_rot1.pk)
        self.assertEqual(rot_day3['WEEKLY'].pk, chp_rot1.pk)
        sub_rot1.refresh_from_db()
        sub_rot1.examination.refresh_from_db()
        self.assertFalse(sub_rot1.is_current)
        self.assertEqual(sub_rot1.examination.status, Examination.Status.ARCHIVED)
        self.assertTrue(ExaminationAttempt.objects.filter(pk=attempt.pk).exists())

        # At +7 days: Weekly chapter rotates and deletes unattempted previous weekly chapter test
        chp_exam1_id = chp_rot1.examination_id
        rot_day7 = ensure_periodic_rotations(target_date=day0 + timedelta(days=7), admin_user=self.admin)
        chp_rot2 = rot_day7['WEEKLY']
        self.assertNotEqual(chp_rot2.pk, chp_rot1.pk)
        self.assertFalse(Examination.objects.filter(pk=chp_exam1_id).exists())
        self.assertIn(f"{(day0 + timedelta(days=7)):%d %b %Y}", chp_rot2.examination.title)
        self.assertIn(f"{(day0 + timedelta(days=3)):%d %b %Y}", sub_rot2.examination.title)

        # Refresh context returns valid future ISO strings for all 3 cadences even if an existing rotation timestamp is stale
        PeriodicTestRotation.objects.filter(pk=sub_rot2.pk).update(next_refresh_at=timezone.now() - timedelta(hours=2))
        ctx = get_periodic_refresh_context()
        self.assertIn('daily_refresh_iso', ctx)
        self.assertIn('subject_refresh_iso', ctx)
        self.assertIn('chapter_refresh_iso', ctx)
        self.assertGreater(ctx['subject_refresh_at'], timezone.now())
        self.assertEqual(PeriodicTestRotation.objects.filter(is_current=True, cadence='THREE_DAY').count(), 1)
        self.assertEqual(PeriodicTestRotation.objects.filter(is_current=True, cadence='WEEKLY').count(), 1)

    def test_uniform_question_counts_and_marks_across_jee_main_advanced_and_neet(self):
        phy, _ = Subject.objects.get_or_create(code='PHY', defaults={'name': 'Physics', 'display_order': 1})
        chm, _ = Subject.objects.get_or_create(code='CHM', defaults={'name': 'Chemistry', 'display_order': 2})
        mat, _ = Subject.objects.get_or_create(code='MAT', defaults={'name': 'Mathematics', 'display_order': 3})
        bot, _ = Subject.objects.get_or_create(code='BOT', defaults={'name': 'Botany', 'display_order': 4})
        zoo, _ = Subject.objects.get_or_create(code='ZOO', defaults={'name': 'Zoology', 'display_order': 5})
        for sub in (phy, chm, mat, bot, zoo):
            ch, _ = Chapter.objects.get_or_create(subject=sub, name=f'{sub.name} Core')
            for i in range(12):
                q = Question.objects.create(
                    exam_type=Question.ExamType.ALL,
                    subject=sub,
                    chapter=ch,
                    question_type=Question.QuestionType.SINGLE_MCQ,
                    difficulty=Question.Difficulty.MODERATE,
                    statement=f'{sub.code} uniform bank Q{i + 1}',
                    correct_answer={'option': 'A'},
                    explanation='Standard',
                    approval_status=Question.ApprovalStatus.APPROVED,
                    created_by=self.admin,
                )
                QuestionOption.objects.create(question=q, label='A', text='1', is_correct=True, display_order=1)
                QuestionOption.objects.create(question=q, label='B', text='2', is_correct=False, display_order=2)
                QuestionOption.objects.create(question=q, label='C', text='3', is_correct=False, display_order=3)
                QuestionOption.objects.create(question=q, label='D', text='4', is_correct=False, display_order=4)

        schedule = DailyQuestionSchedule.get_solo()
        schedule.is_enabled = True
        schedule.exam_rotation = DailyQuestionSchedule.ExamRotation.ALL
        schedule.questions_per_subject = 5
        schedule.auto_publish_daily_test = True
        schedule.save()

        today = timezone.localdate()
        ensure_daily_questions_for_today(target_date=today, admin_user=self.admin)
        ensure_periodic_rotations(target_date=today, force=True, admin_user=self.admin)

        daily_exams = Examination.objects.filter(code__startswith=f'DAILY-{today:%Y%m%d}', status='PUBLISHED')
        self.assertEqual(set(daily_exams.values_list('exam_type', flat=True)), {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'})
        for ex in daily_exams:
            self.assertEqual(ex.total_questions, 15, ex.code)
            self.assertEqual(float(ex.total_marks), 60.0, ex.code)

        sub_exams = Examination.objects.filter(code__startswith=f'SUB3D-{today:%Y%m%d}', status='PUBLISHED')
        self.assertEqual(set(sub_exams.values_list('exam_type', flat=True)), {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'})
        for ex in sub_exams:
            self.assertEqual(ex.total_questions, 10, ex.code)
            self.assertEqual(float(ex.total_marks), 40.0, ex.code)

        chp_exams = Examination.objects.filter(code__startswith=f'CHP7D-{today:%Y%m%d}', status='PUBLISHED')
        self.assertEqual(set(chp_exams.values_list('exam_type', flat=True)), {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'})
        for ex in chp_exams:
            self.assertEqual(ex.total_questions, 5, ex.code)
            self.assertEqual(float(ex.total_marks), 20.0, ex.code)

        # Admin can decrease & increase question counts per section from Admin Console and resize active tests live
        from django.test import Client
        from django.urls import reverse

        admin_client = Client()
        admin_client.force_login(self.admin)
        dec_resp = admin_client.post(reverse('administrators:daily_schedule'), {
            'is_enabled': 'on',
            'exam_rotation': DailyQuestionSchedule.ExamRotation.ALL,
            'questions_per_subject': 5,
            'daily_exam_questions': 9,
            'subject_exam_questions': 6,
            'chapter_exam_questions': 3,
            'auto_create_daily_draft_exam': 'on',
            'auto_publish_daily_test': 'on',
        })
        self.assertRedirects(dec_resp, reverse('administrators:daily_schedule'))
        for ex in Examination.objects.filter(code__startswith=f'DAILY-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 9, ex.code)
            self.assertEqual(float(ex.total_marks), 36.0, ex.code)
        for ex in Examination.objects.filter(code__startswith=f'SUB3D-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 6, ex.code)
        for ex in Examination.objects.filter(code__startswith=f'CHP7D-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 3, ex.code)

        inc_resp = admin_client.post(reverse('administrators:daily_schedule'), {
            'is_enabled': 'on',
            'exam_rotation': DailyQuestionSchedule.ExamRotation.ALL,
            'questions_per_subject': 5,
            'daily_exam_questions': 12,
            'subject_exam_questions': 8,
            'chapter_exam_questions': 4,
            'auto_create_daily_draft_exam': 'on',
            'auto_publish_daily_test': 'on',
        })
        self.assertRedirects(inc_resp, reverse('administrators:daily_schedule'))
        for ex in Examination.objects.filter(code__startswith=f'DAILY-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 12, ex.code)
        for ex in Examination.objects.filter(code__startswith=f'SUB3D-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 8, ex.code)
        for ex in Examination.objects.filter(code__startswith=f'CHP7D-{today:%Y%m%d}', status='PUBLISHED'):
            self.assertEqual(ex.total_questions, 4, ex.code)

    def test_clean_ai_text_strips_html_tags_and_literal_newlines_preserving_latex(self):
        from ai_engine.validator import clean_ai_text

        cleaned = clean_ai_text(
            r'Consider <i>Bacillus thuringiensis</i> with $x < y$ and $\nu = 5$.\n1. Next line'
        )
        self.assertNotIn('<i>', cleaned)
        self.assertNotIn('</i>', cleaned)
        self.assertIn('Bacillus thuringiensis', cleaned)
        self.assertIn('$x < y$', cleaned)
        self.assertIn(r'$\nu = 5$.', cleaned)
        self.assertIn('\n1. Next line', cleaned)

    def test_ensure_math_delimiters_wraps_raw_latex_and_promotes_displaystyle(self):
        from ai_engine.validator import clean_ai_text
        from questions.math_utils import ensure_math_delimiters

        raw_solenoid = (
            r'\frac{\mu_0 N I}{2L} \left[ \frac{z + L/2}{\sqrt{R^2 + (z + L/2)^2}} '
            r'- \frac{z - L/2}{\sqrt{R^2 + (z - L/2)^2}} \right]'
        )
        cleaned = clean_ai_text(raw_solenoid)
        self.assertTrue(cleaned.startswith('$') and cleaned.endswith('$'))

        refined = ensure_math_delimiters(raw_solenoid, option_display=True)
        self.assertTrue(refined.startswith(r'$\displaystyle '))
        self.assertTrue(refined.endswith('$'))

        # Already-delimited prose keeps prose outside math spans intact
        mixed = ensure_math_delimiters(r'The field is $\frac{\mu_0 I}{2R}$ at the center.', option_display=True)
        self.assertEqual(mixed, r'The field is $\displaystyle \frac{\mu_0 I}{2R}$ at the center.')
