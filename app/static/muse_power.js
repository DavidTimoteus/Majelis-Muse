// Muse VM Kontrol Muse & Unified Izin & Alat Console (v9.5.0)
// Kontrol Muse: File VM Explorer (.md), Memory Studio, Browser & Subagents, Aktivitas & Config.
// Izin & Alat: Sentinel & Approval, Connectors, Credentials Vault, Skills & Goals VM.
// Strictly safe DOM nodes only.

const VM_FILES = [
    "SOUL.md", "IDENTITY.md", "AGENTS.md", "USER.md",
    "MEMORY.md", "TOOLS.md", "HEARTBEAT.md", "PROACTIVE_PREFERENCES.md",
];

const POWER_SECTIONS = [
    ["files", "File VM (.md)"],
    ["memory", "Memory Studio"],
    ["browser", "Browser & Subagents"],
    ["activity", "Aktivitas & Config"],
];

const PERMS_SECTIONS = [
    ["sentinel", "Sentinel & Approval"],
    ["connectors", "Connectors"],
    ["vault", "Credentials Vault"],
    ["skills_goals", "Skills & Goals VM"],
];

function isDeletableVmPath(path) {
    return /^memory\/[A-Za-z0-9._-]+\.md$/.test(path) || /^skills\/[a-z0-9][a-z0-9_-]{0,47}\/SKILL\.md$/.test(path);
}

