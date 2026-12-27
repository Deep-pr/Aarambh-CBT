import re
from decimal import Decimal, InvalidOperation
from typing import Any
from questions.math_utils import ensure_math_delimiters
from questions.models import Question


ALLOWED_SVG_TAGS = {
    'svg', 'g', 'path', 'circle', 'ellipse', 'rect', 'line', 'polyline',
    'polygon', 'text', 'tspan', 'defs', 'marker',
}


def clean_ai_text(raw_text: Any) -> str:
    """Normalize accidental inline HTML tags, markdown emphasis wrappers, double-escaped newlines, and ensure LaTeX math delimiters."""
    text = str(raw_text or '').strip()
    if not text:
        return ''
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</?(?:i|em|b|strong|u)\b[^>]*>', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])', r'\1', text)
    text = re.sub(r'\\n(?![a-zA-Z])', '\n', text)
    return ensure_math_delimiters(text.strip())


def sanitize_svg(raw_svg: str) -> str:
    """
    Validate and sanitize inline SVG diagrams so only safe geometric/text vector
    primitives are kept (strips scripts, event handlers, and javascript: URIs).
    """
    svg = (raw_svg or '').strip()
    if not svg or len(svg) > 15000:
        return ''
    if not re.match(r'^<svg\b[^>]*>.*</svg>$', svg, flags=re.DOTALL | re.IGNORECASE):
        return ''
    # Remove dangerous tags completely
    svg = re.sub(
        r'<(script|iframe|object|embed|foreignObject|link|meta|style)\b[^>]*>.*?</\1>',
        '',
        svg,
        flags=re.DOTALL | re.IGNORECASE,
    )
    svg = re.sub(r'<(script|iframe|object|embed|foreignObject|link|meta)\b[^>]*/?>', '', svg, flags=re.IGNORECASE)
    # Remove inline on* event handlers and javascript:/data: href/xlink:href
    svg = re.sub(r'\s+on[a-z]+\s*=\s*("[^"]*"|\'[^\']*\'|[^\s>]+)', '', svg, flags=re.IGNORECASE)
    svg = re.sub(r'\s+(?:xlink:)?href\s*=\s*("javascript:[^"]*"|\'javascript:[^\']*\')', '', svg, flags=re.IGNORECASE)
    return svg.strip()


OPTION_BASED_TYPES = {
    Question.QuestionType.SINGLE_MCQ,
    Question.QuestionType.MULTI_MCQ,
    Question.QuestionType.MATCH,
    Question.QuestionType.ASSERTION_REASON,
    Question.QuestionType.COMPREHENSION,
    Question.QuestionType.PARAGRAPH,
}

SINGLE_OPTION_TYPES = {
    Question.QuestionType.SINGLE_MCQ,
    Question.QuestionType.MATCH,
    Question.QuestionType.ASSERTION_REASON,
    Question.QuestionType.COMPREHENSION,
    Question.QuestionType.PARAGRAPH,
}

VALID_LABELS = {'A', 'B', 'C', 'D'}


