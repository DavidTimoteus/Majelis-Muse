// Full-Stage App Shell Views + Master-Detail Agent Hub + 3-Layer Referral Card (v6.10)
// Strictly safe DOM construction (no HTML string injection).

import { setBtnIconLabel } from "/static/icons.js";

const VIEW_PAGES = ["agents", "quota", "org", "network", "security"];
const DETAIL_TABS = [
    ["profile", "Profil"],
    ["power", "Kontrol Muse"],
    ["perms", "Izin & Alat"],
    ["ops", "Watchdog & Jadwal"],
    ["quota", "Kuota & Referral"],
    ["network", "Jaringan"],
];

function showToast(app, msg, isError = false) {
    const el = document.getElementById("studioToast");
    if (!el || !msg) return;
    el.textContent = msg;
    el.classList.toggle("error", Boolean(isError));
    el.hidden = false;
    clearTimeout(app._toastTimer);
    app._toastTimer = setTimeout(() => { el.hidden = true; }, 4200);
}

function buildProbeTable(app, probeData) {
    const wrap = app.el("div", "probe-list");
    wrap.append(app.el("small", "muted", `Diagnostik read-only (region ${probeData.region || "US"}) — tidak membocorkan cookie:`));
    for (const p of probeData.probes || []) {
        const row = app.el("div", "probe-row mono");
        const statusCls = p.matched_code ? "probe-ok" : (p.status === 200 ? "probe-warn" : "probe-muted");
        row.append(
            app.el("span", "probe-path", p.path),
            app.el("span", statusCls, p.status ? String(p.status) : "ERR"),
            app.el("small", "muted", p.note || p.content_type || "-"),
        );
        wrap.append(row);
    }
    return wrap;
}

function setElHidden(id, hidden) {
    const el = document.getElementById(id);
    if (el) el.hidden = hidden;
}

function toggleShellVisibility(app, valid) {
    const isChat = valid === "chat";
    const hasRoom = Boolean(app.currentRoomId && app.rooms.some((r) => r.id === app.currentRoomId));
    setElHidden("studioRail", !isChat);
    setElHidden("studioPages", isChat);
    setElHidden("emptyState", !isChat || hasRoom);
    setElHidden("workspaceView", !isChat || !hasRoom);
    if (!isChat) {
        for (const name of VIEW_PAGES) setElHidden(`page-${name}`, name !== valid);
    }
}

function maybeAutoSyncReferrals(app) {
    if (app._autoRefSynced || !app.accounts?.length) return;
    if (!app.accounts.some((a) => !a.referral_code)) return;
    app._autoRefSynced = true;
    app.api("/api/referrals/sync", { method: "POST" }).then(async () => {
        if (typeof app.loadAccounts === "function") await app.loadAccounts();
        if (typeof app.loadUsage === "function") await app.loadUsage(false);
    }).catch(() => {});
}

function loadActiveViewData(app, valid) {
    if (valid === "agents") { app.renderAgentsView(); maybeAutoSyncReferrals(app); }
    else if (valid === "quota") { app.loadUsage(false); app.renderReferralOverview(); app.loadGeminiConnectors?.(); maybeAutoSyncReferrals(app); }
    else if (valid === "network") { app.loadProxies(); app.loadWireGuard(); app.loadMuseNetwork?.(); }
    else if (valid === "org" && !document.getElementById("orgPanel")?.childElementCount) {
        app.loadDashboard().catch(() => {});
    }
}

