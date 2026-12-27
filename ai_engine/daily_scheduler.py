from datetime import datetime, time, timedelta
from decimal import Decimal
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone
from accounts.cleanup import purge_unverified_accounts
from accounts.models import User
from administrators.models import AdminActivityLog
from examinations.models import Examination, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, Subject, subjects_for_exam_type
from .models import DailyQuestionRun, DailyQuestionSchedule, PeriodicTestRotation
from .service import generate_and_queue_questions


SUBJECT_WISE_QUESTION_COUNT = 10
CHAPTER_WISE_QUESTION_COUNT = 5


def _distribute_subject_question_counts(total_questions: int, num_subjects: int) -> list[int]:
    """Distribute `total_questions` as evenly as possible across `num_subjects`."""
    if num_subjects <= 0:
        return []
    base, rem = divmod(max(0, total_questions), num_subjects)
    return [base + (1 if idx < rem else 0) for idx in range(num_subjects)]


def next_local_midnight_after(cycle_date, days_ahead: int):
    """Return timezone-aware local midnight `days_ahead` days after `cycle_date`."""
    target_day = cycle_date + timedelta(days=days_ahead)
    naive = datetime.combine(target_day, time.min)
    return timezone.make_aware(naive, timezone.get_current_timezone())


def _cleanup_superseded_periodic_exams(cadence: str, keep_exam: Examination) -> None:
    """
    Once `keep_exam` is published with questions, delete old-date periodic tests
    that have no attempts, and archive any with historical attempts so student
    test sections only show current tests.
    """
    if keep_exam.status != Examination.Status.PUBLISHED or keep_exam.total_questions <= 0:
        return

    prev_rot_qs = PeriodicTestRotation.objects.filter(cadence=cadence, is_current=True).exclude(examination=keep_exam)
    old_ids = set(prev_rot_qs.values_list('examination_id', flat=True))
    prev_rot_qs.update(is_current=False)

    if cadence == PeriodicTestRotation.Cadence.DAILY:
        code_parts = keep_exam.code.split('-')
        today_prefix = f"DAILY-{code_parts[1]}" if keep_exam.code.startswith('DAILY-') and len(code_parts) >= 2 else ''
        extra_qs = Examination.objects.filter(
            test_category=Examination.TestCategory.FULL_LENGTH,
        ).filter(Q(code__startswith='DAILY-') | Q(code__contains='-GEMINI-')).exclude(pk=keep_exam.pk)
        if today_prefix:
            extra_qs = extra_qs.exclude(code__startswith=today_prefix)
    elif cadence == PeriodicTestRotation.Cadence.THREE_DAY:
        code_parts = keep_exam.code.split('-')
        today_prefix = f"SUB3D-{code_parts[1]}" if keep_exam.code.startswith('SUB3D-') and len(code_parts) >= 2 else ''
        extra_qs = Examination.objects.filter(
            test_category=Examination.TestCategory.SUBJECT_WISE,
            code__startswith='SUB3D-',
        ).exclude(pk=keep_exam.pk)
        if today_prefix:
            extra_qs = extra_qs.exclude(code__startswith=today_prefix)
    else:
        code_parts = keep_exam.code.split('-')
        today_prefix = f"CHP7D-{code_parts[1]}" if keep_exam.code.startswith('CHP7D-') and len(code_parts) >= 2 else ''
        extra_qs = Examination.objects.filter(
            test_category=Examination.TestCategory.CHAPTER_WISE,
            code__startswith='CHP7D-',
        ).exclude(pk=keep_exam.pk)
        if today_prefix:
            extra_qs = extra_qs.exclude(code__startswith=today_prefix)

    old_ids.update(extra_qs.values_list('id', flat=True))
    if not old_ids:
        return

    now = timezone.now()
    for old_exam in Examination.objects.filter(pk__in=old_ids):
        if old_exam.attempts.exists():
            if old_exam.status != Examination.Status.ARCHIVED:
                old_exam.status = Examination.Status.ARCHIVED
                old_exam.save(update_fields=['status', 'updated_at'])
        else:
            old_exam.delete()


def _register_periodic_rotation(cadence: str, cycle_date, days_ahead: int, exam: Examination) -> PeriodicTestRotation:
    """Register `exam` as the active rotation for `cadence` and clean up superseded old-date tests."""
    next_refresh = next_local_midnight_after(cycle_date, days_ahead)
    _cleanup_superseded_periodic_exams(cadence, exam)

    rot, _ = PeriodicTestRotation.objects.update_or_create(
        cadence=cadence,
        examination=exam,
        defaults={
            'cycle_date': cycle_date,
            'next_refresh_at': next_refresh,
            'is_current': True,
        },
    )
    return rot


DAILY_QUESTION_TYPE_ROTATION = [
    Question.QuestionType.SINGLE_MCQ,
    Question.QuestionType.NUMERICAL,
    Question.QuestionType.MULTI_MCQ,
    Question.QuestionType.INTEGER,
    Question.QuestionType.ASSERTION_REASON,
    Question.QuestionType.MATCH,
    Question.QuestionType.COMPREHENSION,
]

DAILY_DIFFICULTY_ROTATION = [
    Question.Difficulty.EASY,
    Question.Difficulty.MODERATE,
    Question.Difficulty.DIFFICULT,
]


