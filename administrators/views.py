import csv
import io
import json
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth.forms import PasswordChangeForm
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, Max, Min, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from accounts.cleanup import delete_unverified_user, purge_unverified_accounts
from accounts.decorators import admin_api_required, admin_required
from accounts.models import AdminProfile, User
from accounts.profile_utils import (
    apply_common_user_profile_update,
    compute_completeness,
    handle_avatar_upload_json,
    process_password_change,
)
from ai_engine.auto_runner import trigger_daily_check_async
from ai_engine.daily_scheduler import (
    apply_section_question_counts_to_active_tests,
    approve_and_publish_daily_run,
    ensure_daily_questions_for_today,
    ensure_periodic_rotations,
    get_periodic_refresh_context,
)
from ai_engine.models import AIQuestionGeneration, DailyQuestionRun, DailyQuestionSchedule, PeriodicTestRotation
from ai_engine.providers import AIProviderError
from ai_engine.service import RateLimitExceededError, generate_and_queue_questions
from ai_engine.validator import clean_ai_text, sanitize_svg
from examinations.models import Examination, ExaminationAttempt, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, QuestionOption, Subject, Topic, subjects_for_exam_type
from scoring.engine import compute_exam_rankings, compute_overall_rankings, process_due_auto_releases
from scoring.models import ExaminationResult, QuestionEvaluation
from students.notifications import notify_results_released, revoke_results_notifications
from .forms import (
    AIExamBuilderForm,
    AIGenerationForm,
    ChapterForm,
    DailyScheduleForm,
    ExaminationForm,
    ExaminationSectionForm,
    QuestionForm,
    SubjectForm,
    TopicForm,
)
from .models import AdminActivityLog


def _log_admin(request, action: str, target_model: str = '', target_id: str = '', details: dict | None = None):
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    ip = xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR')
    AdminActivityLog.objects.create(
        admin_user=request.user,
        action=action,
        target_model=target_model,
        target_id=str(target_id),
        details=details or {},
        ip_address=ip,
    )