def validate_generated_question(
    raw: dict[str, Any],
    expected_question_type: str,
    seen_hashes: set[str],
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """
    Validate a single AI-generated question payload against schema, answer integrity,
    and duplicate content checks.
    Returns (is_valid, normalized_payload, error_message).
    """
    if not isinstance(raw, dict):
        return False, None, 'Question entry must be a JSON object.'

    statement = clean_ai_text(raw.get('statement', ''))
    if len(statement) < 12:
        return False, None, 'Question statement is missing or too short.'

    passage = clean_ai_text(raw.get('comprehension_passage', ''))
    if expected_question_type in {Question.QuestionType.COMPREHENSION, Question.QuestionType.PARAGRAPH}:
        if len(passage) < 20:
            return False, None, 'Comprehension/Paragraph question requires a non-empty passage.'

    explanation = clean_ai_text(raw.get('explanation', ''))
    if len(explanation) < 10:
        return False, None, 'Detailed explanation is required.'

    content_hash = Question.compute_content_hash(statement, passage)
    if content_hash in seen_hashes or Question.objects.filter(content_hash=content_hash).exists():
        return False, None, 'Duplicate question detected (matches existing question bank or batch).'

    raw_answer = raw.get('correct_answer')
    if not isinstance(raw_answer, dict):
        return False, None, 'correct_answer must be a JSON object.'

    normalized_options: list[dict[str, Any]] = []
    normalized_answer: dict[str, Any] = {}
    match_columns = raw.get('match_columns_json') or {}

    if expected_question_type in OPTION_BASED_TYPES:
        raw_options = raw.get('options')
        if not isinstance(raw_options, list) or len(raw_options) != 4:
            return False, None, 'Option-based questions must provide exactly 4 options (A, B, C, D).'

        seen_labels = set()
        for idx, opt in enumerate(raw_options, start=1):
            if not isinstance(opt, dict):
                return False, None, f'Option #{idx} must be an object.'
            label = str(opt.get('label', '')).strip().upper()
            text = clean_ai_text(opt.get('text', ''))
            if label not in VALID_LABELS or label in seen_labels:
                return False, None, f'Invalid or duplicate option label: {label!r}.'
            if not text:
                return False, None, f'Option {label} has empty text.'
            seen_labels.add(label)
            normalized_options.append({'label': label, 'text': text, 'display_order': idx})

        if seen_labels != VALID_LABELS:
            return False, None, 'Options must cover all labels A, B, C, and D.'

        if expected_question_type == Question.QuestionType.MULTI_MCQ:
            opts = raw_answer.get('options')
            if not isinstance(opts, list) or not opts:
                return False, None, 'MULTI_MCQ requires non-empty correct_answer.options list.'
            clean_opts = sorted({str(o).strip().upper() for o in opts})
            if not set(clean_opts).issubset(VALID_LABELS):
                return False, None, f'Invalid MULTI_MCQ correct option(s): {clean_opts}.'
            normalized_answer = {'options': clean_opts}
            correct_set = set(clean_opts)
        else:
            opt_val = str(raw_answer.get('option', '')).strip().upper()
            if opt_val not in VALID_LABELS:
                return False, None, f'Single-option question requires correct_answer.option in A-D, got {opt_val!r}.'
            normalized_answer = {'option': opt_val}
            correct_set = {opt_val}

        for opt in normalized_options:
            opt['is_correct'] = opt['label'] in correct_set

        if expected_question_type == Question.QuestionType.MATCH:
            if not isinstance(match_columns, dict) or not match_columns.get('column_a') or not match_columns.get('column_b'):
                return False, None, 'MATCH question requires match_columns_json with column_a and column_b.'

    elif expected_question_type == Question.QuestionType.NUMERICAL:
        val = raw_answer.get('value')
        try:
            num_val = float(Decimal(str(val)))
        except (InvalidOperation, TypeError, ValueError):
            return False, None, f'NUMERICAL question requires numeric correct_answer.value, got {val!r}.'
        tol = raw_answer.get('tolerance', 0.02)
        try:
            tol_val = abs(float(Decimal(str(tol))))
        except (InvalidOperation, TypeError, ValueError):
            tol_val = 0.02
        normalized_answer = {'value': num_val, 'tolerance': tol_val}

    elif expected_question_type == Question.QuestionType.INTEGER:
        val = raw_answer.get('value')
        try:
            dec_val = Decimal(str(val))
            if dec_val != dec_val.to_integral_value():
                return False, None, f'INTEGER question requires an integer value, got {val!r}.'
            int_val = int(dec_val)
        except (InvalidOperation, TypeError, ValueError):
            return False, None, f'INTEGER question requires integer correct_answer.value, got {val!r}.'
        normalized_answer = {'value': int_val}

    else:
        return False, None, f'Unsupported question type: {expected_question_type}.'

    seen_hashes.add(content_hash)

    clean_svg = sanitize_svg(str(raw.get('diagram_svg', '') or ''))

    return True, {
        'comprehension_passage': passage,
        'statement': statement,
        'diagram_svg': clean_svg,
        'match_columns_json': match_columns if isinstance(match_columns, dict) else {},
        'options': normalized_options,
        'correct_answer': normalized_answer,
        'explanation': explanation,
        'content_hash': content_hash,
    }, None