def _ensure_companion_daily_track_exams(today, primary_exam_type: str, actor: User, schedule: DailyQuestionSchedule) -> list[Examination]:
    """
    Ensure every configured daily track (JEE Main, JEE Advanced, NEET) has an active
    published Daily Mock Test for `today`, so filtering by JEE Advanced or NEET always
    shows today's daily test.
    """
    if schedule.exam_rotation == DailyQuestionSchedule.ExamRotation.BOTH:
        tracks = ['JEE_MAIN', 'JEE_ADVANCED']
    elif schedule.exam_rotation == DailyQuestionSchedule.ExamRotation.ALL:
        tracks = ['JEE_MAIN', 'JEE_ADVANCED', 'NEET']
    else:
        tracks = [schedule.exam_rotation]

    now = timezone.now()
    next_refresh = next_local_midnight_after(today, 1)
    base_per_sub = max(1, min(int(schedule.questions_per_subject or 5), 5))
    created_exams: list[Examination] = []

    for track in tracks:
        if track == primary_exam_type:
            continue
        subjects = list(subjects_for_exam_type(track))
        if not subjects:
            continue

        configured_daily = int(getattr(schedule, 'daily_exam_questions', 0) or 0)
        target_total = (
            max(3, configured_daily)
            if len(subjects) >= 3 and configured_daily > 0
            else base_per_sub * len(subjects)
        )
        per_sub_counts = _distribute_subject_question_counts(target_total, len(subjects))

        suffix = {'JEE_MAIN': 'JEEM', 'JEE_ADVANCED': 'JEEA', 'NEET': 'NEET'}.get(track, track)
        track_label = {'JEE_MAIN': 'JEE Main', 'JEE_ADVANCED': 'JEE Advanced', 'NEET': 'NEET UG'}.get(track, track)
        daily_code = f"DAILY-{today:%Y%m%d}-{suffix}"
        existing = Examination.objects.filter(code=daily_code, status=Examination.Status.PUBLISHED).first()
        if existing and existing.total_questions == target_total:
            continue

        with transaction.atomic():
            exam, _ = Examination.objects.get_or_create(
                code=daily_code,
                defaults={
                    'title': f"Daily AI {track_label} Mock Test ({today:%d %b %Y})",
                    'exam_type': track,
                    'test_category': Examination.TestCategory.FULL_LENGTH,
                    'duration_minutes': 90,
                    'description': f'Daily {track_label} assessment for {today:%d %b %Y}.',
                    'status': Examination.Status.PUBLISHED,
                    'show_solutions_to_students': True,
                    'scheduled_end': next_refresh,
                    'is_active': True,
                    'created_by': actor,
                },
            )
            if not exam.attempts.exists() and exam.exam_questions.count() > target_total:
                exam.exam_questions.all().delete()
            for order, (sub, sec_target) in enumerate(zip(subjects, per_sub_counts), start=1):
                sec = exam.sections.filter(subject=sub).first()
                if not sec:
                    sec = ExaminationSection.objects.create(
                        examination=exam,
                        name=f"{sub.name} Daily Section",
                        subject=sub,
                        display_order=order,
                        positive_marks=Decimal('4.00'),
                        negative_marks=Decimal('1.00'),
                        partial_marking=(track == 'JEE_ADVANCED'),
                    )
                if sec.section_questions.count() >= sec_target:
                    continue

                needed = sec_target - sec.section_questions.count()
                already_ids = set(exam.exam_questions.values_list('question_id', flat=True))
                qs_pool = Question.objects.filter(
                    subject=sub,
                    approval_status=Question.ApprovalStatus.APPROVED,
                    is_active=True,
                ).exclude(pk__in=already_ids)
                preferred = list(qs_pool.filter(exam_type__in=[track, 'BOTH', 'ALL']).order_by('-created_at')[:needed])
                if len(preferred) < needed:
                    more = list(qs_pool.exclude(pk__in=[q.id for q in preferred]).order_by('-created_at')[: needed - len(preferred)])
                    preferred.extend(more)
                if not preferred:
                    ch = sub.chapters.filter(is_active=True).order_by('display_order', 'id').first()
                    if ch:
                        try:
                            _, gen_qs, _ = generate_and_queue_questions(
                                admin_user=actor,
                                exam_type=track,
                                subject=sub,
                                chapter=ch,
                                topic=ch.topics.filter(is_active=True).first(),
                                difficulty=Question.Difficulty.MODERATE,
                                question_type=Question.QuestionType.SINGLE_MCQ,
                                count=needed,
                                positive_marks=Decimal('4.00'),
                                negative_marks=Decimal('1.00'),
                                skip_rate_limit=True,
                            )
                            for q in gen_qs:
                                q.approval_status = Question.ApprovalStatus.APPROVED
                                q.approved_by = actor
                                q.approved_at = now
                                q.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'updated_at'])
                            preferred.extend(gen_qs)
                        except Exception:
                            pass

                next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
                for q in preferred:
                    if not ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                        ExaminationQuestion.objects.create(
                            examination=exam,
                            section=sec,
                            question=q,
                            question_number=next_num,
                            positive_marks=Decimal('4.00'),
                            negative_marks=Decimal('1.00'),
                            partial_marking=sec.partial_marking,
                        )
                        next_num += 1

            exam.recalculate_totals()
            if exam.total_questions > 0:
                exam.status = Examination.Status.PUBLISHED
                exam.scheduled_end = next_refresh
                exam.show_solutions_to_students = True
                exam.save(update_fields=['status', 'scheduled_end', 'show_solutions_to_students', 'updated_at'])
                created_exams.append(exam)
    return created_exams