function buildVmFolderChips(app, a, onPick) {
    const wrap = app.el("div", "row-gap");
    const extraBox = app.el("div", "row-gap power-file-pills");
    const loadDir = async (dir) => {
        extraBox.replaceChildren(app.el("small", "muted", `Memindai folder ${dir}/…`));
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-files?path=${encodeURIComponent(dir)}`);
            const entries = (r.entries || []).filter((e) => e.name && (String(e.name).endsWith(".md") || e.type === "dir"));
            extraBox.replaceChildren();
            if (!entries.length) { extraBox.append(app.el("small", "muted", `Tidak ada file di ${dir}/.`)); return; }
            for (const e of entries) {
                const name = String(e.name);
                const full = dir === "skills" && e.type === "dir" ? `skills/${name}/SKILL.md` : `${dir}/${name}`;
                const b = app.el("button", "tab-pill", full);
                b.type = "button";
                b.addEventListener("click", () => onPick(full));
                extraBox.append(b);
            }
        } catch (err) {
            extraBox.replaceChildren(app.el("small", "error-line", err.message));
        }
    };
    for (const [dir, lbl] of [["memory", "Jelajahi memory/"], ["skills", "Jelajahi skills/"]]) {
        const b = app.el("button", "btn soft sm", lbl);
        b.type = "button";
        b.addEventListener("click", () => loadDir(dir));
        wrap.append(b);
    }
    return { wrap, extraBox };
}

async function renderFilesPane(app, a, pane) {
    pane.replaceChildren();
    let activeFile = app._powerFile || "SOUL.md";
    let dirty = false;
    let previewOn = false;
    const pills = app.el("div", "row-gap power-file-pills");
    const status = app.el("small", "muted", "Pilih file lalu edit langsung di VM. Pintasan: Ctrl+S untuk simpan.");
    const editor = document.createElement("textarea");
    editor.className = "mono power-editor";
    editor.rows = 11;
    editor.placeholder = "Memuat isi file dari Muse VM…";
    const preview = app.el("div", "power-md-preview");
    preview.hidden = true;
    const delBtn = app.el("button", "btn danger sm", "Hapus File");
    delBtn.type = "button";
    delBtn.hidden = true;

    const setDirty = (val) => {
        dirty = val;
        if (val && !status.textContent.endsWith("· belum disimpan")) status.textContent += " · belum disimpan";
    };

    const loadFile = async (fn) => {
        activeFile = fn;
        app._powerFile = fn;
        dirty = false;
        delBtn.hidden = !isDeletableVmPath(fn);
        pills.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.fn === fn));
        status.textContent = `Membaca ${fn} dari VM ${a.name}…`;
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-file?path=${encodeURIComponent(fn)}`);
            editor.value = r.content || "";
            if (previewOn) preview.textContent = editor.value || "(kosong)";
            status.textContent = `${fn} dimuat (${editor.value.length} karakter).`;
        } catch (e) {
            editor.value = "";
            status.textContent = `Gagal membaca ${fn}: ${e.message}`;
        }
    };

    const saveFile = async () => {
        try {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-file`, {
                method: "PUT",
                body: JSON.stringify({ path: activeFile, content: editor.value, append: false }),
            });
            dirty = false;
            status.textContent = `${activeFile} tersimpan langsung di VM ${a.name}.`;
            app.toast(`${activeFile} berhasil diperbarui.`);
        } catch (e) {
            status.textContent = `Gagal simpan: ${e.message}`;
            app.toast(e.message, true);
        }
    };

    editor.addEventListener("input", () => setDirty(true));
    editor.addEventListener("keydown", (ev) => {
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
            ev.preventDefault();
            saveFile();
        }
    });

    for (const fn of VM_FILES) {
        const b = app.el("button", `tab-pill${fn === activeFile ? " active" : ""}`, fn);
        b.type = "button";
        b.dataset.fn = fn;
        b.addEventListener("click", () => {
            if (dirty && !window.confirm("Perubahan belum disimpan. Pindah file?")) return;
            loadFile(fn);
        });
        pills.append(b);
    }

    const folderUi = buildVmFolderChips(app, a, loadFile);
    const prevBtn = app.el("button", "btn soft sm", "Preview Teks");
    prevBtn.type = "button";
    prevBtn.addEventListener("click", () => {
        previewOn = !previewOn;
        editor.hidden = previewOn;
        preview.hidden = !previewOn;
        preview.textContent = editor.value || "(kosong)";
        prevBtn.textContent = previewOn ? "Kembali Edit" : "Preview Teks";
    });
    const reloadBtn = app.el("button", "btn soft sm", "Muat Ulang");
    reloadBtn.type = "button";
    reloadBtn.addEventListener("click", () => loadFile(activeFile));
    const saveBtn = app.el("button", "btn primary sm", "Simpan ke VM");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", saveFile);
    delBtn.addEventListener("click", async () => {
        if (!window.confirm(`Hapus file "${activeFile}" dari VM?`)) return;
        try {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-file?path=${encodeURIComponent(activeFile)}`, { method: "DELETE" });
            app.toast(`${activeFile} dihapus.`);
            loadFile("SOUL.md");
        } catch (e) { app.toast(e.message, true); }
    });
    const acts = app.el("div", "row-gap");
    acts.append(reloadBtn, prevBtn, saveBtn, delBtn);
    pane.append(pills, folderUi.wrap, folderUi.extraBox, editor, preview, acts, status);
    await loadFile(activeFile);
}

function buildMemoryToolsCard(app, a) {
    const card = app.el("div", "power-card");
    card.append(app.el("h4", "section-mini", "Pencarian & Pemeliharaan Memory (0 Token)"));
    const searchRow = app.el("div", "row-gap");
    const qIn = document.createElement("input");
    qIn.type = "search"; qIn.placeholder = "Cari isi memori semantik…";
    const sBtn = app.el("button", "btn soft sm", "Cari");
    sBtn.type = "button";
    const out = app.el("div", "org-row-list");
    sBtn.addEventListener("click", async () => {
        const query = qIn.value.trim();
        if (!query) return;
        out.replaceChildren(app.el("small", "muted", "Mencari di memori VM…"));
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/memory/search`, {
                method: "POST", body: JSON.stringify({ query, limit: 10 }),
            });
            const hits = r.results || r.hits || r.matches || [];
            out.replaceChildren();
            if (!hits.length) { out.append(app.el("small", "muted", "Tidak ada kecocokan.")); return; }
            for (const h of hits) {
                const txt = typeof h === "string" ? h : (h.text || h.snippet || h.content || JSON.stringify(h));
                out.append(app.el("div", "agent-feature-line", String(txt).slice(0, 260)));
            }
        } catch (e) { out.replaceChildren(app.el("small", "error-line", e.message)); }
    });
    searchRow.append(qIn, sBtn);
    const maintRow = app.el("div", "row-gap");
    for (const [ep, lbl] of [["reindex", "Reindex Memory"], ["consolidate", "Konsolidasi Memory"]]) {
        const b = app.el("button", "btn soft sm", lbl);
        b.type = "button";
        b.addEventListener("click", async () => {
            b.disabled = true;
            try {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/memory/${ep}`, { method: "POST" });
                app.toast(`${lbl} selesai.`);
            } catch (e) { app.toast(e.message, true); } finally { b.disabled = false; }
        });
        maintRow.append(b);
    }
    card.append(searchRow, out, maintRow);
    return card;
}