function buildEmailRow(app, a) {
    const row = app.el("div", "ledger-row email-ledger-row");
    row.append(app.el("small", "muted", "Email Tertaut"));
    const wrap = app.el("div", "cred-inline-form email-inline-edit");
    const inp = document.createElement("input");
    inp.type = "email";
    inp.maxLength = 160;
    inp.placeholder = "Belum ditautkan (nama@email.com)";
    inp.value = a.linked_email || "";
    const saveBtn = app.el("button", "btn soft sm", "Simpan");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/email`, {
                method: "PUT", body: JSON.stringify({ email: inp.value.trim() }),
            });
            app.toast(r.linked_email ? `Email ${a.name} tersimpan.` : `Email ${a.name} dihapus.`);
            await app.loadAccounts();
            app.renderAgentsView();
        } catch (e) { app.toast(e.message, true); }
    });
    wrap.append(inp, saveBtn);
    if (a.linked_email) {
        const copyBtn = app.el("button", "btn soft sm", "Salin");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", async () => {
            await navigator.clipboard.writeText(a.linked_email).catch(() => {});
            copyBtn.textContent = "✓";
            setTimeout(() => { copyBtn.textContent = "Salin"; }, 1400);
        });
        wrap.append(copyBtn);
    }
    row.append(wrap);
    return row;
}

function buildSleepSwitch(app, a, awake) {
    const sw = app.el("button", `sleep-switch${awake ? " is-on" : ""}`);
    sw.type = "button";
    sw.title = awake ? `Tidurkan ${a.name} (hemat RAM, login tetap tersimpan)` : `Bangunkan ${a.name}`;
    sw.setAttribute("role", "switch");
    sw.setAttribute("aria-checked", String(awake));
    sw.setAttribute("aria-label", sw.title);
    sw.append(app.el("span", "sleep-knob"));
    sw.addEventListener("click", async (e) => {
        e.stopPropagation();
        sw.disabled = true;
        try {
            const next = !awake;
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/enabled`, {
                method: "POST",
                body: JSON.stringify({ enabled: next }),
            });
            app.toast(`${a.name}: ${next ? "dibangunkan (aktif)." : "tidur hemat RAM (cookie aman)."}`);
            await app.loadAccounts();
        } catch (err) { app.toast(err.message, true); } finally { sw.disabled = false; }
    });
    return sw;
}

function agentSubLabel(a, awake) {
    if (!awake) return "Tidur (hemat RAM)";
    const parts = [a.desk_role || "Agen Muse"];
    if (a.linked_email) parts.push(a.linked_email);
    else if (a.referral_code) parts.push(`Ref ${a.referral_code}`);
    return parts.join(" · ");
}

function buildAgentListItem(app, a, idx, active) {
    const awake = a.enabled !== 0;
    const row = app.el("div", `agent-list-row${active ? " active" : ""}${awake ? "" : " is-sleeping"}`);
    const card = app.el("button", `agent-list-item${active ? " active" : ""}`);
    card.type = "button";
    card.append(app.avatarNode(a, idx, 38, { animated: awake && a.status === "online" }));
    const meta = app.el("div", "agent-list-meta");
    meta.append(app.el("strong", "", a.name), app.el("small", "muted", agentSubLabel(a, awake)));
    const u = app.usageById?.[a.id];
    if (u && awake) meta.append(app.buildMiniQuotaEl(u));
    const dot = app.el("span", `status-dot${awake && a.status === "online" ? " online" : ""}`);
    dot.title = !awake ? "Tidur (hemat RAM, sesi tersimpan)" : (a.status === "online" ? "VM online" : (a.last_error || "siap"));
    card.append(meta, dot);
    card.addEventListener("click", () => { app.selectedAgentId = a.id; app.renderAgentsView(); });
    row.append(card, buildSleepSwitch(app, a, awake));
    return row;
}

function agentStatusSummary(a) {
    if (a.kind === "gemini") return `${a.desk_role || "Gemini API"} · API Key · ${a.status || "idle"}`;
    const vmTag = a.vm_id ? `VM ${a.vm_id.slice(0, 8)}` : "VM siap";
    if (a.status === "online") return `${a.desk_role || "Agen"} · ${vmTag} · online`;
    if (a.last_error) return `Kendala: ${a.last_error.slice(0, 68)}`;
    return `${a.desk_role || "Agen"} · ${a.hint || "siap"}`;
}

