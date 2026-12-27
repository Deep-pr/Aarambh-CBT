from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Avg, Max, Min, Q
from django.utils import timezone
from examinations.models import Examination, ExaminationAttempt, ExaminationQuestion, StudentAnswer
from questions.models import Question
from .models import ExaminationResult, QuestionEvaluation


def _quantize(val: Decimal) -> Decimal:
    return val.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _evaluate_single_question(
    exam_question: ExaminationQuestion,
    answer: StudentAnswer | None,
) -> tuple[str, Decimal, str, str]:
    """
    Evaluate a single student response against Question.correct_answer.
    Returns (eval_status, marks_awarded, student_summary, correct_summary).
    """
    q = exam_question.question
    pos = Decimal(exam_question.positive_marks)
    neg = Decimal(exam_question.negative_marks)
    correct = q.correct_answer or {}

    if answer is None or not answer.has_response:
        if q.is_objective_options:
            corr_str = ', '.join(correct.get('options', [correct.get('option', '')]))
        else:
            corr_str = str(correct.get('value', ''))
        return QuestionEvaluation.EvalStatus.UNATTEMPTED, Decimal('0.00'), 'Not Attempted', corr_str

    if q.question_type in {
        Question.QuestionType.SINGLE_MCQ,
        Question.QuestionType.MATCH,
        Question.QuestionType.ASSERTION_REASON,
        Question.QuestionType.COMPREHENSION,
        Question.QuestionType.PARAGRAPH,
    }:
        expected = str(correct.get('option', '')).strip().upper()
        selected = [str(o).strip().upper() for o in (answer.selected_options or [])]
        chosen = selected[0] if selected else ''
        if chosen == expected:
            return QuestionEvaluation.EvalStatus.CORRECT, _quantize(pos), chosen, expected
        return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), chosen or '-', expected

    if q.question_type == Question.QuestionType.MULTI_MCQ:
        expected_set = {str(o).strip().upper() for o in correct.get('options', [])}
        selected_set = {str(o).strip().upper() for o in (answer.selected_options or [])}
        chosen_str = ', '.join(sorted(selected_set))
        expected_str = ', '.join(sorted(expected_set))

        if selected_set == expected_set:
            return QuestionEvaluation.EvalStatus.CORRECT, _quantize(pos), chosen_str, expected_str

        wrong_selected = selected_set - expected_set
        if not wrong_selected and selected_set and exam_question.partial_marking and expected_set:
            ratio = Decimal(len(selected_set)) / Decimal(len(expected_set))
            partial_marks = _quantize(pos * ratio)
            return QuestionEvaluation.EvalStatus.PARTIAL, partial_marks, chosen_str, expected_str

        return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), chosen_str, expected_str

    if q.question_type == Question.QuestionType.NUMERICAL:
        raw_val = (answer.numerical_answer or '').strip()
        expected_val = Decimal(str(correct.get('value', 0)))
        tolerance = abs(Decimal(str(correct.get('tolerance', 0.02))))
        try:
            student_val = Decimal(raw_val)
        except (InvalidOperation, ValueError):
            return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), raw_val, str(expected_val)

        if abs(student_val - expected_val) <= tolerance:
            return QuestionEvaluation.EvalStatus.CORRECT, _quantize(pos), str(student_val), str(expected_val)
        return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), str(student_val), str(expected_val)

    if q.question_type == Question.QuestionType.INTEGER:
        raw_val = (answer.numerical_answer or '').strip()
        expected_int = int(Decimal(str(correct.get('value', 0))))
        try:
            dec_val = Decimal(raw_val)
            if dec_val != dec_val.to_integral_value():
                return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), raw_val, str(expected_int)
            student_int = int(dec_val)
        except (InvalidOperation, ValueError):
            return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), raw_val, str(expected_int)

        if student_int == expected_int:
            return QuestionEvaluation.EvalStatus.CORRECT, _quantize(pos), str(student_int), str(expected_int)
        return QuestionEvaluation.EvalStatus.INCORRECT, _quantize(-neg), str(student_int), str(expected_int)

    return QuestionEvaluation.EvalStatus.UNATTEMPTED, Decimal('0.00'), '-', '-'