function renderMemoryPane(app, a, pane) {
    pane.replaceChildren();
    const expCard = app.el("div", "power-card");
    expCard.append(
        app.el("h4", "section-mini", "Backup & Restore Memory (.zip)"),
        app.el("small", "muted", "Unduh SOUL.md, IDENTITY.md, AGENTS.md, USER.md, MEMORY.md, dan memory/*.md."),
    );
    const expLink = app.el("a", "btn primary sm", "Download Memory (.zip)");
    expLink.href = `/api/accounts/${encodeURIComponent(a.id)}/memory/export`;
    expLink.download = `${a.name}-memory.zip`;
    expCard.append(expLink);

    const impCard = app.el("div", "power-card");
    const row = app.el("div", "row-gap");
    const targetSel = document.createElement("select");
    for (const f of ["MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "AGENTS.md"]) {
        const o = document.createElement("option"); o.value = f; o.textContent = f; targetSel.append(o);
    }
    const modeSel = document.createElement("select");
    for (const [v, l] of [["true", "Tambahkan (Append)"], ["false", "Timpa (Overwrite)"]]) {
        const o = document.createElement("option"); o.value = v; o.textContent = l; modeSel.append(o);
    }
    const fileIn = document.createElement("input");
    fileIn.type = "file"; fileIn.accept = ".zip,.md,.txt";
    const status = app.el("small", "muted", "");
    const upBtn = app.el("button", "btn soft sm", "Upload & Import");
    upBtn.type = "button";
    upBtn.addEventListener("click", async () => {
        const f = fileIn.files?.[0];
        if (!f) { app.toast("Pilih file .zip atau .md dulu.", true); return; }
        const fd = new FormData();
        fd.append("file", f); fd.append("target", targetSel.value); fd.append("append", modeSel.value);
        try {
            const res = await fetch(`/api/accounts/${encodeURIComponent(a.id)}/memory/import-file`, { method: "POST", body: fd, credentials: "same-origin" });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
            status.textContent = `Berhasil menulis ${(data.written || []).length} file · reindex=${data.reindexed ? "OK" : "skip"}.`;
            app.toast("Memory diimpor ke Muse.");
        } catch (e) { status.textContent = `Gagal impor: ${e.message}`; app.toast(e.message, true); }
    });
    row.append(targetSel, modeSel);
    impCard.append(app.el("h4", "section-mini", "Import Memory ke Muse"), row, fileIn, upBtn, status);
    pane.append(buildMemoryToolsCard(app, a), expCard, impCard);
}

function buildBrowserTaskRow(app, a, t, reloadFn) {
    const tid = t.task_id || t.id || "";
    const row = app.el("div", "org-data-row");
    const meta = app.el("div", "org-data-meta");
    meta.append(app.el("strong", "", t.title || tid || "Browser Task"), app.el("small", "muted mono", `${t.status || "active"} · ${tid}`));
    const btns = app.el("div", "row-gap");
    for (const [act, lbl] of [["takeover", "Take Over"], ["release", "Release"], ["stop", "Stop"]]) {
        const b = app.el("button", `btn sm ${act === "stop" ? "danger" : (act === "takeover" ? "primary" : "soft")}`, lbl);
        b.type = "button";
        b.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/browser/${encodeURIComponent(tid)}/${act}`, { method: "POST" });
            app.toast(`Browser task ${tid}: ${act} selesai.`);
            reloadFn();
        });
        btns.append(b);
    }
    row.append(meta, btns);
    return row;
}

function fillSubagentsBox(app, subBox, sData) {
    const rawSubs = sData.subagents;
    const subs = Array.isArray(rawSubs) ? rawSubs : (rawSubs?.subagents || rawSubs?.items || []);
    subBox.replaceChildren(app.el("h4", "section-mini", `Subagents VM (${subs.length})`));
    if (!subs.length) subBox.append(app.el("small", "muted", "Tidak ada subagent berjalan di VM."));
    for (const s of subs) {
        subBox.append(app.el("div", "agent-feature-line", `${s.name || s.id || "subagent"} · ${s.status || "active"}`));
    }
}

async function renderBrowserPane(app, a, pane) {
    const clearAuto = () => { if (app._browserPollTimer) { clearInterval(app._browserPollTimer); app._browserPollTimer = null; } };
    clearAuto();
    const body = app.el("div", "org-row-list");
    const subBox = app.el("div", "power-card");
    const loadOnce = async () => {
        try {
            const [bData, sData] = await Promise.all([
                app.api(`/api/accounts/${encodeURIComponent(a.id)}/browser`),
                app.api(`/api/accounts/${encodeURIComponent(a.id)}/subagents`).catch(() => ({ subagents: null })),
            ]);
            const tasks = [...(bData.tasks || []), ...(bData.computer_control_tasks || [])];
            body.replaceChildren();
            if (!tasks.length) body.append(app.el("p", "muted", "Tidak ada browser task aktif saat ini."));
            for (const t of tasks) body.append(buildBrowserTaskRow(app, a, t, loadOnce));
            fillSubagentsBox(app, subBox, sData);
        } catch (e) {
            body.replaceChildren(app.el("p", "error-line", e.message));
        }
    };
    const bar = app.el("div", "row-gap");
    const rf = app.el("button", "btn soft sm", "Refresh"); rf.type = "button"; rf.addEventListener("click", loadOnce);
    const autoBtn = app.el("button", "btn soft sm", "Auto-Refresh 5s: OFF"); autoBtn.type = "button";
    autoBtn.addEventListener("click", () => {
        if (app._browserPollTimer) { clearAuto(); autoBtn.textContent = "Auto-Refresh 5s: OFF"; return; }
        app._browserPollTimer = setInterval(loadOnce, 5000);
        autoBtn.textContent = "Auto-Refresh 5s: ON";
    });
    bar.append(rf, autoBtn);
    pane.replaceChildren(bar, body, subBox);
    await loadOnce();
}

async function renderActivityPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Membaca aktivitas & config VM (0 token)…"));
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-activity`);
        pane.replaceChildren();
        const rawAct = data.activity;
        const items = Array.isArray(rawAct) ? rawAct : (rawAct?.items || rawAct?.activities || rawAct?.events || []);
        const actCard = app.el("div", "power-card");
        actCard.append(app.el("h4", "section-mini", `Aktivitas VM Terbaru (${items.length})`));
        if (!items.length) actCard.append(app.el("small", "muted", "Belum ada log aktivitas terbaru."));
        for (const it of items.slice(0, 20)) {
            const label = it.summary || it.title || it.action || it.kind || JSON.stringify(it).slice(0, 120);
            actCard.append(app.el("div", "agent-feature-line", label));
        }
        const cfgCard = app.el("div", "power-card");
        const pre = app.el("pre", "mono ops-json-out");
        pre.textContent = JSON.stringify(data.config || {}, null, 2).slice(0, 2000);
        cfgCard.append(app.el("h4", "section-mini", "Ringkasan Config VM (Read-only)"), pre);
        pane.append(actCard, cfgCard);
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

function buildSentinelLedger(app, a, perms, pendingLen) {
    const ledger = app.el("div", "ledger-list");
    for (const [k, v] of [
        ["HITL Mode (Sentinel)", String(perms.hitl_mode || "-")],
        ["Network Default", String(perms.network_default || "-")],
        ["Auto-Approve Majelis (2.5s)", a.auto_allow ? "AKTIF" : "NONAKTIF"],
        ["Approval Tertunda", String(pendingLen)],
    ]) {
        const r = app.el("div", "ledger-row");
        r.append(app.el("small", "muted", k), app.el("span", "org-pill mono", v));
        ledger.append(r);
    }
    return ledger;
}

function buildPendingApprovalsBox(app, a, pending, reloadFn) {
    if (!pending.length) return null;
    const wrap = app.el("div", "org-row-list");
    for (const p of pending) {
        const row = app.el("div", "org-data-row");
        const meta = app.el("div", "org-data-meta");
        meta.append(app.el("strong", "", `${p.host || "VM"} ${p.path || ""}`), app.el("small", "muted", p.purpose_summary || p.approval_id || ""));
        const btns = app.el("div", "row-gap");
        for (const [dec, lbl] of [["allow_once", "Allow"], ["allow_always", "Always"], ["deny", "Deny"]]) {
            const b = app.el("button", `btn sm ${dec === "deny" ? "danger" : "soft"}`, lbl);
            b.type = "button";
            b.addEventListener("click", async () => {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/approvals/${encodeURIComponent(p.approval_id)}/decide`, {
                    method: "POST", body: JSON.stringify({ decision: dec }),
                });
                reloadFn();
            });
            btns.append(b);
        }
        row.append(meta, btns);
        wrap.append(row);
    }
    return wrap;
}

function buildActiveRulesBox(app, a, rules, reloadFn) {
    if (!rules.length) return null;
    const wrap = app.el("div", "org-row-list");
    for (const rule of rules.slice(0, 20)) {
        const row = app.el("div", "org-data-row");
        const meta = app.el("div", "org-data-meta");
        meta.append(app.el("strong", "mono", rule.host || rule.pattern || rule.id || "Rule"), app.el("small", "muted", rule.scope || rule.decision || ""));
        const rev = app.el("button", "btn danger sm", "Cabut");
        rev.type = "button";
        rev.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions/revoke`, {
                method: "POST", body: JSON.stringify({ rule_id: String(rule.id || rule.rule_id || ""), host: String(rule.host || "") }),
            });
            reloadFn();
        });
        row.append(meta, rev);
        wrap.append(row);
    }
    return wrap;
}

function buildApprovalHistoryBox(app, hist) {
    if (!hist.length) return null;
    const det = app.el("details", "quota-raw-details");
    det.append(app.el("summary", "", `Riwayat Approval (${hist.length})`));
    const ul = app.el("div", "org-row-list");
    for (const h of hist.slice(0, 15)) {
        ul.append(app.el("div", "agent-feature-line", `${h.decision || "-"} · ${h.host || h.summary || h.approval_id || ""}`));
    }
    det.append(ul);
    return det;
}

async function renderSentinelPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Membaca status nyata SERVICE_SENTINEL…"));
    const reload = () => renderSentinelPane(app, a, pane);
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions`);
        const perms = data.permissions || {};
        const pending = data.approvals?.pending_approvals || data.approvals?.pending || [];
        const activeRules = data.active?.rules || data.active?.permissions || (Array.isArray(data.active) ? data.active : []);
        const hist = data.history?.history || data.history?.items || (Array.isArray(data.history) ? data.history : []);
        const acts = app.el("div", "row-gap");
        const aaBtn = app.el("button", `btn sm ${a.auto_allow ? "primary" : "soft"}`, a.auto_allow ? "Auto-Approve: ON" : "Auto-Approve: OFF");
        aaBtn.type = "button";
        aaBtn.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/auto-allow`, { method: "POST", body: JSON.stringify({ on: !a.auto_allow }) });
            await app.loadAccounts();
        });
        const autoBtn = app.el("button", "btn primary sm", "Setujui Pending Sekarang");
        autoBtn.type = "button";
        autoBtn.addEventListener("click", async () => {
            try {
                const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/approvals/auto-run`, { method: "POST" });
                app.toast(`${r.count || 0} approval aman disetujui.`); reload();
            } catch (e) { app.toast(e.message, true); }
        });
        const modeSel = document.createElement("select");
        for (const m of ["full", "balanced", "strict"]) {
            const o = document.createElement("option"); o.value = m; o.textContent = `HITL: ${m}`; o.selected = perms.hitl_mode === m; modeSel.append(o);
        }
        const applyBtn = app.el("button", "btn soft sm", "Terapkan"); applyBtn.type = "button";
        applyBtn.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions/mode`, { method: "POST", body: JSON.stringify({ mode: modeSel.value }) });
            app.toast(`Mode HITL → ${modeSel.value}.`); reload();
        });
        const resetBtn = app.el("button", "btn danger sm", "Reset Rules"); resetBtn.type = "button";
        resetBtn.addEventListener("click", async () => {
            if (!window.confirm("Reset seluruh aturan izin Sentinel ke default?")) return;
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions/reset`, { method: "POST" });
            app.toast("Aturan Sentinel direset."); reload();
        });
        acts.append(aaBtn, autoBtn, modeSel, applyBtn, resetBtn);
        pane.replaceChildren(buildSentinelLedger(app, a, perms, pending.length), acts);
        const pBox = buildPendingApprovalsBox(app, a, pending, reload);
        if (pBox) pane.append(app.el("h4", "section-mini", "Approval Tertunda"), pBox);
        const rBox = buildActiveRulesBox(app, a, activeRules, reload);
        if (rBox) pane.append(app.el("h4", "section-mini", `Aturan Aktif (${activeRules.length})`), rBox);
        const hBox = buildApprovalHistoryBox(app, hist);
        if (hBox) pane.append(hBox);
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

function buildConnectorRow(app, a, c, reloadFn) {
    const isConn = Boolean(c.connected || c.status === "connected");
    const row = app.el("div", "org-data-row");
    const meta = app.el("div", "org-data-meta");
    meta.append(app.el("strong", "", c.name || c.id), app.el("small", "muted", c.description || c.id));
    const btns = app.el("div", "row-gap");
    if (isConn) {
        const rec = app.el("button", "btn soft sm", "Reconnect"); rec.type = "button";
        rec.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/connectors/${encodeURIComponent(c.id)}/reconnect`, { method: "POST" });
            app.toast(`${c.name} di-reconnect.`);
        });
        btns.append(rec);
    }
    const act = isConn ? "disconnect" : "connect";
    const btn = app.el("button", `btn sm ${isConn ? "danger" : "soft"}`, isConn ? "Putus" : "Hubungkan");
    btn.type = "button";
    btn.addEventListener("click", async () => {
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/connectors/${encodeURIComponent(c.id)}/${act}`, { method: "POST" });
            const url = r.auth_url || r.result?.auth_url || r.result?.url || "";
            if (url && url.startsWith("http")) { window.open(url, "_blank", "noopener,noreferrer"); return; }
            app.toast(`${c.name}: ${act} selesai.`); reloadFn();
        } catch (err) { app.toast(err.message, true); }
    });
    btns.append(btn);
    row.append(meta, btns);
    return row;
}

async function renderConnectorsPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Memuat daftar connector asli muse.ai…"));
    const reload = () => renderConnectorsPane(app, a, pane);
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/connectors`);
        const all = data.connectors || [];
        let filterMode = "all";
        const search = document.createElement("input");
        search.type = "search"; search.placeholder = `Cari dari ${all.length} connector muse.ai…`;
        const filters = app.el("div", "row-gap");
        const list = app.el("div", "org-row-list power-scroll");
        const draw = () => {
            const q = search.value.trim().toLowerCase();
            const shown = all.filter((c) => {
                const isConn = Boolean(c.connected || c.status === "connected");
                if (filterMode === "connected" && !isConn) return false;
                if (filterMode === "available" && isConn) return false;
                return !q || String(c.name || c.id || "").toLowerCase().includes(q) || String(c.description || "").toLowerCase().includes(q);
            }).slice(0, 40);
            list.replaceChildren(...shown.map((c) => buildConnectorRow(app, a, c, reload)));
        };
        for (const [m, lbl] of [["all", "Semua"], ["connected", "Terhubung"], ["available", "Belum Terhubung"]]) {
            const b = app.el("button", `tab-pill${m === filterMode ? " active" : ""}`, lbl); b.type = "button";
            b.addEventListener("click", () => {
                filterMode = m;
                filters.querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
                draw();
            });
            filters.append(b);
        }
        search.addEventListener("input", draw);
        pane.replaceChildren(filters, search, list);
        draw();
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

async function renderVaultPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Membaca SERVICE_AUTHD credentials vault…"));
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/credentials`);
        const creds = data.credentials || [];
        pane.replaceChildren();
        const formCard = app.el("div", "power-card");
        const heading = app.el("h4", "section-mini", "Tambah / Edit Kredensial Custom");
        const nameIn = document.createElement("input"); nameIn.type = "text"; nameIn.placeholder = "Nama (mis. my.api_key)";
        const domIn = document.createElement("input"); domIn.type = "text"; domIn.placeholder = "Domains dipisah koma";
        const placeSel = document.createElement("select");
        for (const [v, l] of [["bearer_header", "Bearer Header"], ["custom_header", "Custom Header"], ["query_param", "Query Param"]]) {
            const o = document.createElement("option"); o.value = v; o.textContent = l; placeSel.append(o);
        }
        const headerIn = document.createElement("input"); headerIn.type = "text"; headerIn.placeholder = "Nama Header/Param"; headerIn.hidden = true;
        placeSel.addEventListener("change", () => { headerIn.hidden = placeSel.value === "bearer_header"; });
        const valIn = document.createElement("input"); valIn.type = "password"; valIn.placeholder = "Secret / API key baru";
        const saveBtn = app.el("button", "btn primary sm", "Simpan ke Vault"); saveBtn.type = "button";
        saveBtn.addEventListener("click", async () => {
            const domains = domIn.value.split(",").map((s) => s.trim()).filter(Boolean);
            if (!nameIn.value.trim() || !domains.length || !valIn.value.trim()) { app.toast("Isi nama, domain, dan secret.", true); return; }
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/credentials`, {
                method: "POST",
                body: JSON.stringify({ name: nameIn.value.trim(), domains, value: valIn.value.trim(), placement: placeSel.value, header_or_param: headerIn.value.trim(), key_name: placeSel.value === "bearer_header" ? "Authorization" : (headerIn.value.trim() || "api_key") }),
            });
            app.toast("Kredensial tersimpan."); renderVaultPane(app, a, pane);
        });
        formCard.append(heading, nameIn, domIn, placeSel, headerIn, valIn, saveBtn);
        pane.append(formCard);
        const list = app.el("div", "org-row-list");
        for (const c of creds) {
            const row = app.el("div", "org-data-row");
            const meta = app.el("div", "org-data-meta");
            meta.append(app.el("strong", "mono", c.name || "-"), app.el("small", "muted", (c.domains || []).slice(0, 4).join(", ") || "-"));
            const btns = app.el("div", "row-gap");
            if (c.source !== "dynamic_credential") {
                const editBtn = app.el("button", "btn soft sm", "Edit"); editBtn.type = "button";
                editBtn.addEventListener("click", () => { nameIn.value = c.name || ""; domIn.value = (c.domains || []).join(", "); valIn.focus(); });
                btns.append(editBtn);
            }
            const del = app.el("button", "btn danger sm", "Hapus"); del.type = "button";
            del.addEventListener("click", async () => {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/credentials/${encodeURIComponent(c.name)}`, { method: "DELETE" });
                renderVaultPane(app, a, pane);
            });
            btns.append(del); row.append(meta, btns); list.append(row);
        }
        pane.append(creds.length ? list : app.el("p", "muted", "Belum ada kredensial di vault."));
    } catch (e) { pane.replaceChildren(app.el("p", "error-line", e.message)); }
}

function buildVmSkillsCard(app, a, skills, reloadFn) {
    const skCard = app.el("div", "power-card");
    skCard.append(app.el("h4", "section-mini", `Skills Terpasang di VM (${skills.length})`));
    if (!skills.length) skCard.append(app.el("small", "muted", "Belum ada daftar skill dari VM."));
    for (const s of skills) {
        const sid = String(s.skill_id || s.id || s.name || "");
        const disabled = Boolean(s.disabled);
        const row = app.el("div", "org-data-row skill-toggle-row");
        const meta = app.el("div", "org-data-meta");
        meta.append(app.el("strong", "", s.name || sid), app.el("small", "muted", s.description || (disabled ? "Nonaktif" : "Aktif")));
        const tog = app.el("button", `btn sm ${disabled ? "primary" : "soft"}`, disabled ? "Aktifkan" : "Nonaktifkan");
        tog.type = "button";
        tog.addEventListener("click", async () => {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-skills/toggle`, {
                method: "POST", body: JSON.stringify({ skill_id: sid, disabled: !disabled }),
            });
            reloadFn();
        });
        row.append(meta, tog); skCard.append(row);
    }
    return skCard;
}

