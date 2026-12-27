import json
from django.contrib import messages
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from accounts.decorators import student_api_required, student_required
from accounts.models import StudentProfile, User
from accounts.profile_utils import (
    apply_common_user_profile_update,
    compute_completeness,
    handle_avatar_upload_json,
    process_password_change,
)
from ai_engine.auto_runner import trigger_daily_check_async
from ai_engine.daily_scheduler import get_periodic_refresh_context
from ai_engine.providers import explain_mistake_with_ai
from examinations.models import Examination, ExaminationAttempt
from examinations.services import finalize_attempt
from questions.models import Chapter, Question, Subject
from scoring.engine import (
    compute_exam_rankings,
    compute_overall_rankings,
    get_pacing_comparison,
    get_student_rank_for_result,
    get_student_released_rank_summary,
    process_due_auto_releases,
)
from scoring.models import ExaminationResult, QuestionEvaluation
from .models import BookmarkedQuestion, StudentNotification
from .notifications import mark_result_notification_read


def _released_results_for_student(user):
    """Return ONLY results explicitly released by an Administrator for this student."""
    return (
        ExaminationResult.objects.filter(student=user)
        .filter(Q(is_released_to_student=True) | Q(examination__results_published_to_students=True))
        .select_related(
            'examination',
            'examination__results_published_by',
            'examination__results_published_by__admin_profile',
            'examination__created_by',
            'examination__created_by__admin_profile',
            'attempt',
            'released_by',
            'released_by__admin_profile',
        )
        .order_by('-released_at', '-evaluated_at')
    )


def _auto_finalize_expired_attempts(user) -> None:
    """Auto-submit any expired in-progress attempts for this student so history & status stay accurate."""
    expired = ExaminationAttempt.objects.filter(
        student=user,
        status=ExaminationAttempt.Status.IN_PROGRESS,
        expires_at__lte=timezone.now(),
    ).select_related('examination')
    for att in expired:
        finalize_attempt(att, auto_submitted=True)


@student_required
def dashboard_view(request):
    """
    Student Dashboard.
    SECURITY CRITICAL: Never queries or exposes unreleased scores, ranks, or answer keys.
    Only results explicitly released by an Administrator are shown.
    """
    _auto_finalize_expired_attempts(request.user)
    process_due_auto_releases()
    trigger_daily_check_async()
    now = timezone.now()
    exam_type_filter = request.GET.get('exam_type', '').strip()
    subject_filter = request.GET.get('subject', '').strip()
    chapter_filter = request.GET.get('chapter', '').strip()
    category_filter = request.GET.get('category', '').strip()

    base_exams = (
        Examination.objects.filter(status=Examination.Status.PUBLISHED, is_active=True)
        .select_related('subject', 'chapter', 'chapter__subject')
        .prefetch_related('sections')
        .order_by('-created_at')
    )

    if exam_type_filter in {
        Examination.ExamType.JEE_MAIN,
        Examination.ExamType.JEE_ADVANCED,
        Examination.ExamType.NEET,
    }:
        base_exams = base_exams.filter(exam_type=exam_type_filter)
    if subject_filter:
        base_exams = base_exams.filter(
            Q(subject__slug=subject_filter) | Q(sections__subject__slug=subject_filter)
        ).distinct()
    if chapter_filter:
        base_exams = base_exams.filter(chapter_id=chapter_filter)
    if category_filter in {
        Examination.TestCategory.FULL_LENGTH,
        Examination.TestCategory.SUBJECT_WISE,
        Examination.TestCategory.CHAPTER_WISE,
    }:
        base_exams = base_exams.filter(test_category=category_filter)

    available_exams = []
    upcoming_exams = []
    for exam in base_exams:
        if exam.scheduled_start and exam.scheduled_start > now:
            upcoming_exams.append(exam)
        elif not exam.scheduled_end or exam.scheduled_end >= now:
            available_exams.append(exam)

    jee_main_tests = [e for e in available_exams if e.exam_type == Examination.ExamType.JEE_MAIN]
    jee_advanced_tests = [e for e in available_exams if e.exam_type == Examination.ExamType.JEE_ADVANCED]
    neet_tests = [e for e in available_exams if e.exam_type == Examination.ExamType.NEET]
    full_length_tests = [e for e in available_exams if e.test_category == Examination.TestCategory.FULL_LENGTH]
    subject_wise_tests = [e for e in available_exams if e.test_category == Examination.TestCategory.SUBJECT_WISE]
    chapter_wise_tests = [e for e in available_exams if e.test_category == Examination.TestCategory.CHAPTER_WISE]

    recent_attempts = (
        ExaminationAttempt.objects.filter(student=request.user)
        .select_related('examination', 'examination__subject', 'examination__chapter')
        .annotate(answered_count=Count('answers'))
        .order_by('-started_at')[:8]
    )

    # Strictly fetch ONLY admin-released results & released competition ranks
    released_results = list(_released_results_for_student(request.user))
    released_results_by_attempt = {r.attempt_id: r for r in released_results}
    rank_summary = get_student_released_rank_summary(request.user)

    in_progress_map = {
        att.examination_id: att
        for att in ExaminationAttempt.objects.filter(
            student=request.user,
            status=ExaminationAttempt.Status.IN_PROGRESS,
            expires_at__gt=now,
        )
    }

    subjects = Subject.objects.filter(is_active=True).order_by('display_order')
    chapters = Chapter.objects.filter(is_active=True).select_related('subject').order_by('subject__display_order', 'display_order')

    context = {
        'profile': getattr(request.user, 'student_profile', None),
        'subjects': subjects,
        'chapters': chapters,
        'available_exams': available_exams,
        'upcoming_exams': upcoming_exams,
        'jee_main_tests': jee_main_tests,
        'jee_advanced_tests': jee_advanced_tests,
        'neet_tests': neet_tests,
        'full_length_tests': full_length_tests,
        'subject_wise_tests': subject_wise_tests,
        'chapter_wise_tests': chapter_wise_tests,
        'recent_attempts': recent_attempts,
        'released_results': released_results[:6],
        'released_results_by_attempt': released_results_by_attempt,
        'rank_summary': rank_summary,
        'in_progress_map': in_progress_map,
        'periodic_ctx': get_periodic_refresh_context(),
        'active_filters': {
            'exam_type': exam_type_filter,
            'subject': subject_filter,
            'chapter': chapter_filter,
            'category': category_filter,
        },
        'total_attempts_count': ExaminationAttempt.objects.filter(student=request.user).count(),
        'completed_attempts_count': ExaminationAttempt.objects.filter(
            student=request.user,
            status__in=[ExaminationAttempt.Status.SUBMITTED, ExaminationAttempt.Status.AUTO_SUBMITTED],
        ).count(),
        'released_results_count': len(released_results),
    }
    return render(request, 'student/dashboard.html', context)