def _filtered_results_queryset(request):
    qs = ExaminationResult.objects.select_related(
        'student',
        'student__student_profile',
        'examination',
        'examination__subject',
        'attempt',
    ).order_by('-evaluated_at')

    student_q = request.GET.get('student', '').strip()
    exam_id = request.GET.get('examination', '').strip()
    subject_id = request.GET.get('subject', '').strip()
    test_type = request.GET.get('test_type', '').strip()
    exam_type = request.GET.get('exam_type', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    if student_q:
        qs = qs.filter(
            Q(student__username__icontains=student_q)
            | Q(student__first_name__icontains=student_q)
            | Q(student__last_name__icontains=student_q)
            | Q(student__student_profile__roll_number__icontains=student_q)
        )
    if exam_id:
        qs = qs.filter(examination_id=exam_id)
    if subject_id:
        qs = qs.filter(
            Q(examination__subject_id=subject_id)
            | Q(examination__sections__subject_id=subject_id)
        ).distinct()
    if test_type:
        qs = qs.filter(examination__test_category=test_type)
    if exam_type:
        qs = qs.filter(examination__exam_type=exam_type)
    if date_from:
        qs = qs.filter(evaluated_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(evaluated_at__date__lte=date_to)

    return qs


@admin_required
def dashboard_view(request):
    # Release any examinations whose scheduled auto_release_at has arrived
    process_due_auto_releases()
    # Trigger non-blocking automatic daily test sync if not yet completed today
    trigger_daily_check_async()

    total_students = User.objects.filter(role=User.Role.STUDENT).count()
    total_exams = Examination.objects.count()
    total_questions = Question.objects.count()
    total_attempts = ExaminationAttempt.objects.count()
    completed_attempts = ExaminationAttempt.objects.filter(
        status__in=[ExaminationAttempt.Status.SUBMITTED, ExaminationAttempt.Status.AUTO_SUBMITTED]
    ).count()
    pending_ai_questions = Question.objects.filter(
        source=Question.Source.AI_GENERATED,
        approval_status=Question.ApprovalStatus.PENDING,
    ).count()

    filtered_results = _filtered_results_queryset(request)
    agg = filtered_results.aggregate(
        avg_marks=Avg('total_marks'),
        highest_marks=Max('total_marks'),
        lowest_marks=Min('total_marks'),
        avg_accuracy=Avg('accuracy_percentage'),
    )

    completion_rate = round((completed_attempts / total_attempts) * 100, 1) if total_attempts else 0.0

    # Subject-wise average marks across filtered results
    subject_totals: dict[str, list[float]] = {}
    total_correct = 0
    total_incorrect = 0
    total_unattempted = 0
    for res in filtered_results:
        total_correct += res.correct_count
        total_incorrect += res.incorrect_count
        total_unattempted += res.unattempted_count
        for sub_name, stats in (res.subject_wise_marks or {}).items():
            subject_totals.setdefault(sub_name, []).append(float(stats.get('obtained', 0)))

    subject_averages = {
        sub: round(sum(vals) / len(vals), 2)
        for sub, vals in subject_totals.items()
        if vals
    }

    # Difficulty analysis from QuestionEvaluation
    difficulty_stats = []
    for diff_code, diff_label in Question.Difficulty.choices:
        evals = QuestionEvaluation.objects.filter(exam_question__question__difficulty=diff_code)
        if request.GET.get('examination'):
            evals = evals.filter(result__examination_id=request.GET.get('examination'))
        total_ev = evals.count()
        correct_ev = evals.filter(status=QuestionEvaluation.EvalStatus.CORRECT).count()
        incorrect_ev = evals.filter(status=QuestionEvaluation.EvalStatus.INCORRECT).count()
        acc = round((correct_ev / (correct_ev + incorrect_ev)) * 100, 1) if (correct_ev + incorrect_ev) else 0.0
        difficulty_stats.append({
            'label': diff_label,
            'total': total_ev,
            'correct': correct_ev,
            'incorrect': incorrect_ev,
            'accuracy': acc,
        })

    # Top rankings from filtered results
    top_results = filtered_results.order_by('-total_marks', '-accuracy_percentage')[:10]
    recent_logs = AdminActivityLog.objects.select_related('admin_user')[:8]

    chart_data = {
        'subject_labels': list(subject_averages.keys()),
        'subject_values': list(subject_averages.values()),
        'correct_vs_incorrect': [total_correct, total_incorrect, total_unattempted],
        'difficulty_labels': [d['label'] for d in difficulty_stats],
        'difficulty_accuracy': [d['accuracy'] for d in difficulty_stats],
    }

    context = {
        'summary': {
            'total_students': total_students,
            'total_exams': total_exams,
            'total_questions': total_questions,
            'total_attempts': total_attempts,
            'completed_attempts': completed_attempts,
            'completion_rate': completion_rate,
            'pending_ai_questions': pending_ai_questions,
            'avg_marks': round(float(agg['avg_marks'] or 0), 2),
            'highest_marks': round(float(agg['highest_marks'] or 0), 2),
            'lowest_marks': round(float(agg['lowest_marks'] or 0), 2),
            'avg_accuracy': round(float(agg['avg_accuracy'] or 0), 2),
        },
        'top_results': top_results,
        'difficulty_stats': difficulty_stats,
        'subject_averages': subject_averages,
        'recent_logs': recent_logs,
        'chart_data_json': json.dumps(chart_data),
        'examinations': Examination.objects.all().order_by('title'),
        'subjects': Subject.objects.all().order_by('display_order'),
        'filters': {
            'student': request.GET.get('student', ''),
            'examination': request.GET.get('examination', ''),
            'subject': request.GET.get('subject', ''),
            'test_type': request.GET.get('test_type', ''),
            'date_from': request.GET.get('date_from', ''),
            'date_to': request.GET.get('date_to', ''),
        },
    }
    return render(request, 'admin/dashboard.html', context)


# ---- Student Management ----

@admin_required
def students_list_view(request):
    purge_unverified_accounts()
    q = request.GET.get('q', '').strip()
    students = User.objects.filter(role=User.Role.STUDENT).select_related('student_profile').annotate(
        attempt_count=Count('exam_attempts', distinct=True),
        avg_score=Avg('exam_results__total_marks'),
    )
    if q:
        students = students.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(email__icontains=q)
            | Q(student_profile__roll_number__icontains=q)
        )
    unverified_count = User.objects.filter(
        role=User.Role.STUDENT,
        is_email_verified=False,
        is_superuser=False,
        is_staff=False,
    ).count()
    page_obj = Paginator(students.order_by('-date_joined'), 25).get_page(request.GET.get('page'))
    return render(request, 'admin/students_list.html', {
        'students': page_obj,
        'page_obj': page_obj,
        'q': q,
        'unverified_count': unverified_count,
    })


@admin_required
@require_POST
def student_delete_unverified_view(request, user_id):
    student = get_object_or_404(User, pk=user_id, role=User.Role.STUDENT)
    if student.is_email_verified:
        messages.warning(request, 'Verified student accounts cannot be deleted from unverified cleanup.')
        return redirect(request.META.get('HTTP_REFERER') or 'administrators:students_list')
    email = student.email
    username = student.username
    if delete_unverified_user(student):
        _log_admin(request, 'DELETE_UNVERIFIED_STUDENT', 'User', user_id, {'username': username, 'email': email})
        messages.success(request, f'Deleted unverified account "{username}" ({email}) from the database.')
    else:
        messages.warning(request, 'Could not delete account (it already has examination attempts or is protected).')
    return redirect('administrators:students_list')


@admin_required
@require_POST
def students_purge_unverified_view(request):
    deleted = purge_unverified_accounts(older_than_hours=0)
    if deleted:
        _log_admin(request, 'PURGE_UNVERIFIED_STUDENTS', 'User', 'bulk', {'deleted_count': deleted})
        messages.success(request, f'Deleted {deleted} unverified email account(s) from the database.')
    else:
        messages.info(request, 'No unverified student accounts found to delete.')
    return redirect('administrators:students_list')


@admin_required
@require_POST
def student_toggle_active_view(request, user_id):
    student = get_object_or_404(User, pk=user_id, role=User.Role.STUDENT)
    student.is_active = not student.is_active
    student.save(update_fields=['is_active', 'updated_at'])
    _log_admin(request, 'TOGGLE_STUDENT_ACTIVE', 'User', student.id, {'is_active': student.is_active})
    messages.success(request, f"Student {student.username} is now {'Active' if student.is_active else 'Inactive'}.")
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:students_list')


@admin_required
@require_POST
def student_verify_email_view(request, user_id):
    student = get_object_or_404(User, pk=user_id, role=User.Role.STUDENT)
    if not student.is_email_verified:
        student.is_email_verified = True
        student.email_verified_at = timezone.now()
        student.save(update_fields=['is_email_verified', 'email_verified_at', 'updated_at'])
        _log_admin(request, 'MANUAL_VERIFY_STUDENT_EMAIL', 'User', student.id, {'email': student.email})
        messages.success(request, f"Marked email {student.email} as verified for {student.username}.")
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:students_list')


@admin_required
def student_detail_view(request, user_id):
    student = get_object_or_404(User.objects.select_related('student_profile'), pk=user_id, role=User.Role.STUDENT)
    results = ExaminationResult.objects.filter(student=student).select_related('examination', 'attempt').order_by('-evaluated_at')
    attempts = ExaminationAttempt.objects.filter(student=student).select_related('examination').order_by('-started_at')
    agg = results.aggregate(
        avg_score=Avg('total_marks'),
        best_accuracy=Max('accuracy_percentage'),
    )
    tab_switches = attempts.aggregate(total=Sum('tab_switch_count'))['total'] or 0
    return render(request, 'admin/student_detail.html', {
        'student_obj': student,
        'results': results,
        'attempts': attempts,
        'attempts_count': attempts.count(),
        'avg_score': round(float(agg['avg_score'] or 0), 2),
        'best_accuracy': round(float(agg['best_accuracy'] or 0), 1),
        'total_tab_switches': tab_switches,
    })


@admin_required
def admin_profile_view(request):
    """Executive Administrator Profile, Security, and Governance Activity Console."""
    admin_profile, _ = AdminProfile.objects.get_or_create(user=request.user)
    password_form = PasswordChangeForm(request.user)
    active_tab = request.GET.get('tab', 'overview').strip() or 'overview'

    if request.method == 'POST':
        form_action = request.POST.get('form_action', 'update_profile')
        if form_action == 'change_password':
            active_tab = 'security'
            ok, password_form = process_password_change(request)
            if ok:
                _log_admin(request, 'CHANGE_ADMIN_PASSWORD', 'User', request.user.id)
                messages.success(request, 'Administrator password updated securely.')
                return redirect(f"{request.path}?tab=security")
            messages.error(request, 'Please correct the password validation errors below.')
        else:
            active_tab = 'edit'
            errors = apply_common_user_profile_update(request.user, request.POST, request.FILES)
            designation = request.POST.get('designation', '').strip()[:100]
            department = request.POST.get('department', '').strip()[:120]
            office_location = request.POST.get('office_location', '').strip()[:100]
            default_track = request.POST.get('default_exam_track', admin_profile.default_exam_track).strip()

            if designation:
                admin_profile.designation = designation
            if department:
                admin_profile.department = department
            admin_profile.office_location = office_location
            if default_track in dict(AdminProfile.DefaultTrack.choices):
                admin_profile.default_exam_track = default_track
            admin_profile.save()

            if errors:
                for err in errors:
                    messages.error(request, err)
            else:
                _log_admin(request, 'UPDATE_ADMIN_PROFILE', 'AdminProfile', admin_profile.id)
                messages.success(request, 'Administrator profile updated.')
                return redirect('administrators:profile')

    questions_authored = Question.objects.filter(created_by=request.user).count()
    questions_approved = Question.objects.filter(approved_by=request.user).count()
    exams_created = Examination.objects.filter(created_by=request.user).count()
    results_released = ExaminationResult.objects.filter(released_by=request.user).count()
    recent_logs = AdminActivityLog.objects.filter(admin_user=request.user).order_by('-created_at')[:12]

    completeness = compute_completeness([
        ('Full Name', bool(request.user.first_name and request.user.last_name)),
        ('Contact Phone', bool(request.user.phone)),
        ('Governance Bio', bool(request.user.bio)),
        ('Official Designation', bool(admin_profile.designation)),
        ('Department', bool(admin_profile.department)),
        ('Office / Campus', bool(admin_profile.office_location)),
    ])

    return render(request, 'admin/profile.html', {
        'admin_profile': admin_profile,
        'avatar_themes': User.AvatarTheme.choices,
        'track_choices': AdminProfile.DefaultTrack.choices,
        'password_form': password_form,
        'active_tab': active_tab,
        'questions_authored': questions_authored,
        'questions_approved': questions_approved,
        'exams_created': exams_created,
        'results_released': results_released,
        'recent_logs': recent_logs,
        'completeness': completeness,
    })


@admin_required
@require_POST
def api_admin_avatar_upload(request):
    """Instant photo upload / removal endpoint for Administrator Profile."""
    return handle_avatar_upload_json(request)


# ---- Syllabus Management (Subjects / Chapters / Topics) ----

@admin_required
def syllabus_manage_view(request):
    from django.db.models import Prefetch

    subject_form = SubjectForm()
    chapter_form = ChapterForm()
    topic_form = TopicForm()
    active_form_panel = ''

    if request.method == 'POST':
        action = request.POST.get('form_action')
        if action == 'create_subject':
            active_form_panel = 'subject'
            subject_form = SubjectForm(request.POST)
            if subject_form.is_valid():
                sub = subject_form.save()
                _log_admin(request, 'CREATE_SUBJECT', 'Subject', sub.id, {'name': sub.name})
                messages.success(request, f'Subject "{sub.name}" created.')
                return redirect('administrators:syllabus')
            messages.error(request, 'Please fix the errors in the Subject form below.')
        elif action == 'create_chapter':
            active_form_panel = 'chapter'
            chapter_form = ChapterForm(request.POST)
            if chapter_form.is_valid():
                ch = chapter_form.save()
                _log_admin(request, 'CREATE_CHAPTER', 'Chapter', ch.id, {'name': ch.name})
                messages.success(request, f'Chapter "{ch.name}" created under {ch.subject.name}.')
                return redirect('administrators:syllabus')
            messages.error(request, 'Please fix the errors in the Chapter form below.')
        elif action == 'create_topic':
            active_form_panel = 'topic'
            topic_form = TopicForm(request.POST)
            if topic_form.is_valid():
                tp = topic_form.save()
                _log_admin(request, 'CREATE_TOPIC', 'Topic', tp.id, {'name': tp.name})
                messages.success(request, f'Topic "{tp.name}" created under {tp.chapter.name}.')
                return redirect('administrators:syllabus')
            messages.error(request, 'Please fix the errors in the Topic form below.')
        elif action == 'edit_chapter':
            ch = get_object_or_404(Chapter, pk=request.POST.get('chapter_id'))
            edit_form = ChapterForm(request.POST, instance=ch)
            if edit_form.is_valid():
                ch = edit_form.save()
                _log_admin(request, 'EDIT_CHAPTER', 'Chapter', ch.id, {'name': ch.name})
                messages.success(request, f'Chapter "{ch.name}" updated.')
                return redirect('administrators:syllabus')
            messages.error(request, 'Could not update chapter: ' + '; '.join(
                f'{k}: {", ".join(v)}' for k, v in edit_form.errors.items()
            ))
        elif action == 'toggle_subject':
            sub = get_object_or_404(Subject, pk=request.POST.get('subject_id'))
            sub.is_active = not sub.is_active
            sub.save(update_fields=['is_active', 'updated_at'])
            _log_admin(request, 'TOGGLE_SUBJECT', 'Subject', sub.id, {'is_active': sub.is_active})
            messages.success(request, f'Subject "{sub.name}" is now {"Active" if sub.is_active else "Paused"}.')
            return redirect('administrators:syllabus')
        elif action == 'toggle_chapter':
            ch = get_object_or_404(Chapter, pk=request.POST.get('chapter_id'))
            ch.is_active = not ch.is_active
            ch.save(update_fields=['is_active', 'updated_at'])
            _log_admin(request, 'TOGGLE_CHAPTER', 'Chapter', ch.id, {'is_active': ch.is_active})
            messages.success(request, f'Chapter "{ch.name}" is now {"Active" if ch.is_active else "Paused"}.')
            return redirect('administrators:syllabus')
        elif action == 'delete_chapter':
            ch = get_object_or_404(Chapter, pk=request.POST.get('chapter_id'))
            if ch.questions.exists() or ch.examinations.exists():
                messages.warning(
                    request,
                    f'Chapter "{ch.name}" has linked questions or examinations, so it cannot be deleted. Pause it instead.',
                )
            else:
                ch_name = ch.name
                ch_id = ch.id
                ch.delete()
                _log_admin(request, 'DELETE_CHAPTER', 'Chapter', ch_id, {'name': ch_name})
                messages.success(request, f'Deleted unused chapter "{ch_name}".')
            return redirect('administrators:syllabus')

    chapters_qs = (
        Chapter.objects.annotate(
            total_q_count=Count('questions', distinct=True),
            approved_q_count=Count(
                'questions',
                filter=Q(questions__approval_status=Question.ApprovalStatus.APPROVED, questions__is_active=True),
                distinct=True,
            ),
        )
        .prefetch_related('topics')
        .order_by('display_order', 'name')
    )
    subjects = list(
        Subject.objects.annotate(
            chapter_total=Count('chapters', distinct=True),
            question_total=Count('questions', distinct=True),
            approved_question_total=Count(
                'questions',
                filter=Q(questions__approval_status=Question.ApprovalStatus.APPROVED, questions__is_active=True),
                distinct=True,
            ),
        )
        .prefetch_related(Prefetch('chapters', queryset=chapters_qs))
        .order_by('display_order', 'name')
    )

    stats = {
        'total_subjects': len(subjects),
        'active_subjects': sum(1 for s in subjects if s.is_active),
        'total_chapters': Chapter.objects.count(),
        'active_chapters': Chapter.objects.filter(is_active=True).count(),
        'total_topics': Topic.objects.count(),
        'approved_questions': Question.objects.filter(
            approval_status=Question.ApprovalStatus.APPROVED, is_active=True
        ).count(),
    }

    return render(request, 'admin/syllabus.html', {
        'subjects': subjects,
        'stats': stats,
        'subject_form': subject_form,
        'chapter_form': chapter_form,
        'topic_form': topic_form,
        'active_form_panel': active_form_panel,
        'exam_relevance_choices': Chapter.ExamRelevance.choices,
        'class_level_choices': Chapter.ClassLevel.choices,
    })


# ---- Question Bank & Manual CRUD ----

def _save_question_from_form(form: QuestionForm, admin_user, existing_question=None) -> Question:
    q = form.save(commit=False)
    q.diagram_svg = sanitize_svg(form.cleaned_data.get('diagram_svg', ''))
    if not existing_question:
        q.created_by = admin_user
        q.source = Question.Source.MANUAL
    if q.approval_status == Question.ApprovalStatus.APPROVED and not q.approved_by:
        q.approved_by = admin_user
        q.approved_at = timezone.now()

    qtype = q.question_type
    if qtype in {
        Question.QuestionType.SINGLE_MCQ,
        Question.QuestionType.MATCH,
        Question.QuestionType.ASSERTION_REASON,
        Question.QuestionType.COMPREHENSION,
        Question.QuestionType.PARAGRAPH,
    }:
        chosen = (form.cleaned_data.get('correct_single_option') or 'A').upper()
        q.correct_answer = {'option': chosen}
    elif qtype == Question.QuestionType.MULTI_MCQ:
        chosen_list = sorted({o.upper() for o in (form.cleaned_data.get('correct_multi_options') or ['A'])})
        q.correct_answer = {'options': chosen_list}
    elif qtype == Question.QuestionType.NUMERICAL:
        raw_val = form.cleaned_data.get('correct_numerical_value') or '0'
        tol = float(form.cleaned_data.get('numerical_tolerance') or 0.02)
        try:
            num_val = float(Decimal(str(raw_val)))
        except (InvalidOperation, ValueError):
            num_val = 0.0
        q.correct_answer = {'value': num_val, 'tolerance': tol}
    elif qtype == Question.QuestionType.INTEGER:
        raw_val = form.cleaned_data.get('correct_numerical_value') or '0'
        try:
            int_val = int(Decimal(str(raw_val)))
        except (InvalidOperation, ValueError):
            int_val = 0
        q.correct_answer = {'value': int_val}

    if qtype == Question.QuestionType.MATCH:
        col_a = [line.strip() for line in (form.cleaned_data.get('match_column_a') or '').splitlines() if line.strip()]
        col_b = [line.strip() for line in (form.cleaned_data.get('match_column_b') or '').splitlines() if line.strip()]
        q.match_columns_json = {'column_a': col_a, 'column_b': col_b}

    q.save()

    if q.is_objective_options:
        option_texts = {
            'A': form.cleaned_data.get('option_a', '').strip(),
            'B': form.cleaned_data.get('option_b', '').strip(),
            'C': form.cleaned_data.get('option_c', '').strip(),
            'D': form.cleaned_data.get('option_d', '').strip(),
        }
        correct_set = (
            set(q.correct_answer.get('options', []))
            if qtype == Question.QuestionType.MULTI_MCQ
            else {q.correct_answer.get('option', 'A')}
        )
        q.options.all().delete()
        for idx, label in enumerate(['A', 'B', 'C', 'D'], start=1):
            text = option_texts[label] or f'Option {label}'
            QuestionOption.objects.create(
                question=q,
                label=label,
                text=text,
                is_correct=label in correct_set,
                display_order=idx,
            )
    else:
        q.options.all().delete()

    return q


@admin_required
def question_bank_view(request):
    questions = Question.objects.select_related('subject', 'chapter', 'topic').prefetch_related('options')

    subject_id = request.GET.get('subject', '').strip()
    exam_type = request.GET.get('exam_type', '').strip()
    qtype = request.GET.get('question_type', '').strip()
    difficulty = request.GET.get('difficulty', '').strip()
    approval = request.GET.get('approval_status', '').strip()
    source = request.GET.get('source', '').strip()
    q = request.GET.get('q', '').strip()

    if subject_id:
        questions = questions.filter(subject_id=subject_id)
    if exam_type:
        questions = questions.filter(exam_type=exam_type)
    if qtype:
        questions = questions.filter(question_type=qtype)
    if difficulty:
        questions = questions.filter(difficulty=difficulty)
    if approval:
        questions = questions.filter(approval_status=approval)
    if source:
        questions = questions.filter(source=source)
    if q:
        questions = questions.filter(
            Q(statement__icontains=q) | Q(chapter__name__icontains=q) | Q(topic__name__icontains=q)
        )

    page_obj = Paginator(questions, 25).get_page(request.GET.get('page'))
    return render(request, 'admin/question_bank.html', {
        'questions': page_obj,
        'page_obj': page_obj,
        'subjects': Subject.objects.all(),
        'question_types': Question.QuestionType.choices,
        'difficulties': Question.Difficulty.choices,
        'approval_statuses': Question.ApprovalStatus.choices,
        'filters': {
            'subject': subject_id,
            'exam_type': exam_type,
            'question_type': qtype,
            'difficulty': difficulty,
            'approval_status': approval,
            'source': source,
            'q': q,
        },
    })


@admin_required
def question_create_view(request):
    form = QuestionForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        q = _save_question_from_form(form, request.user)
        _log_admin(request, 'CREATE_QUESTION', 'Question', q.id, {'subject': q.subject.name})
        messages.success(request, f'Question #{q.id} created successfully.')
        return redirect('administrators:question_bank')
    return render(request, 'admin/question_form.html', {'form': form, 'is_edit': False})


@admin_required
def question_edit_view(request, question_id):
    question = get_object_or_404(Question.objects.prefetch_related('options'), pk=question_id)
    if request.method == 'POST':
        form = QuestionForm(request.POST, request.FILES, instance=question)
        if form.is_valid():
            q = _save_question_from_form(form, request.user, existing_question=question)
            _log_admin(request, 'EDIT_QUESTION', 'Question', q.id)
            messages.success(request, f'Question #{q.id} updated.')
            return redirect('administrators:question_bank')
    else:
        opts = {o.label: o.text for o in question.options.all()}
        corr = question.correct_answer or {}
        match_json = question.match_columns_json or {}
        initial = {
            'option_a': opts.get('A', ''),
            'option_b': opts.get('B', ''),
            'option_c': opts.get('C', ''),
            'option_d': opts.get('D', ''),
            'correct_single_option': corr.get('option', 'A'),
            'correct_multi_options': corr.get('options', []),
            'correct_numerical_value': corr.get('value', ''),
            'numerical_tolerance': corr.get('tolerance', 0.02),
            'match_column_a': '\n'.join(match_json.get('column_a', [])),
            'match_column_b': '\n'.join(match_json.get('column_b', [])),
        }
        form = QuestionForm(instance=question, initial=initial)
    return render(request, 'admin/question_form.html', {'form': form, 'question': question, 'is_edit': True})


@admin_required
@require_POST
def question_delete_view(request, question_id):
    question = get_object_or_404(Question, pk=question_id)
    if question.exam_usages.exists():
        question.is_active = False
        question.save(update_fields=['is_active', 'updated_at'])
        messages.warning(request, f'Question #{question.id} is used in examinations, so it was archived (deactivated).')
    else:
        qid = question.id
        question.delete()
        _log_admin(request, 'DELETE_QUESTION', 'Question', qid)
        messages.success(request, f'Question #{qid} deleted.')
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:question_bank')


@admin_required
def question_import_csv_view(request):
    """Download sample CSV template or bulk-import validated questions from CSV."""
    if request.GET.get('sample') == '1':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = 'attachment; filename="aarambh_question_import_sample.csv"'
        writer = csv.writer(resp)
        writer.writerow([
            'exam_type', 'subject_code', 'chapter_name', 'question_type', 'difficulty',
            'statement', 'option_a', 'option_b', 'option_c', 'option_d',
            'correct_answer', 'explanation', 'positive_marks', 'negative_marks',
        ])
        writer.writerow([
            'JEE_MAIN', 'PHY', 'Electrostatics & Capacitance', 'SINGLE_MCQ', 'MODERATE',
            'Two point charges +q and -q are separated by distance 2a. Find the electric potential at the midpoint.',
            'Zero', 'kq/a', '2kq/a', '-kq/a',
            'A', 'Potential contributions +kq/a and -kq/a cancel out to zero at the midpoint.', '4', '1',
        ])
        return resp

    if request.method != 'POST':
        return redirect('administrators:question_bank')

    csv_file = request.FILES.get('csv_file')
    if not csv_file:
        messages.error(request, 'Please select a CSV file to upload.')
        return redirect('administrators:question_bank')

    if csv_file.size > 2 * 1024 * 1024:
        messages.error(request, 'CSV file must be 2 MB or smaller.')
        return redirect('administrators:question_bank')

    try:
        raw_text = csv_file.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        messages.error(request, 'CSV file must be UTF-8 encoded.')
        return redirect('administrators:question_bank')

    approve_now = request.POST.get('approve_immediately') == '1'
    reader = csv.DictReader(io.StringIO(raw_text))
    subjects_by_code = {s.code.upper(): s for s in Subject.objects.all()}
    subjects_by_name = {s.name.lower(): s for s in Subject.objects.all()}

    imported = 0
    skipped = 0
    skip_reasons: list[str] = []

    with transaction.atomic():
        for row_num, row in enumerate(reader, start=2):
            if row_num > 202:
                skip_reasons.append('Row limit (200) exceeded; remaining rows skipped.')
                break

            sub_key = (row.get('subject_code') or row.get('subject') or '').strip()
            subject = subjects_by_code.get(sub_key.upper()) or subjects_by_name.get(sub_key.lower())
            if not subject:
                skipped += 1
                skip_reasons.append(f'Row {row_num}: unknown subject "{sub_key}"')
                continue

            ch_name = (row.get('chapter_name') or '').strip()
            chapter = (
                Chapter.objects.filter(subject=subject, name__iexact=ch_name).first()
                if ch_name
                else Chapter.objects.filter(subject=subject, is_active=True).order_by('display_order').first()
            )
            if not chapter:
                skipped += 1
                skip_reasons.append(f'Row {row_num}: chapter "{ch_name}" not found under {subject.code}')
                continue

            qtype = (row.get('question_type') or 'SINGLE_MCQ').strip().upper()
            if qtype not in dict(Question.QuestionType.choices):
                skipped += 1
                skip_reasons.append(f'Row {row_num}: invalid question_type "{qtype}"')
                continue

            exam_type = (row.get('exam_type') or 'JEE_MAIN').strip().upper()
            if exam_type not in dict(Question.ExamType.choices):
                exam_type = Question.ExamType.JEE_MAIN

            difficulty = (row.get('difficulty') or 'MODERATE').strip().upper()
            if difficulty not in dict(Question.Difficulty.choices):
                difficulty = Question.Difficulty.MODERATE

            statement = clean_ai_text(row.get('statement', ''))
            explanation = clean_ai_text(row.get('explanation', ''))
            passage = clean_ai_text(row.get('comprehension_passage', ''))
            if len(statement) < 10:
                skipped += 1
                skip_reasons.append(f'Row {row_num}: statement is too short')
                continue

            c_hash = Question.compute_content_hash(statement, passage)
            if Question.objects.filter(content_hash=c_hash).exists():
                skipped += 1
                skip_reasons.append(f'Row {row_num}: duplicate statement')
                continue

            raw_ans = (row.get('correct_answer') or '').strip()
            if qtype == Question.QuestionType.NUMERICAL:
                try:
                    ans_json = {'value': float(Decimal(raw_ans)), 'tolerance': 0.02}
                except (InvalidOperation, ValueError):
                    skipped += 1
                    skip_reasons.append(f'Row {row_num}: invalid numerical answer "{raw_ans}"')
                    continue
            elif qtype == Question.QuestionType.INTEGER:
                try:
                    dec = Decimal(raw_ans)
                    if dec != dec.to_integral_value():
                        raise ValueError('Not integer')
                    ans_json = {'value': int(dec)}
                except (InvalidOperation, ValueError):
                    skipped += 1
                    skip_reasons.append(f'Row {row_num}: invalid integer answer "{raw_ans}"')
                    continue
            elif qtype == Question.QuestionType.MULTI_MCQ:
                opts = sorted({o.strip().upper() for o in raw_ans.split(',') if o.strip().upper() in {'A', 'B', 'C', 'D'}})
                if not opts:
                    skipped += 1
                    skip_reasons.append(f'Row {row_num}: invalid multi-correct answer "{raw_ans}"')
                    continue
                ans_json = {'options': opts}
            else:
                opt_val = raw_ans.upper()
                if opt_val not in {'A', 'B', 'C', 'D'}:
                    skipped += 1
                    skip_reasons.append(f'Row {row_num}: invalid single option "{raw_ans}"')
                    continue
                ans_json = {'option': opt_val}

            try:
                pos_m = Decimal(str(row.get('positive_marks') or '4'))
                neg_m = Decimal(str(row.get('negative_marks') or '1'))
            except (InvalidOperation, ValueError):
                pos_m, neg_m = Decimal('4.00'), Decimal('1.00')

            q = Question.objects.create(
                exam_type=exam_type,
                subject=subject,
                chapter=chapter,
                question_type=qtype,
                difficulty=difficulty,
                comprehension_passage=passage,
                statement=statement,
                correct_answer=ans_json,
                explanation=explanation or 'Imported via CSV.',
                positive_marks=pos_m,
                negative_marks=neg_m,
                source=Question.Source.MANUAL,
                approval_status=Question.ApprovalStatus.APPROVED if approve_now else Question.ApprovalStatus.PENDING,
                approved_by=request.user if approve_now else None,
                approved_at=timezone.now() if approve_now else None,
                is_active=True,
                created_by=request.user,
            )

            if q.is_objective_options:
                correct_set = set(ans_json.get('options', [])) if qtype == Question.QuestionType.MULTI_MCQ else {ans_json.get('option')}
                for idx, label in enumerate(['A', 'B', 'C', 'D'], start=1):
                    opt_txt = clean_ai_text(row.get(f'option_{label.lower()}', '')) or f'Option {label}'
                    QuestionOption.objects.create(
                        question=q,
                        label=label,
                        text=opt_txt,
                        is_correct=label in correct_set,
                        display_order=idx,
                    )
            imported += 1

    _log_admin(request, 'IMPORT_QUESTIONS_CSV', 'Question', 'batch', {'imported': imported, 'skipped': skipped})
    if imported:
        messages.success(request, f'Imported {imported} question(s) from CSV ({skipped} skipped).')
    else:
        messages.warning(request, f'No questions imported ({skipped} skipped).')
    if skip_reasons:
        messages.info(request, ' | '.join(skip_reasons[:3]))
    return redirect('administrators:question_bank')


# ---- AI Question Generation & Pending Review ----

@admin_required
def ai_generator_view(request):
    form = AIGenerationForm(request.POST or None)
    recent_batches = AIQuestionGeneration.objects.select_related('subject', 'chapter', 'requested_by')[:12]

    if request.method == 'POST' and form.is_valid():
        cd = form.cleaned_data
        xff = request.META.get('HTTP_X_FORWARDED_FOR')
        ip = xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR')
        try:
            batch, created_qs, errors = generate_and_queue_questions(
                admin_user=request.user,
                exam_type=cd['exam_type'],
                subject=cd['subject'],
                chapter=cd['chapter'],
                topic=cd.get('topic'),
                difficulty=cd['difficulty'],
                question_type=cd['question_type'],
                count=cd['count'],
                positive_marks=cd['positive_marks'],
                negative_marks=cd['negative_marks'],
                ip_address=ip,
            )
            if created_qs:
                messages.success(
                    request,
                    f'Generated {len(created_qs)}/{cd["count"]} question(s) via {batch.provider.upper()} and queued for Pending Review.',
                )
            if errors:
                messages.warning(request, f'Validation skipped {len(errors)} item(s): ' + ' | '.join(errors[:2]))
            return redirect('administrators:ai_pending_review')
        except (RateLimitExceededError, AIProviderError) as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, f'AI generation failed: {exc}')

    return render(request, 'admin/ai_generator.html', {
        'form': form,
        'recent_batches': recent_batches,
    })


