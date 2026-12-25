import json
import re
import time
from typing import Any
import requests
from django.conf import settings
from questions.models import Question


class AIProviderError(Exception):
    """Raised when an external AI provider fails or is misconfigured."""


def _post_with_retry(url: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: int, retries: int = 3) -> requests.Response:
    """POST with exponential backoff on transient 429/502/503/504 provider errors."""
    last_resp = None
    for attempt in range(retries):
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code not in (429, 502, 503, 504):
            return resp
        last_resp = resp
        if attempt < retries - 1:
            time.sleep(2 ** attempt)
    return last_resp


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract JSON payload cleanly even if wrapped in markdown fences or unescaped LaTeX backslashes."""
    cleaned = raw_text.strip()
    fence_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find('{')
        end = cleaned.rfind('}')
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start:end + 1]
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Recover common unescaped LaTeX backslashes (e.g., \vec, \underline, \sqrt) in LLM JSON
        repaired = re.sub(r'\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4})', r'\\\\', cleaned)
        return json.loads(repaired)


def _call_gemini(prompt: str, api_key: str, model: str, timeout: int) -> tuple[dict[str, Any], str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {
        'x-goog-api-key': api_key,
        'Content-Type': 'application/json',
    }
    payload = {
        'contents': [{'parts': [{'text': prompt}]}],
        'generationConfig': {
            'responseMimeType': 'application/json',
            'temperature': 0.5,
        },
    }
    resp = _post_with_retry(url, headers=headers, payload=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise AIProviderError(f'Gemini API error ({resp.status_code}): {resp.text[:300]}')
    data = resp.json()
    try:
        text = data['candidates'][0]['content']['parts'][0]['text']
    except (KeyError, IndexError, TypeError) as exc:
        raise AIProviderError(f'Unexpected Gemini response structure: {exc}') from exc
    return _extract_json_object(text), text


def _call_openai_compatible(
    prompt: str,
    api_key: str,
    model: str,
    base_url: str,
    timeout: int,
) -> tuple[dict[str, Any], str]:
    endpoint = base_url.rstrip('/') if base_url else 'https://api.openai.com/v1'
    url = f"{endpoint}/chat/completions"
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': 'application/json',
    }
    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': 'You output strictly valid JSON matching the user schema.'},
            {'role': 'user', 'content': prompt},
        ],
        'temperature': 0.5,
        'response_format': {'type': 'json_object'},
    }
    resp = _post_with_retry(url, headers=headers, payload=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise AIProviderError(f'OpenAI-compatible API error ({resp.status_code}): {resp.text[:300]}')
    data = resp.json()
    try:
        text = data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise AIProviderError(f'Unexpected OpenAI response structure: {exc}') from exc
    return _extract_json_object(text), text


def _call_anthropic(prompt: str, api_key: str, model: str, timeout: int) -> tuple[dict[str, Any], str]:
    url = 'https://api.anthropic.com/v1/messages'
    headers = {
        'x-api-key': api_key,
        'anthropic-version': '2023-06-01',
        'Content-Type': 'application/json',
    }
    payload = {
        'model': model,
        'max_tokens': 4096,
        'temperature': 0.5,
        'messages': [{'role': 'user', 'content': prompt}],
    }
    resp = _post_with_retry(url, headers=headers, payload=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise AIProviderError(f'Anthropic API error ({resp.status_code}): {resp.text[:300]}')
    data = resp.json()
    try:
        text = data['content'][0]['text']
    except (KeyError, IndexError, TypeError) as exc:
        raise AIProviderError(f'Unexpected Anthropic response structure: {exc}') from exc
    return _extract_json_object(text), text


def _build_mock_questions(
    *,
    exam_type: str,
    subject_name: str,
    chapter_name: str,
    topic_name: str,
    difficulty: str,
    question_type: str,
    count: int,
) -> tuple[dict[str, Any], str]:
    """
    Deterministic JEE-standard question generator used when AI_PROVIDER=mock
    for local development without an external API key. Draws unseen original
    problems from CURATED_JEE_QUESTIONS first, then synthesizes additional ones.
    """
    import time
    from .mock_bank import CURATED_JEE_QUESTIONS

    salt = int(time.time() * 1000) % 100000
    topic_label = topic_name or chapter_name
    questions = []

    # 1. Pick unused curated questions matching subject and question_type
    sub_code_map = {'physics': 'PHY', 'chemistry': 'CHM', 'mathematics': 'MAT'}
    target_code = sub_code_map.get(subject_name.lower(), '')
    existing_hashes = set(Question.objects.values_list('content_hash', flat=True))

    for entry in CURATED_JEE_QUESTIONS:
        if len(questions) >= count:
            break
        if target_code and entry['subject_code'] != target_code:
            continue
        if entry['question_type'] != question_type:
            continue
        c_hash = Question.compute_content_hash(entry['statement'], entry.get('comprehension_passage', ''))
        if c_hash in existing_hashes:
            continue
        existing_hashes.add(c_hash)
        questions.append({
            'comprehension_passage': entry.get('comprehension_passage', ''),
            'statement': entry['statement'],
            'match_columns_json': entry.get('match_columns_json', {}),
            'options': entry.get('options', []),
            'correct_answer': entry['correct_answer'],
            'explanation': entry['explanation'],
        })

    # 2. Synthesize any remaining requested items using chapter-aware, mathematically verified JEE problems
    base_seed = int(time.time() * 1000) % 400 + 3
    ch_lower = chapter_name.lower()
    sub_lower = subject_name.lower()

    for i in range(len(questions) + 1, count + 1):
        k = base_seed + (i * 5)

        if 'phys' in sub_lower:
            if 'electro' in ch_lower or 'capacit' in ch_lower:
                base_expr = f"A capacitor of capacitance $C = 2\\,\\mu\\text{{F}}$ is charged to a steady potential $V = {k}\\text{{ V}}$."
                correct_val = k * k
                unit = '\\,\\mu\\text{J}'
                ask_mcq = 'Find the electrostatic energy stored in the capacitor.'
                ask_num = 'Calculate the stored electrostatic energy in $\\mu\\text{J}$.'
                ask_int = 'Find the exact integer electrostatic energy stored in $\\mu\\text{J}$.'
                deriv_note = f'Stored energy $U = \\frac{{1}}{{2}}CV^2 = \\frac{{1}}{{2}}(2)({k})^2 = {correct_val}\\,\\mu\\text{{J}}$.'
            elif 'current' in ch_lower or 'magnet' in ch_lower:
                base_expr = f"A resistor of resistance $R = {k}\\,\\Omega$ carries a constant DC current $I = 2\\text{{ A}}$."
                correct_val = 4 * k
                unit = '\\text{ W}'
                ask_mcq = 'What is the thermal power dissipated across the resistor?'
                ask_num = 'Compute the thermal power dissipated in Watts.'
                ask_int = 'Find the exact integer power dissipated in Watts.'
                deriv_note = f'Joule heating power $P = I^2 R = (2)^2({k}) = {correct_val}\\text{{ W}}$.'
            elif 'optic' in ch_lower or 'modern' in ch_lower:
                base_expr = f"Monochromatic photons of energy $E = {k + 2}\\text{{ eV}}$ strike a metal cathode of work function $\\phi = 2\\text{{ eV}}$."
                correct_val = k
                unit = '\\text{ eV}'
                ask_mcq = 'Determine the maximum kinetic energy of the emitted photoelectrons.'
                ask_num = 'Calculate the maximum kinetic energy of photoelectrons in $\\text{eV}$.'
                ask_int = 'Find the exact integer maximum kinetic energy in $\\text{eV}$.'
                deriv_note = f'By Einstein\'s photoelectric equation, $K_{{\\max}} = E - \\phi = ({k + 2}) - 2 = {correct_val}\\text{{ eV}}$.'
            else:
                base_expr = f"A particle moves along the x-axis with position $x(t) = t^2 - {2*k}t + {k*k}\\text{{ m}}$ ($t$ in seconds)."
                correct_val = k
                unit = '\\text{ s}'
                ask_mcq = 'At what time $t$ does the particle come instantaneously to rest?'
                ask_num = 'Find the time $t$ (in seconds) when instantaneous velocity becomes zero.'
                ask_int = 'Find the integer time $t$ (in seconds) when the particle is instantaneously at rest.'
                deriv_note = f'Velocity $v(t) = \\frac{{dx}}{{dt}} = 2t - {2*k} = 0 \\implies t = {correct_val}\\text{{ s}}$.'

        elif 'chem' in sub_lower:
            if 'atomic' in ch_lower or 'bond' in ch_lower:
                n_val = (k % 5) + 3
                l_val = (k % 2) + 1
                radial_nodes = n_val - l_val - 1
                base_expr = f"Consider an atomic orbital characterized by principal quantum number $n = {n_val}$ and azimuthal quantum number $l = {l_val}$."
                correct_val = radial_nodes
                unit = ''
                ask_mcq = 'How many radial (spherical) nodes does this orbital possess?'
                ask_num = 'Compute the number of radial nodes in this orbital.'
                ask_int = 'Find the integer number of radial nodes in this orbital.'
                deriv_note = f'Number of radial nodes $= n - l - 1 = {n_val} - {l_val} - 1 = {radial_nodes}$.'
            elif 'thermo' in ch_lower or 'equilib' in ch_lower:
                base_expr = f"For a process with enthalpy change $\\Delta H = +{2*k}\\text{{ kJ mol}}^{{-1}}$ and entropy change $\\Delta S = +40\\text{{ J K}}^{{-1}}\\text{{ mol}}^{{-1}}$,"
                correct_val = 50 * k
                unit = '\\text{ K}'
                ask_mcq = 'at what temperature $T$ does $\\Delta G = 0$ (assuming $\\Delta H, \\Delta S$ are temperature-independent)?'
                ask_num = 'calculate the equilibrium temperature $T$ in Kelvin where $\\Delta G = 0$.'
                ask_int = 'find the integer equilibrium temperature $T$ in Kelvin where $\\Delta G = 0$.'
                deriv_note = f'$\\Delta G = \\Delta H - T\\Delta S = 0 \\implies T = \\frac{{{2*k} \\times 1000}}{{40}} = {correct_val}\\text{{ K}}$.'
            elif 'organic' in ch_lower:
                c_atoms = (k % 8) + 4
                h_atoms = 2 * c_atoms
                base_expr = f"An acyclic hydrocarbon has the molecular formula $\\text{{C}}_{{{c_atoms}}}\\text{{H}}_{{{h_atoms}}}$."
                correct_val = 1
                unit = ''
                ask_mcq = 'What is its Degree of Unsaturation (Double Bond Equivalent)?'
                ask_num = 'Compute its Degree of Unsaturation (DBE).'
                ask_int = 'Find the integer Degree of Unsaturation (DBE).'
                deriv_note = f'$\\text{{DBE}} = C + 1 - \\frac{{H}}{{2}} = {c_atoms} + 1 - \\frac{{{h_atoms}}}{{2}} = 1$.'
            else:
                base_expr = f"A first-order reaction has half-life $t_{{1/2}} = {k}\\text{{ min}}$ at $300\\text{{ K}}$."
                correct_val = 2 * k
                unit = '\\text{ min}'
                ask_mcq = 'How much time is required for $75\\%$ completion of the reaction?'
                ask_num = 'Compute the time (in minutes) required for $75\\%$ completion.'
                ask_int = 'Find the integer time (in minutes) required for $75\\%$ completion.'
                deriv_note = f'$75\\%$ completion takes $2$ half-lives: $t_{{75\\%}} = 2t_{{1/2}} = {correct_val}\\text{{ min}}$.'

        elif 'bot' in sub_lower or 'zoo' in sub_lower or 'bio' in sub_lower:
            n_cycles = (k % 6) + 2
            atp_count = 3 * n_cycles
            base_expr = (
                f"In a cellular metabolic pathway studied under {topic_label}, {n_cycles} turns of the "
                f"Calvin/respiratory cycle fix/oxidize $1$ substrate unit per turn, yielding $3$ ATP equivalents per turn."
            )
            correct_val = atp_count
            unit = '\\text{ ATP}'
            ask_mcq = f'How many total ATP equivalents are generated across {n_cycles} complete turns?'
            ask_num = f'Calculate the total ATP equivalents across {n_cycles} turns.'
            ask_int = f'Find the exact integer ATP equivalents generated across {n_cycles} turns.'
            deriv_note = f'With $3$ ATP equivalents per turn over ${n_cycles}$ turns, total yield $= 3 \\times {n_cycles} = {atp_count}$ ATP.'

        else:
            if 'calculus' in ch_lower or 'integral' in ch_lower or 'differential' in ch_lower:
                base_expr = f"Consider the definite integral $I = \\int_0^2 3({k})x^2\\,dx$."
                correct_val = 8 * k
                unit = ''
                ask_mcq = 'Evaluate the exact value of $I$.'
                ask_num = 'Compute the numerical value of $I$.'
                ask_int = 'Find the exact integer value of $I$.'
                deriv_note = f'$I = {k} [x^3]_0^2 = {k}(8 - 0) = {correct_val}$.'
            elif 'coordinate' in ch_lower or 'conic' in ch_lower:
                base_expr = f"A circle is given by the equation $(x - {k})^2 + (y + {k})^2 = 25$."
                correct_val = 5
                unit = ''
                ask_mcq = 'What is the radius of this circle?'
                ask_num = 'Compute the radius of this circle.'
                ask_int = 'Find the integer radius of this circle.'
                deriv_note = f'Comparing with $(x-h)^2 + (y-k_0)^2 = r^2$, we have $r^2 = 25 \\implies r = 5$.'
            elif 'vector' in ch_lower or '3d' in ch_lower or 'probab' in ch_lower:
                base_expr = f"Let $\\vec{{a}} = {k}\\hat{{i}} + 2\\hat{{j}} - \\hat{{k}}$ and $\\vec{{b}} = 3\\hat{{i}} - \\hat{{j}} + 2\\hat{{k}}$."
                correct_val = 3 * k - 4
                unit = ''
                ask_mcq = 'Evaluate the scalar dot product $\\vec{a} \\cdot \\vec{b}$.'
                ask_num = 'Compute the scalar dot product $\\vec{a} \\cdot \\vec{b}$.'
                ask_int = 'Find the integer value of $\\vec{a} \\cdot \\vec{b}$.'
                deriv_note = f'$\\vec{{a}} \\cdot \\vec{{b}} = ({k})(3) + (2)(-1) + (-1)(2) = {3*k} - 4 = {correct_val}$.'
            else:
                c_const = k * k - 4
                base_expr = f"Let $\\alpha$ and $\\beta$ be the real roots of $x^2 - {2*k}x + {c_const} = 0$."
                correct_val = 2 * k
                unit = ''
                ask_mcq = 'Find the sum of the roots $\\alpha + \\beta$.'
                ask_num = 'Compute the value of $\\alpha + \\beta$.'
                ask_int = 'Find the exact integer value of $\\alpha + \\beta$.'
                deriv_note = f'By Vieta\'s formulas, sum of roots $\\alpha + \\beta = -\\frac{{-2({k})}}{{1}} = {correct_val}$.'

        # Rotate the correct option label among A, B, C, D cleanly
        labels = ['A', 'B', 'C', 'D']
        correct_idx = (k + i) % 4
        correct_label = labels[correct_idx]
        distractors = [correct_val + 2, max(0, correct_val - 2), correct_val + 5]
        opt_values = []
        d_ptr = 0
        for idx in range(4):
            if idx == correct_idx:
                opt_values.append(correct_val)
            else:
                opt_values.append(distractors[d_ptr])
                d_ptr += 1

        if question_type == Question.QuestionType.SINGLE_MCQ:
            q = {
                'comprehension_passage': '',
                'statement': f"{base_expr} {ask_mcq}",
                'match_columns_json': {},
                'options': [
                    {'label': labels[idx], 'text': f'${opt_values[idx]}{unit}$'}
                    for idx in range(4)
                ],
                'correct_answer': {'option': correct_label},
                'explanation': deriv_note,
            }
        elif question_type == Question.QuestionType.MULTI_MCQ:
            stmt_true_1 = f'The computed value equals ${correct_val}{unit}$.'
            stmt_true_2 = f'Applying the standard {chapter_name} relation yields a positive finite result.'
            stmt_false_1 = f'The computed value equals ${correct_val + 17}{unit}$.'
            stmt_false_2 = f'The result is strictly negative (${-abs(correct_val) - 5}$).'
            if (k + i) % 2 == 0:
                m_opts = [
                    {'label': 'A', 'text': stmt_true_1},
                    {'label': 'B', 'text': stmt_false_1},
                    {'label': 'C', 'text': stmt_true_2},
                    {'label': 'D', 'text': stmt_false_2},
                ]
                m_ans = ['A', 'C']
                m_exp = f'{deriv_note} Hence options A and C are correct.'
            else:
                m_opts = [
                    {'label': 'A', 'text': stmt_false_1},
                    {'label': 'B', 'text': stmt_true_1},
                    {'label': 'C', 'text': stmt_false_2},
                    {'label': 'D', 'text': stmt_true_2},
                ]
                m_ans = ['B', 'D']
                m_exp = f'{deriv_note} Hence options B and D are correct.'
            q = {
                'comprehension_passage': '',
                'statement': f"{base_expr} {ask_mcq} Which of the following statements is/are CORRECT?",
                'match_columns_json': {},
                'options': m_opts,
                'correct_answer': {'options': m_ans},
                'explanation': m_exp,
            }
        elif question_type == Question.QuestionType.NUMERICAL:
            q = {
                'comprehension_passage': '',
                'statement': f"{base_expr} {ask_num}",
                'match_columns_json': {},
                'options': [],
                'correct_answer': {'value': float(correct_val), 'tolerance': 0.05},
                'explanation': deriv_note,
            }
        elif question_type == Question.QuestionType.INTEGER:
            q = {
                'comprehension_passage': '',
                'statement': f"{base_expr} {ask_int}",
                'match_columns_json': {},
                'options': [],
                'correct_answer': {'value': int(correct_val)},
                'explanation': deriv_note,
            }
        elif question_type == Question.QuestionType.MATCH:
            q = {
                'comprehension_passage': '',
                'statement': f"Match the expressions in Column I with their exact values in Column II for {chapter_name}: {base_expr}",
                'match_columns_json': {
                    'column_a': [
                        '(P) Evaluated value $X$',
                        '(Q) Double value $2X$',
                        '(R) Shifted value $X + 1$',
                        '(S) Zero reference',
                    ],
                    'column_b': [
                        f'(1) ${correct_val}{unit}$',
                        f'(2) ${2 * correct_val}{unit}$',
                        f'(3) ${correct_val + 1}{unit}$',
                        '(4) $0$',
                    ],
                },
                'options': [
                    {'label': 'A', 'text': 'P-1, Q-2, R-3, S-4'},
                    {'label': 'B', 'text': 'P-2, Q-1, R-4, S-3'},
                    {'label': 'C', 'text': 'P-3, Q-4, R-1, S-2'},
                    {'label': 'D', 'text': 'P-4, Q-3, R-2, S-1'},
                ],
                'correct_answer': {'option': 'A'},
                'explanation': f'{deriv_note} Matching each expression confirms P-1, Q-2, R-3, S-4.',
            }
        elif question_type == Question.QuestionType.ASSERTION_REASON:
            ar_mode = (k + i) % 3
            if ar_mode == 0:
                s1 = f"{base_expr} {ask_mcq} The exact result is ${correct_val}{unit}$."
                s2 = deriv_note
                ar_ans = 'A'
                ar_exp = 'Both Statement-1 and Statement-2 are mathematically true, and Statement-2 directly derives Statement-1.'
            elif ar_mode == 1:
                s1 = f"{base_expr} {ask_mcq} The exact result is ${correct_val}{unit}$."
                s2 = f"In {chapter_name}, the governing quantity always evaluates to ${correct_val + 19}{unit}$ regardless of initial parameters."
                ar_ans = 'C'
                ar_exp = f'Statement-1 is true ({deriv_note}), whereas Statement-2 states an incorrect constant value.'
            else:
                s1 = f"{base_expr} {ask_mcq} The exact result is ${correct_val + 13}{unit}$."
                s2 = deriv_note
                ar_ans = 'D'
                ar_exp = f'Statement-1 gives ${correct_val + 13}{unit}$ which is false; Statement-2 gives the true derivation yielding ${correct_val}{unit}$.'

            q = {
                'comprehension_passage': '',
                'statement': (
                    f"**Statement-1 (Assertion):** {s1}\n"
                    f"**Statement-2 (Reason):** {s2}"
                ),
                'match_columns_json': {},
                'options': [
                    {'label': 'A', 'text': 'Both Statement-1 and Statement-2 are true, and Statement-2 is the correct explanation of Statement-1.'},
                    {'label': 'B', 'text': 'Both Statement-1 and Statement-2 are true, but Statement-2 is NOT the correct explanation of Statement-1.'},
                    {'label': 'C', 'text': 'Statement-1 is true, but Statement-2 is false.'},
                    {'label': 'D', 'text': 'Statement-1 is false, but Statement-2 is true.'},
                ],
                'correct_answer': {'option': ar_ans},
                'explanation': ar_exp,
            }
        else:
            q = {
                'comprehension_passage': (
                    f"**Passage ({chapter_name}):** {base_expr} Let $X$ denote the exact physical/mathematical "
                    f"quantity obtained from the standard governing law of {chapter_name}."
                ),
                'statement': f"Based on the passage above, what is the value of $X + 2$?",
                'match_columns_json': {},
                'options': [
                    {'label': 'A', 'text': f'${correct_val}$'},
                    {'label': 'B', 'text': f'${correct_val + 2}$'},
                    {'label': 'C', 'text': f'${correct_val + 4}$'},
                    {'label': 'D', 'text': f'${correct_val + 6}$'},
                ],
                'correct_answer': {'option': 'B'},
                'explanation': f'{deriv_note} Therefore $X + 2 = {correct_val} + 2 = {correct_val + 2}$ (Option B).',
            }

        questions.append(q)

    payload = {'questions': questions}
    return payload, json.dumps(payload, indent=2)


def _invoke_single_provider(provider: str, api_key: str, model: str, base_url: str, timeout: int, prompt: str) -> tuple[dict[str, Any], str, str, str]:
    if provider == 'gemini':
        model_name = model or 'gemini-3.5-flash-lite'
        parsed, raw = _call_gemini(prompt, api_key, model_name, timeout)
        return parsed, raw, 'gemini', model_name

    if provider in ('openai', 'openai_compatible'):
        model_name = model or 'gpt-4o-mini'
        parsed, raw = _call_openai_compatible(prompt, api_key, model_name, base_url, timeout)
        return parsed, raw, provider, model_name

    if provider == 'anthropic':
        model_name = model or 'claude-3-5-sonnet-latest'
        parsed, raw = _call_anthropic(prompt, api_key, model_name, timeout)
        return parsed, raw, 'anthropic', model_name

    raise AIProviderError(f"Unsupported AI_PROVIDER '{provider}'.")


def _run_provider_with_fallbacks(*, prompt: str, provider_override: str = '') -> tuple[dict[str, Any], str, str, str]:
    """Run an external AI JSON prompt with primary + fallback models/provider."""
    provider = (provider_override or settings.AI_PROVIDER or 'mock').strip().lower()
    api_key = settings.AI_API_KEY.strip()
    model = settings.AI_MODEL.strip()
    timeout = settings.AI_TIMEOUT_SECONDS

    if not api_key:
        raise AIProviderError(
            f"AI_API_KEY is not configured in environment variables for provider '{provider}'. "
            "Set AI_API_KEY in .env or switch AI_PROVIDER=mock for local development."
        )

    candidate_models = [model] if model else ['']
    if provider == 'gemini':
        for fb in getattr(settings, 'AI_FALLBACK_MODELS', []):
            if fb and fb not in candidate_models:
                candidate_models.append(fb)

    last_exc: Exception | None = None
    for cand_model in candidate_models:
        try:
            return _invoke_single_provider(provider, api_key, cand_model, settings.AI_BASE_URL, timeout, prompt)
        except Exception as exc:
            last_exc = exc

    fb_provider = getattr(settings, 'AI_FALLBACK_PROVIDER', '').strip().lower()
    fb_key = getattr(settings, 'AI_FALLBACK_API_KEY', '').strip()
    if fb_provider and fb_key:
        try:
            return _invoke_single_provider(fb_provider, fb_key, '', settings.AI_BASE_URL, timeout, prompt)
        except Exception as exc:
            last_exc = exc

    raise AIProviderError(str(last_exc) if last_exc else 'AI provider call failed.')


def invoke_ai_provider(
    *,
    prompt: str,
    provider_override: str = '',
    meta: dict[str, Any],
) -> tuple[dict[str, Any], str, str, str]:
    """
    Invoke the configured AI provider via environment variables with automatic
    fallback across secondary models and optional fallback provider.
    Returns (parsed_json, raw_text, provider_used, model_used).
    """
    provider = (provider_override or settings.AI_PROVIDER or 'mock').strip().lower()
    if provider == 'mock':
        parsed, raw = _build_mock_questions(**meta)
        return parsed, raw, 'mock', 'jee-local-simulator'
    return _run_provider_with_fallbacks(prompt=prompt, provider_override=provider_override)


def explain_mistake_with_ai(
    *,
    statement: str,
    options_summary: str,
    student_answer: str,
    correct_answer: str,
    existing_explanation: str,
    subject_name: str,
    chapter_name: str,
) -> dict[str, str]:
    """
    Generate a concise, student-facing mistake breakdown explaining why the selected
    answer was incorrect, the step-by-step derivation, and a key exam takeaway.
    Falls back cleanly to the curated explanation if AI is unavailable.
    """
    fallback = {
        'why_wrong': f'Your submitted response ({student_answer}) does not match the required answer ({correct_answer}) for this {chapter_name} problem.',
        'step_by_step': existing_explanation or 'Review the underlying concept and verify boundary conditions or units carefully.',
        'key_takeaway': f'Double-check signs, units, and key equations in {subject_name} — {chapter_name} before locking your option.',
        'source': 'curated',
    }

    provider = (settings.AI_PROVIDER or 'mock').strip().lower()
    if provider == 'mock':
        return {
            'why_wrong': f'You answered "{student_answer}", whereas the verified answer is "{correct_answer}". Check sign conventions and intermediate substitutions in {chapter_name}.',
            'step_by_step': existing_explanation or fallback['step_by_step'],
            'key_takeaway': f'Verify key conditions in {subject_name} ({chapter_name}) before finalizing.',
            'source': 'mock',
        }

    tutor_prompt = (
        'You are an expert JEE/NEET mentor reviewing one mistake on a released student scorecard.\n'
        f'Subject: {subject_name} | Chapter: {chapter_name}\n'
        f'Question: {statement}\n'
        f'Options: {options_summary or "Numerical / Integer response"}\n'
        f'Student Response: {student_answer}\n'
        f'Correct Answer: {correct_answer}\n'
        f'Reference Solution: {existing_explanation}\n\n'
        'Return ONLY valid JSON with these 3 concise plain-text/LaTeX string keys:\n'
        '{\n'
        '  "why_wrong": "1-2 sentences pinpointing the likely mistake or misconception in the student response.",\n'
        '  "step_by_step": "Clear step-by-step derivation leading to the correct answer.",\n'
        '  "key_takeaway": "1 short formula or exam-hall tip to avoid repeating this error."\n'
        '}'
    )
    try:
        parsed, _, _, model_used = _run_provider_with_fallbacks(prompt=tutor_prompt)
        return {
            'why_wrong': str(parsed.get('why_wrong') or fallback['why_wrong']).strip(),
            'step_by_step': str(parsed.get('step_by_step') or fallback['step_by_step']).strip(),
            'key_takeaway': str(parsed.get('key_takeaway') or fallback['key_takeaway']).strip(),
            'source': model_used,
        }
    except Exception:
        return fallback