def _render_track_or_mock_hub(request, *, mode: str):
    """Render a dedicated page for JEE Main, JEE Advanced, NEET UG, or Daily/Full-Length Mock Tests."""
    _auto_finalize_expired_attempts(request.user)
    process_due_auto_releases()
    trigger_daily_check_async()
    now = timezone.now()

    qs = (
        Examination.objects.filter(status=Examination.Status.PUBLISHED, is_active=True)
        .select_related('subject', 'chapter', 'chapter__subject')
        .prefetch_related('sections__subject')
        .order_by('-created_at')
    )
    if mode == 'mock_tests':
        qs = qs.filter(test_category=Examination.TestCategory.FULL_LENGTH)
    else:
        qs = qs.filter(exam_type=mode)

    available_exams = [
        e for e in qs
        if (not e.scheduled_start or e.scheduled_start <= now)
        and (not e.scheduled_end or e.scheduled_end >= now)
    ]

    in_progress_map = {
        att.examination_id: att
        for att in ExaminationAttempt.objects.filter(
            student=request.user,
            status=ExaminationAttempt.Status.IN_PROGRESS,
            expires_at__gt=now,
        )
    }

    meta_by_mode = {
        'JEE_MAIN': {
            'hub_title': 'JEE Main Mock Examinations',
            'hub_kicker': 'JEE Main Track',
            'hub_subtitle': 'Full-length daily mocks, 3-day subject drills, and weekly chapter tests aligned to JEE Main.',
            'hub_border_class': 'border-l-[#315EFB]',
            'hub_badge_class': 'bg-blue-50 text-blue-700 border border-blue-200',
        },
        'JEE_ADVANCED': {
            'hub_title': 'JEE Advanced Mock Examinations',
            'hub_kicker': 'JEE Advanced Track',
            'hub_subtitle': 'Multi-concept daily tests, subject drills, and weekly chapter tests aligned to JEE Advanced.',
            'hub_border_class': 'border-l-[#635BFF]',
            'hub_badge_class': 'bg-indigo-50 text-indigo-700 border border-indigo-200',
        },
        'NEET': {
            'hub_title': 'NEET UG Mock Examinations',
            'hub_kicker': 'NEET UG Track',
            'hub_subtitle': 'NCERT-aligned Physics, Chemistry, Botany & Zoology daily mocks, subject tests, and chapter drills.',
            'hub_border_class': 'border-l-emerald-600',
            'hub_badge_class': 'bg-emerald-50 text-emerald-700 border border-emerald-200',
        },
        'mock_tests': {
            'hub_title': 'Daily & Full-Length Mock Tests',
            'hub_kicker': 'Full-Length Suite',
            'hub_subtitle': 'Timed full-syllabus mock examinations refreshed daily across JEE Main, JEE Advanced & NEET UG.',
            'hub_border_class': 'border-l-navy-900',
            'hub_badge_class': 'bg-slate-100 text-navy-900 border border-slate-200',
        },
    }

    context = {
        'mode': mode,
        'total_tests': len(available_exams),
        'full_length_tests': [e for e in available_exams if e.test_category == Examination.TestCategory.FULL_LENGTH],
        'subject_wise_tests': [e for e in available_exams if e.test_category == Examination.TestCategory.SUBJECT_WISE],
        'chapter_wise_tests': [e for e in available_exams if e.test_category == Examination.TestCategory.CHAPTER_WISE],
        'jee_main_tests': [e for e in available_exams if e.exam_type == Examination.ExamType.JEE_MAIN],
        'jee_advanced_tests': [e for e in available_exams if e.exam_type == Examination.ExamType.JEE_ADVANCED],
        'neet_tests': [e for e in available_exams if e.exam_type == Examination.ExamType.NEET],
        'in_progress_map': in_progress_map,
        'periodic_ctx': get_periodic_refresh_context(),
        **meta_by_mode[mode],
    }
    return render(request, 'student/track_hub.html', context)