@transaction.atomic
def evaluate_attempt(attempt: ExaminationAttempt) -> ExaminationResult:
    """
    Independent backend scoring engine.
    Computes total marks, subject-wise marks, accuracy, and question-wise evaluations.
    SECURITY CRITICAL: Results are stored strictly in scoring models for admin access only.
    """
    exam = attempt.examination
    exam_questions = list(
        exam.exam_questions.select_related('question', 'section', 'section__subject', 'question__subject')
        .order_by('question_number')
    )
    answers_map = {
        ans.exam_question_id: ans
        for ans in attempt.answers.all()
    }

    # Track section attempt caps (e.g., JEE Main Section B: best/first N out of M)
    section_attempt_counts: dict[int, int] = {}

    total_marks = Decimal('0.00')
    max_marks = Decimal('0.00')
    correct_count = 0
    incorrect_count = 0
    partial_count = 0
    unattempted_count = 0
    subject_stats: dict[str, dict] = {}
    evaluations_to_create: list[QuestionEvaluation] = []

    # Compute max marks respecting section caps
    section_q_groups: dict[int, list[ExaminationQuestion]] = {}
    for eq in exam_questions:
        section_q_groups.setdefault(eq.section_id, []).append(eq)

    for sec_id, sec_qs in section_q_groups.items():
        sec = sec_qs[0].section
        sub_name = sec.subject.name
        if sub_name not in subject_stats:
            subject_stats[sub_name] = {
                'obtained': 0.0,
                'max': 0.0,
                'correct': 0,
                'incorrect': 0,
                'partial': 0,
                'unattempted': 0,
            }
        cap = sec.max_attemptable_questions
        if cap and cap < len(sec_qs):
            top_marks = sorted([Decimal(q.positive_marks) for q in sec_qs], reverse=True)[:cap]
            sec_max = sum(top_marks, Decimal('0.00'))
        else:
            sec_max = sum((Decimal(q.positive_marks) for q in sec_qs), Decimal('0.00'))
        max_marks += sec_max
        subject_stats[sub_name]['max'] = round(subject_stats[sub_name]['max'] + float(sec_max), 2)

    for eq in exam_questions:
        sub_name = eq.section.subject.name
        ans = answers_map.get(eq.id)
        sec_cap = eq.section.max_attemptable_questions
        current_sec_attempts = section_attempt_counts.get(eq.section_id, 0)

        if ans is not None and ans.has_response:
            if sec_cap and current_sec_attempts >= sec_cap:
                # Over section attempt cap: treat as unattempted for scoring
                eval_status = QuestionEvaluation.EvalStatus.UNATTEMPTED
                marks = Decimal('0.00')
                student_summary = 'Ignored (Section Limit Reached)'
                corr = eq.question.correct_answer or {}
                if eq.question.is_objective_options:
                    corr_summary = ', '.join(corr.get('options', [corr.get('option', '')]))
                else:
                    corr_summary = str(corr.get('value', ''))
            else:
                section_attempt_counts[eq.section_id] = current_sec_attempts + 1
                eval_status, marks, student_summary, corr_summary = _evaluate_single_question(eq, ans)
        else:
            eval_status, marks, student_summary, corr_summary = _evaluate_single_question(eq, None)

        total_marks += marks
        subject_stats[sub_name]['obtained'] = round(subject_stats[sub_name]['obtained'] + float(marks), 2)

        if eval_status == QuestionEvaluation.EvalStatus.CORRECT:
            correct_count += 1
            subject_stats[sub_name]['correct'] += 1
        elif eval_status == QuestionEvaluation.EvalStatus.INCORRECT:
            incorrect_count += 1
            subject_stats[sub_name]['incorrect'] += 1
        elif eval_status == QuestionEvaluation.EvalStatus.PARTIAL:
            partial_count += 1
            subject_stats[sub_name]['partial'] += 1
        else:
            unattempted_count += 1
            subject_stats[sub_name]['unattempted'] += 1

        evaluations_to_create.append(
            QuestionEvaluation(
                exam_question=eq,
                status=eval_status,
                marks_awarded=marks,
                time_spent_seconds=(ans.time_spent_seconds if ans else 0),
                student_response_summary=student_summary[:255],
                correct_answer_summary=corr_summary[:255],
            )
        )

    attempted = correct_count + incorrect_count + partial_count
    accuracy = _quantize((Decimal(correct_count) / Decimal(attempted)) * Decimal('100')) if attempted > 0 else Decimal('0.00')

    result, _ = ExaminationResult.objects.update_or_create(
        attempt=attempt,
        defaults={
            'student': attempt.student,
            'examination': exam,
            'total_marks': _quantize(total_marks),
            'max_marks': _quantize(max_marks),
            'subject_wise_marks': subject_stats,
            'correct_count': correct_count,
            'incorrect_count': incorrect_count,
            'partial_count': partial_count,
            'unattempted_count': unattempted_count,
            'accuracy_percentage': accuracy,
        },
    )

    result.question_evaluations.all().delete()
    for ev in evaluations_to_create:
        ev.result = result
    QuestionEvaluation.objects.bulk_create(evaluations_to_create)

    return result