@admin_required
def ai_pending_review_view(request):
    pending_questions = (
        Question.objects.filter(approval_status=Question.ApprovalStatus.PENDING)
        .select_related('subject', 'chapter', 'topic', 'ai_generation')
        .prefetch_related('options')
        .order_by('-created_at')
    )
    page_obj = Paginator(pending_questions, 20).get_page(request.GET.get('page'))
    return render(request, 'admin/ai_pending_review.html', {
        'pending_questions': page_obj,
        'page_obj': page_obj,
        'total_pending_count': pending_questions.count(),
    })


@admin_required
@require_POST
def ai_bulk_decision_view(request):
    q_ids = [qid for qid in request.POST.getlist('question_ids') if qid.isdigit()]
    decision = request.POST.get('decision', '').strip()
    if not q_ids or decision not in {'approve', 'reject'}:
        messages.warning(request, 'Select one or more pending questions and a valid bulk action.')
        return redirect('administrators:ai_pending_review')

    now = timezone.now()
    qs = Question.objects.filter(pk__in=q_ids, approval_status=Question.ApprovalStatus.PENDING)
    if decision == 'approve':
        updated = qs.update(
            approval_status=Question.ApprovalStatus.APPROVED,
            approved_by=request.user,
            approved_at=now,
            updated_at=now,
        )
        _log_admin(request, 'BULK_APPROVE_QUESTIONS', 'Question', ','.join(q_ids[:20]), {'count': updated})
        messages.success(request, f'Approved {updated} question(s) and added them to the active Question Bank.')
    else:
        updated = qs.update(
            approval_status=Question.ApprovalStatus.REJECTED,
            is_active=False,
            updated_at=now,
        )
        _log_admin(request, 'BULK_REJECT_QUESTIONS', 'Question', ','.join(q_ids[:20]), {'count': updated})
        messages.info(request, f'Rejected {updated} question(s).')
    return redirect('administrators:ai_pending_review')