@student_required
def jee_main_view(request):
    return _render_track_or_mock_hub(request, mode=Examination.ExamType.JEE_MAIN)


@student_required
def jee_advanced_view(request):
    return _render_track_or_mock_hub(request, mode=Examination.ExamType.JEE_ADVANCED)


@student_required
def neet_view(request):
    return _render_track_or_mock_hub(request, mode=Examination.ExamType.NEET)


@student_required
def mock_tests_view(request):
    return _render_track_or_mock_hub(request, mode='mock_tests')


@student_required
def subject_practice_view(request):
    """Dedicated Subject-Wise Practice directory & filterable test launcher."""
    process_due_auto_releases()
    trigger_daily_check_async()
    now = timezone.now()
    exam_type_filter = request.GET.get('exam_type', '').strip()
    subject_filter = request.GET.get('subject', '').strip()

    qs = (
        Examination.objects.filter(
            status=Examination.Status.PUBLISHED,
            is_active=True,
            test_category=Examination.TestCategory.SUBJECT_WISE,
        )
        .select_related('subject', 'chapter')
        .prefetch_related('sections__subject')
        .order_by('-created_at')
    )
    all_subject_tests = [
        e for e in qs
        if (not e.scheduled_start or e.scheduled_start <= now)
        and (not e.scheduled_end or e.scheduled_end >= now)
    ]

    subject_counts: dict[str, int] = {}
    for ex in all_subject_tests:
        slugs = set()
        if ex.subject_id:
            slugs.add(ex.subject.slug)
        for sec in ex.sections.all():
            slugs.add(sec.subject.slug)
        for slug in slugs:
            subject_counts[slug] = subject_counts.get(slug, 0) + 1

    filtered_tests = []
    for ex in all_subject_tests:
        if exam_type_filter in {
            Examination.ExamType.JEE_MAIN,
            Examination.ExamType.JEE_ADVANCED,
            Examination.ExamType.NEET,
        } and ex.exam_type != exam_type_filter:
            continue
        if subject_filter:
            ex_slugs = {ex.subject.slug} if ex.subject_id else set()
            ex_slugs.update(sec.subject.slug for sec in ex.sections.all())
            if subject_filter not in ex_slugs:
                continue
        filtered_tests.append(ex)

    subjects = list(Subject.objects.filter(is_active=True).order_by('display_order'))
    for sub in subjects:
        sub.practice_count = subject_counts.get(sub.slug, 0)

    in_progress_map = {
        att.examination_id: att
        for att in ExaminationAttempt.objects.filter(
            student=request.user,
            status=ExaminationAttempt.Status.IN_PROGRESS,
            expires_at__gt=now,
        )
    }

    return render(request, 'student/subject_practice.html', {
        'subjects': subjects,
        'tests': filtered_tests,
        'total_subject_tests': len(all_subject_tests),
        'in_progress_map': in_progress_map,
        'periodic_ctx': get_periodic_refresh_context(),
        'active_filters': {
            'exam_type': exam_type_filter,
            'subject': subject_filter,
        },
    })


