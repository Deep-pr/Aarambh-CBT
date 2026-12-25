import json
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST
from accounts.decorators import student_api_required, student_required
from .models import Examination, ExaminationAttempt
from .services import (
    ExamAccessError,
    build_safe_submission_receipt,
    finalize_attempt,
    record_proctoring_event,
    save_student_response,
    serialize_exam_for_student,
    start_or_resume_attempt,
)


def _get_client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


@student_required
def exam_instructions_view(request, exam_id):
    exam = get_object_or_404(
        Examination.objects.prefetch_related('sections__subject'),
        pk=exam_id,
        status=Examination.Status.PUBLISHED,
        is_active=True,
    )
    active_attempt = (
        ExaminationAttempt.objects.filter(
            student=request.user,
            examination=exam,
            status=ExaminationAttempt.Status.IN_PROGRESS,
        )
        .order_by('-started_at')
        .first()
    )
    can_resume = bool(
        active_attempt
        and not active_attempt.is_expired
        and exam.allow_resume
        and active_attempt.resume_count < exam.max_resume_count
    )
    return render(
        request,
        'examination/instructions.html',
        {
            'exam': exam,
            'sections': exam.sections.select_related('subject').order_by('display_order'),
            'can_resume': can_resume,
            'active_attempt': active_attempt,
        },
    )


@student_required
@require_POST
def exam_start_view(request, exam_id):
    exam = get_object_or_404(
        Examination,
        pk=exam_id,
        status=Examination.Status.PUBLISHED,
        is_active=True,
    )
    if not request.POST.get('agree_instructions'):
        messages.error(request, 'Please confirm that you have read and understood the examination instructions.')
        return redirect('examinations:instructions', exam_id=exam.id)

    try:
        attempt, is_resumed = start_or_resume_attempt(
            student=request.user,
            examination=exam,
            ip_address=_get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
    except ExamAccessError as exc:
        messages.error(request, str(exc))
        return redirect('students:dashboard')

    if is_resumed:
        messages.info(request, 'Resumed your active examination session.')
    return redirect('examinations:interface', attempt_id=attempt.id)


@student_required
def exam_interface_view(request, attempt_id):
    attempt = get_object_or_404(
        ExaminationAttempt.objects.select_related('examination'),
        id=attempt_id,
        student=request.user,
    )
    if attempt.status != ExaminationAttempt.Status.IN_PROGRESS:
        return redirect('examinations:receipt', attempt_id=attempt.id)

    if attempt.is_expired:
        finalize_attempt(attempt, auto_submitted=True)
        return redirect('examinations:receipt', attempt_id=attempt.id)

    payload = serialize_exam_for_student(attempt)
    return render(
        request,
        'examination/cbt_interface.html',
        {
            'attempt': attempt,
            'exam': attempt.examination,
            'exam_payload': payload,
        },
    )


@student_api_required
@require_POST
def api_save_answer(request, attempt_id):
    attempt = get_object_or_404(
        ExaminationAttempt,
        id=attempt_id,
        student=request.user,
    )
    try:
        data = json.loads(request.body.decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON payload.'}, status=400)

    exam_question_id = data.get('exam_question_id')
    if not exam_question_id:
        return JsonResponse({'error': 'exam_question_id is required.'}, status=400)

    try:
        result = save_student_response(
            attempt=attempt,
            exam_question_id=int(exam_question_id),
            selected_options=data.get('selected_options'),
            numerical_answer=data.get('numerical_answer'),
            is_marked_for_review=bool(data.get('is_marked_for_review', False)),
            time_spent_delta=int(data.get('time_spent_delta', 0) or 0),
            visit_only=bool(data.get('visit_only', False)),
            clear_response=bool(data.get('clear_response', False)),
            current_question_number=data.get('current_question_number'),
        )
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)

    if result.get('expired'):
        return JsonResponse({
            'expired': True,
            'submitted': True,
            'redirect_url': f'/exam/receipt/{attempt.id}/',
        })

    return JsonResponse(result)


@student_api_required
@require_GET
def api_timer_sync(request, attempt_id):
    attempt = get_object_or_404(
        ExaminationAttempt,
        id=attempt_id,
        student=request.user,
    )
    if attempt.status == ExaminationAttempt.Status.IN_PROGRESS and attempt.is_expired:
        finalize_attempt(attempt, auto_submitted=True)
        return JsonResponse({
            'expired': True,
            'remaining_seconds': 0,
            'status': ExaminationAttempt.Status.AUTO_SUBMITTED,
            'redirect_url': f'/exam/receipt/{attempt.id}/',
        })

    return JsonResponse({
        'expired': attempt.status != ExaminationAttempt.Status.IN_PROGRESS,
        'remaining_seconds': attempt.remaining_seconds,
        'status': attempt.status,
    })


@student_api_required
@require_POST
def api_proctor_event(request, attempt_id):
    attempt = get_object_or_404(
        ExaminationAttempt,
        id=attempt_id,
        student=request.user,
    )
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = {}
    res = record_proctoring_event(attempt, data.get('event_type', 'TAB_SWITCH'))
    return JsonResponse(res)


@student_required
@require_POST
def exam_submit_view(request, attempt_id):
    attempt = get_object_or_404(
        ExaminationAttempt,
        id=attempt_id,
        student=request.user,
    )
    auto = request.POST.get('auto') == '1'
    if request.content_type == 'application/json':
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
            auto = bool(body.get('auto', False))
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
        receipt = finalize_attempt(attempt, auto_submitted=auto)
        return JsonResponse({
            'submitted': True,
            'status': receipt['status'],
            'redirect_url': f'/exam/receipt/{attempt.id}/',
        })

    finalize_attempt(attempt, auto_submitted=auto)
    return redirect('examinations:receipt', attempt_id=attempt.id)


@student_required
def exam_receipt_view(request, attempt_id):
    """
    Submission confirmation screen for students.
    SECURITY CRITICAL: Never queries ExaminationResult or displays marks/answers/ranks.
    """
    attempt = get_object_or_404(
        ExaminationAttempt.objects.select_related('examination'),
        id=attempt_id,
        student=request.user,
    )
    if attempt.status == ExaminationAttempt.Status.IN_PROGRESS:
        return redirect('examinations:interface', attempt_id=attempt.id)

    receipt = build_safe_submission_receipt(attempt)
    return render(request, 'examination/receipt.html', {'receipt': receipt, 'attempt': attempt})
