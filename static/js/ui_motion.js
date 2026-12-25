/**
 * Lightweight UI interaction helpers (loaded outside the distraction-free CBT view).
 */
(function () {
    const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // 1. Smooth KPI number count-up
    document.querySelectorAll('[data-countup]').forEach((el) => {
        const raw = el.getAttribute('data-countup') || el.textContent.trim();
        const suffix = el.getAttribute('data-suffix') || '';
        const target = parseFloat(raw);
        if (isNaN(target) || prefersReduced || target === 0) return;

        const isDecimal = raw.includes('.');
        const decimals = isDecimal ? (raw.split('.')[1]?.length || 1) : 0;
        const duration = 520;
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

    // 2. Non-blocking submit loading state for long-running actions (AI generation, sync)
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

    // 3. Dismissible toast notifications with subtle auto-fade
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
})();