@student_required
def chapter_practice_view(request):
    """Dedicated Chapter-Wise Practice directory with subject & chapter search filters."""
    process_due_auto_releases()
    trigger_daily_check_async()
    now = timezone.now()
    exam_type_filter = request.GET.get('exam_type', '').strip()
    subject_filter = request.GET.get('subject', '').strip()
    chapter_filter = request.GET.get('chapter', '').strip()
    q = request.GET.get('q', '').strip()

    qs = (
        Examination.objects.filter(
            status=Examination.Status.PUBLISHED,
            is_active=True,
            test_category=Examination.TestCategory.CHAPTER_WISE,
        )
        .select_related('subject', 'chapter', 'chapter__subject')
        .prefetch_related('sections__subject')
        .order_by('-created_at')
    )
    all_chapter_tests = [
        e for e in qs
        if (not e.scheduled_start or e.scheduled_start <= now)
        and (not e.scheduled_end or e.scheduled_end >= now)
    ]

    filtered_tests = []
    for ex in all_chapter_tests:
        if exam_type_filter in {
            Examination.ExamType.JEE_MAIN,
            Examination.ExamType.JEE_ADVANCED,
            Examination.ExamType.NEET,
        } and ex.exam_type != exam_type_filter:
            continue
        if subject_filter:
            sub_slug = ex.subject.slug if ex.subject_id else (ex.chapter.subject.slug if ex.chapter_id else '')
            if sub_slug != subject_filter:
                continue
        if chapter_filter and str(ex.chapter_id or '') != chapter_filter:
            continue
        if q:
            hay = f"{ex.title} {ex.chapter.name if ex.chapter_id else ''} {ex.subject.name if ex.subject_id else ''}".lower()
            if q.lower() not in hay:
                continue
        filtered_tests.append(ex)

    subjects = Subject.objects.filter(is_active=True).order_by('display_order')
    chapters_qs = Chapter.objects.filter(is_active=True).select_related('subject').order_by('subject__display_order', 'display_order')
    if subject_filter:
        chapters_qs = chapters_qs.filter(subject__slug=subject_filter)

    in_progress_map = {
        att.examination_id: att
        for att in ExaminationAttempt.objects.filter(
            student=request.user,
            status=ExaminationAttempt.Status.IN_PROGRESS,
            expires_at__gt=now,
        )
    }

    return render(request, 'student/chapter_practice.html', {
        'subjects': subjects,
        'chapters': chapters_qs,
        'tests': filtered_tests,
        'total_chapter_tests': len(all_chapter_tests),
        'in_progress_map': in_progress_map,
        'periodic_ctx': get_periodic_refresh_context(),
        'active_filters': {
            'exam_type': exam_type_filter,
            'subject': subject_filter,
            'chapter': chapter_filter,
            'q': q,
        },
    })


@student_required
def exam_history_view(request):
    """
    Student Examination History.
    Shows scores/result link ONLY for attempts whose result has been released by an Administrator.
    """
    _auto_finalize_expired_attempts(request.user)
    process_due_auto_releases()
    attempts_qs = (
        ExaminationAttempt.objects.filter(student=request.user)
        .select_related('examination', 'examination__subject', 'examination__chapter')
        .order_by('-started_at')
    )
    released_results_by_attempt = {
        r.attempt_id: r for r in _released_results_for_student(request.user)
    }
    page_obj = Paginator(attempts_qs, 20).get_page(request.GET.get('page'))
    for att in page_obj.object_list:
        att.released_result = released_results_by_attempt.get(att.id)

    total_attempts_count = attempts_qs.count()
    completed_attempts_count = attempts_qs.filter(
        status__in=[ExaminationAttempt.Status.SUBMITTED, ExaminationAttempt.Status.AUTO_SUBMITTED]
    ).count()

    return render(request, 'student/history.html', {
        'attempts': page_obj,
        'page_obj': page_obj,
        'released_results_by_attempt': released_results_by_attempt,
        'total_attempts_count': total_attempts_count,
        'completed_attempts_count': completed_attempts_count,
        'released_results_count': len(released_results_by_attempt),
    })


