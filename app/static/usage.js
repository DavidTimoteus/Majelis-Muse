// Usage/quota panel + direct feature actions (v6.4 — visible everywhere, zero hidden-tab bugs).
// Methods run with the MuseStudioApp instance as `this`. Strictly DOM nodes (no HTML strings).

function makeQuotaBar(el, pct) {
    const track = el("div", "quota-track");
    const fill = el("div", "quota-fill");
    const safePct = Math.max(0, Math.min(100, Number(pct ?? 0)));
    fill.style.width = `${safePct}%`;
    track.append(fill);
    return track;
}

function appendWeeklyQuota(app, container, q) {
    if (!q.plan && q.weekly_used_pct === null) return;
    const reset = q.weekly_reset ? ` · reset ${q.weekly_reset}` : "";
    container.append(
        app.el("small", "", `${q.plan || "Plan"} · ${q.weekly_used_pct ?? "-"}% terpakai${reset}`),
        makeQuotaBar(app.el.bind(app), q.weekly_used_pct),
    );
}

function appendAdditionalQuota(app, container, q) {
    if (q.additional_used_pct === null && !q.additional_left) return;
    const left = q.additional_left ? ` (${q.additional_left} tersisa)` : "";
    const exp = q.additional_expiry ? ` · ${q.additional_expiry}` : "";
    container.append(
        app.el("small", "", `Tambahan · ${q.additional_used_pct ?? "-"}%${left}${exp}`),
        makeQuotaBar(app.el.bind(app), q.additional_used_pct),
    );
}

function appendQuotaDetails(app, container, a) {
    const q = a.quota;
    if (q && (q.plan || q.weekly_used_pct !== null || q.additional_left)) {
        appendWeeklyQuota(app, container, q);
        appendAdditionalQuota(app, container, q);
        if (a.quota_snapshot?.created_at) {
            container.append(app.el("small", "muted", `Snapshot resmi: ${a.quota_snapshot.created_at.slice(0, 16).replace("T", " ")}`));
        }
        return;
    }
    if (a.quota_snapshot?.report) {
        const ts = (a.quota_snapshot.created_at || "").slice(0, 16).replace("T", " ");
        container.append(app.el("small", "", `Snapshot (${ts}): ${a.quota_snapshot.report.slice(0, 220)}`));
    } else {
        container.append(app.el("small", "muted", "Belum ada snapshot kuota resmi. Klik Perbarui via Agent untuk cek."));
    }
}

async function runAvatarFeature(app, account, box) {
    try {
        await app.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
            method: "POST", body: JSON.stringify({ action: "avatar" }),
        });
        box.replaceChildren(
            app.renderFeatureBoxHeader(box, `${account.name} — Avatar`),
            app.el("p", "muted", "Permintaan terkirim. Agent memilih wajahnya sendiri, avatar berubah sesudah ia membalas. Kamu juga bisa ganti manual lewat Edit Agen."),
        );
    } catch (e) {
        box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — Avatar`), app.el("p", "error-line", e.message));
    }
}

async function runReferralFeature(app, account, box) {
    try {
        const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/referral`, { method: "POST" });
        const ref = r.referral || {};
        box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — Kode Referral (${ref.source || "ok"})`));
        box.append(app.el("p", "referral-code", ref.code || "-"));
        if (ref.uses_left !== undefined && ref.uses_left !== null) box.append(app.el("small", "muted", `${ref.uses_left} sisa pakai`));
        if (ref.reward) box.append(app.el("small", "muted", ref.reward));
        const copy = app.el("button", "btn soft sm", "Salin Kode");
        copy.addEventListener("click", async () => {
            await navigator.clipboard.writeText(ref.code || "").catch(() => {});
            copy.textContent = "Tersalin ✓";
        });
        box.append(copy);
    } catch (e) {
        box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — Kode Referral`), app.el("p", "muted", e.message));
    }
}

