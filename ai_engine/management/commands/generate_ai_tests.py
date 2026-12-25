from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from accounts.models import User
from administrators.models import AdminActivityLog
from ai_engine.mock_bank import CURATED_JEE_QUESTIONS
from ai_engine.models import AIQuestionGeneration
from ai_engine.service import generate_and_queue_questions
from ai_engine.validator import validate_generated_question
from examinations.models import Examination, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, QuestionOption, Subject


class Command(BaseCommand):
    help = 'Generate AI-curated JEE Main & JEE Advanced questions (validated + approved) and assemble complete mock tests.'

    @transaction.atomic
    def handle(self, *args, **options):
        admin_user = User.objects.filter(role=User.Role.ADMIN).order_by('id').first()
        if not admin_user:
            self.stderr.write('No Administrator user found. Run seed_platform first.')
            return

        subjects = {s.code: s for s in Subject.objects.all()}
        chapters_by_name = {c.name: c for c in Chapter.objects.select_related('subject')}

        # 1. Process all curated AI practice questions through validator -> AIQuestionGeneration -> admin approval
        seen_hashes = set()
        created_by_key = {}

        batch_records = {}
        for item in CURATED_JEE_QUESTIONS:
            sub = subjects.get(item['subject_code'])
            ch = chapters_by_name.get(item['chapter'])
            if not sub or not ch:
                continue

            ok, clean_data, _ = validate_generated_question(item, item['question_type'], seen_hashes)
            if not ok or not clean_data:
                # Already exists in DB; retrieve it so exams can still reference it
                c_hash = Question.compute_content_hash(item['statement'], item.get('comprehension_passage', ''))
                existing_q = Question.objects.filter(content_hash=c_hash).first()
                if existing_q:
                    created_by_key.setdefault((item['subject_code'], item['exam_type'], item['question_type']), []).append(existing_q)
                continue

            batch_key = item['subject_code']
            if batch_key not in batch_records:
                batch_records[batch_key] = AIQuestionGeneration.objects.create(
                    requested_by=admin_user,
                    provider='ai_curated',
                    model_name='jee-curated-v1',
                    exam_type=item['exam_type'],
                    subject=sub,
                    chapter=ch,
                    difficulty=item['difficulty'],
                    question_type=item['question_type'],
                    requested_count=1,
                    generated_count=0,
                    positive_marks=Decimal('4.00'),
                    negative_marks=Decimal('1.00'),
                    status=AIQuestionGeneration.Status.SUCCESS,
                    prompt_summary=f"AI generation batch for {sub.name} (JEE Main & Advanced)",
                )
            batch = batch_records[batch_key]
            batch.requested_count = batch.generated_count + 1
            batch.generated_count += 1
            batch.save(update_fields=['requested_count', 'generated_count', 'updated_at'])

            pos = Decimal('4.00')
            neg = Decimal('2.00') if item['question_type'] == 'MULTI_MCQ' else Decimal('1.00')

            q = Question.objects.create(
                exam_type=item['exam_type'],
                subject=sub,
                chapter=ch,
                question_type=item['question_type'],
                difficulty=item['difficulty'],
                comprehension_passage=clean_data['comprehension_passage'],
                statement=clean_data['statement'],
                match_columns_json=clean_data['match_columns_json'],
                correct_answer=clean_data['correct_answer'],
                explanation=clean_data['explanation'],
                positive_marks=pos,
                negative_marks=neg,
                source=Question.Source.AI_GENERATED,
                approval_status=Question.ApprovalStatus.APPROVED,
                is_active=True,
                created_by=admin_user,
                approved_by=admin_user,
                approved_at=timezone.now(),
                ai_generation=batch,
            )
            for opt in clean_data['options']:
                QuestionOption.objects.create(
                    question=q,
                    label=opt['label'],
                    text=opt['text'],
                    is_correct=opt['is_correct'],
                    display_order=opt['display_order'],
                )

            created_by_key.setdefault((item['subject_code'], item['exam_type'], item['question_type']), []).append(q)

        # Helper to build an AI mock test cleanly
        def build_exam(code, title, exam_type, category, duration, subject_obj, section_specs):
            exam, created = Examination.objects.get_or_create(
                code=code,
                defaults={
                    'title': title,
                    'exam_type': exam_type,
                    'test_category': category,
                    'subject': subject_obj,
                    'duration_minutes': duration,
                    'description': f'AI-generated {title} featuring original JEE-standard problems.',
                    'status': Examination.Status.PUBLISHED,
                    'is_active': True,
                    'created_by': admin_user,
                },
            )
            if not created and exam.exam_questions.exists():
                return exam

            q_num = 1
            for order, (sec_name, sec_sub, pos, neg, partial, q_list) in enumerate(section_specs, start=1):
                if not q_list:
                    continue
                sec = ExaminationSection.objects.create(
                    examination=exam,
                    name=sec_name,
                    subject=sec_sub,
                    display_order=order,
                    positive_marks=pos,
                    negative_marks=neg,
                    partial_marking=partial,
                )
                for q_obj in q_list:
                    if ExaminationQuestion.objects.filter(examination=exam, question=q_obj).exists():
                        continue
                    ExaminationQuestion.objects.create(
                        examination=exam,
                        section=sec,
                        question=q_obj,
                        question_number=q_num,
                        positive_marks=pos,
                        negative_marks=neg,
                        partial_marking=partial,
                    )
                    q_num += 1
            exam.recalculate_totals()
            return exam

        # 2. Build JEE Main AI Full-Length Mock Test (30 Questions: 10 PHY + 10 CHM + 10 MAT)
        phy_main_mcq = list(Question.objects.filter(subject=subjects['PHY'], exam_type='JEE_MAIN', question_type='SINGLE_MCQ', source='AI_GENERATED', approval_status='APPROVED'))
        phy_main_num = list(Question.objects.filter(subject=subjects['PHY'], exam_type='JEE_MAIN', question_type='NUMERICAL', source='AI_GENERATED', approval_status='APPROVED'))
        chm_main_mcq = list(Question.objects.filter(subject=subjects['CHM'], exam_type='JEE_MAIN', question_type='SINGLE_MCQ', source='AI_GENERATED', approval_status='APPROVED'))
        chm_main_num = list(Question.objects.filter(subject=subjects['CHM'], exam_type='JEE_MAIN', question_type='NUMERICAL', source='AI_GENERATED', approval_status='APPROVED'))
        mat_main_mcq = list(Question.objects.filter(subject=subjects['MAT'], exam_type='JEE_MAIN', question_type='SINGLE_MCQ', source='AI_GENERATED', approval_status='APPROVED'))
        mat_main_num = list(Question.objects.filter(subject=subjects['MAT'], exam_type='JEE_MAIN', question_type='NUMERICAL', source='AI_GENERATED', approval_status='APPROVED'))

        jeem_ai = build_exam(
            code='JEEM-AI-01',
            title='AI-Generated JEE Main Full-Length Mock Test',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.FULL_LENGTH,
            duration=180,
            subject_obj=None,
            section_specs=[
                ('Physics - Section A (MCQ)', subjects['PHY'], Decimal('4.00'), Decimal('1.00'), False, phy_main_mcq),
                ('Physics - Section B (Numerical)', subjects['PHY'], Decimal('4.00'), Decimal('1.00'), False, phy_main_num),
                ('Chemistry - Section A (MCQ)', subjects['CHM'], Decimal('4.00'), Decimal('1.00'), False, chm_main_mcq),
                ('Chemistry - Section B (Numerical)', subjects['CHM'], Decimal('4.00'), Decimal('1.00'), False, chm_main_num),
                ('Mathematics - Section A (MCQ)', subjects['MAT'], Decimal('4.00'), Decimal('1.00'), False, mat_main_mcq),
                ('Mathematics - Section B (Numerical)', subjects['MAT'], Decimal('4.00'), Decimal('1.00'), False, mat_main_num),
            ],
        )

        # 3. Build JEE Advanced AI Full-Length Paper (Multi MCQ, Integer, Match, Assertion-Reason, Comprehension, Paragraph)
        phy_adv = list(Question.objects.filter(subject=subjects['PHY'], exam_type='JEE_ADVANCED', source='AI_GENERATED', approval_status='APPROVED'))
        chm_adv = list(Question.objects.filter(subject=subjects['CHM'], exam_type='JEE_ADVANCED', source='AI_GENERATED', approval_status='APPROVED'))
        mat_adv = list(Question.objects.filter(subject=subjects['MAT'], exam_type='JEE_ADVANCED', source='AI_GENERATED', approval_status='APPROVED'))

        jeea_ai = build_exam(
            code='JEEA-AI-01',
            title='AI-Generated JEE Advanced Full-Length Paper',
            exam_type=Examination.ExamType.JEE_ADVANCED,
            category=Examination.TestCategory.FULL_LENGTH,
            duration=180,
            subject_obj=None,
            section_specs=[
                ('Physics (Advanced Pattern)', subjects['PHY'], Decimal('4.00'), Decimal('2.00'), True, phy_adv),
                ('Chemistry (Advanced Pattern)', subjects['CHM'], Decimal('4.00'), Decimal('2.00'), True, chm_adv),
                ('Mathematics (Advanced Pattern)', subjects['MAT'], Decimal('4.00'), Decimal('2.00'), True, mat_adv),
            ],
        )

        # 4. Subject-Wise AI Tests for Chemistry & Mathematics
        chm_ai = build_exam(
            code='CHM-AI-01',
            title='AI Chemistry Subject-Wise Mock Test',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.SUBJECT_WISE,
            duration=60,
            subject_obj=subjects['CHM'],
            section_specs=[
                ('Chemistry Core (MCQ + Numerical)', subjects['CHM'], Decimal('4.00'), Decimal('1.00'), False, chm_main_mcq + chm_main_num),
            ],
        )
        mat_ai = build_exam(
            code='MAT-AI-01',
            title='AI Mathematics Subject-Wise Mock Test',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.SUBJECT_WISE,
            duration=60,
            subject_obj=subjects['MAT'],
            section_specs=[
                ('Mathematics Core (MCQ + Numerical)', subjects['MAT'], Decimal('4.00'), Decimal('1.00'), False, mat_main_mcq + mat_main_num),
            ],
        )

        # 5. Also queue 3 fresh AI-generated questions into PENDING review so the admin review queue is populated
        if Question.objects.filter(approval_status=Question.ApprovalStatus.PENDING).count() == 0:
            for code in ('PHY', 'CHM', 'MAT'):
                sub = subjects[code]
                ch = sub.chapters.first()
                if ch:
                    generate_and_queue_questions(
                        admin_user=admin_user,
                        exam_type='JEE_MAIN',
                        subject=sub,
                        chapter=ch,
                        topic=None,
                        difficulty='MODERATE',
                        question_type='SINGLE_MCQ',
                        count=1,
                        positive_marks=Decimal('4.00'),
                        negative_marks=Decimal('1.00'),
                    )

        AdminActivityLog.objects.create(
            admin_user=admin_user,
            action='AI_BUILD_MOCK_TESTS',
            target_model='Examination',
            target_id='JEEM-AI-01,JEEA-AI-01,CHM-AI-01,MAT-AI-01',
            details={'approved_ai_questions': Question.objects.filter(source='AI_GENERATED', approval_status='APPROVED').count()},
        )

        self.stdout.write(self.style.SUCCESS('AI Tests & Questions generated successfully!'))
        for ex in (jeem_ai, jeea_ai, chm_ai, mat_ai):
            self.stdout.write(f'  [{ex.code}] {ex.title} -> {ex.total_questions} Qs | {ex.total_marks} Marks | {ex.status}')
        self.stdout.write(f'  Pending Review Queue: {Question.objects.filter(approval_status="PENDING").count()} question(s)')