function buildDetailHeader(app, a, idx) {
    const head = app.el("div", "detail-head");
    const idWrap = app.el("div", "agent-card-left");
    const meta = app.el("div");
    meta.append(app.el("h3", "", a.name), app.el("small", "muted", agentStatusSummary(a)));
    idWrap.append(app.avatarNode(a, idx, 46), meta);

    const headActs = app.el("div", "agent-card-acts");
    const isGem = a.kind === "gemini";
    const editBtn = app.el("button", "btn soft sm", "Edit");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => (isGem ? (app.switchView("quota"), app.loadGeminiConnectors?.()) : app.startEditAccount(a)));
    const testBtn = app.el("button", "btn primary sm", isGem ? "Uji Key" : "Uji VM");
    testBtn.type = "button";
    testBtn.addEventListener("click", async () => {
        testBtn.textContent = "…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" });
            app.toast(`${a.name}: ${r.detail}`, !r.ok);
            testBtn.textContent = r.ok ? "OK" : "Gagal";
            await app.loadAccounts();
        } catch (e) {
            app.toast(e.message, true);
            testBtn.textContent = isGem ? "Uji Key" : "Uji VM";
        }
    });
    headActs.append(editBtn, testBtn, app.buildAgentMoreMenu(a));
    head.append(idWrap, headActs);
    return head;
}

function buildDetailTabs(app, box, a, idx, activeTab) {
    const tabs = app.el("div", "detail-tabs");
    tabs.setAttribute("role", "tablist");
    const allowed = a.kind === "gemini"
        ? DETAIL_TABS.filter(([id]) => id === "profile" || id === "quota")
        : DETAIL_TABS;
    for (const [id, label] of allowed) {
        const t = app.el("button", `tab-pill${activeTab === id ? " active" : ""}`, label);
        t.type = "button";
        t.setAttribute("role", "tab");
        t.setAttribute("aria-selected", String(activeTab === id));
        t.addEventListener("click", () => { app.agentDetailTab = id; app.renderAgentDetail(box, a, idx); });
        tabs.append(t);
    }
    return tabs;
}

function referralMetaText(account) {
    const parts = [];
    if (account.referral_uses_left !== null && account.referral_uses_left !== undefined) {
        parts.push(`${account.referral_uses_left} sisa pakai`);
    }
    if (account.referral_reward) parts.push(account.referral_reward);
    if (account.referral_updated_at) parts.push(`diperbarui ${account.referral_updated_at.slice(0, 10)}`);
    return parts.join(" · ");
}