@admin_required
@require_POST
def question_approve_reject_view(request, question_id):
    question = get_object_or_404(Question, pk=question_id)
    decision = request.POST.get('decision')
    if decision == 'approve':
        question.approval_status = Question.ApprovalStatus.APPROVED
        question.approved_by = request.user
        question.approved_at = timezone.now()
        question.save(update_fields=['approval_status', 'approved_by', 'approved_at', 'updated_at'])
        _log_admin(request, 'APPROVE_QUESTION', 'Question', question.id)
        messages.success(request, f'Question #{question.id} approved and added to the active Question Bank.')
    elif decision == 'reject':
        question.approval_status = Question.ApprovalStatus.REJECTED
        question.is_active = False
        question.save(update_fields=['approval_status', 'is_active', 'updated_at'])
        _log_admin(request, 'REJECT_QUESTION', 'Question', question.id)
        messages.info(request, f'Question #{question.id} rejected.')
    return redirect('administrators:ai_pending_review')


@admin_api_required
@require_GET
def api_chapters_for_subject(request):
    subject_id = (request.GET.get('subject_id') or '').strip()
    if not subject_id.isdigit():
        return JsonResponse({'chapters': []})
    chapters = Chapter.objects.filter(subject_id=int(subject_id), is_active=True).values('id', 'name')
    return JsonResponse({'chapters': list(chapters)})


