/**
 * Global UI Interactions:
 * - Light/Dark Theme Switching (localStorage persisted)
 * - KPI count-up
 * - Submit button loading states
 * - Toast auto-dismiss
 * - Live CSRF cookie sync across multi-tab & bfcache pages
 */
(function () {
    const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const THEME_KEY = 'aarambh_theme';

    // 1. Theme Switcher (syncs with head pre-boot script)
    function applyTheme(theme, persist) {
        const next = theme === 'dark' ? 'dark' : 'light';
        document.documentElement.setAttribute('data-theme', next);
        document.documentElement.classList.toggle('dark', next === 'dark');
        if (persist) {
            try {
                localStorage.setItem(THEME_KEY, next);
            } catch (e) {}
        }
        document.querySelectorAll('[data-theme-toggle]').forEach((btn) => {
            btn.setAttribute('aria-pressed', next === 'dark' ? 'true' : 'false');
            btn.setAttribute('aria-checked', next === 'dark' ? 'true' : 'false');
            const sun = btn.querySelector('[data-theme-icon="sun"]');
            const moon = btn.querySelector('[data-theme-icon="moon"]');
            const label = btn.querySelector('[data-theme-label]');
            if (sun && moon) {
                sun.classList.toggle('hidden', next !== 'dark');
                moon.classList.toggle('hidden', next === 'dark');
            }
            if (label) {
                label.textContent = next === 'dark' ? 'Dark' : 'Light';
            }
        });
        document.querySelectorAll('[data-theme-choice]').forEach((radio) => {
            radio.checked = radio.value === next;
        });
        window.dispatchEvent(new CustomEvent('aarambh:themechange', { detail: { theme: next } }));
    }

    const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
    applyTheme(currentTheme, false);

    document.addEventListener('click', (e) => {
        const toggle = e.target.closest('[data-theme-toggle]');
        if (!toggle) return;
        const curr = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
        applyTheme(curr === 'dark' ? 'light' : 'dark', true);
    });

    document.addEventListener('change', (e) => {
        const choice = e.target.closest('[data-theme-choice]');
        if (!choice) return;
        applyTheme(choice.value, true);
    });

    // 2. Smooth KPI number count-up
    document.querySelectorAll('[data-countup]').forEach((el) => {
        const raw = el.getAttribute('data-countup') || el.textContent.trim();
        const suffix = el.getAttribute('data-suffix') || '';
        const target = parseFloat(raw);
        if (isNaN(target) || prefersReduced || target === 0) return;

        const isDecimal = raw.includes('.');
        const decimals = isDecimal ? (raw.split('.')[1]?.length || 1) : 0;
        const duration = 420;
        const start = performance.now();

        function tick(now) {
            const elapsed = Math.min((now - start) / duration, 1);
            const eased = 1 - Math.pow(1 - elapsed, 3);
            const val = target * eased;
            el.textContent = (isDecimal ? val.toFixed(decimals) : Math.round(val)) + suffix;
            if (elapsed < 1) {
                requestAnimationFrame(tick);
            } else {
                el.textContent = (isDecimal ? target.toFixed(decimals) : String(target)) + suffix;
            }
        }
        requestAnimationFrame(tick);
    });

    // 3. Non-blocking submit loading state for long-running actions
    document.querySelectorAll('form').forEach((form) => {
        form.addEventListener('submit', (e) => {
            const btn = e.submitter || form.querySelector('button[data-loading-text]');
            const loadingText = btn?.getAttribute('data-loading-text');
            if (!btn || !loadingText) return;
            setTimeout(() => {
                btn.disabled = true;
                btn.classList.add('opacity-70', 'cursor-wait');
                btn.textContent = loadingText;
            }, 0);
        });
    });

    // 4. Dismissible toast notifications with subtle auto-fade
    document.querySelectorAll('[data-toast-item]').forEach((toast) => {
        const closeBtn = toast.querySelector('[data-toast-close]');
        const dismiss = () => {
            toast.style.transition = 'opacity 0.2s ease, transform 0.2s ease';
            toast.style.opacity = '0';
            toast.style.transform = 'translateY(-4px)';
            setTimeout(() => toast.remove(), 220);
        };
        closeBtn?.addEventListener('click', dismiss);
        if (toast.getAttribute('data-toast-auto') === 'true') {
            setTimeout(dismiss, 6000);
        }
    });

    // 5. Sync CSRF hidden inputs & meta tag with the latest csrftoken cookie
    function getCsrfCookie() {
        const prefix = 'csrftoken=';
        for (const part of document.cookie.split(';')) {
            const item = part.trim();
            if (item.startsWith(prefix)) {
                return decodeURIComponent(item.slice(prefix.length));
            }
        }
        return '';
    }

    function syncCsrfTokens() {
        const token = getCsrfCookie();
        if (!token) return;
        const meta = document.querySelector('meta[name="csrf-token"]');
        if (meta) meta.setAttribute('content', token);
        document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach((input) => {
            input.value = token;
        });
    }

    syncCsrfTokens();
    window.addEventListener('pageshow', syncCsrfTokens);
    window.addEventListener('focus', syncCsrfTokens);
    document.addEventListener('submit', syncCsrfTokens, true);
})();
