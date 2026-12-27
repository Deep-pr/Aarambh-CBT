from datetime import timedelta
import random
from django.db import transaction
from django.utils import timezone
from questions.math_utils import ensure_math_delimiters
from scoring.engine import evaluate_attempt
from .models import Examination, ExaminationAttempt, StudentAnswer


class ExamAccessError(Exception):
    """Raised when an examination cannot be started or resumed."""


def start_or_resume_attempt(
    *,
    student,
    examination: Examination,
    ip_address: str | None = None,
    user_agent: str = '',
) -> tuple[ExaminationAttempt, bool]:
    """
    Start a new examination attempt or resume an active in-progress attempt
    according to examination rules and server-side timestamps.
    Returns (attempt, is_resumed).
    """
    if not examination.is_currently_available:
        raise ExamAccessError('This examination is not currently available.')

    if examination.exam_questions.count() == 0:
        raise ExamAccessError('This examination has no questions configured yet.')

    existing = (
        ExaminationAttempt.objects.filter(
            student=student,
            examination=examination,
            status=ExaminationAttempt.Status.IN_PROGRESS,
        )
        .order_by('-started_at')
        .first()
    )

    if existing:
        if existing.is_expired:
            finalize_attempt(existing, auto_submitted=True)
        elif examination.allow_resume and existing.resume_count < examination.max_resume_count:
            existing.resume_count += 1
            existing.save(update_fields=['resume_count', 'last_activity_at', 'updated_at'])
            return existing, True
        else:
            # Auto-submit interrupted attempt when resume is disallowed or limit reached
            finalize_attempt(existing, auto_submitted=True)

    now = timezone.now()
    expires_at = now + timedelta(minutes=examination.duration_minutes)
    if examination.scheduled_end and examination.scheduled_end < expires_at:
        expires_at = examination.scheduled_end

    with transaction.atomic():
        attempt = ExaminationAttempt.objects.create(
            student=student,
            examination=examination,
            status=ExaminationAttempt.Status.IN_PROGRESS,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent[:255],
        )
        exam_questions = list(examination.exam_questions.order_by('question_number'))
        answers = []
        for idx, eq in enumerate(exam_questions):
            status = (
                StudentAnswer.PaletteStatus.NOT_ANSWERED
                if idx == 0
                else StudentAnswer.PaletteStatus.NOT_VISITED
            )
            answers.append(
                StudentAnswer(
                    attempt=attempt,
                    exam_question=eq,
                    palette_status=status,
                )
            )
        StudentAnswer.objects.bulk_create(answers)

    return attempt, False