@admin_api_required
@require_GET
def api_topics_for_chapter(request):
    chapter_id = (request.GET.get('chapter_id') or '').strip()
    if not chapter_id.isdigit():
        return JsonResponse({'topics': []})
    topics = Topic.objects.filter(chapter_id=int(chapter_id), is_active=True).values('id', 'name')
    return JsonResponse({'topics': list(topics)})


# ---- Examination Builder & Pattern Configuration ----

@admin_required
def exam_list_view(request):
    all_exams = Examination.objects.all()
    summary = {
        'total': all_exams.count(),
        'published': all_exams.filter(status=Examination.Status.PUBLISHED).count(),
        'draft': all_exams.filter(status=Examination.Status.DRAFT).count(),
        'archived': all_exams.filter(status=Examination.Status.ARCHIVED).count(),
    }

    exams = (
        Examination.objects.select_related('subject', 'chapter')
        .annotate(attempt_count=Count('attempts', distinct=True))
        .order_by('-created_at')
    )
    q = request.GET.get('q', '').strip()
    exam_type = request.GET.get('exam_type', '').strip()
    test_category = request.GET.get('test_category', '').strip()
    status_filter = request.GET.get('status', '').strip()

    if q:
        exams = exams.filter(Q(title__icontains=q) | Q(code__icontains=q))
    if exam_type in {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'}:
        exams = exams.filter(exam_type=exam_type)
    if test_category in {'FULL_LENGTH', 'SUBJECT_WISE', 'CHAPTER_WISE'}:
        exams = exams.filter(test_category=test_category)
    if status_filter in dict(Examination.Status.choices):
        exams = exams.filter(status=status_filter)

    page_obj = Paginator(exams, 25).get_page(request.GET.get('page'))
    return render(request, 'admin/exam_list.html', {
        'exams': page_obj,
        'page_obj': page_obj,
        'summary': summary,
        'filters': {
            'q': q,
            'exam_type': exam_type,
            'test_category': test_category,
            'status': status_filter,
        },
    })


@admin_required
def exam_create_view(request):
    form = ExaminationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        exam = form.save(commit=False)
        exam.created_by = request.user
        exam.save()
        _log_admin(request, 'CREATE_EXAMINATION', 'Examination', exam.id, {'code': exam.code})
        messages.success(request, f'Examination "{exam.title}" created. Now configure sections and questions.')
        return redirect('administrators:exam_builder', exam_id=exam.id)
    return render(request, 'admin/exam_form.html', {'form': form, 'is_edit': False})


@admin_required
def exam_edit_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    form = ExaminationForm(request.POST or None, instance=exam)
    if request.method == 'POST' and form.is_valid():
        form.save()
        exam.recalculate_totals()
        _log_admin(request, 'EDIT_EXAMINATION', 'Examination', exam.id)
        messages.success(request, f'Examination "{exam.title}" updated.')
        return redirect('administrators:exam_builder', exam_id=exam.id)
    return render(request, 'admin/exam_form.html', {'form': form, 'exam': exam, 'is_edit': True})


@admin_required
def exam_builder_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    section_form = ExaminationSectionForm()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_section':
            section_form = ExaminationSectionForm(request.POST)
            if section_form.is_valid():
                sec = section_form.save(commit=False)
                sec.examination = exam
                sec.save()
                messages.success(request, f'Section "{sec.name}" added.')
                return redirect('administrators:exam_builder', exam_id=exam.id)

        elif action == 'add_questions':
            section = get_object_or_404(ExaminationSection, pk=request.POST.get('section_id'), examination=exam)
            q_ids = request.POST.getlist('question_ids')
            next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
            added = 0
            with transaction.atomic():
                for qid in q_ids:
                    q = Question.objects.filter(
                        pk=qid,
                        approval_status=Question.ApprovalStatus.APPROVED,
                        is_active=True,
                    ).first()
                    if not q or ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                        continue
                    ExaminationQuestion.objects.create(
                        examination=exam,
                        section=section,
                        question=q,
                        question_number=next_num,
                        positive_marks=section.positive_marks,
                        negative_marks=section.negative_marks,
                        partial_marking=section.partial_marking,
                    )
                    next_num += 1
                    added += 1
                exam.recalculate_totals()
            messages.success(request, f'Added {added} approved question(s) to {section.name}.')
            return redirect('administrators:exam_builder', exam_id=exam.id)

        elif action == 'add_quantity':
            section = get_object_or_404(ExaminationSection, pk=request.POST.get('section_id'), examination=exam)
            try:
                qty = max(1, min(50, int(request.POST.get('quantity') or 0)))
            except (TypeError, ValueError):
                qty = 0
            if qty <= 0:
                messages.warning(request, 'Enter a valid quantity between 1 and 50.')
                return redirect('administrators:exam_builder', exam_id=exam.id)

            allow_other_chapters = request.POST.get('allow_other_chapters') == '1'
            assigned_ids = set(exam.exam_questions.values_list('question_id', flat=True))
            qs_pool = Question.objects.filter(
                subject=section.subject,
                approval_status=Question.ApprovalStatus.APPROVED,
                is_active=True,
            ).exclude(id__in=assigned_ids)

            chosen: list[Question] = []
            if exam.chapter_id:
                chosen.extend(
                    list(
                        qs_pool.filter(chapter_id=exam.chapter_id, exam_type__in=[exam.exam_type, 'BOTH', 'ALL'])
                        .order_by('-created_at')[:qty]
                    )
                )
                if len(chosen) < qty:
                    chosen.extend(
                        list(
                            qs_pool.filter(chapter_id=exam.chapter_id)
                            .exclude(pk__in=[q.id for q in chosen])
                            .order_by('-created_at')[: qty - len(chosen)]
                        )
                    )
            if not exam.chapter_id or allow_other_chapters:
                if len(chosen) < qty:
                    chosen.extend(
                        list(
                            qs_pool.filter(exam_type__in=[exam.exam_type, 'BOTH', 'ALL'])
                            .exclude(pk__in=[q.id for q in chosen])
                            .order_by('-created_at')[: qty - len(chosen)]
                        )
                    )
                if len(chosen) < qty:
                    chosen.extend(
                        list(qs_pool.exclude(pk__in=[q.id for q in chosen]).order_by('-created_at')[: qty - len(chosen)])
                    )

            next_num = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1
            added = 0
            with transaction.atomic():
                for q in chosen[:qty]:
                    if ExaminationQuestion.objects.filter(examination=exam, question=q).exists():
                        continue
                    ExaminationQuestion.objects.create(
                        examination=exam,
                        section=section,
                        question=q,
                        question_number=next_num,
                        positive_marks=section.positive_marks,
                        negative_marks=section.negative_marks,
                        partial_marking=section.partial_marking,
                    )
                    next_num += 1
                    added += 1
                exam.recalculate_totals()
            if added == qty:
                messages.success(request, f'Added {added} approved question(s) to {section.name}.')
            elif added > 0:
                messages.warning(
                    request,
                    f'Added {added} of {qty} requested question(s) to {section.name} (no more unused approved questions in bank).',
                )
            else:
                messages.warning(request, f'No unused approved questions found in Question Bank for {section.subject.name}.')
            return redirect('administrators:exam_builder', exam_id=exam.id)

        elif action == 'remove_question':
            eq = get_object_or_404(ExaminationQuestion, pk=request.POST.get('exam_question_id'), examination=exam)
            eq.delete()
            # Two-pass renumbering avoids UNIQUE(examination_id, question_number) collisions
            with transaction.atomic():
                ordered_ids = list(
                    exam.exam_questions.order_by('section__display_order', 'question_number', 'id').values_list('id', flat=True)
                )
                offset = (exam.exam_questions.aggregate(m=Max('question_number'))['m'] or 0) + 1000
                for idx, eq_id in enumerate(ordered_ids, start=1):
                    ExaminationQuestion.objects.filter(pk=eq_id).update(question_number=offset + idx)
                for idx, eq_id in enumerate(ordered_ids, start=1):
                    ExaminationQuestion.objects.filter(pk=eq_id).update(question_number=idx)
                exam.recalculate_totals()
            messages.info(request, 'Question removed and numbering updated.')
            return redirect('administrators:exam_builder', exam_id=exam.id)

    sections = exam.sections.select_related('subject').prefetch_related('section_questions__question')
    assigned_ids = set(exam.exam_questions.values_list('question_id', flat=True))

    available_questions = (
        Question.objects.filter(approval_status=Question.ApprovalStatus.APPROVED, is_active=True)
        .exclude(id__in=assigned_ids)
        .select_related('subject', 'chapter')
        .order_by('subject__display_order', '-created_at')
    )
    if exam.subject_id:
        available_questions = available_questions.filter(subject_id=exam.subject_id)
    if exam.chapter_id:
        available_questions = available_questions.filter(chapter_id=exam.chapter_id)
    q_search = request.GET.get('q', '').strip()
    if q_search:
        available_questions = available_questions.filter(
            Q(statement__icontains=q_search) | Q(chapter__name__icontains=q_search)
        )

    page_obj = Paginator(available_questions, 30).get_page(request.GET.get('page'))
    return render(request, 'admin/exam_builder.html', {
        'exam': exam,
        'sections': sections,
        'section_form': section_form,
        'available_questions': page_obj,
        'page_obj': page_obj,
        'q_search': q_search,
    })


@admin_required
@require_POST
def exam_toggle_publish_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    if exam.status == Examination.Status.PUBLISHED:
        exam.status = Examination.Status.DRAFT
    else:
        if exam.exam_questions.count() == 0:
            messages.error(request, 'Cannot publish an examination with zero questions.')
            return redirect('administrators:exam_builder', exam_id=exam.id)
        unapproved_exists = exam.exam_questions.exclude(
            question__approval_status=Question.ApprovalStatus.APPROVED,
            question__is_active=True,
        ).exists()
        if unapproved_exists:
            messages.error(request, 'Cannot publish an examination containing unapproved or inactive questions.')
            return redirect('administrators:exam_builder', exam_id=exam.id)
        exam.recalculate_totals()
        exam.status = Examination.Status.PUBLISHED
    exam.save(update_fields=['status', 'updated_at'])
    _log_admin(request, 'TOGGLE_EXAM_STATUS', 'Examination', exam.id, {'status': exam.status})
    messages.success(request, f'Examination "{exam.title}" status changed to {exam.get_status_display()}.')
    return redirect('administrators:exam_list')


@admin_required
@require_POST
def exam_archive_or_delete_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    if exam.attempts.exists():
        exam.status = Examination.Status.ARCHIVED
        exam.is_active = False
        exam.save(update_fields=['status', 'is_active', 'updated_at'])
        _log_admin(request, 'ARCHIVE_EXAMINATION', 'Examination', exam.id, {'code': exam.code})
        messages.warning(
            request,
            f'Examination "{exam.title}" has historical student attempts, so it was safely archived.',
        )
    else:
        title = exam.title
        code = exam.code
        exam.delete()
        _log_admin(request, 'DELETE_EXAMINATION', 'Examination', exam_id, {'code': code})
        messages.success(request, f'Examination "{title}" deleted.')
    return redirect('administrators:exam_list')


@admin_required
def ai_exam_builder_view(request):
    """
    Create a Draft Examination + Sections and generate its questions via AI into
    Pending Review so the administrator can review & approve them before publishing.
    """
    form = AIExamBuilderForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        cd = form.cleaned_data
        if Examination.objects.filter(code=cd['code']).exists():
            messages.error(request, f"An examination with code '{cd['code']}' already exists.")
            return render(request, 'admin/ai_exam_builder.html', {'form': form})

        if cd['test_category'] == Examination.TestCategory.FULL_LENGTH:
            target_subjects = list(subjects_for_exam_type(cd['exam_type']))
        else:
            if not cd.get('subject'):
                messages.error(request, 'Please select a Subject for Subject-Wise or Chapter-Wise tests.')
                return render(request, 'admin/ai_exam_builder.html', {'form': form})
            target_subjects = [cd['subject']]

        xff = request.META.get('HTTP_X_FORWARDED_FOR')
        ip = xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR')

        try:
            exam = Examination.objects.create(
                title=cd['title'],
                code=cd['code'],
                exam_type=cd['exam_type'],
                test_category=cd['test_category'],
                subject=cd.get('subject') if cd['test_category'] != Examination.TestCategory.FULL_LENGTH else None,
                chapter=cd.get('chapter') if cd['test_category'] == Examination.TestCategory.CHAPTER_WISE else None,
                duration_minutes=cd['duration_minutes'],
                description=f"AI-generated {cd['exam_type']} assessment ({cd['difficulty']}).",
                status=Examination.Status.DRAFT,
                created_by=request.user,
            )

            total_generated = 0
            for order, sub in enumerate(target_subjects, start=1):
                chapter = cd.get('chapter') if (cd.get('chapter') and cd['chapter'].subject_id == sub.id) else sub.chapters.filter(is_active=True).first()
                if not chapter:
                    continue
                ExaminationSection.objects.create(
                    examination=exam,
                    name=f"{sub.name} Section",
                    subject=sub,
                    question_type=cd['question_type'],
                    display_order=order,
                    positive_marks=cd['positive_marks'],
                    negative_marks=cd['negative_marks'],
                    partial_marking=bool(cd.get('partial_marking')),
                )
                _, created_qs, _ = generate_and_queue_questions(
                    admin_user=request.user,
                    exam_type=cd['exam_type'],
                    subject=sub,
                    chapter=chapter,
                    topic=None,
                    difficulty=cd['difficulty'],
                    question_type=cd['question_type'],
                    count=cd['questions_per_subject'],
                    positive_marks=cd['positive_marks'],
                    negative_marks=cd['negative_marks'],
                    ip_address=ip,
                )
                total_generated += len(created_qs)

            _log_admin(request, 'AI_BUILD_EXAM_DRAFT', 'Examination', exam.id, {'generated_questions': total_generated})
            messages.success(
                request,
                f'Created Draft Exam "{exam.title}" and generated {total_generated} question(s) into Pending Review. '
                f'Approve the questions below, then assign them in the Exam Builder to publish.',
            )
            return redirect('administrators:ai_pending_review')
        except (RateLimitExceededError, AIProviderError) as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, f'AI Exam generation failed: {exc}')

    return render(request, 'admin/ai_exam_builder.html', {'form': form})