@student_required
def student_result_detail_view(request, attempt_id):
    """
    Student Result View.
    SECURITY CRITICAL: Enforces ownership (IDOR) AND Admin release authorization.
    Returns HTTP 403 if the administrator has not released the result.
    """
    process_due_auto_releases()
    attempt = get_object_or_404(
        ExaminationAttempt.objects.select_related('examination'),
        id=attempt_id,
        student=request.user,
    )
    result = (
        ExaminationResult.objects.filter(attempt=attempt)
        .select_related(
            'released_by',
            'released_by__admin_profile',
            'examination__results_published_by',
            'examination__results_published_by__admin_profile',
            'examination__created_by',
            'examination__created_by__admin_profile',
        )
        .first()
    )
    if not result or not result.is_visible_to_student:
        raise PermissionDenied('This examination result has not been released by the administrator yet.')

    mark_result_notification_read(request.user, result)
    exam = attempt.examination
    rank, total_candidates, percentile = get_student_rank_for_result(result)
    pacing = get_pacing_comparison(result)

    evaluations = None
    mistake_evaluations = None
    mistake_by_subject: dict[str, int] = {}
    bookmarked_q_ids = set()
    if exam.show_solutions_to_students:
        eval_list = list(
            result.question_evaluations.select_related(
                'exam_question__question',
                'exam_question__question__chapter',
                'exam_question__section__subject',
            )
            .prefetch_related('exam_question__question__options')
            .order_by('exam_question__question_number')
        )
        answers_by_eq = {ans.exam_question_id: ans for ans in attempt.answers.all()}
        mistake_list = []
        for ev in eval_list:
            ans = answers_by_eq.get(ev.exam_question_id)
            ev.selected_option_labels = {
                str(o).strip().upper()
                for o in (ans.selected_options if ans and ans.selected_options else [])
            }
            if not ev.selected_option_labels and ev.student_response_summary and ev.student_response_summary not in {'-', 'Not Attempted'}:
                ev.selected_option_labels = {
                    part.strip().upper()
                    for part in ev.student_response_summary.split(',')
                    if part.strip() in {'A', 'B', 'C', 'D'}
                }
            ev.pacing_info = pacing['by_eq'].get(
                ev.exam_question_id,
                {
                    'student_seconds': ev.time_spent_seconds,
                    'exam_avg_seconds': 0.0,
                    'topper_seconds': ev.time_spent_seconds,
                },
            )
            if ev.status in {QuestionEvaluation.EvalStatus.INCORRECT, QuestionEvaluation.EvalStatus.PARTIAL}:
                mistake_list.append(ev)
                sub_name = ev.exam_question.section.subject.name
                mistake_by_subject[sub_name] = mistake_by_subject.get(sub_name, 0) + 1
        evaluations = eval_list
        mistake_evaluations = mistake_list
        bookmarked_q_ids = set(
            BookmarkedQuestion.objects.filter(student=request.user).values_list('question_id', flat=True)
        )

    return render(request, 'student/result.html', {
        'attempt': attempt,
        'exam': exam,
        'result': result,
        'publisher_admin': result.publisher_admin,
        'rank': rank,
        'total_candidates': total_candidates,
        'percentile': percentile,
        'evaluations': evaluations,
        'mistake_evaluations': mistake_evaluations,
        'mistake_by_subject': mistake_by_subject,
        'bookmarked_q_ids': bookmarked_q_ids,
        'total_time_seconds': pacing['attempt_duration_seconds'],
        'question_time_seconds': pacing['total_question_seconds'],
    })


@student_required
@require_POST
def api_explain_mistake(request, attempt_id):
    """
    Generate or refine an AI step-by-step mistake explanation for a single wrong answer
    on a released result with solutions enabled.
    """
    attempt = get_object_or_404(
        ExaminationAttempt.objects.select_related('examination'),
        id=attempt_id,
        student=request.user,
    )
    result = ExaminationResult.objects.filter(attempt=attempt).first()
    if not result or not result.is_visible_to_student or not attempt.examination.show_solutions_to_students:
        return JsonResponse({'ok': False, 'error': 'Solutions are not enabled for this result.'}, status=403)

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON payload.'}, status=400)

    ev_id = payload.get('evaluation_id')
    if not ev_id:
        return JsonResponse({'ok': False, 'error': 'evaluation_id is required.'}, status=400)

    ev = get_object_or_404(
        QuestionEvaluation.objects.select_related(
            'exam_question__question',
            'exam_question__question__chapter',
            'exam_question__section__subject',
        ).prefetch_related('exam_question__question__options'),
        pk=ev_id,
        result=result,
    )

    q = ev.exam_question.question
    options_summary = ' | '.join(
        f"({opt.label}) {opt.text}" for opt in q.options.all().order_by('display_order', 'label')
    )
    breakdown = explain_mistake_with_ai(
        statement=q.statement,
        options_summary=options_summary,
        student_answer=ev.student_response_summary,
        correct_answer=ev.correct_answer_summary,
        existing_explanation=q.explanation,
        subject_name=ev.exam_question.section.subject.name,
        chapter_name=q.chapter.name,
    )
    return JsonResponse({'ok': True, **breakdown})


