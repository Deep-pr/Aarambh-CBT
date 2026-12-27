import re

_DELIMITED_MATH_RE = re.compile(r'(\$\$[\s\S]+?\$\$|\$[^$\n]+\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\])')

_LATEX_MACRO_RE = re.compile(
    r'\\(?:frac|dfrac|tfrac|sqrt|left|right|mu|nu|pi|theta|alpha|beta|gamma|delta|omega|lambda|sigma|rho|epsilon|phi|psi|'
    r'Delta|Sigma|Omega|Phi|Psi|int|sum|prod|lim|times|cdot|div|pm|mp|leq|geq|neq|approx|equiv|propto|infty|'
    r'hat|vec|bar|tilde|dot|ddot|overline|underline|text|mathrm|mathbf|ln|log|sin|cos|tan|cot|sec|csc|circ|degree)\b'
    r'|\^\{[^}]+\}|_\{[^}]+\}'
)

_PROSE_BEFORE_LATEX_RE = re.compile(
    r'^([A-Za-z][A-Za-z0-9,\'\-\s:()]{4,}?)\s+([-+]?\\(?:frac|dfrac|tfrac|sqrt|left|mu|pi|theta|alpha|beta|gamma|Delta|sum|int|hat|vec|ln|log|sin|cos|tan)\b[\s\S]*)$'
)

_DISPLAY_WORTHY_RE = re.compile(r'\\(?:frac|dfrac|sum|int|prod|lim|left)\b')


def _inject_displaystyle(segment: str) -> str:
    """Promote fraction/integral inline math inside options to \\displaystyle for clean readability."""
    if not _DISPLAY_WORTHY_RE.search(segment) or '\\displaystyle' in segment:
        return segment
    if segment.startswith('$$') or segment.startswith('\\['):
        return segment
    if segment.startswith('$') and segment.endswith('$') and len(segment) >= 2:
        inner = segment[1:-1].strip()
        return f'$\\displaystyle {inner}$'
    if segment.startswith('\\(') and segment.endswith('\\)') and len(segment) >= 4:
        inner = segment[2:-2].strip()
        return f'\\(\\displaystyle {inner}\\)'
    return segment


def ensure_math_delimiters(raw_text: str | None, *, option_display: bool = False) -> str:
    """
    Ensure unwrapped LaTeX formulas (such as `\\frac{\\mu_0 N I}{2L} [...]`) are wrapped
    in `$...$` so MathJax renders crisp equations instead of raw TeX source.
    When `option_display=True`, promotes fractions/integrals inside inline math to `\\displaystyle`.
    """
    text = (raw_text or '').strip()
    if not text:
        return ''

    if '$' not in text and '\\(' not in text and '\\[' not in text:
        if _LATEX_MACRO_RE.search(text):
            prose_match = _PROSE_BEFORE_LATEX_RE.match(text)
            if prose_match and len(prose_match.group(1).split()) >= 2:
                text = f"{prose_match.group(1).strip()} ${prose_match.group(2).strip()}$"
            else:
                text = f'${text}$'

    if option_display:
        parts = _DELIMITED_MATH_RE.split(text)
        text = ''.join(_inject_displaystyle(p) if idx % 2 == 1 else p for idx, p in enumerate(parts))

    return text