def ensure_daily_questions_for_today(
    *,
    triggered_by: str = DailyQuestionRun.TriggerSource.AUTO,
    force: bool = False,
    admin_user=None,
    target_date=None,
) -> tuple[DailyQuestionRun | None, bool]:
    """
    Guarantee that new AI-generated JEE questions are added once per calendar day.
    Generated questions always enter PENDING review status so an administrator
    approves them before student publication.
    Returns (DailyQuestionRun, created_new_questions_bool).
    """
    schedule = DailyQuestionSchedule.get_solo()
    purge_unverified_accounts()
    if not schedule.is_enabled and not force:
        return None, False

    today = target_date or timezone.localdate()
    existing_run = DailyQuestionRun.objects.filter(run_date=today).first()
    if existing_run and not force:
        if existing_run.status != DailyQuestionRun.RunStatus.FAILED or existing_run.questions_generated > 0:
            return existing_run, False

    actor = admin_user or User.objects.filter(role=User.Role.ADMIN).order_by('id').first()
    if not actor:
        return None, False

    ordinal = today.toordinal()
    if schedule.exam_rotation == DailyQuestionSchedule.ExamRotation.BOTH:
        exam_type = 'JEE_MAIN' if ordinal % 2 == 0 else 'JEE_ADVANCED'
    elif schedule.exam_rotation == DailyQuestionSchedule.ExamRotation.ALL:
        exam_type = ['JEE_MAIN', 'JEE_ADVANCED', 'NEET'][ordinal % 3]
    else:
        exam_type = schedule.exam_rotation

    subjects = list(subjects_for_exam_type(exam_type))
    if not subjects:
        return None, False

    total_generated = 0
    notes_list: list[str] = []
    daily_exam = None

    # Create or fetch today's Daily Practice Draft Examination if configured
    if schedule.auto_create_daily_draft_exam:
        track_label = {
            'JEE_MAIN': 'JEE Main',
            'JEE_ADVANCED': 'JEE Advanced',
            'NEET': 'NEET UG',
        }.get(exam_type, 'JEE')
        daily_code = f"DAILY-{today:%Y%m%d}"
        daily_exam, exam_created = Examination.objects.get_or_create(
            code=daily_code,
            defaults={
                'title': f"Daily AI {track_label} Mock Test ({today:%d %b %Y})",
                'exam_type': exam_type,
                'test_category': Examination.TestCategory.FULL_LENGTH,
                'duration_minutes': 90,
                'description': f'Daily Gemini AI-generated {track_label} assessment for {today:%d %b %Y}.',
                'status': Examination.Status.DRAFT,
                'show_solutions_to_students': True,
                'scheduled_end': next_local_midnight_after(today, 1),
                'is_active': True,
                'created_by': actor,
            },
        )
        if exam_created:
            for order, sub in enumerate(subjects, start=1):
                ExaminationSection.objects.create(
                    examination=daily_exam,
                    name=f"{sub.name} Daily Section",
                    subject=sub,
                    display_order=order,
                    positive_marks=Decimal('4.00'),
                    negative_marks=Decimal('1.00'),
                    partial_marking=(exam_type == 'JEE_ADVANCED'),
                )

    generated_batch_ids: list[int] = []
    generated_question_ids: list[int] = []
    configured_daily = int(getattr(schedule, 'daily_exam_questions', 0) or 0)
    daily_target_total = (
        max(3, configured_daily)
        if len(subjects) >= 3 and configured_daily > 0
        else schedule.questions_per_subject * len(subjects)
    )
    per_sub_targets = _distribute_subject_question_counts(daily_target_total, len(subjects))

    for s_idx, (sub, sub_count) in enumerate(zip(subjects, per_sub_targets)):
        chapters = list(sub.chapters.filter(is_active=True).order_by('display_order', 'id'))
        if not chapters:
            notes_list.append(f'{sub.name}: skipped (no active chapters).')
            continue

        chapter = chapters[(ordinal + s_idx) % len(chapters)]
        topic = chapter.topics.filter(is_active=True).first()
        q_type = DAILY_QUESTION_TYPE_ROTATION[(ordinal + s_idx) % len(DAILY_QUESTION_TYPE_ROTATION)]
        if exam_type == 'NEET' and q_type not in {
            Question.QuestionType.SINGLE_MCQ,
            Question.QuestionType.ASSERTION_REASON,
            Question.QuestionType.MATCH,
        }:
            q_type = Question.QuestionType.SINGLE_MCQ
        elif exam_type == 'JEE_MAIN' and q_type in {
            Question.QuestionType.MULTI_MCQ,
            Question.QuestionType.MATCH,
            Question.QuestionType.PARAGRAPH,
        }:
            q_type = Question.QuestionType.SINGLE_MCQ if s_idx % 2 == 0 else Question.QuestionType.NUMERICAL

        difficulty = DAILY_DIFFICULTY_ROTATION[(ordinal + s_idx) % len(DAILY_DIFFICULTY_ROTATION)]
        pos = Decimal('4.00')
        neg = Decimal('2.00') if q_type == Question.QuestionType.MULTI_MCQ else Decimal('1.00')

        try:
            batch, created_qs, errs = generate_and_queue_questions(
                admin_user=actor,
                exam_type=exam_type,
                subject=sub,
                chapter=chapter,
                topic=topic,
                difficulty=difficulty,
                question_type=q_type,
                count=sub_count,
                positive_marks=pos,
                negative_marks=neg,
                skip_rate_limit=True,
            )
            generated_batch_ids.append(batch.id)
            generated_question_ids.extend(q.id for q in created_qs)
            total_generated += len(created_qs)
            notes_list.append(
                f"{sub.code} ({chapter.name}, {q_type}): +{len(created_qs)}/{sub_count}"
            )
            if errs:
                notes_list.append(f"{sub.code} validation notes: {'; '.join(errs[:2])}")
        except Exception as exc:
            notes_list.append(f"{sub.code} error: {exc}")

    expected_total = sum(per_sub_targets)
    if total_generated == expected_total and expected_total > 0:
        status = DailyQuestionRun.RunStatus.SUCCESS
    elif total_generated > 0:
        status = DailyQuestionRun.RunStatus.PARTIAL
    else:
        status = DailyQuestionRun.RunStatus.FAILED

    with transaction.atomic():
        if existing_run:
            existing_run.questions_generated += total_generated
            existing_run.exam_type_used = exam_type
            existing_run.daily_exam = daily_exam or existing_run.daily_exam
            existing_run.status = status
            existing_run.triggered_by = triggered_by
            existing_run.notes = (existing_run.notes + '\n' + '\n'.join(notes_list)).strip()
            existing_run.save()
            run_record = existing_run
        else:
            try:
                run_record = DailyQuestionRun.objects.create(
                    run_date=today,
                    questions_generated=total_generated,
                    exam_type_used=exam_type,
                    daily_exam=daily_exam,
                    status=status,
                    triggered_by=triggered_by,
                    notes='\n'.join(notes_list),
                )
            except IntegrityError:
                return DailyQuestionRun.objects.get(run_date=today), False

        schedule.last_run_date = today
        schedule.save(update_fields=['last_run_date', 'updated_at'])

        AdminActivityLog.objects.create(
            admin_user=actor,
            action='DAILY_AI_QUESTION_SYNC',
            target_model='DailyQuestionRun',
            target_id=str(run_record.pk),
            details={
                'run_date': str(today),
                'questions_generated': total_generated,
                'triggered_by': triggered_by,
                'exam_type': exam_type,
                'batch_ids': generated_batch_ids,
            },
        )

    if schedule.auto_publish_daily_test and daily_exam and total_generated > 0:
        approve_and_publish_daily_run(run_record, actor, question_ids=generated_question_ids)

    daily_exam_ref = run_record.daily_exam
    if daily_exam_ref and daily_exam_ref.status == Examination.Status.PUBLISHED:
        _register_periodic_rotation(PeriodicTestRotation.Cadence.DAILY, today, 1, daily_exam_ref)
        if schedule.auto_publish_daily_test:
            _ensure_companion_daily_track_exams(today, exam_type, actor, schedule)

    return run_record, True