def serialize_exam_for_student(attempt: ExaminationAttempt) -> dict:
    """
    SECURITY BOUNDARY: Builds the CBT payload for the student interface.
    Explicitly excludes correct_answer, explanation, is_correct, and any scoring fields.
    """
    exam = attempt.examination
    sections = list(exam.sections.select_related('subject').order_by('display_order'))
    exam_questions = list(
        exam.exam_questions.select_related('question', 'section', 'section__subject', 'question__subject')
        .prefetch_related('question__options')
        .order_by('question_number')
    )
    if exam.shuffle_questions and len(exam_questions) > 1:
        rng = random.Random(attempt.id.int)
        by_section: dict[int, list] = {}
        for eq in exam_questions:
            by_section.setdefault(eq.section_id, []).append(eq)
        shuffled_questions = []
        for sec in sections:
            group = by_section.pop(sec.id, [])
            rng.shuffle(group)
            shuffled_questions.extend(group)
        for leftover in by_section.values():
            rng.shuffle(leftover)
            shuffled_questions.extend(leftover)
        exam_questions = shuffled_questions
    answers_map = {
        ans.exam_question_id: ans
        for ans in attempt.answers.all()
    }

    serialized_sections = [
        {
            'id': sec.id,
            'name': sec.name,
            'subject_id': sec.subject_id,
            'subject_name': sec.subject.name,
            'subject_code': sec.subject.code,
            'positive_marks': float(sec.positive_marks),
            'negative_marks': float(sec.negative_marks),
            'partial_marking': sec.partial_marking,
            'max_attemptable_questions': sec.max_attemptable_questions,
        }
        for sec in sections
    ]

    serialized_questions = []
    for eq in exam_questions:
        q = eq.question
        ans = answers_map.get(eq.id)
        # SAFE options only: label, text, image_url. NEVER include is_correct!
        safe_options = [
            {
                'label': opt.label,
                'text': ensure_math_delimiters(opt.text, option_display=True),
                'image_url': opt.image.url if opt.image else None,
            }
            for opt in q.options.all().order_by('display_order', 'label')
        ]
        raw_match = q.match_columns_json or {}
        if isinstance(raw_match, dict) and (raw_match.get('column_a') or raw_match.get('column_b')):
            match_cols = {
                'column_a': [ensure_math_delimiters(item, option_display=True) for item in (raw_match.get('column_a') or [])],
                'column_b': [ensure_math_delimiters(item, option_display=True) for item in (raw_match.get('column_b') or [])],
            }
        else:
            match_cols = raw_match
        serialized_questions.append({
            'exam_question_id': eq.id,
            'question_number': eq.question_number,
            'section_id': eq.section_id,
            'section_name': eq.section.name,
            'subject_id': eq.section.subject_id,
            'subject_name': eq.section.subject.name,
            'question_type': q.question_type,
            'question_type_display': q.get_question_type_display(),
            'positive_marks': float(eq.positive_marks),
            'negative_marks': float(eq.negative_marks),
            'partial_marking': eq.partial_marking,
            'comprehension_passage': ensure_math_delimiters(q.comprehension_passage),
            'statement': ensure_math_delimiters(q.statement),
            'image_url': q.image.url if q.image else None,
            'diagram_svg': q.diagram_svg or '',
            'match_columns': match_cols,
            'options': safe_options,
            'response': {
                'selected_options': ans.selected_options if ans else [],
                'numerical_answer': ans.numerical_answer if ans else '',
                'palette_status': ans.palette_status if ans else StudentAnswer.PaletteStatus.NOT_VISITED,
                'is_marked_for_review': ans.is_marked_for_review if ans else False,
                'time_spent_seconds': ans.time_spent_seconds if ans else 0,
            },
        })

    return {
        'attempt_id': str(attempt.id),
        'exam_title': exam.title,
        'exam_type': exam.get_exam_type_display(),
        'test_category': exam.get_test_category_display(),
        'duration_minutes': exam.duration_minutes,
        'remaining_seconds': attempt.remaining_seconds,
        'current_question_number': attempt.current_question_number,
        'sections': serialized_sections,
        'questions': serialized_questions,
    }


def compute_palette_status(has_response: bool, is_marked: bool, visited: bool = True) -> str:
    if has_response and is_marked:
        return StudentAnswer.PaletteStatus.ANSWERED_AND_MARKED
    if has_response:
        return StudentAnswer.PaletteStatus.ANSWERED
    if is_marked:
        return StudentAnswer.PaletteStatus.MARKED_FOR_REVIEW
    if visited:
        return StudentAnswer.PaletteStatus.NOT_ANSWERED
    return StudentAnswer.PaletteStatus.NOT_VISITED


def save_student_response(
    *,
    attempt: ExaminationAttempt,
    exam_question_id: int,
    selected_options: list[str] | None = None,
    numerical_answer: str | None = None,
    is_marked_for_review: bool = False,
    time_spent_delta: int = 0,
    visit_only: bool = False,
    clear_response: bool = False,
    current_question_number: int | None = None,
) -> dict:
    """Persist student response and palette status atomically with row-level locking."""
    with transaction.atomic():
        locked_attempt = ExaminationAttempt.objects.select_for_update().get(pk=attempt.pk)
        if locked_attempt.status != ExaminationAttempt.Status.IN_PROGRESS:
            return {'status': locked_attempt.status, 'submitted': True, 'remaining_seconds': 0}

        if locked_attempt.is_expired:
            receipt = finalize_attempt(locked_attempt, auto_submitted=True)
            return {'expired': True, 'submitted': True, 'receipt': receipt}

        answer = (
            StudentAnswer.objects.select_for_update()
            .select_related('exam_question__question')
            .prefetch_related('exam_question__question__options')
            .get(attempt=locked_attempt, exam_question_id=exam_question_id)
        )

        if clear_response:
            answer.selected_options = []
            answer.numerical_answer = ''
            answer.is_marked_for_review = False
            answer.answered_at = None
            answer.palette_status = StudentAnswer.PaletteStatus.NOT_ANSWERED
        elif visit_only:
            if answer.palette_status == StudentAnswer.PaletteStatus.NOT_VISITED:
                answer.palette_status = StudentAnswer.PaletteStatus.NOT_ANSWERED
        else:
            q = answer.exam_question.question
            if q.is_objective_options:
                allowed_labels = {opt.label.upper() for opt in q.options.all()} or {'A', 'B', 'C', 'D'}
                clean_opts = []
                if selected_options:
                    clean_opts = sorted({
                        str(o).strip().upper()
                        for o in selected_options
                        if str(o).strip().upper() in allowed_labels
                    })
                    if q.question_type != q.QuestionType.MULTI_MCQ and len(clean_opts) > 1:
                        clean_opts = [clean_opts[0]]
                answer.selected_options = clean_opts
                answer.numerical_answer = ''
            else:
                answer.selected_options = []
                answer.numerical_answer = str(numerical_answer or '').strip()[:64]

            answer.is_marked_for_review = bool(is_marked_for_review)
            has_resp = bool(answer.selected_options) or bool(answer.numerical_answer)
            answer.palette_status = compute_palette_status(has_resp, answer.is_marked_for_review, visited=True)
            answer.answered_at = timezone.now() if has_resp else None

        if time_spent_delta and time_spent_delta > 0:
            answer.time_spent_seconds += min(int(time_spent_delta), 3600)

        answer.save()

        if current_question_number:
            locked_attempt.current_question_number = int(current_question_number)
        locked_attempt.save(update_fields=['current_question_number', 'last_activity_at', 'updated_at'])

    return {
        'saved': True,
        'exam_question_id': exam_question_id,
        'palette_status': answer.palette_status,
        'remaining_seconds': locked_attempt.remaining_seconds,
    }


