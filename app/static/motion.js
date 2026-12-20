// Flagship Motion, View Transitions, Sliding Pill Glider & Live Studio Clock (v7.0)
// Distilled from award-web-craft + design-motion-principles + impeccable.
// Strictly DOM nodes (no HTML strings). Respects prefers-reduced-motion everywhere.

export const ACCENT_MOODS = [
    { id: "terracotta", label: "Amber" },
    { id: "sage", label: "Sage" },
    { id: "cobalt", label: "Cobalt" },
    { id: "plum", label: "Plum" },
];

function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function runCircularReveal(applyFn, originEl) {
    if (prefersReducedMotion() || typeof document.startViewTransition !== "function") {
        applyFn();
        return;
    }
    const rect = originEl?.getBoundingClientRect?.();
    const x = rect ? rect.left + rect.width / 2 : window.innerWidth / 2;
    const y = rect ? rect.top + rect.height / 2 : window.innerHeight / 2;
    const endRadius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
    document.documentElement.classList.add("vt-switching");
    const transition = document.startViewTransition(() => { applyFn(); });
    transition.ready.then(() => {
        document.documentElement.animate(
            { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${endRadius}px at ${x}px ${y}px)`] },
            { duration: 500, easing: "cubic-bezier(0.16, 1, 0.3, 1)", pseudoElement: "::view-transition-new(root)" },
        );
    }).catch(() => {});
    transition.finished.finally(() => { document.documentElement.classList.remove("vt-switching"); });
}

function applyStaggerIndices(container) {
    if (!container) return;
    Array.from(container.children).forEach((child, idx) => {
        child.style.setProperty("--i", String(Math.min(idx, 6)));
    });
}

function wireSpotlight(root) {
    if (!root || prefersReducedMotion()) return;
    let rafId = 0;
    let lastEvent = null;
    root.addEventListener("pointermove", (ev) => {
        lastEvent = ev;
        if (rafId) return;
        rafId = requestAnimationFrame(() => {
            rafId = 0;
            const e = lastEvent;
            if (!e) return;
            const card = e.target?.closest?.(".bento-cell, .org-section-card, .kpi-chip, .net-card, .referral-card, .topo-card");
            if (!card) return;
            const r = card.getBoundingClientRect();
            card.style.setProperty("--mx", `${((e.clientX - r.left) / Math.max(1, r.width)) * 100}%`);
            card.style.setProperty("--my", `${((e.clientY - r.top) / Math.max(1, r.height)) * 100}%`);
        });
    }, { passive: true });
}

function moveGlider(group, activeBtn) {
    if (!group || !activeBtn) return;
    let glider = group.querySelector(".pill-glider");
    if (!glider) {
        glider = document.createElement("span");
        glider.className = "pill-glider";
        glider.setAttribute("aria-hidden", "true");
        group.prepend(glider);
    }
    const gr = group.getBoundingClientRect();
    const br = activeBtn.getBoundingClientRect();
    if (!gr.width || !br.width) return;
    glider.style.transform = `translate3d(${br.left - gr.left}px, ${br.top - gr.top}px, 0)`;
    glider.style.width = `${br.width}px`;
    glider.style.height = `${br.height}px`;
    glider.classList.add("ready");
}

function syncOrgGlider() {
    const bar = document.querySelector(".org-toolbar");
    const active = bar?.querySelector("[data-org-tab].active-feat");
    if (bar && active) requestAnimationFrame(() => moveGlider(bar, active));
}

function startStudioClock() {
    const el = document.getElementById("studioClock");
    if (!el) return;
    const fmt = new Intl.DateTimeFormat("id-ID", {
        hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Jakarta",
    });
    const tick = () => { el.textContent = fmt.format(new Date()); };
    tick();
    setInterval(tick, 30_000);
}

function syncAccentSwatches(accent) {
    document.querySelectorAll("[data-accent-choice]").forEach((btn) => {
        const active = btn.dataset.accentChoice === accent;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", String(active));
    });
}

const motionMethods = {
    restoreTheme() {
        const saved = localStorage.getItem("muse_studio_theme") || "daylight";
        const accent = localStorage.getItem("muse_studio_accent") || "terracotta";
        document.documentElement.setAttribute("data-theme", saved);
        document.documentElement.setAttribute("data-accent", accent);
        syncAccentSwatches(accent);
    },

    toggleTheme(originEl = null) {
        const trigger = originEl || document.getElementById("themeToggleBtn");
        const cur = document.documentElement.getAttribute("data-theme") || "daylight";
        const next = cur === "daylight" ? "twilight" : "daylight";
        runCircularReveal(() => {
            document.documentElement.setAttribute("data-theme", next);
            localStorage.setItem("muse_studio_theme", next);
            this.renderWelcomeMascots?.();
            this.renderMascotPicker?.();
            this.refreshAvatarThemes?.();
        }, trigger);
    },

    setAccentMood(mood, originEl = null) {
        const valid = ACCENT_MOODS.some((m) => m.id === mood) ? mood : "terracotta";
        runCircularReveal(() => {
            document.documentElement.setAttribute("data-accent", valid);
            localStorage.setItem("muse_studio_accent", valid);
            syncAccentSwatches(valid);
        }, originEl);
    },

    syncOrgGlider,

    initMotionLayer() {
        wireSpotlight(document.getElementById("studioPages"));
        startStudioClock();
        document.querySelectorAll("[data-accent-choice]").forEach((btn) => {
            btn.addEventListener("click", () => this.setAccentMood(btn.dataset.accentChoice, btn));
        });
        document.getElementById("moodModeToggleBtn")?.addEventListener("click", (e) => {
            this.toggleTheme(e.currentTarget);
        });
        const orgPanel = document.getElementById("orgPanel");
        if (orgPanel && typeof MutationObserver === "function") {
            new MutationObserver(() => {
                applyStaggerIndices(orgPanel);
                syncOrgGlider();
            }).observe(orgPanel, { childList: true });
        }
        window.addEventListener("resize", () => syncOrgGlider(), { passive: true });
    },
};

export function attachMotion(AppClass) {
    Object.assign(AppClass.prototype, motionMethods);
}
