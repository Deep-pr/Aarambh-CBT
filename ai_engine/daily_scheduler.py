from datetime import datetime, time, timedelta
from decimal import Decimal
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from accounts.cleanup import purge_unverified_accounts
from accounts.models import User
from administrators.models import AdminActivityLog
from examinations.models import Examination, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, Subject, subjects_for_exam_type
from .models import DailyQuestionRun, DailyQuestionSchedule, PeriodicTestRotation
from .service import generate_and_queue_questions


def next_local_midnight_after(cycle_date, days_ahead: int):
    """Return timezone-aware local midnight `days_ahead` days after `cycle_date`."""
    target_day = cycle_date + timedelta(days=days_ahead)
    naive = datetime.combine(target_day, time.min)
    return timezone.make_aware(naive, timezone.get_current_timezone())


def _register_periodic_rotation(cadence: str, cycle_date, days_ahead: int, exam: Examination) -> PeriodicTestRotation:
    """Mark any previous rotation for `cadence` inactive (preserving old attempts) and register `exam`."""
    next_refresh = next_local_midnight_after(cycle_date, days_ahead)
    prev_qs = PeriodicTestRotation.objects.filter(cadence=cadence, is_current=True).exclude(examination=exam)
    old_exam_ids = list(prev_qs.values_list('examination_id', flat=True))
    prev_qs.update(is_current=False)
    if old_exam_ids:
        Examination.objects.filter(pk__in=old_exam_ids, status=Examination.Status.PUBLISHED).update(
            status=Examination.Status.ARCHIVED,
            updated_at=timezone.now(),
        )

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
    for s_idx, sub in enumerate(subjects):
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
                count=schedule.questions_per_subject,
                positive_marks=pos,
                negative_marks=neg,
                skip_rate_limit=True,
            )
            generated_batch_ids.append(batch.id)
            generated_question_ids.extend(q.id for q in created_qs)
            total_generated += len(created_qs)
            notes_list.append(
                f"{sub.code} ({chapter.name}, {q_type}): +{len(created_qs)}/{schedule.questions_per_subject}"
            )
            if errs:
                notes_list.append(f"{sub.code} validation notes: {'; '.join(errs[:2])}")
        except Exception as exc:
            notes_list.append(f"{sub.code} error: {exc}")

    expected_total = schedule.questions_per_subject * len(subjects)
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
        for q in chosen_questions:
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
            sub_exam = _build_periodic_exam_with_questions(
                code=f"SUB3D-{today:%Y%m%d}-{sub.code}",
                title=f"3-Day Subject Rotation: {sub.name} ({today:%d %b})",
                description=f"Auto-refreshed every 3 days covering key {sub.name} concepts.",
                exam_type=exam_track,
                test_category=Examination.TestCategory.SUBJECT_WISE,
                subject=sub,
                chapter=picked_ch,
                duration_minutes=45,
                section_name=f"{sub.name} 3-Day Challenge",
                actor=actor,
                question_count=max(3, min(schedule.questions_per_subject + 2, 5)),
                next_refresh_at=next_sub_refresh,
            )
            if sub_exam:
                results['THREE_DAY'] = _register_periodic_rotation(
                    PeriodicTestRotation.Cadence.THREE_DAY,
                    today,
                    3,
                    sub_exam,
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
            ch_exam = _build_periodic_exam_with_questions(
                code=f"CHP7D-{today:%Y%m%d}-{ch.id}",
                title=f"Weekly Chapter Test: {ch.name} ({today:%d %b})",
                description=f"Weekly (7-day) chapter-wise test focused on {ch.name} ({ch.subject.name}).",
                exam_type=exam_track,
                test_category=Examination.TestCategory.CHAPTER_WISE,
                subject=ch.subject,
                chapter=ch,
                duration_minutes=30,
                section_name=f"{ch.name} Weekly Drill",
                actor=actor,
                question_count=3,
                next_refresh_at=next_ch_refresh,
            )
            if ch_exam:
                results['WEEKLY'] = _register_periodic_rotation(
                    PeriodicTestRotation.Cadence.WEEKLY,
                    today,
                    7,
                    ch_exam,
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
