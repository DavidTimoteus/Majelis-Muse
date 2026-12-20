// Dense Account Matrix Table View + Bulk Actions (v9.3.0)
// Safe DOM construction only.

function acctQuotaPct(app, acct) {
    const q = app.usageById?.[acct.id]?.quota;
    if (q && q.weekly_used_pct !== null && q.weekly_used_pct !== undefined) return Number(q.weekly_used_pct);
    return null;
}

function acctStatusLabel(acct) {
    if (!acct.enabled) return { text: "Tidur", cls: "muted" };
    if (acct.status === "online") return { text: "Online", cls: "ok" };
    if (acct.status === "error") return { text: "Error", cls: "danger" };
    return { text: "Siap", cls: "" };
}

function sortMatrixAccounts(app, rows, sortKey, dir) {
    const mul = dir === "desc" ? -1 : 1;
    return [...rows].sort((a, b) => {
        if (sortKey === "quota") return mul * ((acctQuotaPct(app, a) ?? -1) - (acctQuotaPct(app, b) ?? -1));
        if (sortKey === "latency") return mul * ((a.latency_ms || 999999) - (b.latency_ms || 999999));
        if (sortKey === "status") return mul * String(acctStatusLabel(a).text).localeCompare(String(acctStatusLabel(b).text));
        return mul * String(a.name || "").localeCompare(String(b.name || ""));
    });
}

function buildMatrixBulkBar(app, selectedIds) {
    const bar = app.el("div", "matrix-bulk-bar");
    bar.append(app.el("strong", "mono", `${selectedIds.length} dipilih`));
    const acts = app.el("div", "row-gap");
    const runBulk = async (label, fn) => {
        if (!selectedIds.length) { app.toast("Centang minimal 1 akun dulu.", true); return; }
        let ok = 0;
        for (const id of selectedIds) {
            try { await fn(id); ok += 1; } catch (_) {}
        }
        app.toast(`${label}: ${ok}/${selectedIds.length} akun selesai.`, ok === 0);
        await app.loadAccounts();
        app.renderAgentsMatrix();
    };
    const specs = [
        ["Uji VM", "btn soft sm", (id) => app.api(`/api/accounts/${encodeURIComponent(id)}/test`, { method: "POST" })],
        ["Tidurkan", "btn soft sm", (id) => app.api(`/api/accounts/${encodeURIComponent(id)}/enabled`, { method: "PUT", body: JSON.stringify({ enabled: false }) })],
        ["Bangunkan", "btn soft sm", (id) => app.api(`/api/accounts/${encodeURIComponent(id)}/enabled`, { method: "PUT", body: JSON.stringify({ enabled: true }) })],
        ["Auto-Failover Proxy", "btn soft sm", (id) => app.api(`/api/accounts/${encodeURIComponent(id)}/proxy/auto-failover`, { method: "POST" })],
        ["Sync Kuota", "btn primary sm", (id) => app.api(`/api/accounts/${encodeURIComponent(id)}/usage/sync`, { method: "POST" })],
    ];
    for (const [label, cls, fn] of specs) {
        const b = app.el("button", cls, label);
        b.type = "button";
        b.addEventListener("click", () => runBulk(label, fn));
        acts.append(b);
    }
    bar.append(acts);
    return bar;
}

function buildMatrixHeader(app, allIds) {
    const thead = document.createElement("thead");
    const tr = document.createElement("tr");
    const chkTh = document.createElement("th");
    const allChk = document.createElement("input");
    allChk.type = "checkbox";
    allChk.setAttribute("aria-label", "Pilih semua akun");
    const sel = app._matrixSelected || new Set();
    allChk.checked = allIds.length > 0 && allIds.every((id) => sel.has(id));
    allChk.addEventListener("change", () => {
        app._matrixSelected = allChk.checked ? new Set(allIds) : new Set();
        app.renderAgentsMatrix();
    });
    chkTh.append(allChk);
    tr.append(chkTh);

    for (const [key, label] of [
        ["name", "Akun"],
        ["status", "Status"],
        ["quota", "Kuota %"],
        ["", "Ekstra Token"],
        ["latency", "Latensi"],
        ["", "Proxy"],
        ["", "Referral"],
        ["", "Aksi"],
    ]) {
        const th = document.createElement("th");
        if (key) {
            const btn = app.el("button", "matrix-sort-btn", label + (app._matrixSortKey === key ? (app._matrixSortDir === "desc" ? " ↓" : " ↑") : ""));
            btn.type = "button";
            btn.addEventListener("click", () => {
                if (app._matrixSortKey === key) app._matrixSortDir = app._matrixSortDir === "asc" ? "desc" : "asc";
                else { app._matrixSortKey = key; app._matrixSortDir = "asc"; }
                app.renderAgentsMatrix();
            });
            th.append(btn);
        } else {
            th.textContent = label;
        }
        tr.append(th);
    }
    thead.append(tr);
    return thead;
}

