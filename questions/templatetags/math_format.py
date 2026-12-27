from django import template
from questions.math_utils import ensure_math_delimiters

register = template.Library()


@register.filter(name='format_math')
def format_math(value: str) -> str:
    return ensure_math_delimiters(value, option_display=False)


@register.filter(name='format_option_math')
def format_option_math(value: str) -> str:
    return ensure_math_delimiters(value, option_display=True)