function buildReferralActions(app, account, probeOut) {
    const acts = app.el("div", "row-gap");
    const fetchBtn = app.el("button", "btn soft sm", "Cek Otomatis");
    fetchBtn.type = "button";
    fetchBtn.addEventListener("click", async () => {
        fetchBtn.textContent = "Mengecek…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/referral`, { method: "POST" });
            const ref = r.referral || {};
            app.toast(`${account.name}: kode ${ref.code} (${ref.source || "ok"}).`);
            await app.loadAccounts();
            app.renderReferralOverview();
        } catch (e) { app.toast(e.message, true); } finally { fetchBtn.textContent = "Cek Otomatis"; }
    });
    const agentBtn = app.el("button", "btn soft sm", "Cek via Agent");
    agentBtn.type = "button";
    agentBtn.addEventListener("click", async () => {
        agentBtn.textContent = "Mengecek…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
                method: "POST", body: JSON.stringify({ action: "referral" }),
            });
            app.toast(r.ok ? `Cek referral ${account.name} selesai di sesi khusus.` : (r.error || "Gagal cek referral."), !r.ok);
            await app.loadAccounts();
            app.renderReferralOverview();
        } catch (e) { app.toast(e.message, true); } finally { agentBtn.textContent = "Cek via Agent"; }
    });
    const probeBtn = app.el("button", "btn soft sm", "Probe Endpoint");
    probeBtn.type = "button";
    probeBtn.addEventListener("click", async () => {
        probeOut.hidden = false;
        probeOut.replaceChildren(app.el("small", "muted", "Memeriksa status HTTP kandidat endpoint muse.ai…"));
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/referral/probe`);
            probeOut.replaceChildren(buildProbeTable(app, r));
        } catch (e) { probeOut.replaceChildren(app.el("small", "error-line", e.message)); }
    });
    acts.append(fetchBtn, agentBtn, probeBtn);
    return acts;
}

function _availableOtherCodes(app, account) {
    return (app.accounts || []).filter(
        (o) => o.id !== account.id && o.referral_code && (o.referral_uses_left == null || o.referral_uses_left > 0),
    );
}

function _buildRedeemChips(app, others, codeIn) {
    const chips = app.el("div", "row-gap redeem-chips");
    for (const o of others) {
        const ch = app.el("button", "btn soft sm redeem-chip", `Pakai kode ${o.name} (${o.referral_code})`);
        ch.type = "button";
        ch.addEventListener("click", () => { codeIn.value = o.referral_code; codeIn.focus(); });
        chips.append(ch);
    }
    return chips;
}

function _redeemBadge(app, status) {
    if (status === 1 || status === true) return app.el("span", "redeem-badge is-done", "Sudah Redeem");
    if (status === 0 || status === false) return app.el("span", "redeem-badge is-eligible", "Belum Redeem · Bonus +1B");
    return app.el("span", "redeem-badge", "Status belum dicek");
}

function buildInviteRedeemBox(app, account) {
    const box = app.el("div", "redeem-box");
    const status = account.has_redeemed_invite;
    const head = app.el("div", "row-between");
    head.append(app.el("strong", "redeem-title", "Redeem Invite Code"), _redeemBadge(app, status));
    box.append(head);
    if (status === 1 || status === true) {
        box.append(app.el("small", "muted", "Akun ini sudah pernah menukarkan invite code di muse.ai."));
        return box;
    }
    const form = app.el("div", "cred-inline-form");
    const codeIn = document.createElement("input");
    codeIn.type = "text"; codeIn.maxLength = 32; codeIn.placeholder = "Masukkan kode invite (mis. WGYS4J)…";
    const redeemBtn = app.el("button", "btn primary sm", "Redeem Kode");
    redeemBtn.type = "button";
    redeemBtn.addEventListener("click", async () => {
        const code = codeIn.value.trim().toUpperCase();
        if (!code) { app.toast("Masukkan kode invite terlebih dahulu.", true); return; }
        redeemBtn.disabled = true; redeemBtn.textContent = "Menukarkan…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/referral/redeem`, {
                method: "POST", body: JSON.stringify({ code }),
            });
            app.toast(r.message || (r.ok ? "Redeem berhasil!" : "Redeem gagal."), !r.ok);
            if (r.ok || r.already_redeemed) { codeIn.value = ""; await app.loadAccounts(); app.renderReferralOverview(); }
        } catch (e) { app.toast(e.message, true); } finally { redeemBtn.disabled = false; redeemBtn.textContent = "Redeem Kode"; }
    });
    form.append(codeIn, redeemBtn);
    box.append(form);
    const others = _availableOtherCodes(app, account);
    if (others.length) box.append(_buildRedeemChips(app, others, codeIn));
    return box;
}

function buildReferralManualForm(app, account, codeVal) {
    const form = app.el("div", "cred-inline-form");
    const codeIn = document.createElement("input");
    codeIn.type = "text";
    codeIn.maxLength = 32;
    codeIn.placeholder = "Tempel kode referral manual…";
    codeIn.value = codeVal;
    const saveBtn = app.el("button", "btn soft sm", "Simpan Manual");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        try {
            await app.api(`/api/accounts/${encodeURIComponent(account.id)}/referral`, {
                method: "PUT",
                body: JSON.stringify({ code: codeIn.value.trim(), uses_left: account.referral_uses_left, reward: account.referral_reward || "" }),
            });
            app.toast(codeIn.value.trim() ? `Kode referral ${account.name} tersimpan.` : `Kode referral ${account.name} dihapus.`);
            await app.loadAccounts();
            app.renderReferralOverview();
        } catch (e) { app.toast(e.message, true); }
    });
    form.append(codeIn, saveBtn);
    return form;
}