function buildMatrixRow(app, acct, idx) {
    const sel = app._matrixSelected || (app._matrixSelected = new Set());
    const tr = document.createElement("tr");
    if (!acct.enabled) tr.classList.add("is-sleeping");

    const tdChk = document.createElement("td");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = sel.has(acct.id);
    cb.setAttribute("aria-label", `Pilih ${acct.name}`);
    cb.addEventListener("change", () => {
        if (cb.checked) sel.add(acct.id);
        else sel.delete(acct.id);
        app.renderAgentsMatrix();
    });
    tdChk.append(cb);

    const tdName = document.createElement("td");
    const nameWrap = app.el("div", "matrix-name-cell");
    nameWrap.append(app.avatarNode(acct, idx, 24, { animated: false }));
    const meta = app.el("div", "org-data-meta");
    meta.append(app.el("strong", "", acct.name), app.el("small", "muted", acct.desk_role || "Agen Muse"));
    nameWrap.append(meta);
    tdName.append(nameWrap);

    const st = acctStatusLabel(acct);
    const tdStatus = document.createElement("td");
    tdStatus.append(app.el("span", `org-pill mono ${st.cls}`, st.text));

    const q = app.usageById?.[acct.id]?.quota || {};
    const pct = acctQuotaPct(app, acct);
    const tdQuota = app.el("td", "mono", pct !== null ? `${pct}%` : "—");
    const tdExtra = app.el("td", "mono", q.additional_left_short || q.additional_left || "—");
    const tdLat = app.el("td", "mono", acct.latency_ms ? `${acct.latency_ms}ms` : "—");
    const tdProxy = app.el("td", "mono muted", acct.proxy_url ? "Proxy" : "Direct");
    const tdRef = app.el("td", "mono", acct.referral_code || "—");

    const tdAct = document.createElement("td");
    const chatBtn = app.el("button", "btn soft sm", "Chat");
    chatBtn.type = "button";
    chatBtn.addEventListener("click", () => app.openDirectChat(acct));
    tdAct.append(chatBtn);

    tr.append(tdChk, tdName, tdStatus, tdQuota, tdExtra, tdLat, tdProxy, tdRef, tdAct);
    return tr;
}

const matrixMethods = {
    initAgentsMatrix() {
        this._agentsViewMode = localStorage.getItem("majelis.agentsViewMode") || "cards";
        this._matrixSortKey = "name";
        this._matrixSortDir = "asc";
        this._matrixSelected = new Set();
        this._matrixFilter = "";
        const btn = document.getElementById("agentsViewModeBtn");
        btn?.addEventListener("click", () => {
            this._agentsViewMode = this._agentsViewMode === "matrix" ? "cards" : "matrix";
            localStorage.setItem("majelis.agentsViewMode", this._agentsViewMode);
            this.syncAgentsViewMode();
        });
        this.syncAgentsViewMode();
    },

    syncAgentsViewMode() {
        const isMatrix = this._agentsViewMode === "matrix";
        const shell = document.querySelector("#page-agents .agents-shell");
        const mat = document.getElementById("agentsMatrixView");
        const btn = document.getElementById("agentsViewModeBtn");
        if (shell) shell.hidden = isMatrix;
        if (mat) mat.hidden = !isMatrix;
        if (btn) btn.textContent = isMatrix ? "Tampilan: Tabel" : "Tampilan: Kartu";
        if (isMatrix) this.renderAgentsMatrix();
    },

    renderAgentsMatrix() {
        const root = document.getElementById("agentsMatrixView");
        if (!root) return;
        const q = (this._matrixFilter || "").trim().toLowerCase();
        const filtered = (this.accounts || []).filter((a) => (
            !q || a.name.toLowerCase().includes(q) || (a.desk_role || "").toLowerCase().includes(q)
            || (a.linked_email || "").toLowerCase().includes(q)
        ));
        const rows = sortMatrixAccounts(this, filtered, this._matrixSortKey || "name", this._matrixSortDir || "asc");
        const sel = this._matrixSelected || (this._matrixSelected = new Set());
        const activeIds = rows.map((a) => a.id);

        const filterRow = this.el("div", "row-between matrix-toolbar");
        const inp = document.createElement("input");
        inp.type = "search";
        inp.placeholder = "Filter akun, peran, atau email…";
        inp.value = this._matrixFilter || "";
        inp.addEventListener("input", () => {
            this._matrixFilter = inp.value;
            const pos = inp.selectionStart;
            this.renderAgentsMatrix();
            const nextInp = root.querySelector("input[type='search']");
            if (nextInp) { nextInp.focus(); nextInp.setSelectionRange(pos, pos); }
        });
        filterRow.append(inp, this.el("small", "muted mono", `${rows.length} akun`));

        const bulk = buildMatrixBulkBar(this, Array.from(sel).filter((id) => this.accounts.some((a) => a.id === id)));
        const tableWrap = this.el("div", "matrix-table-wrap");
        const table = this.el("table", "matrix-table");
        const tbody = document.createElement("tbody");
        rows.forEach((a, idx) => tbody.append(buildMatrixRow(this, a, idx)));
        table.append(buildMatrixHeader(this, activeIds), tbody);
        tableWrap.append(table);

        root.replaceChildren(filterRow, bulk, tableWrap);
    },
};

export function attachAgentsMatrix(AppClass) {
    Object.assign(AppClass.prototype, matrixMethods);
}