def get_examination_analytics_summary(examination_id=None) -> dict:
    """Admin-only aggregate analytics summary across submitted ExaminationResults."""
    qs = ExaminationResult.objects.all()
    if examination_id:
        qs = qs.filter(examination_id=examination_id)

    agg = qs.aggregate(
        avg_marks=Avg('total_marks'),
        highest_marks=Max('total_marks'),
        lowest_marks=Min('total_marks'),
        avg_accuracy=Avg('accuracy_percentage'),
    )
    return {
        'count': qs.count(),
        'avg_marks': round(float(agg['avg_marks'] or 0), 2),
        'highest_marks': round(float(agg['highest_marks'] or 0), 2),
        'lowest_marks': round(float(agg['lowest_marks'] or 0), 2),
        'avg_accuracy': round(float(agg['avg_accuracy'] or 0), 2),
    }


def _attempt_duration_seconds(attempt: ExaminationAttempt) -> int:
    if attempt and attempt.submitted_at and attempt.started_at:
        return max(0, int((attempt.submitted_at - attempt.started_at).total_seconds()))
    return 10 ** 9


def _best_result_sort_key(res: ExaminationResult):
    """Best score first, then higher accuracy, fewer wrong answers, faster completion, earlier evaluation."""
    return (
        -float(res.total_marks),
        -float(res.accuracy_percentage),
        res.incorrect_count,
        _attempt_duration_seconds(res.attempt),
        res.evaluated_at,
    )


def compute_exam_rankings(examination, *, released_only: bool = False) -> list[dict]:
    """
    Canonical per-examination ranking engine.
    - Deduplicates by student_id using each student's best evaluated attempt.
    - Uses Standard Competition Ranking (1, 1, 3) on ties of (total_marks, accuracy, incorrect_count).
    - Computes NTA-style percentile across unique competitors.
    """
    qs = ExaminationResult.objects.filter(examination=examination)
    if released_only:
        qs = qs.filter(Q(examination__results_published_to_students=True) | Q(is_released_to_student=True))

    all_results = list(
        qs.select_related('student', 'student__student_profile', 'attempt')
    )
    if not all_results:
        return []

    best_by_student: dict[int, ExaminationResult] = {}
    attempt_counts: dict[int, int] = {}
    for res in all_results:
        sid = res.student_id
        attempt_counts[sid] = attempt_counts.get(sid, 0) + 1
        current_best = best_by_student.get(sid)
        if current_best is None or _best_result_sort_key(res) < _best_result_sort_key(current_best):
            best_by_student[sid] = res

    sorted_best = sorted(best_by_student.values(), key=_best_result_sort_key)
    total_n = len(sorted_best)

    rankings: list[dict] = []
    prev_tie_key = None
    current_rank = 0
    for idx, res in enumerate(sorted_best, start=1):
        tie_key = (float(res.total_marks), float(res.accuracy_percentage), res.incorrect_count)
        if tie_key != prev_tie_key:
            current_rank = idx
            prev_tie_key = tie_key

        below_or_equal = sum(1 for r in sorted_best if r.total_marks <= res.total_marks)
        percentile = round((below_or_equal / total_n) * 100, 2) if total_n else 0.0
        prof = getattr(res.student, 'student_profile', None)

        rankings.append({
            'rank': current_rank,
            'result': res,
            'student': res.student,
            'student_id': res.student_id,
            'roll_number': prof.roll_number if prof else res.student.username,
            'total_marks': float(res.total_marks),
            'max_marks': float(res.max_marks),
            'accuracy': float(res.accuracy_percentage),
            'correct': res.correct_count,
            'incorrect': res.incorrect_count,
            'partial': res.partial_count,
            'unattempted': res.unattempted_count,
            'percentile': percentile,
            'attempt_id': res.attempt_id,
            'attempts_taken': attempt_counts.get(res.student_id, 1),
            'time_taken_seconds': _attempt_duration_seconds(res.attempt),
        })

    return rankings