@student_required
def student_profile_view(request):
    """
    Modern Candidate Profile, Academic Settings, and Account Security View.
    SECURITY CRITICAL: Never exposes unreleased scores, percentages, or ranks.
    """
    profile, _ = StudentProfile.objects.get_or_create(user=request.user)
    password_form = PasswordChangeForm(request.user)
    active_tab = request.GET.get('tab', 'overview').strip() or 'overview'

    if request.method == 'POST':
        form_action = request.POST.get('form_action', 'update_profile')
        if form_action == 'change_password':
            active_tab = 'security'
            ok, password_form = process_password_change(request)
            if ok:
                messages.success(request, 'Password updated securely.')
                return redirect(f"{request.path}?tab=security")
            messages.error(request, 'Please correct the password errors below.')
        else:
            active_tab = 'edit'
            errors = apply_common_user_profile_update(request.user, request.POST, request.FILES)
            target_exam = request.POST.get('target_exam', profile.target_exam)
            if target_exam in dict(StudentProfile.TargetExam.choices):
                profile.target_exam = target_exam
            try:
                year = int(request.POST.get('target_year', profile.target_year))
                if 2026 <= year <= 2032:
                    profile.target_year = year
            except (TypeError, ValueError):
                pass
            try:
                goal = int(request.POST.get('daily_study_goal_minutes', profile.daily_study_goal_minutes))
                if 15 <= goal <= 720:
                    profile.daily_study_goal_minutes = goal
            except (TypeError, ValueError):
                pass
            profile.batch_name = request.POST.get('batch_name', '').strip()[:80]
            profile.institution = request.POST.get('institution', '').strip()[:150]
            profile.city = request.POST.get('city', '').strip()[:80]
            profile.state = request.POST.get('state', '').strip()[:80]
            profile.save()

            if errors:
                for err in errors:
                    messages.error(request, err)
            else:
                messages.success(request, 'Candidate profile updated.')
                return redirect('students:profile')

    completed_attempts_count = ExaminationAttempt.objects.filter(
        student=request.user,
        status__in=[ExaminationAttempt.Status.SUBMITTED, ExaminationAttempt.Status.AUTO_SUBMITTED],
    ).count()
    recent_attempts = (
        ExaminationAttempt.objects.filter(student=request.user)
        .select_related('examination')
        .order_by('-started_at')[:5]
    )
    released_results = list(_released_results_for_student(request.user))
    released_by_attempt = {r.attempt_id: r for r in released_results}
    released_avg_accuracy = (
        round(sum(float(r.accuracy_percentage) for r in released_results) / len(released_results), 1)
        if released_results
        else None
    )
    rank_summary = get_student_released_rank_summary(request.user)
    bookmarked_count = BookmarkedQuestion.objects.filter(student=request.user).count()

    completeness = compute_completeness([
        ('Full Name', bool(request.user.first_name and request.user.last_name)),
        ('Phone Number', bool(request.user.phone)),
        ('Study Bio / Motto', bool(request.user.bio)),
        ('School / Institute', bool(profile.institution)),
        ('City & State', bool(profile.city and profile.state)),
        ('Verified Email', bool(request.user.is_email_verified)),
    ])

    return render(request, 'student/profile.html', {
        'profile': profile,
        'target_choices': StudentProfile.TargetExam.choices,
        'avatar_themes': User.AvatarTheme.choices,
        'password_form': password_form,
        'active_tab': active_tab,
        'completed_attempts_count': completed_attempts_count,
        'recent_attempts': recent_attempts,
        'released_by_attempt': released_by_attempt,
        'released_count': len(released_results),
        'released_avg_accuracy': released_avg_accuracy,
        'rank_summary': rank_summary,
        'bookmarked_count': bookmarked_count,
        'completeness': completeness,
    })


@student_required
@require_POST
def api_student_avatar_upload(request):
    """Instant photo upload / removal endpoint for the Student Profile photo uploader."""
    return handle_avatar_upload_json(request)