@admin_required
def daily_schedule_view(request):
    if request.method == 'GET':
        trigger_daily_check_async()
    schedule = DailyQuestionSchedule.get_solo()
    form = DailyScheduleForm(request.POST or None, instance=schedule)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'run_now':
            force = request.POST.get('force') == '1'
            run_rec, created = ensure_daily_questions_for_today(
                triggered_by=DailyQuestionRun.TriggerSource.ADMIN_MANUAL,
                force=force,
                admin_user=request.user,
            )
            if created and run_rec:
                messages.success(
                    request,
                    f'Daily AI sync completed for {run_rec.run_date}: added {run_rec.questions_generated} new question(s) into Pending Review.',
                )
            elif run_rec:
                messages.info(
                    request,
                    f'Daily AI sync already ran today ({run_rec.run_date}). Use "Force Add Extra Daily Batch" to generate another set today.',
                )
            else:
                messages.warning(request, 'Daily schedule is currently paused. Enable it or use Force run.')
            return redirect('administrators:daily_schedule')

        if action == 'run_periodic_now':
            force = request.POST.get('force') == '1'
            rotations = ensure_periodic_rotations(force=force, admin_user=request.user)
            created_parts = []
            for key, label in (('THREE_DAY', '3-Day Subject-Wise'), ('WEEKLY', 'Weekly Chapter-Wise')):
                rot = rotations.get(key)
                if rot and rot.examination:
                    created_parts.append(f'{label}: {rot.examination.code}')
            if created_parts:
                messages.success(request, 'Periodic rotation synced — ' + ' | '.join(created_parts))
            else:
                messages.info(request, 'Subject-Wise (3-day) and Chapter-Wise (7-day) rotations are already up to date.')
            return redirect('administrators:daily_schedule')

        if form.is_valid():
            schedule = form.save()
            applied = apply_section_question_counts_to_active_tests(schedule, admin_user=request.user)
            _log_admin(request, 'UPDATE_DAILY_SCHEDULE', 'DailyQuestionSchedule', schedule.pk, {
                'is_enabled': schedule.is_enabled,
                'questions_per_subject': schedule.questions_per_subject,
                'daily_exam_questions': schedule.daily_exam_questions,
                'subject_exam_questions': schedule.subject_exam_questions,
                'chapter_exam_questions': schedule.chapter_exam_questions,
                'exam_rotation': schedule.exam_rotation,
                'applied_tests': applied,
            })
            total_updated = applied['daily'] + applied['subject'] + applied['chapter']
            messages.success(
                request,
                f"Section question counts saved & applied across {total_updated} active test(s) "
                f"(Daily Long: {schedule.daily_exam_questions} Qs, Subject-Wise: {schedule.subject_exam_questions} Qs, "
                f"Chapter-Wise: {schedule.chapter_exam_questions} Qs).",
            )
            if applied.get('skipped_attempted'):
                messages.info(
                    request,
                    f"{applied['skipped_attempted']} active test(s) already have student attempts and were preserved unchanged for grading integrity.",
                )
            if applied.get('shortfall'):
                messages.warning(
                    request,
                    'Some tests received fewer questions than configured due to Question Bank/AI availability: '
                    + ', '.join(applied['shortfall'][:5]),
                )
            return redirect('administrators:daily_schedule')

    recent_runs = DailyQuestionRun.objects.select_related('daily_exam')[:15]
    periodic_rotations = (
        PeriodicTestRotation.objects.filter(is_current=True)
        .select_related('examination', 'examination__subject', 'examination__chapter')
    )
    active_counts = {
        'daily': Examination.objects.filter(
            status__in=[Examination.Status.PUBLISHED, Examination.Status.DRAFT],
            is_active=True,
            test_category=Examination.TestCategory.FULL_LENGTH,
            code__startswith='DAILY-',
        ).count(),
        'subject': Examination.objects.filter(
            status__in=[Examination.Status.PUBLISHED, Examination.Status.DRAFT],
            is_active=True,
            test_category=Examination.TestCategory.SUBJECT_WISE,
        ).count(),
        'chapter': Examination.objects.filter(
            status__in=[Examination.Status.PUBLISHED, Examination.Status.DRAFT],
            is_active=True,
            test_category=Examination.TestCategory.CHAPTER_WISE,
        ).count(),
    }
    return render(request, 'admin/daily_schedule.html', {
        'schedule': schedule,
        'form': form,
        'recent_runs': recent_runs,
        'periodic_rotations': periodic_rotations,
        'periodic_ctx': get_periodic_refresh_context(),
        'active_counts': active_counts,
    })


