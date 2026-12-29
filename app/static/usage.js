import { createIcon } from "/static/icons.js";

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
    const dispLeft = q.additional_left_label || q.additional_left;
    const left = dispLeft ? ` (${dispLeft} tersisa)` : "";
    const exp = q.additional_expiry ? ` · ${q.additional_expiry}` : "";
    container.append(
        app.el("small", "", `Tambahan · ${q.additional_used_pct ?? "-"}%${left}${exp}`),
        makeQuotaBar(app.el.bind(app), q.additional_used_pct),
    );
}

function appendQuotaDetails(app, container, a) {
    if (a.kind === "gemini") {
        container.append(app.el("small", "muted", "Konektor Gemini API · lihat RPM/TPM/RPD & token exact di panel atas."));
        return;
    }
    const q = a.quota;
    if (q && (q.plan || q.weekly_used_pct !== null || q.additional_left)) {
        appendWeeklyQuota(app, container, q);
        appendAdditionalQuota(app, container, q);
        if (a.quota_snapshot?.created_at) {
            container.append(app.el("small", "muted", `Snapshot resmi: ${a.quota_snapshot.created_at.slice(0, 16).replace("T", " ")}`));
        }
        return;
    }
    const raw = a.quota_raw_latest || a.quota_snapshot;
    if (raw?.report) {
        const det = app.el("details", "quota-raw-details");
        det.append(app.el("summary", "", "Lihat teks balasan terakhir"));
        det.append(app.el("pre", "mono", raw.report.slice(0, 600)));
        container.append(app.el("span", "org-pill warn mono", "Perlu sync ulang"), det);
    } else {
        container.append(app.el("small", "muted", "Belum ada snapshot kuota resmi. Klik Sync Semua atau Cek via Agent."));
    }
}

