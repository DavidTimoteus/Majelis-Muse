// Multi-Key Gemini API Connector & Exact Usage Readability Console (v10.2.0)
// Tracks exact prompt/output/thinking/cached/total tokens, rolling 60s RPM/TPM,
// PT-day RPD with countdown, USD cost estimate, 429 forensics & Muse VM vault sync.
// Strictly safe DOM construction (zero unsafe markup strings).

const TIER_PRESETS = {
    free: [15, 250000, 500],
    tier1: [1000, 1000000, 10000],
    tier2: [2000, 4000000, 50000],
};

const TIER_LABELS = {
    free: "Free Tier",
    tier1: "Tier 1 Paid",
    tier2: "Tier 2+ Paid",
};

const DUTY_OPTIONS = [
    ["advisor_reviewer", "Pemberi Saran & Penilai QC (Rekomendasi)"],
    ["advisor", "Pemberi Saran Saja (Diskusi)"],
    ["reviewer", "Penilai QC Saja (Audit Hasil)"],
    ["off", "Nonaktif di Chat (Hanya /v1 & Vault)"],
];

const DUTY_BADGES = {
    advisor_reviewer: "Saran & Penilai QC",
    advisor: "Pemberi Saran",
    reviewer: "Penilai QC",
    off: "Hanya /v1 & Vault",
};