@admin_required
@require_POST
def daily_run_publish_view(request, run_id):
    run_rec = get_object_or_404(DailyQuestionRun.objects.select_related('daily_exam'), pk=run_id)
    attached = approve_and_publish_daily_run(run_rec, request.user)
    if run_rec.daily_exam and run_rec.daily_exam.status == Examination.Status.PUBLISHED:
        messages.success(
            request,
            f'Approved questions and published "{run_rec.daily_exam.title}" ({attached} question(s) added).',
        )
    else:
        messages.warning(request, 'No daily questions were available to publish for this run.')
    return redirect('administrators:daily_schedule')


# ---- Results, Leaderboards, Detailed Reports & CSV Export ----

@admin_required
def results_list_view(request):
    process_due_auto_releases()
    results = _filtered_results_queryset(request)
    released_count = results.filter(
        Q(is_released_to_student=True) | Q(examination__results_published_to_students=True)
    ).count()
    total_count = results.count()
    avg_acc = round(float(results.aggregate(avg=Avg('accuracy_percentage'))['avg'] or 0), 1)
    page_obj = Paginator(results, 25).get_page(request.GET.get('page'))
    return render(request, 'admin/results_list.html', {
        'results': page_obj,
        'page_obj': page_obj,
        'examinations': Examination.objects.all().order_by('title'),
        'subjects': Subject.objects.all().order_by('display_order'),
        'summary_stats': {
            'total': total_count,
            'released': released_count,
            'hidden': max(0, total_count - released_count),
            'avg_accuracy': avg_acc,
        },
        'filters': {
            'student': request.GET.get('student', ''),
            'examination': request.GET.get('examination', ''),
            'subject': request.GET.get('subject', ''),
            'test_type': request.GET.get('test_type', ''),
            'date_from': request.GET.get('date_from', ''),
            'date_to': request.GET.get('date_to', ''),
        },
    })