async function runAvatarFeature(app, account, box) {
    try {
        const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
            method: "POST", body: JSON.stringify({ action: "avatar" }),
        });
        await app.loadAccounts?.();
        box.replaceChildren(
            app.renderFeatureBoxHeader(box, `${account.name} — Avatar (sesi khusus)`),
            app.el("p", "muted", r.reply || "Permintaan avatar selesai di sesi khusus tanpa mengotori Main chat."),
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

async function handleUsageSyncNotice(app, forceSync, data, list) {
    const statusEl = document.getElementById("quotaSyncStatus");
    if (forceSync && data.note) {
        if (statusEl) { statusEl.hidden = false; statusEl.textContent = data.note; }
        if (typeof app.toast === "function") app.toast(data.note, false);
        if (typeof app.loadAccounts === "function") await app.loadAccounts();
        return;
    }
    if (statusEl && list.length && list.some((a) => !a.quota_snapshot)) {
        statusEl.hidden = false;
        statusEl.textContent = "Kode referral disinkron langsung (0 token) via /api/hatch/invite. Untuk snapshot kuota resmi terbaru, klik 'Cek via Agent' pada akun (sesi VM otomatis dipulihkan jika 404).";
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
            const card = this.el("div", "agent-card quota-card-clean");
            const head = this.el("div", "row-between");
            const left = this.el("div", "quota-head-left");
            const acct = (this.accounts || []).find((x) => x.id === (a.id || a.account_id));
            if (!compact && acct && typeof this.avatarNode === "function") {
                left.append(this.avatarNode(acct, 0, 32, { animated: false }));
            }
            const nameWrap = this.el("div", "");
            const nameRow = this.el("div", "quota-name-row");
            nameRow.append(this.el("strong", "", a.name));
            if (a.quota?.plan) nameRow.append(this.el("span", "org-pill mono", a.quota.plan));
            nameWrap.append(nameRow);
            if (a.linked_email) nameWrap.append(this.el("small", "muted mono account-email-tag", a.linked_email));
            left.append(nameWrap);

            const askBtn = this.el("button", "btn soft sm", "Cek via Agent");
            askBtn.type = "button";
            askBtn.title = `Minta ${a.name} melaporkan kuota resminya di chat 1-on-1`;
            askBtn.addEventListener("click", () => this.askAgentForQuota(a));
            if (a.kind === "gemini") head.append(left);
            else head.append(left, askBtn);

            const mini = this.el("div", "quota-mini-grid");
            for (const [lbl, val] of [
                ["Hari Ini", `≈${this.fmtTokens(a.today.est_tokens)}`],
                ["7 Hari", `≈${this.fmtTokens(a.week.est_tokens)}`],
                ["Total", `≈${this.fmtTokens(a.total.est_tokens)}`],
            ]) {
                const cell = this.el("div", "quota-mini-cell");
                cell.append(this.el("small", "", lbl), this.el("strong", "mono", val));
                mini.append(cell);
            }

            card.append(head, mini);
            if (!compact && a.daily_14d && a.daily_14d.length >= 2) {
                const max = Math.max(...a.daily_14d.map((d) => d.est_tokens), 1);
                const bars = this.el("div", "usage-spark-row");
                for (const d of a.daily_14d) {
                    const bar = this.el("span", "usage-bar");
                    bar.style.height = `${6 + Math.round(28 * d.est_tokens / max)}px`;
                    bar.title = `${d.date}: ≈${this.fmtTokens(d.est_tokens)}`;
                    bars.append(bar);
                }
                card.append(bars);
            }
            appendQuotaDetails(this, card, a);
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
                const statusEl = document.getElementById("quotaSyncStatus");
                if (forceSync && statusEl) {
                    statusEl.hidden = false;
                    statusEl.textContent = "Menyinkronkan kuota & referral semua akun secara paralel (sesi terpisah)…";
                }
                const data = forceSync
                    ? await this.api("/api/usage/sync-agents", { method: "POST" }).catch(() => this.api("/api/usage/sync", { method: "POST" }))
                    : await this.api("/api/usage");
                const list = data.accounts || [];
                this.usageById = Object.fromEntries(list.map((a) => [a.id || a.account_id, a]));
                this.usageTotals = data.totals || null;
                await handleUsageSyncNotice(this, forceSync, data, list);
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

        async syncAllReferrals(btn = null) {
            if (btn) btn.textContent = "Menyinkron…";
            try {
                const r = await this.api("/api/referrals/sync", { method: "POST" });
                if (typeof this.loadAccounts === "function") await this.loadAccounts();
                await this.loadUsage(false);
                const msg = `Referral tersinkron: ${r.synced_referrals || 0} akun dari /api/hatch/invite (0 token).`;
                const statusEl = document.getElementById("quotaSyncStatus");
                if (statusEl) { statusEl.hidden = false; statusEl.textContent = msg; }
                if (typeof this.toast === "function") this.toast(msg, false);
            } catch (e) {
                if (typeof this.toast === "function") this.toast(`Gagal sync referral: ${e.message}`, true);
            } finally {
                if (btn) btn.textContent = "Sync Referral";
            }
        },

        async askAgentForQuota(account) {
            if (typeof this.toast === "function") this.toast(`Menyinkron kuota ${account.name} di sesi khusus…`, false);
            try {
                const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
                    method: "POST",
                    body: JSON.stringify({ action: "quota" }),
                });
                await this.loadUsage(false);
                if (r.ok) {
                    if (typeof this.toast === "function") this.toast(`Kuota ${account.name} diperbarui di sesi khusus (Main chat tetap bersih).`, false);
                } else if (typeof this.toast === "function") {
                    this.toast(r.detail || r.error || `Gagal sinkron kuota ${account.name}.`, true);
                }
            } catch (e) {
                if (typeof this.toast === "function") this.toast(`Gagal sinkron kuota: ${e.message}`, true);
            }
        },

        renderFeatureBoxHeader(box, title) {
            const head = this.el("div", "agent-feature-head");
            head.append(this.el("strong", "", title));
            const close = this.el("button", "msg-act-btn");
            close.append(createIcon("x", 12));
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