@student_required
def scoreboard_view(request):
    """
    Student Competition Scoreboard.
    SECURITY CRITICAL: Exposes ONLY examinations and results explicitly released
    by an Administrator (`results_published_to_students=True`).
    Uses canonical deduplicated competition rankings & percentiles.
    """
    process_due_auto_releases()
    exam_type_filter = request.GET.get('exam_type', '').strip()
    test_category_filter = request.GET.get('test_category', '').strip()
    exam_id = request.GET.get('examination', '').strip()
    mode = request.GET.get('mode', 'exam').strip()

    released_exams = Examination.objects.filter(
        Q(results_published_to_students=True) | Q(results__is_released_to_student=True),
        results__isnull=False,
    ).select_related(
        'results_published_by',
        'results_published_by__admin_profile',
        'created_by',
        'created_by__admin_profile',
    ).distinct().order_by('-created_at')

    if exam_type_filter in {
        Examination.ExamType.JEE_MAIN,
        Examination.ExamType.JEE_ADVANCED,
        Examination.ExamType.NEET,
    }:
        released_exams = released_exams.filter(exam_type=exam_type_filter)
    if test_category_filter in {
        Examination.TestCategory.FULL_LENGTH,
        Examination.TestCategory.SUBJECT_WISE,
        Examination.TestCategory.CHAPTER_WISE,
    }:
        released_exams = released_exams.filter(test_category=test_category_filter)

    selected_exam = None
    if mode != 'overall':
        selected_exam = released_exams.filter(pk=exam_id).first() if exam_id else released_exams.first()

    standings = []
    my_entry = None

    overall_standings = compute_overall_rankings(
        exam_type_filter=exam_type_filter,
        test_category_filter=test_category_filter,
        released_only=True,
    )
    overall_my_entry = None
    for row in overall_standings:
        row['is_me'] = (row['student_id'] == request.user.id)
        if row['is_me']:
            overall_my_entry = row

    if mode == 'overall':
        standings = overall_standings
        my_entry = overall_my_entry
    elif selected_exam:
        standings = compute_exam_rankings(selected_exam, released_only=True)
        for entry in standings:
            entry['is_me'] = (entry['student_id'] == request.user.id)
            if entry['is_me']:
                my_entry = entry

    podium = standings[:3]
    leader_score = standings[0]['total_marks'] if standings else None
    scoreboard_publisher = None
    if selected_exam:
        first_rel = (
            ExaminationResult.objects.filter(examination=selected_exam)
            .filter(Q(examination__results_published_to_students=True) | Q(is_released_to_student=True))
            .select_related('released_by', 'released_by__admin_profile')
            .order_by('-released_at')
            .first()
        )
        scoreboard_publisher = (
            selected_exam.results_published_by
            or (first_rel.released_by if first_rel else None)
            or selected_exam.created_by
        )

    return render(request, 'student/scoreboard.html', {
        'mode': 'overall' if mode == 'overall' else 'exam',
        'released_exams': released_exams,
        'selected_exam': selected_exam,
        'scoreboard_publisher': scoreboard_publisher,
        'exam_type_filter': exam_type_filter,
        'test_category_filter': test_category_filter,
        'standings': standings,
        'podium': podium,
        'my_entry': my_entry,
        'leader_score': leader_score,
        'total_competitors': len(standings),
        'overall_standings': overall_standings,
        'overall_my_entry': overall_my_entry,
        'overall_total_competitors': len(overall_standings),
    })


@student_required
@require_POST
def api_toggle_bookmark(request):
    """Toggle revision bookmark on a question from a released examination result."""
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON payload'}, status=400)

    question_id = payload.get('question_id')
    attempt_id = payload.get('attempt_id')
    note = str(payload.get('note', '')).strip()[:255]
    if not question_id:
        return JsonResponse({'error': 'question_id is required'}, status=400)

    question = get_object_or_404(Question, pk=question_id)

    # Security check: question must belong to at least one released result for this student
    released_q_exists = QuestionEvaluation.objects.filter(
        result__in=_released_results_for_student(request.user),
        exam_question__question=question,
    ).exists()
    if not released_q_exists:
        return JsonResponse({'error': 'Cannot bookmark questions from unreleased exams.'}, status=403)

    existing = BookmarkedQuestion.objects.filter(student=request.user, question=question).first()
    if existing:
        existing.delete()
        bookmarked = False
    else:
        attempt_obj = None
        if attempt_id:
            attempt_obj = ExaminationAttempt.objects.filter(pk=attempt_id, student=request.user).first()
        BookmarkedQuestion.objects.create(
            student=request.user,
            question=question,
            attempt=attempt_obj,
            note=note,
        )
        bookmarked = True

    return JsonResponse({
        'bookmarked': bookmarked,
        'count': BookmarkedQuestion.objects.filter(student=request.user).count(),
    })