@admin_required
@require_POST
def results_bulk_release_view(request):
    result_ids = [rid for rid in request.POST.getlist('result_ids') if rid.isdigit()]
    bulk_action = request.POST.get('bulk_action', '').strip()
    if not result_ids or bulk_action not in {'release', 'hide'}:
        messages.warning(request, 'Select one or more results and a valid bulk visibility action.')
        return redirect('administrators:results_list')

    now = timezone.now()
    qs = ExaminationResult.objects.filter(pk__in=result_ids)
    if bulk_action == 'release':
        updated = qs.update(is_released_to_student=True, released_at=now, released_by=request.user, updated_at=now)
        exam_ids = list(qs.values_list('examination_id', flat=True).distinct())
        Examination.objects.filter(pk__in=exam_ids, results_published_by__isnull=True).update(
            results_published_by=request.user,
            updated_at=now,
        )
        if request.POST.get('include_solutions') == '1':
            Examination.objects.filter(pk__in=exam_ids).update(show_solutions_to_students=True, updated_at=now)
        notify_results_released(
            qs.select_related('student', 'examination', 'released_by'),
            publisher=request.user,
        )
        _log_admin(request, 'BULK_RELEASE_RESULTS', 'ExaminationResult', ','.join(result_ids[:20]), {'count': updated})
        messages.success(request, f'Released {updated} examination result(s) to students.')
    else:
        updated = qs.update(is_released_to_student=False, released_at=None, released_by=None, updated_at=now)
        revoke_results_notifications(results=qs)
        _log_admin(request, 'BULK_HIDE_RESULTS', 'ExaminationResult', ','.join(result_ids[:20]), {'count': updated})
        messages.info(request, f'Hid {updated} examination result(s) from students.')
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:results_list')


@admin_required
def result_detail_view(request, result_id):
    result = get_object_or_404(
        ExaminationResult.objects.select_related('student', 'student__student_profile', 'examination', 'attempt', 'released_by'),
        pk=result_id,
    )
    evaluations = (
        result.question_evaluations.select_related('exam_question__question', 'exam_question__section__subject')
        .order_by('exam_question__question_number')
    )
    return render(request, 'admin/result_detail.html', {
        'result': result,
        'evaluations': evaluations,
    })


@admin_required
@require_POST
def result_toggle_release_view(request, result_id):
    result = get_object_or_404(ExaminationResult.objects.select_related('examination', 'student'), pk=result_id)
    new_state = not result.is_released_to_student
    result.is_released_to_student = new_state
    result.released_at = timezone.now() if new_state else None
    result.released_by = request.user if new_state else None
    result.save(update_fields=['is_released_to_student', 'released_at', 'released_by', 'updated_at'])

    if new_state:
        if not result.examination.results_published_by:
            result.examination.results_published_by = request.user
            result.examination.save(update_fields=['results_published_by', 'updated_at'])
        notify_results_released([result], publisher=request.user)
    else:
        if result.examination.results_published_to_students:
            result.examination.results_published_to_students = False
            result.examination.save(update_fields=['results_published_to_students', 'updated_at'])
        revoke_results_notifications(results=[result])

    _log_admin(
        request,
        'RELEASE_RESULT_TO_STUDENT' if new_state else 'HIDE_RESULT_FROM_STUDENT',
        'ExaminationResult',
        result.id,
        {'student': result.student.username, 'exam': result.examination.code},
    )
    messages.success(
        request,
        f"Result for {result.student.username} ({result.examination.title}) is now "
        f"{'visible on their student dashboard' if new_state else 'hidden from the student'}.",
    )
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:results_list')


@admin_required
@require_POST
def exam_toggle_results_release_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    new_state = not exam.results_published_to_students
    exam.results_published_to_students = new_state
    exam.results_published_by = request.user if new_state else None
    exam.save(update_fields=['results_published_to_students', 'results_published_by', 'updated_at'])

    now = timezone.now()
    if new_state:
        ExaminationResult.objects.filter(examination=exam).update(
            is_released_to_student=True,
            released_at=now,
            released_by=request.user,
        )
        notify_results_released(
            ExaminationResult.objects.filter(examination=exam).select_related('student', 'examination', 'released_by'),
            publisher=request.user,
        )
    else:
        ExaminationResult.objects.filter(examination=exam).update(
            is_released_to_student=False,
            released_at=None,
            released_by=None,
        )
        revoke_results_notifications(examination=exam)

    _log_admin(
        request,
        'RELEASE_EXAM_RESULTS' if new_state else 'HIDE_EXAM_RESULTS',
        'Examination',
        exam.id,
        {'code': exam.code, 'results_published_to_students': new_state},
    )
    messages.success(
        request,
        f"Results for \"{exam.title}\" are now {'released to all candidates' if new_state else 'hidden from candidates'}.",
    )
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:exam_list')


@admin_required
@require_POST
def exam_toggle_solutions_view(request, exam_id):
    exam = get_object_or_404(Examination, pk=exam_id)
    new_state = not exam.show_solutions_to_students
    exam.show_solutions_to_students = new_state
    exam.save(update_fields=['show_solutions_to_students', 'updated_at'])
    _log_admin(
        request,
        'SHOW_EXAM_SOLUTIONS' if new_state else 'HIDE_EXAM_SOLUTIONS',
        'Examination',
        exam.id,
        {'code': exam.code, 'show_solutions_to_students': new_state},
    )
    messages.success(
        request,
        f"Mistake analysis & solutions for \"{exam.title}\" are now {'visible on released results' if new_state else 'hidden'}.",
    )
    return redirect(request.META.get('HTTP_REFERER') or 'administrators:exam_list')


@admin_required
def leaderboard_view(request):
    exam_id = request.GET.get('examination', '').strip()
    exam_type_filter = request.GET.get('exam_type', '').strip()
    test_category_filter = request.GET.get('test_category', '').strip()
    mode = request.GET.get('mode', 'exam').strip()

    exams = Examination.objects.filter(attempts__isnull=False).distinct().order_by('-created_at')
    if exam_type_filter in {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'}:
        exams = exams.filter(exam_type=exam_type_filter)
    if test_category_filter in {'FULL_LENGTH', 'SUBJECT_WISE', 'CHAPTER_WISE'}:
        exams = exams.filter(test_category=test_category_filter)

    selected_exam = None
    if mode != 'overall':
        selected_exam = Examination.objects.filter(pk=exam_id).first() if exam_id else exams.first()

    if mode == 'overall':
        ranked_results = compute_overall_rankings(
            exam_type_filter=exam_type_filter,
            test_category_filter=test_category_filter,
            released_only=False,
        )
    elif selected_exam:
        ranked_results = compute_exam_rankings(selected_exam, released_only=False)
    else:
        ranked_results = []

    leaderboard_stats = {
        'total_ranked': len(ranked_results),
        'top_score': ranked_results[0]['total_marks'] if ranked_results else 0,
        'top_max': ranked_results[0]['max_marks'] if ranked_results else 0,
        'top_accuracy': ranked_results[0]['accuracy'] if ranked_results else 0,
    }

    return render(request, 'admin/leaderboard.html', {
        'mode': 'overall' if mode == 'overall' else 'exam',
        'exams': exams,
        'selected_exam': selected_exam,
        'ranked_results': ranked_results,
        'leaderboard_stats': leaderboard_stats,
        'exam_type_filter': exam_type_filter,
        'test_category_filter': test_category_filter,
    })


@admin_required
def export_results_csv_view(request):
    results = _filtered_results_queryset(request)
    _log_admin(request, 'EXPORT_RESULTS_CSV', 'ExaminationResult', 'batch', {'count': results.count()})

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="jee_results_report_{timezone.now():%Y%m%d_%H%M}.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Roll Number',
        'Student Name',
        'Username',
        'Examination',
        'Exam Type',
        'Category',
        'Total Marks',
        'Max Marks',
        'Correct',
        'Incorrect',
        'Partial',
        'Unattempted',
        'Accuracy (%)',
        'Subject-wise Breakdown',
        'Submitted At',
    ])

    for r in results:
        profile = getattr(r.student, 'student_profile', None)
        writer.writerow([
            profile.roll_number if profile else '-',
            r.student.get_full_name() or r.student.username,
            r.student.username,
            r.examination.title,
            r.examination.get_exam_type_display(),
            r.examination.get_test_category_display(),
            r.total_marks,
            r.max_marks,
            r.correct_count,
            r.incorrect_count,
            r.partial_count,
            r.unattempted_count,
            r.accuracy_percentage,
            json.dumps(r.subject_wise_marks),
            r.attempt.submitted_at.strftime('%Y-%m-%d %H:%M:%S') if r.attempt.submitted_at else '',
        ])

    return response