def compute_overall_rankings(
    *,
    exam_type_filter: str = '',
    test_category_filter: str = '',
    released_only: bool = False,
) -> list[dict]:
    """
    Canonical cumulative competition standings across distinct examinations.
    Uses each student's best score per exam (so re-attempts never inflate totals),
    computes true weighted accuracy, Standard Competition Rank (1, 1, 3), and percentile.
    """
    qs = ExaminationResult.objects.select_related(
        'student', 'student__student_profile', 'examination', 'attempt'
    )
    if released_only:
        qs = qs.filter(Q(examination__results_published_to_students=True) | Q(is_released_to_student=True))
    if exam_type_filter in {'JEE_MAIN', 'JEE_ADVANCED', 'NEET'}:
        qs = qs.filter(examination__exam_type=exam_type_filter)
    if test_category_filter in {'FULL_LENGTH', 'SUBJECT_WISE', 'CHAPTER_WISE'}:
        qs = qs.filter(examination__test_category=test_category_filter)

    best_per_student_exam: dict[tuple[int, int], ExaminationResult] = {}
    for res in qs:
        key = (res.student_id, res.examination_id)
        prev = best_per_student_exam.get(key)
        if prev is None or _best_result_sort_key(res) < _best_result_sort_key(prev):
            best_per_student_exam[key] = res

    if not best_per_student_exam:
        return []

    agg_by_student: dict[int, dict] = {}
    for res in best_per_student_exam.values():
        sid = res.student_id
        if sid not in agg_by_student:
            prof = getattr(res.student, 'student_profile', None)
            agg_by_student[sid] = {
                'student': res.student,
                'student_id': sid,
                'roll_number': prof.roll_number if prof else res.student.username,
                'total_marks': Decimal('0.00'),
                'max_marks': Decimal('0.00'),
                'correct': 0,
                'incorrect': 0,
                'partial': 0,
                'exams_count': 0,
            }
        entry = agg_by_student[sid]
        entry['total_marks'] += Decimal(res.total_marks)
        entry['max_marks'] += Decimal(res.max_marks)
        entry['correct'] += res.correct_count
        entry['incorrect'] += res.incorrect_count
        entry['partial'] += res.partial_count
        entry['exams_count'] += 1

    rows = []
    for entry in agg_by_student.values():
        attempted = entry['correct'] + entry['incorrect'] + entry['partial']
        accuracy = round((entry['correct'] / attempted) * 100, 2) if attempted > 0 else 0.0
        rows.append({
            'student': entry['student'],
            'student_id': entry['student_id'],
            'roll_number': entry['roll_number'],
            'total_marks': round(float(entry['total_marks']), 2),
            'max_marks': round(float(entry['max_marks']), 2),
            'accuracy': accuracy,
            'correct': entry['correct'],
            'incorrect': entry['incorrect'],
            'partial': entry['partial'],
            'exams_count': entry['exams_count'],
        })

    rows.sort(key=lambda r: (-r['total_marks'], -r['accuracy'], r['incorrect'], r['student_id']))
    total_n = len(rows)

    prev_tie_key = None
    current_rank = 0
    for idx, row in enumerate(rows, start=1):
        tie_key = (row['total_marks'], row['accuracy'], row['incorrect'])
        if tie_key != prev_tie_key:
            current_rank = idx
            prev_tie_key = tie_key
        below_or_equal = sum(1 for r in rows if r['total_marks'] <= row['total_marks'])
        row['rank'] = current_rank
        row['percentile'] = round((below_or_equal / total_n) * 100, 2) if total_n else 0.0

    return rows


def get_student_rank_for_result(result: ExaminationResult) -> tuple[int, int, float]:
    """Return (rank, total_unique_competitors, percentile) matching the canonical exam rankings."""
    rankings = compute_exam_rankings(result.examination, released_only=False)
    total_n = len(rankings)
    for row in rankings:
        if row['student_id'] == result.student_id:
            return row['rank'], total_n, row['percentile']
    return 1, max(1, total_n), 100.0


