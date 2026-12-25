from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from administrators.models import AdminActivityLog
from questions.models import Chapter, Question, QuestionOption, Subject, Topic
from .models import AIQuestionGeneration
from .prompts import build_generation_prompt
from .providers import AIProviderError, invoke_ai_provider
from .validator import validate_generated_question


class RateLimitExceededError(Exception):
    """Raised when an administrator exceeds AI generation requests per minute."""


def check_ai_rate_limit(user) -> None:
    window_start = timezone.now() - timedelta(minutes=1)
    recent_calls = AIQuestionGeneration.objects.filter(
        requested_by=user,
        created_at__gte=window_start,
    ).count()
    limit = getattr(settings, 'AI_RATE_LIMIT_PER_MINUTE', 10)
    if recent_calls >= limit:
        raise RateLimitExceededError(
            f'Rate limit exceeded: maximum {limit} AI generation requests per minute allowed.'
        )


def generate_and_queue_questions(
    *,
    admin_user,
    exam_type: str,
    subject: Subject,
    chapter: Chapter,
    topic: Topic | None,
    difficulty: str,
    question_type: str,
    count: int,
    positive_marks: Decimal,
    negative_marks: Decimal,
    ip_address: str | None = None,
    skip_rate_limit: bool = False,
) -> tuple[AIQuestionGeneration, list[Question], list[str]]:
    """
    Generate JEE practice questions via configured AI provider, validate every item,
    prevent duplicates, and save valid questions into PENDING review status.
    """
    if not skip_rate_limit:
        check_ai_rate_limit(admin_user)

    prompt = build_generation_prompt(
        exam_type=exam_type,
        subject_name=subject.name,
        chapter_name=chapter.name,
        topic_name=topic.name if topic else '',
        difficulty=difficulty,
        question_type=question_type,
        count=count,
        positive_marks=float(positive_marks),
        negative_marks=float(negative_marks),
    )

    batch = AIQuestionGeneration.objects.create(
        requested_by=admin_user,
        provider=settings.AI_PROVIDER,
        model_name=settings.AI_MODEL,
        exam_type=exam_type,
        subject=subject,
        chapter=chapter,
        topic=topic,
        difficulty=difficulty,
        question_type=question_type,
        requested_count=count,
        positive_marks=positive_marks,
        negative_marks=negative_marks,
        status=AIQuestionGeneration.Status.PENDING,
        prompt_summary=prompt[:1500],
    )

    try:
        parsed, raw_text, provider_used, model_used = invoke_ai_provider(
            prompt=prompt,
            meta={
                'exam_type': exam_type,
                'subject_name': subject.name,
                'chapter_name': chapter.name,
                'topic_name': topic.name if topic else '',
                'difficulty': difficulty,
                'question_type': question_type,
                'count': count,
            },
        )
    except (AIProviderError, Exception) as exc:
        batch.status = AIQuestionGeneration.Status.FAILED
        batch.validation_errors = [str(exc)]
        batch.save(update_fields=['status', 'validation_errors', 'updated_at'])
        raise

    batch.provider = provider_used
    batch.model_name = model_used
    batch.raw_response = raw_text

    items = parsed.get('questions') if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        batch.status = AIQuestionGeneration.Status.FAILED
        batch.validation_errors = ['AI response JSON did not contain a "questions" list.']
        batch.save(update_fields=['provider', 'model_name', 'raw_response', 'status', 'validation_errors', 'updated_at'])
        return batch, [], batch.validation_errors

    seen_hashes: set[str] = set()
    created_questions: list[Question] = []
    errors: list[str] = []

    with transaction.atomic():
        for idx, item in enumerate(items, start=1):
            is_valid, clean_data, err = validate_generated_question(item, question_type, seen_hashes)
            if not is_valid or not clean_data:
                errors.append(f'Item #{idx}: {err}')
                continue

            question = Question.objects.create(
                exam_type=exam_type,
                subject=subject,
                chapter=chapter,
                topic=topic,
                question_type=question_type,
                difficulty=difficulty,
                comprehension_passage=clean_data['comprehension_passage'],
                statement=clean_data['statement'],
                diagram_svg=clean_data.get('diagram_svg', ''),
                match_columns_json=clean_data['match_columns_json'],
                correct_answer=clean_data['correct_answer'],
                explanation=clean_data['explanation'],
                positive_marks=positive_marks,
                negative_marks=negative_marks,
                source=Question.Source.AI_GENERATED,
                approval_status=Question.ApprovalStatus.PENDING,
                is_active=True,
                created_by=admin_user,
                ai_generation=batch,
            )

            for opt in clean_data['options']:
                QuestionOption.objects.create(
                    question=question,
                    label=opt['label'],
                    text=opt['text'],
                    is_correct=opt['is_correct'],
                    display_order=opt['display_order'],
                )

            created_questions.append(question)

        batch.generated_count = len(created_questions)
        batch.validation_errors = errors
        if len(created_questions) == count and not errors:
            batch.status = AIQuestionGeneration.Status.SUCCESS
        elif len(created_questions) > 0:
            batch.status = AIQuestionGeneration.Status.PARTIAL
        else:
            batch.status = AIQuestionGeneration.Status.FAILED
        batch.save()

        AdminActivityLog.objects.create(
            admin_user=admin_user,
            action='AI_GENERATE_QUESTIONS',
            target_model='AIQuestionGeneration',
            target_id=str(batch.pk),
            details={
                'provider': provider_used,
                'subject': subject.name,
                'chapter': chapter.name,
                'question_type': question_type,
                'requested': count,
                'generated': len(created_questions),
                'errors': len(errors),
            },
            ip_address=ip_address,
        )

    return batch, created_questions, errors