function fmtCountdown(seconds) {
    const s = Math.max(0, Number(seconds || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return `${h}j ${m}m`;
}

function fmtUsd(val) {
    const n = Number(val || 0);
    if (n <= 0) return "$0.00";
    return n < 0.01 ? `$${n.toFixed(5)}` : `$${n.toFixed(4)}`;
}

function rateBarClass(pct) {
    if (pct >= 90) return "is-crit";
    if (pct >= 70) return "is-warn";
    return "";
}

function buildRateBar(app, label, used, limit, pct, extra = "") {
    const row = app.el("div", "gem-rate-row");
    const top = app.el("div", "gem-rate-meta");
    top.append(
        app.el("span", "gem-rate-label", label),
        app.el("span", "mono gem-rate-val", `${used.toLocaleString("id-ID")} / ${limit.toLocaleString("id-ID")} (${pct}%)${extra}`),
    );
    const track = app.el("div", "quota-track");
    const fill = app.el("div", `quota-fill gem-fill ${rateBarClass(pct)}`);
    fill.style.width = `${Math.max(0, Math.min(100, Number(pct || 0)))}%`;
    track.append(fill);
    row.append(top, track);
    return row;
}

function buildGeminiKpiStrip(app, data) {
    const strip = app.el("div", "kpi-strip kpi-strip-5 gem-kpi-grid");
    const t = data.totals || {};
    const pt = data.pt_window || {};
    const cards = [
        ["Key Aktif", `${t.active_keys || 0}/${t.total_keys || 0}`, t.requests_429_today ? `${t.requests_429_today}× 429 hari ini` : "Semua siap pakai"],
        ["Live 60 Detik", `${t.rpm_60s || 0} RPM`, `${app.fmtTokens(t.tpm_60s || 0)} TPM`],
        ["RPD (Siklus PT)", String(t.rpd_today || 0), pt.reset_label_wib ? `Reset ${fmtCountdown(pt.reset_in_seconds)} (${pt.reset_label_wib})` : "Reset 00:00 PT"],
        ["Token Exact (PT)", app.fmtTokens(t.total_tokens_today || 0), `In ${app.fmtTokens(t.prompt_tokens_today || 0)} · Out ${app.fmtTokens(t.output_tokens_today || 0)}`],
        ["Biaya Hari Ini", fmtUsd(t.cost_usd_today), `Total ${fmtUsd(t.cost_usd_all)}`],
    ];
    for (const [lbl, val, sub] of cards) {
        const chip = app.el("div", "kpi-chip");
        chip.append(app.el("small", "muted", lbl), app.el("strong", "mono", val), app.el("small", "kpi-sub", sub));
        strip.append(chip);
    }
    return strip;
}

function makeField(labelText, inputEl) {
    const wrap = document.createElement("label");
    wrap.className = "gem-field";
    const span = document.createElement("small");
    span.className = "muted";
    span.textContent = labelText;
    wrap.append(span, inputEl);
    return wrap;
}

function buildConnectorForm(app, editing = null, onDone = null) {
    const form = app.el("div", "gem-form");
    const labelIn = document.createElement("input");
    labelIn.type = "text"; labelIn.placeholder = "Gemini Flash #1"; labelIn.value = editing?.label || "";
    const projIn = document.createElement("input");
    projIn.type = "text"; projIn.placeholder = "gcp-proj-a"; projIn.value = editing?.project_label || "default";
    const keyIn = document.createElement("input");
    keyIn.type = "password"; keyIn.placeholder = editing ? "Kosongkan jika tidak ganti key" : "AIzaSy…";
    const tierSel = document.createElement("select");
    for (const [v, l] of Object.entries(TIER_LABELS)) {
        const o = document.createElement("option"); o.value = v; o.textContent = l;
        o.selected = (editing?.tier || "free") === v;
        tierSel.append(o);
    }
    const modelIn = document.createElement("input");
    modelIn.type = "text"; modelIn.placeholder = "gemini-2.5-flash"; modelIn.value = editing?.default_model || "gemini-2.5-flash";
    const proxyIn = document.createElement("input");
    proxyIn.type = "text"; proxyIn.placeholder = "Opsional (socks5h://…)"; proxyIn.value = editing?.proxy_url || "";
    const rpmIn = document.createElement("input");
    rpmIn.type = "number"; rpmIn.min = "1"; rpmIn.value = String(editing?.rpm_limit ?? 15);
    const tpmIn = document.createElement("input");
    tpmIn.type = "number"; tpmIn.min = "1000"; tpmIn.value = String(editing?.tpm_limit ?? 250000);
    const rpdIn = document.createElement("input");
    rpdIn.type = "number"; rpdIn.min = "1"; rpdIn.value = String(editing?.rpd_limit ?? 500);
    tierSel.addEventListener("change", () => {
        const [rpm, tpm, rpd] = TIER_PRESETS[tierSel.value] || TIER_PRESETS.free;
        rpmIn.value = String(rpm); tpmIn.value = String(tpm); rpdIn.value = String(rpd);
    });

    const dutySel = document.createElement("select");
    const curDuty = editing?.agent_duty || (editing && !editing.as_agent ? "off" : "advisor_reviewer");
    for (const [v, l] of DUTY_OPTIONS) {
        const o = document.createElement("option");
        o.value = v;
        o.textContent = l;
        o.selected = curDuty === v;
        dutySel.append(o);
    }

    const grid = app.el("div", "gem-form-grid");
    grid.append(
        makeField("Label Key", labelIn),
        makeField("Label GCP Project", projIn),
        makeField("API Key (Terenkripsi AES-256)", keyIn),
        makeField("Tier Kuota", tierSel),
        makeField("Model Default", modelIn),
        makeField("Proxy Opsional", proxyIn),
        makeField("Batas RPM", rpmIn),
        makeField("Batas TPM", tpmIn),
        makeField("Batas RPD (PT)", rpdIn),
        makeField("Tugas Agen di Studio (Tanpa Eksekusi VM)", dutySel),
    );
    const acts = app.el("div", "row-gap");
    const saveBtn = app.el("button", "btn primary sm", editing ? "Simpan Perubahan" : "Simpan & Uji Key");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        if (!labelIn.value.trim()) { app.toast?.("Label key wajib diisi.", true); return; }
        saveBtn.disabled = true;
        saveBtn.textContent = "Menyimpan…";
        try {
            const r = await app.api("/api/gemini/connectors", {
                method: "POST",
                body: JSON.stringify({
                    id: editing?.id || null,
                    label: labelIn.value.trim(),
                    project_label: projIn.value.trim() || "default",
                    tier: tierSel.value,
                    default_model: modelIn.value.trim() || "gemini-2.5-flash",
                    api_key: keyIn.value.trim() || null,
                    proxy_url: proxyIn.value.trim(),
                    rpm_limit: Number(rpmIn.value || 15),
                    tpm_limit: Number(tpmIn.value || 250000),
                    rpd_limit: Number(rpdIn.value || 500),
                    agent_duty: dutySel.value,
                    as_agent: dutySel.value !== "off",
                    enabled: true,
                    validate_now: true,
                }),
            });
            const p = r.probe;
            app.toast?.(p?.ok ? `Key OK (${p.models.length} model · ${p.latency_ms}ms)` : (p?.error?.message || "Konektor tersimpan."), Boolean(p && !p.ok));
            app._gemFormOpen = false;
            app._gemEditing = null;
            await Promise.all([app.loadAccounts?.(), app.loadRooms?.(), app.loadGeminiConnectors()]);
            onDone?.();
        } catch (e) {
            app.toast?.(e.message, true);
        } finally {
            saveBtn.disabled = false;
            saveBtn.textContent = editing ? "Simpan Perubahan" : "Simpan & Uji Key";
        }
    });
    const cancelBtn = app.el("button", "btn soft sm", "Batal");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", () => {
        app._gemFormOpen = false;
        app._gemEditing = null;
        app.renderGeminiConnectorsPanel();
    });
    acts.append(saveBtn, cancelBtn);
    form.append(grid, acts);
    return form;
}