@transaction.atomic
def approve_and_publish_daily_run(
    run: DailyQuestionRun,
    admin_user,
    question_ids: list[int] | None = None,
) -> int:
    """
    Administrator action: approve PENDING questions generated for `run`,
    attach them to `run.daily_exam` sections, and publish `run.daily_exam`.
    Returns count of questions attached.
    """
    if not run.daily_exam:
        return 0

    exam = run.daily_exam
    now = timezone.now()

    qs_filter = Question.objects.filter(source=Question.Source.AI_GENERATED).exclude(
        approval_status=Question.ApprovalStatus.REJECTED
    )
    if question_ids:
        qs_filter = qs_filter.filter(id__in=question_ids)
    else:
        log = AdminActivityLog.objects.filter(
            action='DAILY_AI_QUESTION_SYNC',
            target_model='DailyQuestionRun',
            target_id=str(run.pk),
        ).order_by('-created_at').first()
        batch_ids = (log.details or {}).get('batch_ids') if log else None
        if batch_ids:
            qs_filter = qs_filter.filter(ai_generation_id__in=batch_ids)
        else:
            qs_filter = qs_filter.filter(created_at__date=run.run_date)

    pending_qs = list(qs_filter.select_related('subject').order_by('subject__display_order', 'id'))

    sections_by_sub = {sec.subject_id: sec for sec in exam.sections.all()}
    next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
    attached = 0

    for q in pending_qs:
        if q.approval_status == Question.ApprovalStatus.PENDING:
            q.approval_status = Question.ApprovalStatus.APPROVED
            q.approved_by = admin_user
            q.approved_at = now
            q.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'updated_at'])

        sec = sections_by_sub.get(q.subject_id)
        if not sec:
            sec = ExaminationSection.objects.create(
                examination=exam,
                name=f"{q.subject.name} Daily Section",
                subject=q.subject,
                display_order=exam.sections.count() + 1,
                positive_marks=q.positive_marks,
                negative_marks=q.negative_marks,
                partial_marking=(exam.exam_type == Examination.ExamType.JEE_ADVANCED),
            )
            sections_by_sub[q.subject_id] = sec

        if not ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
            ExaminationQuestion.objects.create(
                examination=exam,
                section=sec,
                question=q,
                question_number=next_num,
                positive_marks=q.positive_marks,
                negative_marks=q.negative_marks,
                partial_marking=sec.partial_marking,
            )
            next_num += 1
            attached += 1

    exam.recalculate_totals()
    if exam.exam_questions.exists():
        exam.status = Examination.Status.PUBLISHED
        exam.save(update_fields=['status', 'updated_at'])

    AdminActivityLog.objects.create(
        admin_user=admin_user,
        action='APPROVE_AND_PUBLISH_DAILY_EXAM',
        target_model='Examination',
        target_id=str(exam.pk),
        details={'run_date': str(run.run_date), 'attached_questions': attached},
    )
    if exam.status == Examination.Status.PUBLISHED and exam.code.startswith('DAILY-'):
        _register_periodic_rotation(PeriodicTestRotation.Cadence.DAILY, run.run_date, 1, exam)
    return attached