async function runQuotaFeature(app, account, box) {
    const list = await app.loadUsage(false);
    const found = list.find((item) => (item.id || item.account_id) === account.id);
    box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — Kuota & Pemakaian`));
    if (found) {
        box.append(app.el("small", "muted", `Hari ini ≈${app.fmtTokens(found.today.est_tokens)} · Total ≈${app.fmtTokens(found.total.est_tokens)} token`));
        appendQuotaDetails(app, box, found);
    } else {
        box.append(app.el("p", "muted", "Data kuota belum tersedia."));
    }
    const acts = app.el("div", "row-gap");
    const directBtn = app.el("button", "btn soft sm", "Coba Sync Langsung");
    directBtn.type = "button";
    directBtn.addEventListener("click", async () => {
        directBtn.textContent = "Menyinkron…";
        try {
            await app.api(`/api/accounts/${encodeURIComponent(account.id)}/quota-sync`, { method: "POST" });
            await app.runFeature(account, "quota", box);
        } catch {
            directBtn.textContent = "Endpoint belum tersedia";
            directBtn.disabled = true;
        }
    });
    const agentBtn = app.el("button", "btn primary sm", "Perbarui via Agent");
    agentBtn.type = "button";
    agentBtn.addEventListener("click", () => app.askAgentForQuota(account));
    acts.append(directBtn, agentBtn);
    box.append(acts);
}

async function runDirectFeature(app, account, action, label, box) {
    try {
        const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/direct/${action}`, { method: "POST" });
        box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — ${label} (langsung, 0 token)`));
        for (const line of r.lines || []) box.append(app.el("div", "agent-feature-line", line));
        for (const [m, e] of Object.entries(r.errors || {})) box.append(app.el("small", "error-line", `${m}: ${e}`));
    } catch (err) {
        box.replaceChildren(app.renderFeatureBoxHeader(box, `${account.name} — ${label}`), app.el("p", "error-line", `Gagal membaca langsung: ${err.message}`));
    }
}

export function attachUsage(AppClass) {
    Object.assign(AppClass.prototype, {
        fmtTokens(n) {
            if (n >= 1e6) return `${(n / 1e6).toFixed(2)} jt`;
            if (n >= 1e3) return `${(n / 1e3).toFixed(1)} rb`;
            return String(n);
        },

        buildUsageCard(a, compact = false) {
            const card = this.el("div", "agent-card");
            const info = this.el("div");
            info.style.width = "100%";

            const head = this.el("div", "row-between");
            head.append(this.el("strong", "", a.name));
            const askBtn = this.el("button", "btn soft sm", "Cek via Agent");
            askBtn.type = "button";
            askBtn.title = `Minta ${a.name} melaporkan kuota resminya di chat 1-on-1`;
            askBtn.addEventListener("click", () => this.askAgentForQuota(a));
            head.append(askBtn);
            info.append(head);

            info.append(this.el(
                "small",
                "muted",
                `Hari ini ≈${this.fmtTokens(a.today.est_tokens)} · 7h ≈${this.fmtTokens(a.week.est_tokens)} · Total ≈${this.fmtTokens(a.total.est_tokens)} (${a.total.replies} balasan)`,
            ));

            if (!compact && a.daily_14d && a.daily_14d.length) {
                const max = Math.max(...a.daily_14d.map((d) => d.est_tokens), 1);
                const bars = this.el("div", "row-gap");
                for (const d of a.daily_14d) {
                    const bar = this.el("span", "usage-bar");
                    bar.style.height = `${4 + Math.round(24 * d.est_tokens / max)}px`;
                    bar.title = `${d.date}: ≈${this.fmtTokens(d.est_tokens)}`;
                    bars.append(bar);
                }
                info.append(bars);
            }
            appendQuotaDetails(this, info, a);
            card.append(info);
            return card;
        },

        renderUsageInto(boxId, accounts, compact = false) {
            const box = document.getElementById(boxId);
            if (!box) return;
            box.replaceChildren();
            if (!accounts.length) {
                box.append(this.el("p", "muted", "Belum ada akun muse.ai."));
                return;
            }
            for (const a of accounts) box.append(this.buildUsageCard(a, compact));
        },

        async loadUsage(forceSync = false) {
            try {
                const data = forceSync
                    ? await this.api("/api/usage/sync", { method: "POST" }).catch(() => this.api("/api/usage"))
                    : await this.api("/api/usage");
                const list = data.accounts || [];
                this.usageById = Object.fromEntries(list.map((a) => [a.id || a.account_id, a]));
                this.renderUsageInto("deskUsagePanel", list, true);
                this.renderUsageInto("usagePanel", list, false);
                this.renderSidebarAgents();
                if (this.activeView === "quota" && typeof this.renderReferralOverview === "function") {
                    this.renderReferralOverview();
                }
                if (this.activeView === "agents" && typeof this.renderAgentsView === "function") {
                    this.renderAgentsView();
                }
                return list;
            } catch {
                return [];
            }
        },

        async askAgentForQuota(account) {
            const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
                method: "POST",
                body: JSON.stringify({ action: "quota" }),
            });
            this.closeDrawer();
            await this.loadRooms();
            await this.selectRoom(r.room_id);
        },

        renderFeatureBoxHeader(box, title) {
            const head = this.el("div", "agent-feature-head");
            head.append(this.el("strong", "", title));
            const close = this.el("button", "msg-act-btn", "✕");
            close.type = "button";
            close.setAttribute("aria-label", "Tutup hasil");
            close.addEventListener("click", () => { box.hidden = true; });
            head.append(close);
            return head;
        },

        async runFeature(account, action, inlineBox) {
            const box = inlineBox || document.getElementById("usagePanel");
            if (!box) return;
            const labels = { quota: "Kuota", referral: "Referral", avatar: "Avatar", status: "Status", goals: "Goal", schedules: "Jadwal", health: "VM" };
            const label = labels[action] || action;
            box.hidden = false;
            box.replaceChildren(
                this.renderFeatureBoxHeader(box, `${account.name} — ${label}`),
                this.el("p", "muted", `Memuat ${label.toLowerCase()}…`),
            );
            if (action === "avatar") return runAvatarFeature(this, account, box);
            if (action === "referral") return runReferralFeature(this, account, box);
            if (action === "quota") return runQuotaFeature(this, account, box);
            return runDirectFeature(this, account, action, label, box);
        },
    });
}
