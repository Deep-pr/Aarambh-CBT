from questions.models import Question


QUESTION_TYPE_GUIDANCE = {
    Question.QuestionType.SINGLE_MCQ: (
        'Single Correct MCQ with exactly 4 options labeled A, B, C, D and exactly 1 correct option. '
        'correct_answer must be {"option": "A"}.'
    ),
    Question.QuestionType.MULTI_MCQ: (
        'Multiple Correct MCQ (JEE Advanced style) with 4 options labeled A, B, C, D and 1 to 4 correct options. '
        'correct_answer must be {"options": ["A", "C"]}.'
    ),
    Question.QuestionType.NUMERICAL: (
        'Numerical Value Question with NO options. The answer is a real number (up to 2 decimal places). '
        'correct_answer must be {"value": 12.5, "tolerance": 0.05}.'
    ),
    Question.QuestionType.INTEGER: (
        'Integer Type Question with NO options. The answer is an exact integer (e.g., 0 to 999). '
        'correct_answer must be {"value": 4}.'
    ),
    Question.QuestionType.MATCH: (
        'Match the Following question containing match_columns_json with "column_a" (4 items P,Q,R,S) and '
        '"column_b" (4 items 1,2,3,4), plus 4 options A, B, C, D encoding the matching combinations. '
        'correct_answer must be {"option": "B"}.'
    ),
    Question.QuestionType.ASSERTION_REASON: (
        'Assertion and Reason question with clear Statement-1 (Assertion) and Statement-2 (Reason) in the statement, '
        'and 4 standard options A, B, C, D. correct_answer must be {"option": "A"}.'
    ),
    Question.QuestionType.COMPREHENSION: (
        'Comprehension-Based Question with a non-empty "comprehension_passage" (scientific/mathematical passage) '
        'followed by a conceptual question and 4 options A, B, C, D. correct_answer must be {"option": "C"}.'
    ),
    Question.QuestionType.PARAGRAPH: (
        'Paragraph-Based Question (JEE Advanced style) with a detailed "comprehension_passage" describing a system/scenario, '
        'a focused question, and 4 options A, B, C, D. correct_answer must be {"option": "D"}.'
    ),
}


def build_generation_prompt(
    *,
    exam_type: str,
    subject_name: str,
    chapter_name: str,
    topic_name: str,
    difficulty: str,
    question_type: str,
    count: int,
    positive_marks: float,
    negative_marks: float,
) -> str:
    type_rule = QUESTION_TYPE_GUIDANCE.get(question_type, QUESTION_TYPE_GUIDANCE[Question.QuestionType.SINGLE_MCQ])
    topic_line = f"Topic: {topic_name}\n" if topic_name else ""

    if exam_type == 'NEET':
        persona = (
            "You are a senior NEET UG (NTA) question author for Physics, Chemistry, Botany, and Zoology.\n"
            f"Generate {count} ORIGINAL practice question(s) aligned with the official NCERT & NTA NEET UG syllabus and medical entrance rigor.\n"
            "Do NOT copy or claim to be official NTA questions; craft original, scientifically accurate problems."
        )
    else:
        persona = (
            "You are a senior JEE Main & JEE Advanced question author for Physics, Chemistry, and Mathematics.\n"
            f"Generate {count} ORIGINAL practice question(s) aligned with the official JEE syllabus and examination rigor.\n"
            "Do NOT copy or claim to be official NTA questions; craft original, mathematically sound, conceptually rich problems."
        )

    return f"""{persona}

Parameters:
- Examination: {exam_type}
- Subject: {subject_name}
- Chapter: {chapter_name}
{topic_line}- Difficulty: {difficulty}
- Question Type: {question_type}
- Positive Marks: {positive_marks}
- Negative Marks: {negative_marks}

Type Format Requirement:
{type_rule}

Formatting Rules:
1. Return ONLY a valid JSON object with a top-level key `"questions"` containing a JSON array of {count} objects.
2. Use standard LaTeX math delimiters `$ ... $` for inline equations and `$$ ... $$` for display equations so MathJax renders cleanly.
3. Escape backslashes properly inside JSON strings (e.g. `\\\\frac{{a}}{{b}}`).
4. Every question object MUST contain:
   - `"comprehension_passage"`: string (required and non-empty for COMPREHENSION/PARAGRAPH, otherwise "")
   - `"statement"`: string (complete problem statement)
   - `"diagram_svg"`: optional clean inline `<svg viewBox="0 0 360 180" xmlns="http://www.w3.org/2000/svg">...</svg>` string when a geometric, circuit, optics, or molecular diagram helps (no scripts/external URLs; otherwise `""`)
   - `"match_columns_json"`: object (`{{"column_a": [...], "column_b": [...]}}` for MATCH, otherwise `{{}}`)
   - `"options"`: array of 4 objects `[{{"label": "A", "text": "..."}}, ...]` for option-based types, or `[]` for NUMERICAL/INTEGER
   - `"correct_answer"`: object matching the specified Type Format Requirement
   - `"explanation"`: string with rigorous step-by-step derivation and final answer verification
"""