function buildConnectorRoomRow(app, c) {
    const row = app.el("div", "row-gap gem-vault-row");
    const groups = (app.rooms || []).filter((rm) => rm.kind === "group");
    const sel = document.createElement("select");
    if (!groups.length) {
        const o = document.createElement("option");
        o.value = "";
        o.textContent = "Belum ada ruang diskusi";
        sel.append(o);
        sel.disabled = true;
    } else {
        for (const rm of groups) {
            const o = document.createElement("option");
            o.value = rm.id;
            o.textContent = rm.name;
            sel.append(o);
        }
    }
    const joinBtn = app.el("button", "btn soft sm", "Masukkan ke Diskusi");
    joinBtn.type = "button";
    joinBtn.disabled = !groups.length;
    joinBtn.addEventListener("click", async () => {
        if (!sel.value) return;
        joinBtn.disabled = true;
        try {
            const r = await app.api(`/api/gemini/connectors/${encodeURIComponent(c.id)}/join-room`, {
                method: "POST",
                body: JSON.stringify({ room_id: sel.value }),
            });
            await Promise.all([app.loadRooms?.(), app.loadGeminiConnectors()]);
            app.toast?.(`${c.label} ditambahkan ke ${r.room?.name || "ruang diskusi"}.`);
        } catch (e) {
            app.toast?.(e.message, true);
        } finally {
            joinBtn.disabled = !groups.length;
        }
    });
    const chatBtn = app.el("button", "btn soft sm", "Chat Saran 1-on-1");
    chatBtn.type = "button";
    chatBtn.addEventListener("click", async () => {
        await app.openDirectChat({ id: c.account_id, name: c.label });
        app.switchView?.("chat");
    });
    row.append(sel, joinBtn, chatBtn);
    return row;
}

function buildConnectorVaultRow(app, c) {
    const row = app.el("div", "row-gap gem-vault-row");
    const sel = document.createElement("select");
    const optAll = document.createElement("option");
    optAll.value = "all"; optAll.textContent = "Semua VM Muse Aktif";
    sel.append(optAll);
    for (const a of (app.accounts || []).filter((x) => (x.kind || "muse") === "muse")) {
        const o = document.createElement("option"); o.value = a.id; o.textContent = a.name; sel.append(o);
    }
    const btn = app.el("button", "btn soft sm", "Suntik ke Vault VM");
    btn.type = "button";
    btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
            const r = await app.api(`/api/gemini/connectors/${encodeURIComponent(c.id)}/sync-vault`, {
                method: "POST", body: JSON.stringify({ target_account_id: sel.value }),
            });
            app.toast?.(`Key tersuntik ke: ${(r.synced || []).join(", ") || "0 VM"}.`, !r.ok);
        } catch (e) {
            app.toast?.(`Gagal suntik vault: ${e.message}`, true);
        } finally { btn.disabled = false; }
    });
    row.append(sel, btn);
    return row;
}