function buildVmGoalsCard(app, a, goals, reloadFn) {
    const glCard = app.el("div", "power-card");
    glCard.append(app.el("h4", "section-mini", `Goals Aktif VM (${goals.length})`));
    if (!goals.length) glCard.append(app.el("small", "muted", "Belum ada goal aktif di VM."));
    for (const g of goals) {
        const gid = String(g.id || g.goal_id || "");
        const row = app.el("div", "org-data-row");
        const meta = app.el("div", "org-data-meta");
        meta.append(app.el("strong", "", g.title || g.name || gid), app.el("small", "muted", g.status || "active"));
        const del = app.el("button", "btn danger sm", "Hapus"); del.type = "button";
        del.addEventListener("click", async () => {
            if (!window.confirm(`Hapus goal "${g.title || gid}"?`)) return;
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-goals/${encodeURIComponent(gid)}`, { method: "DELETE" });
            reloadFn();
        });
        row.append(meta, del); glCard.append(row);
    }
    return glCard;
}

async function renderSkillsGoalsPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Membaca Skills & Goals aktif langsung dari VM (0 token)…"));
    const reload = () => renderSkillsGoalsPane(app, a, pane);
    try {
        const [skData, glData] = await Promise.all([
            app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-skills`).catch(() => ({ skills: [] })),
            app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-goals`).catch(() => ({ goals: [] })),
        ]);
        const skills = skData.skills || skData.items || [];
        const goals = glData.goals || glData.items || [];
        pane.replaceChildren(buildVmSkillsCard(app, a, skills, reload), buildVmGoalsCard(app, a, goals, reload));
    } catch (e) { pane.replaceChildren(app.el("p", "error-line", e.message)); }
}

function buildTabbedConsole(app, body, sections, stateKey, renderMap) {
    let active = app[stateKey] || sections[0][0];
    if (!renderMap[active]) active = sections[0][0];
    const nav = app.el("div", "row-gap power-subnav");
    const pane = app.el("div", "power-pane");
    const loadSection = (id) => {
        if (app._browserPollTimer) { clearInterval(app._browserPollTimer); app._browserPollTimer = null; }
        active = id;
        app[stateKey] = id;
        nav.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.sec === id));
        renderMap[id](pane);
    };
    for (const [id, label] of sections) {
        const b = app.el("button", `tab-pill${id === active ? " active" : ""}`, label);
        b.type = "button"; b.dataset.sec = id;
        b.addEventListener("click", () => loadSection(id));
        nav.append(b);
    }
    body.append(nav, pane);
    loadSection(active);
}

export function attachMusePower(AppClass) {
    Object.assign(AppClass.prototype, {
        fillDetailPower(body, a) {
            buildTabbedConsole(this, body, POWER_SECTIONS, "_powerSection", {
                files: (p) => renderFilesPane(this, a, p),
                memory: (p) => renderMemoryPane(this, a, p),
                browser: (p) => renderBrowserPane(this, a, p),
                activity: (p) => renderActivityPane(this, a, p),
            });
        },
        fillDetailPermsCenter(body, a) {
            buildTabbedConsole(this, body, PERMS_SECTIONS, "_permsSection", {
                sentinel: (p) => renderSentinelPane(this, a, p),
                connectors: (p) => renderConnectorsPane(this, a, p),
                vault: (p) => renderVaultPane(this, a, p),
                skills_goals: (p) => renderSkillsGoalsPane(this, a, p),
            });
        },
    });
}
