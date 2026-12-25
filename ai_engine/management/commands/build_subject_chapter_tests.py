from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction
from accounts.models import User
from examinations.models import Examination, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, Subject


class Command(BaseCommand):
    help = 'Build and publish Subject-Wise and Chapter-Wise tests from approved questions across JEE Main, JEE Advanced, and NEET UG.'

    @transaction.atomic
    def handle(self, *args, **options):
        admin_user = User.objects.filter(role=User.Role.ADMIN).order_by('id').first()
        subjects = {s.code: s for s in Subject.objects.filter(is_active=True)}

        def upsert_exam(
            *,
            code: str,
            title: str,
            exam_type: str,
            test_category: str,
            subject: Subject,
            chapter: Chapter | None,
            duration_minutes: int,
            questions: list[Question],
            partial_marking: bool = False,
        ):
            if not questions:
                return None
            exam, created = Examination.objects.get_or_create(
                code=code,
                defaults={
                    'title': title,
                    'exam_type': exam_type,
                    'test_category': test_category,
                    'subject': subject,
                    'chapter': chapter,
                    'duration_minutes': duration_minutes,
                    'description': f'{exam_type.replace("_", " ")} {test_category.replace("_", " ").title()} assessment for {chapter.name if chapter else subject.name}.',
                    'status': Examination.Status.PUBLISHED,
                    'is_active': True,
                    'created_by': admin_user,
                },
            )
            if not created and exam.exam_questions.exists():
                if exam.attempts.exists():
                    return exam
                sec = exam.sections.order_by('display_order').first()
                existing_q_ids = set(exam.exam_questions.values_list('question_id', flat=True))
                next_num = exam.exam_questions.count() + 1
                added = False
                for q in questions:
                    if q.id not in existing_q_ids:
                        ExaminationQuestion.objects.create(
                            examination=exam,
                            section=sec,
                            question=q,
                            question_number=next_num,
                            positive_marks=q.positive_marks,
                            negative_marks=q.negative_marks,
                            partial_marking=partial_marking and (q.question_type == Question.QuestionType.MULTI_MCQ),
                        )
                        next_num += 1
                        added = True
                if added:
                    exam.recalculate_totals()
                return exam

            sec = ExaminationSection.objects.create(
                examination=exam,
                name=f'{subject.name} ({chapter.name if chapter else "Full Subject"})',
                subject=subject,
                display_order=1,
                positive_marks=Decimal('4.00'),
                negative_marks=Decimal('2.00') if (exam_type == 'JEE_ADVANCED' and partial_marking) else Decimal('1.00'),
                partial_marking=partial_marking,
            )
            for idx, q in enumerate(questions, start=1):
                ExaminationQuestion.objects.create(
                    examination=exam,
                    section=sec,
                    question=q,
                    question_number=idx,
                    positive_marks=q.positive_marks,
                    negative_marks=q.negative_marks,
                    partial_marking=partial_marking and (q.question_type == Question.QuestionType.MULTI_MCQ),
                )
            exam.recalculate_totals()
            exam.status = Examination.Status.PUBLISHED
            exam.save(update_fields=['status', 'updated_at'])
            return exam

        created_exams = []

        # 1. Subject-Wise Tests
        subject_specs = [
            ('SUB-PHY-JEE', 'Physics Subject-Wise Mock (JEE)', 'JEE_MAIN', 'PHY', ['JEE_MAIN', 'JEE_ADVANCED'], 40, True),
            ('SUB-CHM-JEE', 'Chemistry Subject-Wise Mock (JEE)', 'JEE_MAIN', 'CHM', ['JEE_MAIN', 'JEE_ADVANCED'], 40, False),
            ('SUB-MAT-JEE', 'Mathematics Subject-Wise Mock (JEE)', 'JEE_MAIN', 'MAT', ['JEE_MAIN', 'JEE_ADVANCED'], 40, False),
            ('SUB-PHY-NEET', 'Physics Subject-Wise Mock (NEET UG)', 'NEET', 'PHY', ['NEET'], 30, False),
            ('SUB-CHM-NEET', 'Chemistry Subject-Wise Mock (NEET UG)', 'NEET', 'CHM', ['NEET'], 30, False),
            ('SUB-BOT-NEET', 'Botany Subject-Wise Mock (NEET UG)', 'NEET', 'BOT', ['NEET'], 30, False),
            ('SUB-ZOO-NEET', 'Zoology Subject-Wise Mock (NEET UG)', 'NEET', 'ZOO', ['NEET'], 30, False),
        ]
        for code, title, ex_type, sub_code, q_exam_types, dur, partial in subject_specs:
            sub = subjects.get(sub_code)
            if not sub:
                continue
            qs = list(
                Question.objects.filter(
                    subject=sub,
                    exam_type__in=q_exam_types,
                    approval_status=Question.ApprovalStatus.APPROVED,
                    is_active=True,
                ).order_by('chapter__display_order', 'id')
            )
            ex = upsert_exam(
                code=code,
                title=title,
                exam_type=ex_type,
                test_category=Examination.TestCategory.SUBJECT_WISE,
                subject=sub,
                chapter=None,
                duration_minutes=dur,
                questions=qs,
                partial_marking=partial,
            )
            if ex:
                created_exams.append(ex)

        # 2. Chapter-Wise Tests (built for every chapter that has >=3 approved questions)
        for ch in Chapter.objects.select_related('subject').filter(is_active=True).order_by('subject__display_order', 'display_order'):
            for ex_type in ('JEE_MAIN', 'JEE_ADVANCED', 'NEET'):
                if ex_type == 'NEET' and ch.subject.code == 'MAT':
                    continue
                if ex_type in ('JEE_MAIN', 'JEE_ADVANCED') and ch.subject.code in ('BOT', 'ZOO'):
                    continue
                qs = list(
                    Question.objects.filter(
                        chapter=ch,
                        exam_type=ex_type,
                        approval_status=Question.ApprovalStatus.APPROVED,
                        is_active=True,
                    ).order_by('id')
                )
                if len(qs) < 3:
                    continue
                short_track = 'JEEM' if ex_type == 'JEE_MAIN' else ('JEEA' if ex_type == 'JEE_ADVANCED' else 'NEET')
                code = f'CHP-{ch.subject.code}-{short_track}-{ch.id}'
                ex = upsert_exam(
                    code=code,
                    title=f'{ch.name} — Chapter Practice ({ex_type.replace("_", " ")})',
                    exam_type=ex_type,
                    test_category=Examination.TestCategory.CHAPTER_WISE,
                    subject=ch.subject,
                    chapter=ch,
                    duration_minutes=max(15, len(qs) * 4),
                    questions=qs,
                    partial_marking=(ex_type == 'JEE_ADVANCED'),
                )
                if ex:
                    created_exams.append(ex)

        self.stdout.write(self.style.SUCCESS(f'Prepared {len(created_exams)} Subject-Wise & Chapter-Wise tests!'))
        for ex in created_exams:
            self.stdout.write(f'  [{ex.code}] {ex.title} -> {ex.total_questions} Qs | {ex.total_marks} Marks')