function buildGeminiCard(app, c) {
    const card = app.el("div", "agent-card gem-card");
    const head = app.el("div", "row-between");
    const titleWrap = app.el("div", "quota-head-left");
    const dot = app.el("span", `status-dot${c.status === "online" ? " online" : ""}`);
    const nameBlock = app.el("div", "");
    const titleRow = app.el("div", "quota-name-row");
    const dutyKey = c.agent_duty || (c.as_agent ? "advisor_reviewer" : "off");
    titleRow.append(
        app.el("strong", "", c.label),
        app.el("span", "org-pill mono", TIER_LABELS[c.tier] || c.tier),
        app.el("span", `org-pill mono${dutyKey === "off" ? "" : " ok"}`, DUTY_BADGES[dutyKey] || "Saran & Penilai QC"),
        app.el("span", "org-pill mono", `proj: ${c.project_label}`),
    );
    const metaParts = [c.key_hint, c.default_model];
    if (c.latency_ms) metaParts.push(`${c.latency_ms}ms`);
    if (c.cooldown_seconds_left > 0) metaParts.push(`Cooldown 429: ${c.cooldown_seconds_left}d`);
    nameBlock.append(titleRow, app.el("small", "mono muted", metaParts.join(" · ")));
    titleWrap.append(dot, nameBlock);

    const statusBadge = app.el("span", `org-pill mono${c.status === "online" ? " ok" : (c.status === "cooldown" || c.status === "error" ? " warn" : "")}`, c.status || "idle");
    head.append(titleWrap, statusBadge);
    card.append(head);

    if (c.last_error) {
        const prefix = c.last_error_code ? `HTTP ${c.last_error_code} (${c.last_error_kind || "err"}): ` : "";
        card.append(app.el("small", "error-line", `${prefix}${c.last_error}`));
    }

    const r = c.rates || {};
    const bars = app.el("div", "gem-rate-bars");
    bars.append(
        buildRateBar(app, "RPM (60d)", r.rpm_project_used || 0, r.rpm_limit || 15, r.rpm_pct || 0),
        buildRateBar(app, "TPM (60d)", r.tpm_project_used || 0, r.tpm_limit || 250000, r.tpm_pct || 0),
        buildRateBar(app, "RPD (PT)", r.rpd_project_used || 0, r.rpd_limit || 500, r.rpd_pct || 0, r.rpd_baseline ? ` · base ${r.rpd_baseline}` : ""),
    );
    card.append(bars);

    const u = c.usage?.today_pt || {};
    const tot = c.usage?.total || {};
    const tokGrid = app.el("div", "gem-token-grid");
    for (const [lbl, val] of [
        ["Input", app.fmtTokens(u.prompt_tokens || 0)],
        ["Output", app.fmtTokens(u.output_tokens || 0)],
        ["Thinking", app.fmtTokens(u.thought_tokens || 0)],
        ["Cached", app.fmtTokens(u.cached_tokens || 0)],
        ["Total (PT)", app.fmtTokens(u.total_tokens || 0)],
        ["Biaya", fmtUsd(u.cost_usd || 0)],
    ]) {
        const cell = app.el("div", "quota-mini-cell");
        cell.append(app.el("small", "", lbl), app.el("strong", "mono", val));
        tokGrid.append(cell);
    }
    card.append(tokGrid, app.el("small", "muted", `Total sepanjang waktu: ${app.fmtTokens(tot.total_tokens || 0)} token · ${tot.requests || 0} req · ${fmtUsd(tot.cost_usd || 0)}`));

    const byModel = c.usage?.by_model_today || [];
    if (byModel.length) {
        const chips = app.el("div", "gem-model-chips");
        for (const m of byModel) {
            chips.append(app.el("span", "org-pill mono", `${m.model}: ${app.fmtTokens(m.tokens)} (${m.requests}×)`));
        }
        card.append(chips);
    }

    const daily = c.usage?.daily_14d || [];
    if (daily.length >= 2) {
        const max = Math.max(...daily.map((d) => d.tokens), 1);
        const spark = app.el("div", "usage-spark-row");
        for (const d of daily) {
            const b = app.el("span", "usage-bar");
            b.style.height = `${6 + Math.round(26 * d.tokens / max)}px`;
            b.title = `${d.date}: ${d.tokens.toLocaleString("id-ID")} tok (${d.requests} req)`;
            spark.append(b);
        }
        card.append(spark);
    }

    const acts = app.el("div", "row-gap");
    const testBtn = app.el("button", "btn soft sm", "Tes & Muat Model");
    testBtn.type = "button";
    testBtn.addEventListener("click", async () => {
        testBtn.disabled = true; testBtn.textContent = "Menguji…";
        try {
            const res = await app.api(`/api/gemini/connectors/${encodeURIComponent(c.id)}/test`, { method: "POST" });
            app.toast?.(res.ok ? `${c.label}: OK (${res.models.length} model · ${res.latency_ms}ms)` : (res.error?.message || "Gagal"), !res.ok);
            await app.loadGeminiConnectors();
        } catch (e) { app.toast?.(e.message, true); } finally { testBtn.disabled = false; testBtn.textContent = "Tes & Muat Model"; }
    });
    const baseBtn = app.el("button", "btn soft sm", "Baseline RPD");
    baseBtn.type = "button";
    baseBtn.addEventListener("click", async () => {
        const raw = window.prompt(`Masukkan jumlah RPD yang sudah terpakai di luar Majelis hari ini (${app._gemData?.pt_window?.date_pt || "PT"}):`, String(r.rpd_baseline || 0));
        if (raw === null) return;
        const n = Math.max(0, parseInt(raw, 10) || 0);
        await app.api(`/api/gemini/connectors/${encodeURIComponent(c.id)}/baseline`, { method: "POST", body: JSON.stringify({ rpd_baseline: n }) });
        await app.loadGeminiConnectors();
    });
    const editBtn = app.el("button", "btn soft sm", "Edit");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => { app._gemEditing = c; app._gemFormOpen = true; app.renderGeminiConnectorsPanel(); });
    const delBtn = app.el("button", "btn danger sm", "Hapus");
    delBtn.type = "button";
    delBtn.addEventListener("click", async () => {
        if (!window.confirm(`Hapus konektor Gemini "${c.label}" beserta riwayat usage-nya?`)) return;
        await app.api(`/api/gemini/connectors/${encodeURIComponent(c.id)}`, { method: "DELETE" });
        await Promise.all([app.loadAccounts?.(), app.loadGeminiConnectors()]);
    });
    acts.append(testBtn, baseBtn, editBtn, delBtn);
    if (c.as_agent && c.account_id) {
        card.append(buildConnectorRoomRow(app, c));
    }
    card.append(buildConnectorVaultRow(app, c), acts);
    return card;
}