def _build_periodic_exam_with_questions(
    *,
    code: str,
    title: str,
    description: str,
    exam_type: str,
    test_category: str,
    subject: Subject,
    chapter: Chapter | None,
    duration_minutes: int,
    section_name: str,
    actor: User,
    question_count: int,
    next_refresh_at,
) -> Examination | None:
    """
    Create or populate a periodic Examination using fresh AI questions when possible,
    falling back seamlessly to approved bank questions so periodic test slots never stay empty.
    """
    now = timezone.now()
    chosen_questions: list[Question] = []

    target_chapter = chapter or Chapter.objects.filter(subject=subject, is_active=True).order_by('display_order', 'id').first()
    if target_chapter:
        try:
            _, created_qs, _ = generate_and_queue_questions(
                admin_user=actor,
                exam_type=exam_type,
                subject=subject,
                chapter=target_chapter,
                topic=target_chapter.topics.filter(is_active=True).first(),
                difficulty=Question.Difficulty.MODERATE,
                question_type=Question.QuestionType.SINGLE_MCQ,
                count=min(max(question_count, 1), 5),
                positive_marks=Decimal('4.00'),
                negative_marks=Decimal('1.00'),
                skip_rate_limit=True,
            )
            for q in created_qs:
                q.approval_status = Question.ApprovalStatus.APPROVED
                q.approved_by = actor
                q.approved_at = now
                q.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'updated_at'])
                chosen_questions.append(q)
        except Exception:
            pass

    if len(chosen_questions) < question_count:
        bank_qs = Question.objects.filter(
            subject=subject,
            approval_status=Question.ApprovalStatus.APPROVED,
            is_active=True,
        ).exclude(pk__in=[q.id for q in chosen_questions])
        if chapter:
            ch_qs = list(bank_qs.filter(chapter=chapter).order_by('-created_at')[: question_count - len(chosen_questions)])
            chosen_questions.extend(ch_qs)
        if len(chosen_questions) < question_count:
            extra = list(
                bank_qs.exclude(pk__in=[q.id for q in chosen_questions]).order_by('-created_at')[: question_count - len(chosen_questions)]
            )
            chosen_questions.extend(extra)

    if not chosen_questions:
        return None

    with transaction.atomic():
        exam, _ = Examination.objects.get_or_create(
            code=code,
            defaults={
                'title': title,
                'exam_type': exam_type,
                'test_category': test_category,
                'subject': subject,
                'chapter': chapter,
                'duration_minutes': duration_minutes,
                'description': description,
                'status': Examination.Status.PUBLISHED,
                'show_solutions_to_students': True,
                'scheduled_end': next_refresh_at,
                'is_active': True,
                'created_by': actor,
            },
        )
        sec = exam.sections.first()
        if not sec:
            sec = ExaminationSection.objects.create(
                examination=exam,
                name=section_name,
                subject=subject,
                display_order=1,
                positive_marks=Decimal('4.00'),
                negative_marks=Decimal('1.00'),
            )
        next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
        for q in chosen_questions[:question_count]:
            if not ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                ExaminationQuestion.objects.create(
                    examination=exam,
                    section=sec,
                    question=q,
                    question_number=next_num,
                    positive_marks=Decimal('4.00'),
                    negative_marks=Decimal('1.00'),
                    partial_marking=sec.partial_marking,
                )
                next_num += 1
        exam.status = Examination.Status.PUBLISHED
        exam.show_solutions_to_students = True
        exam.scheduled_end = next_refresh_at
        exam.save(update_fields=['status', 'show_solutions_to_students', 'scheduled_end', 'updated_at'])
        exam.recalculate_totals()
    return exam