def build_safe_submission_receipt(attempt: ExaminationAttempt) -> dict:
    """
    SECURITY CRITICAL: Returns ONLY non-evaluative submission confirmation data
    for the student (status, timestamp, response counts — ZERO marks/answers/ranks).
    """
    answers = list(attempt.answers.all())
    counts = {
        'total_questions': len(answers),
        'answered': sum(1 for a in answers if a.palette_status == StudentAnswer.PaletteStatus.ANSWERED),
        'answered_and_marked': sum(1 for a in answers if a.palette_status == StudentAnswer.PaletteStatus.ANSWERED_AND_MARKED),
        'marked_for_review': sum(1 for a in answers if a.palette_status == StudentAnswer.PaletteStatus.MARKED_FOR_REVIEW),
        'not_answered': sum(1 for a in answers if a.palette_status == StudentAnswer.PaletteStatus.NOT_ANSWERED),
        'not_visited': sum(1 for a in answers if a.palette_status == StudentAnswer.PaletteStatus.NOT_VISITED),
    }
    return {
        'attempt_id': str(attempt.id),
        'examination_title': attempt.examination.title,
        'exam_type': attempt.examination.get_exam_type_display(),
        'test_category': attempt.examination.get_test_category_display(),
        'status': attempt.status,
        'status_display': attempt.get_status_display(),
        'started_at': attempt.started_at,
        'submitted_at': attempt.submitted_at,
        'counts': counts,
    }


def finalize_attempt(attempt: ExaminationAttempt, auto_submitted: bool = False) -> dict:
    """
    Atomically submit an attempt, trigger backend scoring engine,
    and return ONLY the safe submission receipt to the student caller.
    """
    with transaction.atomic():
        locked = ExaminationAttempt.objects.select_for_update().get(pk=attempt.pk)
        if locked.status == ExaminationAttempt.Status.IN_PROGRESS:
            locked.status = (
                ExaminationAttempt.Status.AUTO_SUBMITTED
                if auto_submitted
                else ExaminationAttempt.Status.SUBMITTED
            )
            locked.submitted_at = timezone.now()
            locked.save(update_fields=['status', 'submitted_at', 'updated_at'])
            evaluate_attempt(locked)
    attempt.refresh_from_db()
    return build_safe_submission_receipt(attempt)


def record_proctoring_event(attempt: ExaminationAttempt, event_type: str = 'TAB_SWITCH') -> dict:
    """Record a tab-switch or window-blur proctoring event on an active attempt."""
    if attempt.status != ExaminationAttempt.Status.IN_PROGRESS:
        return {'tab_switch_count': attempt.tab_switch_count, 'ignored': True}
    attempt.tab_switch_count += 1
    events = list(attempt.proctoring_events or [])
    events.append({
        'type': str(event_type)[:32],
        'at': timezone.now().isoformat(),
    })
    attempt.proctoring_events = events[-50:]
    attempt.save(update_fields=['tab_switch_count', 'proctoring_events', 'updated_at'])
    return {'tab_switch_count': attempt.tab_switch_count}
