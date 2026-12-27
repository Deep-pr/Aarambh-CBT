/**
 * NTA-Inspired Computer-Based Testing (CBT) Examination Engine
 * Strictly handles UI presentation, timer countdown, auto-save, palette state,
 * and server-synced submission. Contains zero answer keys or scoring logic.
 */
(function () {
    const payloadEl = document.getElementById('exam-payload-data');
    if (!payloadEl) return;

    const examData = JSON.parse(payloadEl.textContent);
    const questions = examData.questions || [];
    const sections = examData.sections || [];
    const attemptId = examData.attempt_id;

    let currentIndex = Math.max(
        0,
        questions.findIndex((q) => q.question_number === examData.current_question_number)
    );
    if (currentIndex === -1) currentIndex = 0;

    let remainingSeconds = Number(examData.remaining_seconds || 0);
    let questionEnteredAt = Date.now();
    let isSubmitting = false;
    let examFinished = false;

    function getCsrfToken() {
        const prefix = 'csrftoken=';
        for (const part of document.cookie.split(';')) {
            const item = part.trim();
            if (item.startsWith(prefix)) {
                return decodeURIComponent(item.slice(prefix.length));
            }
        }
        return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
    }

    // DOM References
    const timerEl = document.getElementById('cbt-timer');
    const subjectTabsEl = document.getElementById('cbt-subject-tabs');
    const sectionTabsEl = document.getElementById('cbt-section-tabs');
    const qHeaderNumberEl = document.getElementById('cbt-q-number');
    const qHeaderMetaEl = document.getElementById('cbt-q-meta');
    const qPassageEl = document.getElementById('cbt-passage-box');
    const qStatementEl = document.getElementById('cbt-q-statement');
    const qSvgEl = document.getElementById('cbt-q-svg');
    const qImageEl = document.getElementById('cbt-q-image');
    const qMatchEl = document.getElementById('cbt-match-table');
    const qOptionsEl = document.getElementById('cbt-options-container');
    const paletteGridEl = document.getElementById('cbt-palette-grid');
    const saveIndicatorEl = document.getElementById('cbt-save-indicator');
    const proctorWarningEl = document.getElementById('cbt-proctor-warning');

    const btnPrev = document.getElementById('btn-prev');
    const btnClear = document.getElementById('btn-clear');
    const btnMarkReview = document.getElementById('btn-mark-review');
    const btnSaveNext = document.getElementById('btn-save-next');
    const btnOpenSubmit = document.getElementById('btn-open-submit');
    const btnFullscreen = document.getElementById('btn-fullscreen');
    const btnTools = document.getElementById('btn-tools');
    const btnCloseTools = document.getElementById('btn-close-tools');
    const toolsDrawer = document.getElementById('cbt-tools-drawer');
    const calcDisplay = document.getElementById('calc-display');

    const submitModal = document.getElementById('submit-modal');
    const submitSummaryEl = document.getElementById('submit-summary-stats');
    const btnCancelSubmit = document.getElementById('btn-cancel-submit');
    const btnConfirmSubmit = document.getElementById('btn-confirm-submit');

    function formatTime(secs) {
        const s = Math.max(0, Math.floor(secs));
        const hrs = Math.floor(s / 3600);
        const mins = Math.floor((s % 3600) / 60);
        const rem = s % 60;
        return [hrs, mins, rem].map((v) => String(v).padStart(2, '0')).join(':');
    }

    function updateTimerDisplay() {
        if (!timerEl) return;
        timerEl.textContent = formatTime(remainingSeconds);
        if (remainingSeconds <= 300) {
            timerEl.classList.add('text-red-300');
            timerEl.parentElement?.classList.add('timer-urgent', 'border-red-400');
        }
    }

    function setSaveStatus(text, isError) {
        if (!saveIndicatorEl) return;
        saveIndicatorEl.textContent = text;
        saveIndicatorEl.className = isError
            ? 'text-xs font-medium text-red-600'
            : 'text-xs font-medium text-emerald-700';
    }

    function computeTimeDelta() {
        const now = Date.now();
        const delta = Math.round((now - questionEnteredAt) / 1000);
        questionEnteredAt = now;
        return Math.max(0, delta);
    }

    async function persistResponse(question, options) {
        const url = `/exam/attempt/${attemptId}/save/`;
        setSaveStatus('Saving...', false);
        try {
            const resp = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({
                    exam_question_id: question.exam_question_id,
                    selected_options: options.selected_options ?? question.response.selected_options,
                    numerical_answer: options.numerical_answer ?? question.response.numerical_answer,
                    is_marked_for_review: options.is_marked_for_review ?? question.response.is_marked_for_review,
                    time_spent_delta: computeTimeDelta(),
                    visit_only: Boolean(options.visit_only),
                    clear_response: Boolean(options.clear_response),
                    current_question_number: question.question_number,
                }),
            });
            if (!resp.ok) {
                throw new Error(`HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (data.expired && data.redirect_url) {
                examFinished = true;
                window.location.href = data.redirect_url;
                return;
            }
            if (data.palette_status) {
                question.response.palette_status = data.palette_status;
            }
            if (typeof data.remaining_seconds === 'number') {
                remainingSeconds = data.remaining_seconds;
            }
            setSaveStatus('Saved to server', false);
            renderPalette();
        } catch (err) {
            setSaveStatus('Network retry pending', true);
        }
    }

    function getDraftResponseFromDOM(q) {
        if (q.question_type === 'NUMERICAL' || q.question_type === 'INTEGER') {
            const input = document.getElementById('cbt-numerical-input');
            return {
                selected_options: [],
                numerical_answer: input ? input.value.trim() : '',
            };
        }
        const checked = Array.from(document.querySelectorAll('input[name="cbt-option"]:checked')).map((el) => el.value);
        return {
            selected_options: checked,
            numerical_answer: '',
        };
    }

    function renderSubjectTabs() {
        if (!subjectTabsEl) return;
        const currentQ = questions[currentIndex];
        const uniqueSubjects = [];
        const seen = new Set();
        sections.forEach((sec) => {
            if (!seen.has(sec.subject_id)) {
                seen.add(sec.subject_id);
                uniqueSubjects.push(sec);
            }
        });

        subjectTabsEl.innerHTML = '';
        uniqueSubjects.forEach((sec) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            const isActive = currentQ && currentQ.subject_id === sec.subject_id;
            btn.className = isActive
                ? 'px-3 py-1.5 rounded text-xs font-semibold bg-white text-slate-900 shadow-sm'
                : 'px-3 py-1.5 rounded text-xs font-medium text-slate-200 hover:bg-white/10';
            btn.textContent = sec.subject_name;
            btn.addEventListener('click', () => {
                const targetIdx = questions.findIndex((q) => q.subject_id === sec.subject_id);
                if (targetIdx !== -1) navigateTo(targetIdx);
            });
            subjectTabsEl.appendChild(btn);
        });
    }

    function renderSectionTabs() {
        if (!sectionTabsEl) return;
        const currentQ = questions[currentIndex];
        sectionTabsEl.innerHTML = '';

        if (!sections.length) {
            sectionTabsEl.classList.add('hidden');
            return;
        }
        sectionTabsEl.classList.remove('hidden');

        const label = document.createElement('span');
        label.className = 'text-[11px] font-bold uppercase tracking-wider text-slate-500 shrink-0 mr-1';
        label.textContent = 'Sections:';
        sectionTabsEl.appendChild(label);

        sections.forEach((sec) => {
            const firstIdx = questions.findIndex((q) => q.section_id === sec.id);
            const qCount = questions.filter((q) => q.section_id === sec.id).length;
            const isActive = currentQ && currentQ.section_id === sec.id;
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = isActive
                ? 'px-3 py-1 rounded-md text-xs font-semibold bg-navy-900 text-white shadow-sm shrink-0 transition-colors'
                : 'px-3 py-1 rounded-md text-xs font-medium bg-white border border-slate-300 text-slate-700 hover:bg-slate-50 shrink-0 transition-colors';
            btn.textContent = `${sec.name} (${qCount})`;
            btn.disabled = firstIdx === -1;
            btn.addEventListener('click', () => {
                if (firstIdx !== -1) navigateTo(firstIdx);
            });
            sectionTabsEl.appendChild(btn);
        });
    }

    function renderPalette() {
        if (!paletteGridEl) return;
        paletteGridEl.innerHTML = '';

        const counts = {
            NOT_VISITED: 0,
            NOT_ANSWERED: 0,
            ANSWERED: 0,
            MARKED_FOR_REVIEW: 0,
            ANSWERED_AND_MARKED: 0,
        };

        questions.forEach((q) => {
            const st = q.response.palette_status || 'NOT_VISITED';
            if (counts[st] !== undefined) counts[st] += 1;
        });

        const groupedSections = sections.length ? sections : [{ id: null, name: 'All Questions' }];
        groupedSections.forEach((sec) => {
            const secQuestions = sec.id === null
                ? questions.map((q, idx) => ({ q, idx }))
                : questions
                    .map((q, idx) => ({ q, idx }))
                    .filter((item) => item.q.section_id === sec.id);

            if (!secQuestions.length) return;

            const block = document.createElement('div');
            if (groupedSections.length > 1) {
                const hdr = document.createElement('div');
                hdr.className = 'text-[11px] font-bold text-slate-600 mb-1.5 flex items-center justify-between';
                hdr.innerHTML = `<span>${escapeHtml(sec.name)}</span><span class="text-slate-400 font-normal">${secQuestions.length} Qs</span>`;
                block.appendChild(hdr);
            }

            const grid = document.createElement('div');
            grid.className = 'grid grid-cols-5 sm:grid-cols-6 lg:grid-cols-5 gap-2';
            secQuestions.forEach(({ q, idx }) => {
                const st = q.response.palette_status || 'NOT_VISITED';
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = `palette-btn status-${st} ${idx === currentIndex ? 'is-current' : ''}`;
                btn.textContent = String(q.question_number);
                btn.title = `Q${q.question_number} (${q.section_name || q.subject_name})`;
                btn.addEventListener('click', () => navigateTo(idx));
                grid.appendChild(btn);
            });
            block.appendChild(grid);
            paletteGridEl.appendChild(block);
        });

        Object.entries(counts).forEach(([status, count]) => {
            const badge = document.getElementById(`count-${status}`);
            if (badge) badge.textContent = String(count);
        });
    }

    function renderQuestion() {
        const q = questions[currentIndex];
        if (!q) return;

        renderSubjectTabs();
        renderSectionTabs();
        qHeaderNumberEl.textContent = `Question ${q.question_number} of ${questions.length}`;
        qHeaderMetaEl.textContent = `${q.subject_name} • ${q.section_name} • ${q.question_type_display} (+${q.positive_marks} / -${q.negative_marks})`;

        // Passage / Comprehension
        if (q.comprehension_passage) {
            qPassageEl.classList.remove('hidden');
            qPassageEl.innerHTML = `<div class="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-1">Passage / Paragraph</div><div class="text-sm text-slate-800 whitespace-pre-line leading-relaxed">${escapeHtml(q.comprehension_passage)}</div>`;
        } else {
            qPassageEl.classList.add('hidden');
            qPassageEl.innerHTML = '';
        }

        // Statement
        qStatementEl.innerHTML = escapeHtml(q.statement).replace(/\n/g, '<br>');

        // Optional Sanitized Inline Diagram SVG
        if (qSvgEl) {
            if (q.diagram_svg && q.diagram_svg.trim().startsWith('<svg')) {
                qSvgEl.innerHTML = q.diagram_svg;
                qSvgEl.classList.remove('hidden');
            } else {
                qSvgEl.classList.add('hidden');
                qSvgEl.innerHTML = '';
            }
        }

        // Optional Image
        if (q.image_url) {
            qImageEl.src = q.image_url;
            qImageEl.classList.remove('hidden');
        } else {
            qImageEl.classList.add('hidden');
            qImageEl.src = '';
        }

        // Match the Following Table
        if (q.question_type === 'MATCH' && q.match_columns && q.match_columns.column_a) {
            const colA = q.match_columns.column_a || [];
            const colB = q.match_columns.column_b || [];
            const maxLen = Math.max(colA.length, colB.length);
            let rowsHtml = '';
            for (let i = 0; i < maxLen; i++) {
                rowsHtml += `<tr class="border-t border-slate-200"><td class="px-3 py-2 text-sm">${escapeHtml(colA[i] || '')}</td><td class="px-3 py-2 text-sm">${escapeHtml(colB[i] || '')}</td></tr>`;
            }
            qMatchEl.classList.remove('hidden');
            qMatchEl.innerHTML = `
                <table class="w-full border border-slate-200 rounded-lg overflow-hidden bg-slate-50">
                    <thead class="bg-slate-100 text-xs font-semibold text-slate-600 uppercase">
                        <tr><th class="px-3 py-2 text-left">Column I</th><th class="px-3 py-2 text-left">Column II</th></tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            `;
        } else {
            qMatchEl.classList.add('hidden');
            qMatchEl.innerHTML = '';
        }

        // Options or Numerical Input
        qOptionsEl.innerHTML = '';
        if (q.question_type === 'NUMERICAL' || q.question_type === 'INTEGER') {
            const placeholder = q.question_type === 'INTEGER' ? 'Enter integer value (e.g. 4)' : 'Enter numerical value (e.g. 12.50)';
            qOptionsEl.innerHTML = `
                <div class="max-w-sm">
                    <label for="cbt-numerical-input" class="block text-xs font-semibold uppercase tracking-wide text-slate-600 mb-2">
                        Your ${q.question_type === 'INTEGER' ? 'Integer' : 'Numerical'} Answer
                    </label>
                    <input id="cbt-numerical-input" type="text" inputmode="decimal" autocomplete="off"
                        value="${escapeAttr(q.response.numerical_answer || '')}"
                        placeholder="${placeholder}"
                        class="platform-input text-base font-mono py-2.5 px-3.5 border-slate-300" />
                </div>
            `;
            const numInput = document.getElementById('cbt-numerical-input');
            let debounceTimer = null;
            numInput.addEventListener('input', () => {
                q.response.numerical_answer = numInput.value.trim();
                clearTimeout(debounceTimer);
                debounceTimer = setTimeout(() => {
                    persistResponse(q, {
                        numerical_answer: q.response.numerical_answer,
                        is_marked_for_review: q.response.is_marked_for_review,
                    });
                }, 450);
            });
        } else {
            const isMulti = q.question_type === 'MULTI_MCQ';
            const inputType = isMulti ? 'checkbox' : 'radio';
            const selectedSet = new Set(q.response.selected_options || []);

            if (isMulti) {
                const hint = document.createElement('p');
                hint.className = 'text-xs font-medium text-blue-800 bg-blue-50 border border-blue-200 rounded px-3 py-1.5 mb-3';
                hint.textContent = 'Multiple Correct Question: Select one or more correct options.';
                qOptionsEl.appendChild(hint);
            }

            q.options.forEach((opt) => {
                const isChecked = selectedSet.has(opt.label);
                const labelEl = document.createElement('label');
                labelEl.className = `flex items-center gap-3.5 p-3.5 rounded-xl border cursor-pointer transition-all ${
                    isChecked ? 'border-blue-700 bg-blue-50/70 ring-1 ring-blue-600/20' : 'border-slate-200 hover:border-slate-300 hover:bg-slate-50/80'
                }`;
                labelEl.innerHTML = `
                    <input type="${inputType}" name="cbt-option" value="${escapeAttr(opt.label)}" ${isChecked ? 'checked' : ''}
                        class="h-4 w-4 shrink-0 text-blue-800 focus:ring-blue-700 border-slate-300" />
                    <span class="w-7 h-7 rounded-lg border text-xs font-bold flex items-center justify-center shrink-0 ${
                        isChecked ? 'bg-blue-700 text-white border-blue-700' : 'bg-slate-100 text-navy-900 border-slate-200'
                    }">${escapeHtml(opt.label)}</span>
                    <div class="text-sm sm:text-[15px] text-slate-900 leading-relaxed flex-1 min-w-0 overflow-x-auto py-0.5">
                        <span>${escapeHtml(opt.text)}</span>
                    </div>
                `;
                const input = labelEl.querySelector('input');
                input.addEventListener('change', () => {
                    const draft = getDraftResponseFromDOM(q);
                    q.response.selected_options = draft.selected_options;
                    // Auto-save selection immediately
                    persistResponse(q, {
                        selected_options: draft.selected_options,
                        is_marked_for_review: q.response.is_marked_for_review,
                    });
                    // Update border & badge highlight
                    qOptionsEl.querySelectorAll('label').forEach((lbl) => {
                        const cb = lbl.querySelector('input');
                        const badge = lbl.querySelector('span');
                        lbl.className = `flex items-center gap-3.5 p-3.5 rounded-xl border cursor-pointer transition-all ${
                            cb.checked ? 'border-blue-700 bg-blue-50/70 ring-1 ring-blue-600/20' : 'border-slate-200 hover:border-slate-300 hover:bg-slate-50/80'
                        }`;
                        if (badge) {
                            badge.className = `w-7 h-7 rounded-lg border text-xs font-bold flex items-center justify-center shrink-0 ${
                                cb.checked ? 'bg-blue-700 text-white border-blue-700' : 'bg-slate-100 text-navy-900 border-slate-200'
                            }`;
                        }
                    });
                });
                qOptionsEl.appendChild(labelEl);
            });
        }

        btnPrev.disabled = currentIndex === 0;
        btnPrev.classList.toggle('opacity-50', currentIndex === 0);

        if (q.response.palette_status === 'NOT_VISITED') {
            q.response.palette_status = 'NOT_ANSWERED';
            persistResponse(q, { visit_only: true });
        }

        renderPalette();
        if (window.MathJax && window.MathJax.typesetPromise) {
            window.MathJax.typesetPromise([qPassageEl, qStatementEl, qMatchEl, qOptionsEl]).catch(() => {});
        }
    }

    async function navigateTo(targetIdx) {
        if (targetIdx < 0 || targetIdx >= questions.length) return;
        currentIndex = targetIdx;
        questionEnteredAt = Date.now();
        renderQuestion();
    }

    function escapeHtml(str) {
        return String(str || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    function escapeAttr(str) {
        return escapeHtml(str).replace(/"/g, '&quot;');
    }

    // Button handlers
    btnPrev?.addEventListener('click', () => {
        if (currentIndex > 0) navigateTo(currentIndex - 1);
    });

    btnSaveNext?.addEventListener('click', async () => {
        const q = questions[currentIndex];
        const draft = getDraftResponseFromDOM(q);
        q.response.selected_options = draft.selected_options;
        q.response.numerical_answer = draft.numerical_answer;
        q.response.is_marked_for_review = false;
        await persistResponse(q, {
            selected_options: draft.selected_options,
            numerical_answer: draft.numerical_answer,
            is_marked_for_review: false,
        });
        if (currentIndex < questions.length - 1) {
            navigateTo(currentIndex + 1);
        }
    });

    btnMarkReview?.addEventListener('click', async () => {
        const q = questions[currentIndex];
        const draft = getDraftResponseFromDOM(q);
        q.response.selected_options = draft.selected_options;
        q.response.numerical_answer = draft.numerical_answer;
        q.response.is_marked_for_review = true;
        await persistResponse(q, {
            selected_options: draft.selected_options,
            numerical_answer: draft.numerical_answer,
            is_marked_for_review: true,
        });
        if (currentIndex < questions.length - 1) {
            navigateTo(currentIndex + 1);
        }
    });

    btnClear?.addEventListener('click', async () => {
        const q = questions[currentIndex];
        q.response.selected_options = [];
        q.response.numerical_answer = '';
        q.response.is_marked_for_review = false;
        await persistResponse(q, { clear_response: true });
        renderQuestion();
    });

    btnFullscreen?.addEventListener('click', () => {
        if (!document.fullscreenElement) {
            document.documentElement.requestFullscreen?.().catch(() => {});
        } else {
            document.exitFullscreen?.().catch(() => {});
        }
    });

    btnOpenSubmit?.addEventListener('click', () => {
        const summary = {
            answered: 0,
            answeredMarked: 0,
            marked: 0,
            notAnswered: 0,
            notVisited: 0,
        };
        questions.forEach((q) => {
            const st = q.response.palette_status;
            if (st === 'ANSWERED') summary.answered++;
            else if (st === 'ANSWERED_AND_MARKED') summary.answeredMarked++;
            else if (st === 'MARKED_FOR_REVIEW') summary.marked++;
            else if (st === 'NOT_ANSWERED') summary.notAnswered++;
            else summary.notVisited++;
        });
        submitSummaryEl.innerHTML = `
            <div class="grid grid-cols-2 gap-2 text-xs">
                <div class="p-2 rounded bg-emerald-50 text-emerald-800">Answered: <strong>${summary.answered}</strong></div>
                <div class="p-2 rounded bg-purple-50 text-purple-800">Answered & Marked: <strong>${summary.answeredMarked}</strong></div>
                <div class="p-2 rounded bg-violet-50 text-violet-800">Marked for Review: <strong>${summary.marked}</strong></div>
                <div class="p-2 rounded bg-red-50 text-red-800">Not Answered: <strong>${summary.notAnswered}</strong></div>
                <div class="p-2 rounded bg-slate-100 text-slate-700 col-span-2">Not Visited: <strong>${summary.notVisited}</strong></div>
            </div>
        `;
        submitModal.classList.remove('hidden');
    });

    btnCancelSubmit?.addEventListener('click', () => {
        submitModal.classList.add('hidden');
    });

    async function submitExam(auto) {
        if (isSubmitting) return;
        isSubmitting = true;
        examFinished = true;
        try {
            const resp = await fetch(`/exam/attempt/${attemptId}/submit/`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({ auto: Boolean(auto) }),
            });
            if (!resp.ok) {
                throw new Error(`HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (data.redirect_url) {
                window.location.href = data.redirect_url;
                return;
            }
        } catch (err) {
            isSubmitting = false;
            examFinished = false;
            alert('Submission encountered a network error. Please try again.');
        }
    }

    btnConfirmSubmit?.addEventListener('click', () => submitExam(false));

    // Countdown timer + periodic server clock sync
    updateTimerDisplay();
    setInterval(() => {
        if (examFinished) return;
        if (remainingSeconds > 0) {
            remainingSeconds -= 1;
            updateTimerDisplay();
        }
        if (remainingSeconds <= 0) {
            submitExam(true);
        }
    }, 1000);

    setInterval(async () => {
        if (examFinished) return;
        try {
            const resp = await fetch(`/exam/attempt/${attemptId}/timer/`);
            const data = await resp.json();
            if (data.expired && data.redirect_url) {
                examFinished = true;
                window.location.href = data.redirect_url;
                return;
            }
            if (typeof data.remaining_seconds === 'number') {
                remainingSeconds = data.remaining_seconds;
                updateTimerDisplay();
            }
        } catch (e) {}
    }, 30000);

    // Prevent accidental page refresh / exit during active test
    window.addEventListener('beforeunload', (e) => {
        if (!examFinished) {
            e.preventDefault();
            e.returnValue = '';
        }
    });

    // Safe Scientific Calculator (recursive-descent parser, zero eval)
    function evaluateCalcExpression(rawExpr) {
        const expr = String(rawExpr || '').trim();
        if (!expr) return '';
        const tokens = [];
        let i = 0;
        while (i < expr.length) {
            const ch = expr[i];
            if (/\s/.test(ch)) {
                i++;
                continue;
            }
            if (/[0-9.]/.test(ch)) {
                let num = '';
                while (i < expr.length && /[0-9.]/.test(expr[i])) {
                    num += expr[i++];
                }
                const val = Number(num);
                if (!Number.isFinite(val)) throw new Error('Invalid number');
                tokens.push({ type: 'num', value: val });
                continue;
            }
            if (/[a-zA-Z]/.test(ch)) {
                let id = '';
                while (i < expr.length && /[a-zA-Z]/.test(expr[i])) {
                    id += expr[i++];
                }
                if (id === 'pi') tokens.push({ type: 'num', value: Math.PI });
                else if (id === 'e') tokens.push({ type: 'num', value: Math.E });
                else if (['sin', 'cos', 'tan', 'log', 'ln', 'sqrt'].includes(id)) {
                    tokens.push({ type: 'fn', value: id });
                } else {
                    throw new Error('Unknown symbol');
                }
                continue;
            }
            if ('+-*/^()'.includes(ch)) {
                tokens.push({ type: 'op', value: ch });
                i++;
                continue;
            }
            throw new Error('Invalid character');
        }

        let pos = 0;
        function peek() {
            return tokens[pos];
        }
        function consume() {
            return tokens[pos++];
        }
        function parseExpr() {
            let left = parseTerm();
            while (peek() && peek().type === 'op' && (peek().value === '+' || peek().value === '-')) {
                const op = consume().value;
                const right = parseTerm();
                left = op === '+' ? left + right : left - right;
            }
            return left;
        }
        function parseTerm() {
            let left = parsePower();
            while (peek() && peek().type === 'op' && (peek().value === '*' || peek().value === '/')) {
                const op = consume().value;
                const right = parsePower();
                if (op === '/' && right === 0) throw new Error('Div0');
                left = op === '*' ? left * right : left / right;
            }
            return left;
        }
        function parsePower() {
            const base = parseUnary();
            if (peek() && peek().type === 'op' && peek().value === '^') {
                consume();
                const exp = parsePower();
                return Math.pow(base, exp);
            }
            return base;
        }
        function parseUnary() {
            if (peek() && peek().type === 'op' && (peek().value === '+' || peek().value === '-')) {
                const op = consume().value;
                const v = parseUnary();
                return op === '-' ? -v : v;
            }
            return parsePrimary();
        }
        function parsePrimary() {
            const tok = peek();
            if (!tok) throw new Error('Unexpected end');
            if (tok.type === 'num') {
                consume();
                return tok.value;
            }
            if (tok.type === 'fn') {
                const fn = consume().value;
                if (!peek() || peek().type !== 'op' || peek().value !== '(') {
                    throw new Error('Expected (');
                }
                consume();
                const arg = parseExpr();
                if (!peek() || peek().type !== 'op' || peek().value !== ')') {
                    throw new Error('Expected )');
                }
                consume();
                if (fn === 'sin') return Math.sin((arg * Math.PI) / 180);
                if (fn === 'cos') return Math.cos((arg * Math.PI) / 180);
                if (fn === 'tan') return Math.tan((arg * Math.PI) / 180);
                if (fn === 'log') return Math.log10(arg);
                if (fn === 'ln') return Math.log(arg);
                if (fn === 'sqrt') return Math.sqrt(arg);
            }
            if (tok.type === 'op' && tok.value === '(') {
                consume();
                const val = parseExpr();
                if (!peek() || peek().type !== 'op' || peek().value !== ')') {
                    throw new Error('Expected )');
                }
                consume();
                return val;
            }
            throw new Error('Syntax error');
        }
        const result = parseExpr();
        if (pos !== tokens.length || !Number.isFinite(result)) {
            throw new Error('Error');
        }
        return Number(result.toPrecision(10)).toString();
    }

    if (toolsDrawer && btnTools) {
        btnTools.addEventListener('click', () => toolsDrawer.classList.toggle('hidden'));
        btnCloseTools?.addEventListener('click', () => toolsDrawer.classList.add('hidden'));
        document.getElementById('btn-jump-palette')?.addEventListener('click', () => {
            document.getElementById('cbt-palette-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        });
        toolsDrawer.querySelectorAll('.calc-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                if (!calcDisplay) return;
                const action = btn.getAttribute('data-calc');
                if (action === 'C' || action === 'CLR') {
                    calcDisplay.value = '0';
                } else if (action === 'BACK') {
                    calcDisplay.value = calcDisplay.value.slice(0, -1) || '0';
                } else if (action === '=') {
                    try {
                        calcDisplay.value = evaluateCalcExpression(calcDisplay.value);
                    } catch (e) {
                        calcDisplay.value = 'Error';
                    }
                } else {
                    if (calcDisplay.value === 'Error' || (calcDisplay.value === '0' && action !== '.')) {
                        calcDisplay.value = '';
                    }
                    calcDisplay.value += action || '';
                }
            });
        });
    }

    // Keyboard shortcuts: 1-4 option select, ArrowLeft/ArrowRight nav, m Mark for Review
    document.addEventListener('keydown', (e) => {
        if (examFinished) return;
        const activeTag = document.activeElement?.tagName;
        if (activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT') return;
        if (submitModal && !submitModal.classList.contains('hidden')) return;

        if (e.key === 'ArrowLeft') {
            if (currentIndex > 0) {
                e.preventDefault();
                navigateTo(currentIndex - 1);
            }
        } else if (e.key === 'ArrowRight') {
            if (currentIndex < questions.length - 1) {
                e.preventDefault();
                navigateTo(currentIndex + 1);
            }
        } else if (e.key === 'm' || e.key === 'M') {
            e.preventDefault();
            btnMarkReview?.click();
        } else if (['1', '2', '3', '4'].includes(e.key)) {
            const q = questions[currentIndex];
            if (!q || q.question_type === 'NUMERICAL' || q.question_type === 'INTEGER') return;
            const inputs = qOptionsEl?.querySelectorAll('input[name="cbt-option"]');
            const idx = Number(e.key) - 1;
            if (inputs && inputs[idx]) {
                e.preventDefault();
                inputs[idx].checked = q.question_type === 'MULTI_MCQ' ? !inputs[idx].checked : true;
                inputs[idx].dispatchEvent(new Event('change'));
            }
        }
    });

    // Proctoring: detect tab switches & window focus loss (debounced)
    let lastProctorAt = 0;
    async function reportProctorEvent(eventType) {
        if (examFinished) return;
        const now = Date.now();
        if (now - lastProctorAt < 2500) return;
        lastProctorAt = now;
        try {
            const resp = await fetch(`/exam/attempt/${attemptId}/proctor/`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({ event_type: eventType }),
            });
            if (!resp.ok) return;
            const data = await resp.json();
            if (proctorWarningEl && typeof data.tab_switch_count === 'number') {
                proctorWarningEl.textContent = `Proctoring alert: Tab/window switch recorded (${data.tab_switch_count}). Please stay on the examination screen.`;
                proctorWarningEl.classList.remove('hidden');
            }
        } catch (err) {}
    }

    document.addEventListener('visibilitychange', () => {
        if (document.hidden && !examFinished) {
            reportProctorEvent('TAB_SWITCH');
        }
    });
    window.addEventListener('blur', () => {
        if (!examFinished) {
            reportProctorEvent('WINDOW_BLUR');
        }
    });

    // Initial render
    renderQuestion();
})();