@student_required
def revision_hub_view(request):
    """
    Weak-Chapter Analytics, Mistake Notebook, and Bookmarked Questions Hub.
    SECURITY CRITICAL: Uses ONLY released results (and reveals solutions/keys strictly
    when `show_solutions_to_students=True`).
    """
    process_due_auto_releases()
    released_results = list(_released_results_for_student(request.user))
    subject_filter = request.GET.get('subject', '').strip()
    exam_filter = request.GET.get('exam', '').strip()

    eval_qs = QuestionEvaluation.objects.filter(result__in=released_results).select_related(
        'result__examination',
        'exam_question__question',
        'exam_question__question__subject',
        'exam_question__question__chapter',
    ).prefetch_related('exam_question__question__options')
    if subject_filter:
        eval_qs = eval_qs.filter(exam_question__question__subject_id=subject_filter)

    chapter_buckets: dict[int, dict] = {}
    mistakes: list[dict] = []
    mistakes_by_exam_map: dict[int, dict] = {}
    mistake_exam_options: dict[int, Examination] = {}
    solution_allowed_q_ids: set[int] = set()
    latest_eval_by_q: dict[int, QuestionEvaluation] = {}

    for ev in eval_qs:
        q = ev.exam_question.question
        exam = ev.result.examination
        if ev.student_response_summary and ev.student_response_summary not in {'-', 'Not Attempted'}:
            ev.selected_option_labels = {
                part.strip().upper()
                for part in ev.student_response_summary.split(',')
                if part.strip().upper() in {'A', 'B', 'C', 'D'}
            }
        else:
            ev.selected_option_labels = set()
        if exam.show_solutions_to_students:
            solution_allowed_q_ids.add(q.id)
            if q.id not in latest_eval_by_q:
                latest_eval_by_q[q.id] = ev

        ch = q.chapter
        bucket = chapter_buckets.setdefault(
            ch.id,
            {
                'chapter_id': ch.id,
                'chapter_name': ch.name,
                'subject_name': q.subject.name,
                'correct': 0,
                'incorrect': 0,
                'partial': 0,
                'unattempted': 0,
                'total_time': 0,
                'total_questions': 0,
            },
        )
        bucket['total_questions'] += 1
        bucket['total_time'] += int(ev.time_spent_seconds or 0)
        if ev.status == QuestionEvaluation.EvalStatus.CORRECT:
            bucket['correct'] += 1
        elif ev.status == QuestionEvaluation.EvalStatus.INCORRECT:
            bucket['incorrect'] += 1
        elif ev.status == QuestionEvaluation.EvalStatus.PARTIAL:
            bucket['partial'] += 1
        else:
            bucket['unattempted'] += 1

        if (
            exam.show_solutions_to_students
            and ev.status in {QuestionEvaluation.EvalStatus.INCORRECT, QuestionEvaluation.EvalStatus.PARTIAL}
        ):
            mistake_exam_options[exam.id] = exam
            if exam_filter and str(exam.id) != exam_filter:
                continue
            item = {
                'evaluation': ev,
                'question': q,
                'exam': exam,
                'attempt_id': ev.result.attempt_id,
            }
            mistakes.append(item)
            group = mistakes_by_exam_map.setdefault(
                exam.id,
                {
                    'exam': exam,
                    'attempt_id': ev.result.attempt_id,
                    'publisher_admin': ev.result.publisher_admin,
                    'mistakes': [],
                },
            )
            group['mistakes'].append(item)

    mistakes_by_exam = list(mistakes_by_exam_map.values())
    for grp in mistakes_by_exam:
        grp['mistake_count'] = len(grp['mistakes'])

    chapter_analytics = []
    for item in chapter_buckets.values():
        attempted = item['correct'] + item['incorrect'] + item['partial']
        acc = round((item['correct'] / attempted) * 100, 1) if attempted > 0 else 0.0
        avg_t = round(item['total_time'] / item['total_questions'], 1) if item['total_questions'] > 0 else 0.0
        item['attempted'] = attempted
        item['accuracy'] = acc
        item['avg_time'] = avg_t
        item['is_weak'] = attempted > 0 and acc < 60.0
        chapter_analytics.append(item)

    chapter_analytics.sort(key=lambda c: (c['accuracy'], -c['incorrect'], c['chapter_name']))

    bookmarks_qs = BookmarkedQuestion.objects.filter(student=request.user).select_related(
        'question',
        'question__subject',
        'question__chapter',
        'attempt__examination',
    )
    if subject_filter:
        bookmarks_qs = bookmarks_qs.filter(question__subject_id=subject_filter)

    bookmarks = []
    bookmarked_q_ids = set()
    for bm in bookmarks_qs:
        bookmarked_q_ids.add(bm.question_id)
        can_view_solution = bm.question_id in solution_allowed_q_ids
        bookmarks.append({
            'bookmark': bm,
            'question': bm.question,
            'can_view_solution': can_view_solution,
            'latest_eval': latest_eval_by_q.get(bm.question_id) if can_view_solution else None,
        })

    return render(request, 'student/revision.html', {
        'chapter_analytics': chapter_analytics,
        'mistakes': mistakes[:50],
        'mistakes_by_exam': mistakes_by_exam,
        'mistake_exams': sorted(mistake_exam_options.values(), key=lambda e: e.title),
        'exam_filter': exam_filter,
        'bookmarks': bookmarks,
        'bookmarked_q_ids': bookmarked_q_ids,
        'subjects': Subject.objects.filter(is_active=True).order_by('display_order'),
        'subject_filter': subject_filter,
        'released_count': len(released_results),
    })


@student_api_required
@require_POST
def api_mark_notifications_read(request):
    """Mark one or all student notifications as read."""
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        payload = {}

    notif_id = payload.get('notification_id')
    qs = StudentNotification.objects.filter(student=request.user, is_read=False)
    if notif_id:
        qs = qs.filter(pk=notif_id)
    updated = qs.update(is_read=True, read_at=timezone.now())
    unread = StudentNotification.objects.filter(student=request.user, is_read=False).count()
    return JsonResponse({'ok': True, 'updated': updated, 'unread_count': unread})