def ensure_periodic_rotations(
    *,
    target_date=None,
    force: bool = False,
    admin_user=None,
) -> dict[str, PeriodicTestRotation | None]:
    """
    Ensure 3-day Subject-Wise tests and 7-day Weekly Chapter-Wise tests rotate automatically
    on their configured cadences, retiring superseded periodic tests while keeping attempt history.
    """
    schedule = DailyQuestionSchedule.get_solo()
    purge_unverified_accounts()
    if not schedule.is_enabled and not force:
        return {'THREE_DAY': None, 'WEEKLY': None}

    today = target_date or timezone.localdate()
    actor = admin_user or User.objects.filter(role=User.Role.ADMIN).order_by('id').first()
    if not actor:
        return {'THREE_DAY': None, 'WEEKLY': None}

    if schedule.auto_publish_daily_test:
        today_run = DailyQuestionRun.objects.filter(run_date=today).first()
        primary_track = today_run.exam_type_used if today_run else ''
        _ensure_companion_daily_track_exams(today, primary_track, actor, schedule)

    results: dict[str, PeriodicTestRotation | None] = {'THREE_DAY': None, 'WEEKLY': None}

    # 1. Subject-Wise 3-Day Rotation
    current_sub_rot = PeriodicTestRotation.objects.filter(
        cadence=PeriodicTestRotation.Cadence.THREE_DAY,
        is_current=True,
    ).select_related('examination').first()
    sub_due = (
        force
        or schedule.last_subject_run_date is None
        or (today - schedule.last_subject_run_date).days >= 3
        or current_sub_rot is None
        or timezone.now() >= current_sub_rot.next_refresh_at
    )
    if sub_due:
        subjects = list(Subject.objects.filter(is_active=True).order_by('display_order', 'id'))
        if subjects:
            sub = subjects[(today.toordinal() // 3) % len(subjects)]
            exam_track = Examination.ExamType.NEET if sub.code in {'BOT', 'ZOO'} else Examination.ExamType.JEE_MAIN
            next_sub_refresh = next_local_midnight_after(today, 3)
            chapters = list(sub.chapters.filter(is_active=True).order_by('display_order', 'id'))
            picked_ch = chapters[(today.toordinal() // 3) % len(chapters)] if chapters else None
            subject_q_count = max(1, int(getattr(schedule, 'subject_exam_questions', SUBJECT_WISE_QUESTION_COUNT) or SUBJECT_WISE_QUESTION_COUNT))
            sub_exam = _build_periodic_exam_with_questions(
                code=f"SUB3D-{today:%Y%m%d}-{sub.code}",
                title=f"3-Day Subject Rotation: {sub.name} ({today:%d %b %Y})",
                description=f"Auto-refreshed every 3 days covering key {sub.name} concepts.",
                exam_type=exam_track,
                test_category=Examination.TestCategory.SUBJECT_WISE,
                subject=sub,
                chapter=picked_ch,
                duration_minutes=45,
                section_name=f"{sub.name} 3-Day Challenge",
                actor=actor,
                question_count=subject_q_count,
                next_refresh_at=next_sub_refresh,
            )
            if sub_exam:
                results['THREE_DAY'] = _register_periodic_rotation(
                    PeriodicTestRotation.Cadence.THREE_DAY,
                    today,
                    3,
                    sub_exam,
                )
                # Ensure all 3 exam tracks (JEE Main, JEE Advanced, NEET) have an active 3-day test with equal question count
                for comp_track in ('JEE_MAIN', 'JEE_ADVANCED', 'NEET'):
                    if comp_track == exam_track:
                        continue
                    comp_subs = list(subjects_for_exam_type(comp_track))
                    if not comp_subs:
                        continue
                    comp_sub = comp_subs[(today.toordinal() // 3) % len(comp_subs)]
                    comp_ch = comp_sub.chapters.filter(is_active=True).order_by('display_order', 'id').first()
                    t_suffix = {'JEE_MAIN': 'JEEM', 'JEE_ADVANCED': 'JEEA', 'NEET': 'NEET'}[comp_track]
                    t_label = {'JEE_MAIN': 'JEE Main', 'JEE_ADVANCED': 'JEE Advanced', 'NEET': 'NEET UG'}[comp_track]
                    _build_periodic_exam_with_questions(
                        code=f"SUB3D-{today:%Y%m%d}-{t_suffix}-{comp_sub.code}",
                        title=f"3-Day {t_label} Subject Rotation: {comp_sub.name} ({today:%d %b %Y})",
                        description=f"Auto-refreshed every 3 days ({t_label} {comp_sub.name}).",
                        exam_type=comp_track,
                        test_category=Examination.TestCategory.SUBJECT_WISE,
                        subject=comp_sub,
                        chapter=comp_ch,
                        duration_minutes=45,
                        section_name=f"{comp_sub.name} 3-Day Challenge",
                        actor=actor,
                        question_count=subject_q_count,
                        next_refresh_at=next_sub_refresh,
                    )
                schedule.last_subject_run_date = today
                schedule.save(update_fields=['last_subject_run_date', 'updated_at'])
                AdminActivityLog.objects.create(
                    admin_user=actor,
                    action='PERIODIC_SUBJECT_3D_ROTATION',
                    target_model='Examination',
                    target_id=str(sub_exam.pk),
                    details={'code': sub_exam.code, 'subject': sub.name, 'cycle_date': str(today)},
                )
    else:
        results['THREE_DAY'] = current_sub_rot

    # 2. Chapter-Wise Weekly (7-Day) Rotation
    current_ch_rot = PeriodicTestRotation.objects.filter(
        cadence=PeriodicTestRotation.Cadence.WEEKLY,
        is_current=True,
    ).select_related('examination').first()
    ch_due = (
        force
        or schedule.last_chapter_run_date is None
        or (today - schedule.last_chapter_run_date).days >= 7
        or current_ch_rot is None
        or timezone.now() >= current_ch_rot.next_refresh_at
    )
    if ch_due:
        chapters_with_qs = list(
            Chapter.objects.filter(is_active=True, questions__approval_status=Question.ApprovalStatus.APPROVED, questions__is_active=True)
            .select_related('subject')
            .distinct()
            .order_by('subject__display_order', 'display_order', 'id')
        )
        all_chapters = chapters_with_qs or list(Chapter.objects.filter(is_active=True).select_related('subject').order_by('id'))
        if all_chapters:
            ch = all_chapters[(today.toordinal() // 7) % len(all_chapters)]
            exam_track = Examination.ExamType.NEET if ch.subject.code in {'BOT', 'ZOO'} else Examination.ExamType.JEE_MAIN
            next_ch_refresh = next_local_midnight_after(today, 7)
            chapter_q_count = max(1, int(getattr(schedule, 'chapter_exam_questions', CHAPTER_WISE_QUESTION_COUNT) or CHAPTER_WISE_QUESTION_COUNT))
            ch_exam = _build_periodic_exam_with_questions(
                code=f"CHP7D-{today:%Y%m%d}-{ch.id}",
                title=f"Weekly Chapter Test: {ch.name} ({today:%d %b %Y})",
                description=f"Weekly (7-day) chapter-wise test focused on {ch.name} ({ch.subject.name}).",
                exam_type=exam_track,
                test_category=Examination.TestCategory.CHAPTER_WISE,
                subject=ch.subject,
                chapter=ch,
                duration_minutes=30,
                section_name=f"{ch.name} Weekly Drill",
                actor=actor,
                question_count=chapter_q_count,
                next_refresh_at=next_ch_refresh,
            )
            if ch_exam:
                results['WEEKLY'] = _register_periodic_rotation(
                    PeriodicTestRotation.Cadence.WEEKLY,
                    today,
                    7,
                    ch_exam,
                )
                for comp_track in ('JEE_MAIN', 'JEE_ADVANCED', 'NEET'):
                    if comp_track == exam_track:
                        continue
                    comp_subs = list(subjects_for_exam_type(comp_track))
                    if not comp_subs:
                        continue
                    comp_chs = [
                        c for c in all_chapters if c.subject_id in {s.id for s in comp_subs}
                    ]
                    if not comp_chs:
                        continue
                    comp_ch = comp_chs[(today.toordinal() // 7) % len(comp_chs)]
                    t_suffix = {'JEE_MAIN': 'JEEM', 'JEE_ADVANCED': 'JEEA', 'NEET': 'NEET'}[comp_track]
                    t_label = {'JEE_MAIN': 'JEE Main', 'JEE_ADVANCED': 'JEE Advanced', 'NEET': 'NEET UG'}[comp_track]
                    _build_periodic_exam_with_questions(
                        code=f"CHP7D-{today:%Y%m%d}-{t_suffix}-{comp_ch.id}",
                        title=f"Weekly {t_label} Chapter Test: {comp_ch.name} ({today:%d %b %Y})",
                        description=f"Weekly (7-day) {t_label} chapter test focused on {comp_ch.name}.",
                        exam_type=comp_track,
                        test_category=Examination.TestCategory.CHAPTER_WISE,
                        subject=comp_ch.subject,
                        chapter=comp_ch,
                        duration_minutes=30,
                        section_name=f"{comp_ch.name} Weekly Drill",
                        actor=actor,
                        question_count=chapter_q_count,
                        next_refresh_at=next_ch_refresh,
                    )
                schedule.last_chapter_run_date = today
                schedule.save(update_fields=['last_chapter_run_date', 'updated_at'])
                AdminActivityLog.objects.create(
                    admin_user=actor,
                    action='PERIODIC_CHAPTER_WEEKLY_ROTATION',
                    target_model='Examination',
                    target_id=str(ch_exam.pk),
                    details={'code': ch_exam.code, 'chapter': ch.name, 'cycle_date': str(today)},
                )
    else:
        results['WEEKLY'] = current_ch_rot

    return results


def get_periodic_refresh_context() -> dict:
    """Return active periodic refresh ISO timestamps and current rotating exam IDs for all 3 cadences."""
    now = timezone.now()
    today = timezone.localdate()
    schedule = DailyQuestionSchedule.get_solo()

    daily_rot = PeriodicTestRotation.objects.filter(cadence=PeriodicTestRotation.Cadence.DAILY, is_current=True).first()
    sub_rot = PeriodicTestRotation.objects.filter(cadence=PeriodicTestRotation.Cadence.THREE_DAY, is_current=True).first()
    ch_rot = PeriodicTestRotation.objects.filter(cadence=PeriodicTestRotation.Cadence.WEEKLY, is_current=True).first()

    daily_refresh = (
        daily_rot.next_refresh_at
        if (daily_rot and daily_rot.next_refresh_at > now)
        else next_local_midnight_after(today, 1)
    )
    sub_base = schedule.last_subject_run_date or today
    sub_candidate = sub_rot.next_refresh_at if sub_rot else next_local_midnight_after(sub_base, 3)
    sub_refresh = sub_candidate if sub_candidate > now else next_local_midnight_after(today, 3)
    ch_base = schedule.last_chapter_run_date or today
    ch_candidate = ch_rot.next_refresh_at if ch_rot else next_local_midnight_after(ch_base, 7)
    ch_refresh = ch_candidate if ch_candidate > now else next_local_midnight_after(today, 7)

    return {
        'daily_refresh_at': daily_refresh,
        'daily_refresh_iso': daily_refresh.isoformat(),
        'daily_exam_id': daily_rot.examination_id if daily_rot else None,
        'subject_refresh_at': sub_refresh,
        'subject_refresh_iso': sub_refresh.isoformat(),
        'subject_exam_id': sub_rot.examination_id if sub_rot else None,
        'chapter_refresh_at': ch_refresh,
        'chapter_refresh_iso': ch_refresh.isoformat(),
        'chapter_exam_id': ch_rot.examination_id if ch_rot else None,
    }


def _generate_approved_questions_for_section(exam, sec, needed: int, admin_user) -> list[Question]:
    """Generate and auto-approve up to `needed` questions for a section resize."""
    if needed <= 0:
        return []
    actor = admin_user or exam.created_by or User.objects.filter(role=User.Role.ADMIN).order_by('id').first()
    if not actor:
        return []
    ch = (
        exam.chapter
        if (exam.chapter_id and exam.chapter.subject_id == sec.subject_id)
        else sec.subject.chapters.filter(is_active=True).order_by('display_order', 'id').first()
    )
    if not ch:
        return []

    generated: list[Question] = []
    now = timezone.now()
    remaining = needed
    while remaining > 0:
        batch_count = min(remaining, 10)
        try:
            _, gen_qs, _ = generate_and_queue_questions(
                admin_user=actor,
                exam_type=exam.exam_type,
                subject=sec.subject,
                chapter=ch,
                topic=None,
                difficulty=Question.Difficulty.MODERATE,
                question_type=Question.QuestionType.SINGLE_MCQ,
                count=batch_count,
                positive_marks=Decimal('4.00'),
                negative_marks=Decimal('1.00'),
                skip_rate_limit=True,
            )
            if not gen_qs:
                break
            for q in gen_qs:
                q.approval_status = Question.ApprovalStatus.APPROVED
                q.approved_by = actor
                q.approved_at = now
                q.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'updated_at'])
            generated.extend(gen_qs[:remaining])
            remaining -= len(gen_qs)
        except Exception:
            break
    return generated


def resize_examination_question_count(exam: Examination, target_count: int, admin_user=None) -> bool:
    """
    Increase or decrease the question count of an unattempted Examination cleanly,
    keeping section distribution balanced and recalculating total_questions & total_marks.
    Returns True if modified.
    """
    if exam.attempts.exists() or target_count <= 0:
        return False

    sections = list(exam.sections.select_related('subject').order_by('display_order', 'id'))
    if not sections:
        return False

    with transaction.atomic():
        if len(sections) == 1:
            sec = sections[0]
            current_eqs = list(sec.section_questions.order_by('question_number', 'id'))
            if len(current_eqs) > target_count:
                for eq in current_eqs[target_count:]:
                    eq.delete()
            elif len(current_eqs) < target_count:
                needed = target_count - len(current_eqs)
                used_ids = set(exam.exam_questions.values_list('question_id', flat=True))
                qs_pool = Question.objects.filter(
                    subject=sec.subject,
                    approval_status=Question.ApprovalStatus.APPROVED,
                    is_active=True,
                ).exclude(pk__in=used_ids)
                chosen: list[Question] = []
                if exam.chapter_id:
                    chosen.extend(
                        list(
                            qs_pool.filter(chapter_id=exam.chapter_id, exam_type__in=[exam.exam_type, 'BOTH', 'ALL'])
                            .order_by('-created_at')[:needed]
                        )
                    )
                    if len(chosen) < needed:
                        chosen.extend(
                            list(
                                qs_pool.filter(chapter_id=exam.chapter_id)
                                .exclude(pk__in=[q.id for q in chosen])
                                .order_by('-created_at')[: needed - len(chosen)]
                            )
                        )
                if len(chosen) < needed:
                    chosen.extend(
                        list(
                            qs_pool.filter(exam_type__in=[exam.exam_type, 'BOTH', 'ALL'])
                            .exclude(pk__in=[q.id for q in chosen])
                            .order_by('-created_at')[: needed - len(chosen)]
                        )
                    )
                if len(chosen) < needed:
                    chosen.extend(
                        list(qs_pool.exclude(pk__in=[q.id for q in chosen]).order_by('-created_at')[: needed - len(chosen)])
                    )
                if len(chosen) < needed:
                    chosen.extend(_generate_approved_questions_for_section(exam, sec, needed - len(chosen), admin_user))

                next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
                for q in chosen[:needed]:
                    if ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                        continue
                    ExaminationQuestion.objects.create(
                        examination=exam,
                        section=sec,
                        question=q,
                        question_number=next_num,
                        positive_marks=Decimal('4.00'),
                        negative_marks=Decimal('1.00'),
                        partial_marking=sec.partial_marking,
                    )
                    next_num += 1
        else:
            sec_targets = _distribute_subject_question_counts(target_count, len(sections))
            for sec, sec_target in zip(sections, sec_targets):
                sec_eqs = list(sec.section_questions.order_by('question_number', 'id'))
                if len(sec_eqs) > sec_target:
                    for eq in sec_eqs[sec_target:]:
                        eq.delete()
                elif len(sec_eqs) < sec_target:
                    needed = sec_target - len(sec_eqs)
                    used_ids = set(exam.exam_questions.values_list('question_id', flat=True))
                    qs_pool = Question.objects.filter(
                        subject=sec.subject,
                        approval_status=Question.ApprovalStatus.APPROVED,
                        is_active=True,
                    ).exclude(pk__in=used_ids)
                    chosen = list(
                        qs_pool.filter(exam_type__in=[exam.exam_type, 'BOTH', 'ALL']).order_by('-created_at')[:needed]
                    )
                    if len(chosen) < needed:
                        chosen.extend(
                            list(qs_pool.exclude(pk__in=[q.id for q in chosen]).order_by('-created_at')[: needed - len(chosen)])
                        )
                    if len(chosen) < needed:
                        chosen.extend(_generate_approved_questions_for_section(exam, sec, needed - len(chosen), admin_user))

                    next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
                    for q in chosen[:needed]:
                        if ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                            continue
                        ExaminationQuestion.objects.create(
                            examination=exam,
                            section=sec,
                            question=q,
                            question_number=next_num,
                            positive_marks=Decimal('4.00'),
                            negative_marks=Decimal('1.00'),
                            partial_marking=sec.partial_marking,
                        )
                        next_num += 1

        # Two-pass renumbering avoids UNIQUE(examination_id, question_number) collisions during shrink/grow
        ordered_ids = list(
            exam.exam_questions.order_by('section__display_order', 'question_number', 'id').values_list('id', flat=True)
        )
        offset = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1000
        for idx, eq_id in enumerate(ordered_ids, start=1):
            ExaminationQuestion.objects.filter(pk=eq_id).update(question_number=offset + idx)
        for idx, eq_id in enumerate(ordered_ids, start=1):
            ExaminationQuestion.objects.filter(pk=eq_id).update(question_number=idx)
        exam.recalculate_totals()
    return True


def apply_section_question_counts_to_active_tests(schedule: DailyQuestionSchedule, admin_user=None) -> dict:
    """
    Immediately resize unattempted published/draft section tests across JEE Main, JEE Advanced, and NEET
    to match the admin's configured question counts for Daily Long, Subject-Wise, and Chapter-Wise sections.
    """
    counts: dict = {
        'daily': 0,
        'subject': 0,
        'chapter': 0,
        'skipped_attempted': 0,
        'shortfall': [],
    }
    active_statuses = [Examination.Status.PUBLISHED, Examination.Status.DRAFT]

    daily_target = max(3, int(schedule.daily_exam_questions or 15))
    for ex in Examination.objects.filter(
        status__in=active_statuses,
        is_active=True,
        test_category=Examination.TestCategory.FULL_LENGTH,
        code__startswith='DAILY-',
    ):
        if ex.attempts.exists():
            counts['skipped_attempted'] += 1
        elif resize_examination_question_count(ex, daily_target, admin_user=admin_user):
            counts['daily'] += 1
            if ex.total_questions < daily_target:
                counts['shortfall'].append(f'{ex.code} ({ex.total_questions}/{daily_target})')

    subject_target = max(1, int(schedule.subject_exam_questions or 10))
    for ex in Examination.objects.filter(
        status__in=active_statuses,
        is_active=True,
        test_category=Examination.TestCategory.SUBJECT_WISE,
    ):
        if ex.attempts.exists():
            counts['skipped_attempted'] += 1
        elif resize_examination_question_count(ex, subject_target, admin_user=admin_user):
            counts['subject'] += 1
            if ex.total_questions < subject_target:
                counts['shortfall'].append(f'{ex.code} ({ex.total_questions}/{subject_target})')

    chapter_target = max(1, int(schedule.chapter_exam_questions or 5))
    for ex in Examination.objects.filter(
        status__in=active_statuses,
        is_active=True,
        test_category=Examination.TestCategory.CHAPTER_WISE,
    ):
        if ex.attempts.exists():
            counts['skipped_attempted'] += 1
        elif resize_examination_question_count(ex, chapter_target, admin_user=admin_user):
            counts['chapter'] += 1
            if ex.total_questions < chapter_target:
                counts['shortfall'].append(f'{ex.code} ({ex.total_questions}/{chapter_target})')

    return counts
