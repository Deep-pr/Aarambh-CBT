# Aarambh JEE CBT — AI-Powered JEE Main & JEE Advanced Mock Test Platform

Production-grade Django examination platform simulating the NTA Computer-Based Testing (CBT) experience for JEE Main & JEE Advanced aspirants, paired with an AI-powered question generation & review workflow and a strictly isolated Administrator analytics console.

## Key Security Architecture

- **Zero Student Score Leakage:** Students can attempt full-length, subject-wise, and chapter-wise tests, use the NTA CBT interface, and view submission confirmation receipts and attempt history. Marks, accuracy percentages, ranks, answer keys, and solutions are **never** exposed in student UI templates, JavaScript variables, or API responses.
- **Server-Side Authorization & IDOR Prevention:** All administrator endpoints enforce `@admin_required` / `@admin_api_required`. Student examination attempts use UUID primary keys and strict `student=request.user` query filtering.
- **Server-Side Timer & Evaluation:** Countdown timers are anchored to server-side `expires_at` timestamps; scoring (`ExaminationResult` and `QuestionEvaluation`) is executed exclusively on the backend upon submission or auto-expiry.

## Installation & Local Setup

1. **Create and activate a Python virtual environment** (from the workspace root or project folder):

```bash
python3 -m venv .venv
source .venv/bin/activate
```

2. **Install dependencies**:

```bash
cd jee_mock_platform
pip install -r requirements.txt
```

3. **Configure environment variables**:

Copy `.env.example` to `.env` and update values as needed:

```bash
cp .env.example .env
```

- Set `AI_PROVIDER` to `gemini`, `openai`, `anthropic`, `openai_compatible`, or `mock` (local JEE-standard generator for development without an API key).
- Set `AI_API_KEY` and `AI_MODEL` in `.env` when using a live AI provider.
- Switch `DB_ENGINE=postgresql` and supply `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` when upgrading from SQLite to PostgreSQL.

4. **Apply migrations & seed initial JEE syllabus, tests, and dev accounts**:

```bash
python manage.py migrate
python manage.py seed_platform
```

5. **Run the development server**:

```bash
python manage.py runserver
```

Open `http://127.0.0.1:8000/` in your browser.

## Local Development Test Credentials

- **Administrator Console:** Username `admin_jee` | Password `Admin@JEE2026!`
- **Student Candidate Portal:** Username `student_demo` | Password `Student@JEE2026!`

## Running Automated Tests

```bash
python manage.py test -v 2
```