function renderQuotaKpis(app, sum) {
    sum.replaceChildren();
    const online = app.accounts.filter((a) => a.status === "online").length;
    const savedRefs = app.accounts.filter((a) => a.referral_code).length;
    const list = Object.values(app.usageById || {});
    const totals = app.usageTotals || {};
    const totalTok = totals.total_est_tokens ?? list.reduce((acc, u) => acc + (u.total?.est_tokens || 0), 0);
    const totalRep = totals.total_replies ?? list.reduce((acc, u) => acc + (u.total?.replies || 0), 0);
    const todayTok = totals.today_est_tokens ?? list.reduce((acc, u) => acc + (u.today?.est_tokens || 0), 0);
    const extraLbl = totals.total_extra_label || "—";
    for (const [label, val, sub] of [
        ["Total Token Keseluruhan", `≈${app.fmtTokens(totalTok)}`, `${totalRep} balasan tercatat`],
        ["Total Bonus Ekstra", extraLbl.split(" ")[0] || "—", extraLbl.includes("(") ? extraLbl.slice(extraLbl.indexOf("(") + 1, -1) : "Sisa bonus lintas akun"],
        ["Token Hari Ini", `≈${app.fmtTokens(todayTok)}`, "Estimasi lalu lintas"],
        ["VM Online", `${online}/${app.accounts.length}`, "Akun aktif"],
        ["Referral Tersimpan", `${savedRefs}/${app.accounts.length}`, "Kode invite siap"],
    ]) {
        const chip = app.el("div", "kpi-chip");
        chip.append(app.el("small", "muted", label), app.el("strong", "mono", val), app.el("small", "kpi-sub", sub));
        sum.append(chip);
    }
}