def get_pacing_comparison(result: ExaminationResult) -> dict:
    """
    Compute per-question time-spent comparison (student vs exam average & topper)
    for an evaluated ExaminationResult.
    """
    avg_rows = (
        QuestionEvaluation.objects.filter(result__examination=result.examination)
        .values('exam_question_id')
        .annotate(avg_time=Avg('time_spent_seconds'))
    )
    avg_map = {row['exam_question_id']: round(float(row['avg_time'] or 0), 1) for row in avg_rows}

    topper_res = (
        ExaminationResult.objects.filter(examination=result.examination)
        .order_by('-total_marks', '-accuracy_percentage', 'incorrect_count')
        .first()
    )
    topper_map = {}
    if topper_res:
        for ev in topper_res.question_evaluations.values('exam_question_id', 'time_spent_seconds'):
            topper_map[ev['exam_question_id']] = int(ev['time_spent_seconds'] or 0)

    by_eq = {}
    total_q_seconds = 0
    for ev in result.question_evaluations.all():
        sec = int(ev.time_spent_seconds or 0)
        total_q_seconds += sec
        by_eq[ev.exam_question_id] = {
            'student_seconds': sec,
            'exam_avg_seconds': avg_map.get(ev.exam_question_id, 0.0),
            'topper_seconds': topper_map.get(ev.exam_question_id, sec),
        }

    return {
        'by_eq': by_eq,
        'total_question_seconds': total_q_seconds,
        'attempt_duration_seconds': _attempt_duration_seconds(result.attempt),
    }


def process_due_auto_releases() -> int:
    """
    Automatically publish examination results whose scheduled auto_release_at has arrived.
    Returns count of examinations newly released.
    """
    now = timezone.now()
    due_exams = list(
        Examination.objects.filter(
            auto_release_at__isnull=False,
            auto_release_at__lte=now,
            results_published_to_students=False,
        )
    )
    if not due_exams:
        return 0

    released_count = 0
    with transaction.atomic():
        for exam in due_exams:
            publisher = exam.results_published_by or exam.created_by
            exam.results_published_to_students = True
            exam.results_published_by = publisher
            exam.save(update_fields=['results_published_to_students', 'results_published_by', 'updated_at'])
            ExaminationResult.objects.filter(examination=exam, is_released_to_student=False).update(
                is_released_to_student=True,
                released_at=now,
                released_by=publisher,
            )
            from students.notifications import notify_results_released
            notify_results_released(
                ExaminationResult.objects.filter(examination=exam).select_related(
                    'student', 'examination', 'released_by'
                ),
                publisher=publisher,
            )
            released_count += 1
    return released_count


def get_student_released_rank_summary(student) -> dict:
    """
    SECURITY CRITICAL: Compute cumulative and per-examination ranks for a student
    strictly using released results (`released_only=True`). Unreleased results are
    never included or exposed.
    """
    overall_standings = compute_overall_rankings(released_only=True)
    overall_entry = next((row for row in overall_standings if row['student_id'] == student.id), None)

    released_exams = (
        Examination.objects.filter(results__student=student)
        .filter(Q(results_published_to_students=True) | Q(results__is_released_to_student=True))
        .distinct()
        .order_by('-created_at')[:6]
    )

    exam_ranks: list[dict] = []
    for exam in released_exams:
        standings = compute_exam_rankings(exam, released_only=True)
        my_row = next((row for row in standings if row['student_id'] == student.id), None)
        if my_row:
            exam_ranks.append({
                'exam': exam,
                'rank': my_row['rank'],
                'total_competitors': len(standings),
                'percentile': my_row['percentile'],
                'total_marks': my_row['total_marks'],
                'max_marks': my_row['max_marks'],
                'accuracy': my_row['accuracy'],
                'attempt_id': my_row['attempt_id'],
            })

    best_exam_rank = min((er['rank'] for er in exam_ranks), default=None)

    return {
        'overall_entry': overall_entry,
        'overall_total': len(overall_standings),
        'top_overall': overall_standings[:3],
        'overall_standings': overall_standings,
        'exam_ranks': exam_ranks,
        'best_exam_rank': best_exam_rank,
    }