function ensureAgentsQuickAddButton(app) {
    const host = document.querySelector("#page-agents .page-head-acts");
    if (!host || document.getElementById("addGeminiQuickBtn")) return;
    const btn = app.el("button", "btn soft sm", "+ Gemini API");
    btn.id = "addGeminiQuickBtn";
    btn.type = "button";
    btn.addEventListener("click", () => {
        app._gemFormOpen = true;
        app._gemEditing = null;
        app.switchView("quota");
        app.loadGeminiConnectors();
    });
    host.append(btn);
}

const geminiMethods = {
    async loadGeminiConnectors() {
        ensureAgentsQuickAddButton(this);
        try {
            this._gemData = await this.api("/api/gemini/connectors");
        } catch (e) {
            this._gemData = { ok: false, error: e.message, connectors: [], totals: {}, pt_window: {} };
        }
        this.renderGeminiConnectorsPanel();
    },

    renderGeminiConnectorsPanel() {
        ensureAgentsQuickAddButton(this);
        const mount = document.getElementById("apiConnectorsMount");
        if (!mount) return;
        mount.replaceChildren();
        const data = this._gemData || { connectors: [], totals: {}, pt_window: {} };

        const head = this.el("div", "desk-block-head");
        const title = this.el("div", "");
        title.append(
            this.el("h3", "sub-heading", "Konektor Gemini API Key & Usage Exact"),
            this.el("small", "muted", "Token exact dari usageMetadata (Input/Output/Thinking/Cached), RPM/TPM/RPD siklus 00:00 Pacific Time, inject Vault VM Muse & /v1 gemini-pool."),
        );
        const acts = this.el("div", "row-gap");
        const rld = this.el("button", "btn soft sm", "Muat Ulang");
        rld.type = "button"; rld.addEventListener("click", () => this.loadGeminiConnectors());
        const add = this.el("button", "btn primary sm", "+ Tambah Gemini Key");
        add.type = "button"; add.addEventListener("click", () => { this._gemEditing = null; this._gemFormOpen = true; this.renderGeminiConnectorsPanel(); });
        acts.append(rld, add);
        head.append(title, acts);
        mount.append(head, buildGeminiKpiStrip(this, data));

        if (this._gemFormOpen) {
            mount.append(buildConnectorForm(this, this._gemEditing));
        }
        const list = data.connectors || [];
        if (!list.length) {
            mount.append(this.el("small", "muted", "Belum ada Gemini API key. Klik '+ Tambah Gemini Key' untuk memantau usage RPM/TPM/RPD, token exact, atau memakainya di Diskusi Tim & /v1."));
            return;
        }
        const grid = this.el("div", "gem-cards-grid");
        for (const c of list) grid.append(buildGeminiCard(this, c));
        mount.append(grid);
    },
};

export function attachGeminiConnectors(AppClass) {
    Object.assign(AppClass.prototype, geminiMethods);
}