const viewMethods = {
        toast(msg, isError = false) { showToast(this, msg, isError); },

        switchView(viewId = "chat") {
            const valid = viewId === "chat" || VIEW_PAGES.includes(viewId) ? viewId : "chat";
            this.activeView = valid;
            document.querySelectorAll("[data-view]").forEach((btn) => {
                const active = btn.dataset.view === valid;
                btn.classList.toggle("active", active);
                btn.setAttribute("aria-current", active ? "page" : "false");
            });
            const shell = document.querySelector(".studio-shell");
            if (shell) shell.dataset.activeView = valid;
            this.toggleMobileRail(false);
            toggleShellVisibility(this, valid);
            loadActiveViewData(this, valid);
        },

        renderAgentsView() {
            this.renderAgentCards();
            if (this._agentsViewMode === "matrix") this.renderAgentsMatrix?.();
        },

        renderAgentCards() {
            const listCol = document.getElementById("agentsListCol");
            const detailCol = document.getElementById("agentDetailCol");
            const countBadge = document.getElementById("agentsCountBadge");
            if (!listCol || !detailCol) return;
            if (countBadge) {
                const online = this.accounts.filter((a) => a.status === "online").length;
                countBadge.textContent = this.accounts.length ? `${this.accounts.length} akun · ${online} VM online` : "Belum ada akun";
            }
            listCol.replaceChildren();
            if (!this.accounts.length) {
                listCol.append(this.el("p", "muted", "Belum ada akun muse.ai."));
                detailCol.replaceChildren(
                    this.el("h3", "sub-heading", "Mulai Hubungkan Agen"),
                    this.el("p", "muted", "Klik + Tambah Agen di atas untuk menempel cookie muse.ai atau login Email/OTP."),
                );
                return;
            }
            if (!this.selectedAgentId || !this.accounts.some((a) => a.id === this.selectedAgentId)) {
                this.selectedAgentId = this.accounts[0].id;
            }
            this.accounts.forEach((a, idx) => listCol.append(buildAgentListItem(this, a, idx, a.id === this.selectedAgentId)));
            const idx = this.accounts.findIndex((a) => a.id === this.selectedAgentId);
            if (idx >= 0) this.renderAgentDetail(detailCol, this.accounts[idx], idx);
        },

        renderAgentDetail(box, a, idx) {
            const activeTab = this.agentDetailTab || "profile";
            const body = this.el("div", "detail-body");
            const featOut = this.el("div", "agent-feature-out");
            featOut.hidden = true;
            if (activeTab === "profile") this.fillDetailProfile(body, a, featOut);
            else if (activeTab === "power" && typeof this.fillDetailPower === "function") this.fillDetailPower(body, a);
            else if (activeTab === "perms" && typeof this.fillDetailPermsCenter === "function") this.fillDetailPermsCenter(body, a);
            else if (activeTab === "ops" && typeof this.fillDetailOps === "function") this.fillDetailOps(body, a);
            else if (activeTab === "quota") this.fillDetailQuotaReferral(body, a, featOut);
            else if (activeTab === "network") this.fillDetailNetwork(body, a);
            else this.fillDetailPerms(body, a, featOut);
            body.append(featOut);
            box.replaceChildren(buildDetailHeader(this, a, idx), buildDetailTabs(this, box, a, idx, activeTab), body);
        },

        fillDetailProfile(body, a, featOut) {
            const u = this.usageById?.[a.id];
            const stats = this.el("div", "kpi-strip agent-stats-strip");
            for (const [lbl, val] of [
                ["Status VM", a.status === "online" ? "Online" : "Siap"],
                ["Exit IP", a.last_exit_ip || "Belum diuji"],
                ["Kode Referral", a.referral_code || "Belum ada"],
                ["Token Hari Ini", u ? `≈${this.fmtTokens(u.today?.est_tokens || 0)}` : "≈0"],
            ]) {
                const c = this.el("div", "kpi-chip");
                c.append(this.el("small", "muted", lbl), this.el("strong", "mono agent-stat-val", val));
                stats.append(c);
            }
            const ledger = this.el("div", "ledger-list");
            ledger.append(buildEmailRow(this, a));
            const rows = [
                ["Maskot Cadangan", a.avatar_style || "cat"],
                ["VM ID", a.vm_id || "Belum terdeteksi"],
                ["Proxy Khusus", a.proxy_url || "Langsung (tanpa proxy)"],
                ["Auto-Approve", a.auto_allow ? "Aktif (tindakan rutin)" : "Nonaktif"],
            ];
            for (const [k, v] of rows) {
                const r = this.el("div", "ledger-row");
                r.append(this.el("small", "muted", k), this.el("span", "mono detail-meta-val", v));
                ledger.append(r);
            }
            const roleCard = typeof this.buildRoleEditorCard === "function" ? this.buildRoleEditorCard(a) : null;
            const acts = this.el("div", "row-gap");
            const chatBtn = this.el("button", "btn primary sm btn-magnetic", "Buka Meja 1-on-1");
            chatBtn.type = "button";
            chatBtn.addEventListener("click", () => { this.switchView("chat"); this.openDirectChat(a); });
            const talkBtn = this.el("button", "btn soft sm");
            talkBtn.type = "button";
            setBtnIconLabel(talkBtn, "mic", "Talk to Muse", 14);
            talkBtn.addEventListener("click", () => this.openTalkModal?.(a));
            const upBtn = this.el("button", "btn soft sm", "Unggah Foto Avatar");
            upBtn.type = "button";
            upBtn.addEventListener("click", () => this.pickAvatarFile(a));
            const syncAvBtn = this.el("button", "btn soft sm", "Sync Avatar Muse");
            syncAvBtn.type = "button";
            syncAvBtn.addEventListener("click", async () => {
                syncAvBtn.textContent = "Menyinkron…";
                try {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/avatar/sync-muse`, { method: "POST" });
                    const nVid = Object.keys(r.avatar_videos || {}).length;
                    await this.loadAccounts();
                    this.toast(`Avatar ${a.name} disinkron${nVid ? ` (+${nVid} animasi gerak)` : ""}.`);
                } catch (e) { this.toast(e.message, true); } finally { syncAvBtn.textContent = "Sync Avatar Muse"; }
            });
            const aiAvBtn = this.el("button", "btn soft sm", "Minta Agent Pilih Avatar");
            aiAvBtn.type = "button";
            aiAvBtn.addEventListener("click", () => this.runFeature(a, "avatar", featOut));
            const wakeBtn = this.el("button", "btn soft sm", "Bangunkan VM");
            wakeBtn.type = "button";
            wakeBtn.addEventListener("click", async () => {
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/wake`, { method: "POST" });
                this.toast(`${a.name}: ${r.detail || "Wake dikirim"}`, !r.ok);
            });
            acts.append(chatBtn, talkBtn, syncAvBtn, upBtn, aiAvBtn, wakeBtn);
            body.append(stats, ...(roleCard ? [roleCard] : []), ledger, acts);
        },

        fillDetailQuotaReferral(body, a, featOut) {
            const u = this.usageById?.[a.id];
            const qBox = this.el("div", "detail-section");
            qBox.append(this.el("h4", "section-mini", "Kuota & Pemakaian Token"));
            qBox.append(u ? this.buildUsageCard(u, true) : this.el("p", "muted", "Belum ada data token lokal. Buka halaman Kuota untuk sync."));
            const qActs = this.el("div", "row-gap");
            const askBtn = this.el("button", "btn primary sm", "Cek Kuota via Agent");
            askBtn.type = "button";
            askBtn.addEventListener("click", () => this.askAgentForQuota(a));
            const syncBtn = this.el("button", "btn soft sm", "Coba Sync Langsung");
            syncBtn.type = "button";
            syncBtn.addEventListener("click", () => this.runFeature(a, "quota", featOut));
            qActs.append(askBtn, syncBtn);
            qBox.append(qActs);
            body.append(qBox, this.buildReferralCard(a));
        },

        fillDetailNetwork(body, a) {
            const sec = this.el("div", "detail-section");
            sec.append(
                this.el("h4", "section-mini", "Koneksi & Proxy Akun"),
                this.el("div", "detail-kv-line mono", a.proxy_url || "Langsung (tanpa proxy khusus)"),
                this.el("small", "muted", a.last_exit_ip ? `Exit IP terakhir: ${a.last_exit_ip}${a.last_exit_country ? " (" + a.last_exit_country + ")" : ""}` : "Exit IP belum diuji"),
            );
            const acts = this.el("div", "row-gap");
            const testBtn = this.el("button", "btn primary sm", a.proxy_url ? "Tes Rute Proxy" : "Atur Proxy…");
            testBtn.type = "button";
            testBtn.addEventListener("click", () => this.runAgentProxyTest(a));
            const poolBtn = this.el("button", "btn soft sm", "Buka Pool Proxy & VPN");
            poolBtn.type = "button";
            poolBtn.addEventListener("click", () => this.switchView("network"));
            acts.append(testBtn, poolBtn);
            sec.append(acts);
            const resBox = typeof this.buildResilienceBox === "function" ? this.buildResilienceBox(a) : null;
            body.append(sec, ...(resBox ? [resBox] : []));
        },

        fillDetailPerms(body, a, featOut) {
            const sec = this.el("div", "detail-section");
            sec.append(this.el("h4", "section-mini", "Izin & Alat Langsung (0 Token)"));
            const aaRow = this.el("div", "row-gap");
            const aaBtn = this.el("button", `btn sm ${a.auto_allow ? "primary" : "soft"}`, a.auto_allow ? "Auto-Approve: ON" : "Auto-Approve: OFF");
            aaBtn.type = "button";
            aaBtn.addEventListener("click", async () => {
                try {
                    await this.api(`/api/accounts/${encodeURIComponent(a.id)}/auto-allow`, { method: "POST", body: JSON.stringify({ on: !a.auto_allow }) });
                    await this.loadAccounts();
                    this.toast(`Auto-Approve ${a.name}: ${!a.auto_allow ? "aktif" : "mati"}.`);
                } catch (e) { this.toast(e.message, true); }
            });
            const credBtn = this.el("button", "btn soft sm", "Kotak Kredensial");
            credBtn.type = "button";
            credBtn.addEventListener("click", () => this.openCredentialBoxForm(a, featOut));
            aaRow.append(aaBtn, credBtn);
            const directRow = this.el("div", "row-gap");
            for (const [action, label] of [["status", "Status"], ["goals", "Goal"], ["schedules", "Jadwal"], ["health", "Kesehatan VM"]]) {
                const b = this.el("button", "btn soft sm", label);
                b.type = "button";
                b.addEventListener("click", () => this.runFeature(a, action, featOut));
                directRow.append(b);
            }
            sec.append(aaRow, directRow);
            body.append(sec);
        },

        buildReferralCard(account) {
            const card = this.el("div", "detail-section referral-card ref-card-compact");
            const head = this.el("div", "row-between");
            const titleWrap = this.el("div", "");
            titleWrap.append(this.el("h4", "section-mini", account.name));
            if (account.linked_email) titleWrap.append(this.el("small", "muted mono", account.linked_email));
            const redeemed = Boolean(account.has_redeemed_invite);
            head.append(titleWrap, this.el("span", `redeem-badge ${redeemed ? "is-done" : "is-eligible"}`, redeemed ? "Sudah Redeem" : "Bisa Redeem"));

            const codeVal = account.referral_code || "";
            const codeRow = this.el("div", "ref-code-row");
            const codeEl = codeVal
                ? this.el("div", "referral-code mono", codeVal)
                : this.el("p", "referral-empty muted", "Belum ada kode tersimpan");
            codeRow.append(codeEl);
            if (codeVal) {
                const copyBtn = this.el("button", "btn soft sm", "Salin");
                copyBtn.type = "button";
                copyBtn.addEventListener("click", async () => {
                    await navigator.clipboard.writeText(codeVal).catch(() => {});
                    copyBtn.textContent = "Tersalin ✓";
                    setTimeout(() => { copyBtn.textContent = "Salin"; }, 1800);
                });
                codeRow.append(copyBtn);
            }
            card.append(head, codeRow);
            const metaLine = referralMetaText(account);
            if (metaLine) card.append(this.el("small", "muted", metaLine));

            const probeOut = this.el("div", "probe-out");
            probeOut.hidden = true;
            const det = this.el("details", "ref-manage-details");
            const body = this.el("div", "ref-manage-body");
            body.append(
                buildInviteRedeemBox(this, account),
                buildReferralActions(this, account, probeOut),
                buildReferralManualForm(this, account, codeVal),
                probeOut,
            );
            det.append(this.el("summary", "", "Kelola & Redeem"), body);
            card.append(det);
            return card;
        },

        renderReferralOverview() {
            const sum = document.getElementById("quotaSummaryStrip");
            if (sum) renderQuotaKpis(this, sum);
            const box = document.getElementById("referralOverview");
            if (!box) return;
            box.replaceChildren();
            const museAccts = (this.accounts || []).filter((a) => (a.kind || "muse") === "muse");
            if (!museAccts.length) {
                box.append(this.el("p", "muted", "Belum ada akun muse.ai."));
                return;
            }
            box.append(this.el("div", "ref-rule-banner", "Aturan Muse: klaim kode invite di Settings → General dalam 48 jam setelah akun dibuat (bonus ~1B token)."));
            for (const a of museAccts) box.append(this.buildReferralCard(a));
        },
};

export function attachViews(AppClass) {
    Object.assign(AppClass.prototype, viewMethods);
}
