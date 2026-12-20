// Full-Stage Organisasi AI Views — Bento Grid, Live Constellation SVG & Hairline Ledgers (v7.0)
// Strictly safe DOM/SVG construction (zero HTML strings).

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
}

function setOrgTabActive(app, tabName) {
    document.querySelectorAll("[data-org-tab]").forEach((btn) => {
        const active = btn.dataset.orgTab === tabName;
        btn.classList.toggle("active-feat", active);
        btn.setAttribute("aria-pressed", String(active));
    });
    app?.syncOrgGlider?.();
}

function makeKpiGrid(app, items) {
    const strip = app.el("div", "kpi-strip");
    for (const [label, value, tone] of items) {
        const chip = app.el("div", `kpi-chip${tone ? " " + tone : ""}`);
        chip.append(app.el("small", "muted", label), app.el("strong", "mono", String(value)));
        strip.append(chip);
    }
    return strip;
}

function makePill(app, text, cls = "") {
    return app.el("span", `org-pill mono${cls ? " " + cls : ""}`, text);
}

function makeLabeledField(app, labelText, control) {
    const wrap = app.el("div", "org-field");
    wrap.append(app.el("label", "", labelText), control);
    return wrap;
}

function makeTextInput(placeholder, value = "", maxLen = 120) {
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = placeholder;
    input.maxLength = maxLen;
    if (value) input.value = value;
    return input;
}

function buildSparklineBars(values) {
    const svg = svgEl("svg", { viewBox: "0 0 120 32", class: "spark-svg", "aria-hidden": "true" });
    const data = values.length ? values : [18, 28, 22, 30, 24, 31, 20, 27, 29, 25];
    const max = Math.max(...data, 1);
    const gap = 120 / data.length;
    data.forEach((v, i) => {
        const h = Math.max(4, Math.round((v / max) * 26));
        svg.append(svgEl("rect", {
            x: (i * gap + 1).toFixed(1),
            y: String(30 - h),
            width: Math.max(3, gap - 4).toFixed(1),
            height: String(h),
            rx: "2",
            class: i === data.length - 1 ? "spark-bar live" : "spark-bar",
        }));
    });
    return svg;
}

function drawCurvedEdge(svg, x1, y1, x2, y2, active) {
    const cx = (x1 + x2) / 2;
    const d = `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`;
    svg.append(svgEl("path", { d, class: "topo-edge-base" }));
    svg.append(svgEl("path", { d, class: active ? "topo-edge-flow active" : "topo-edge-flow" }));
}

function buildAgentNodePositions(items, x, height) {
    const n = Math.max(1, items.length);
    return items.map((item, i) => ({
        item,
        x,
        y: n === 1 ? height / 2 : 52 + (i * (height - 104)) / (n - 1),
    }));
}

function buildAgentTopologyCanvas(app, accounts, rooms) {
    const card = app.el("div", "bento-cell topo-card");
    const top = app.el("div", "topo-head");
    top.append(
        app.el("span", "mono drawer-eyebrow", "LIVE CONSTELLATION"),
        makePill(app, `${accounts.filter((a) => a.status === "online").length}/${accounts.length} terhubung`, "ok"),
    );
    const stage = app.el("div", "topo-stage");
    const W = 640;
    const H = 240;
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "topo-svg", role: "img", "aria-label": "Peta koneksi tim agen muse.ai" });

    const agList = accounts.slice(0, 5);
    const rmList = (rooms || []).slice(0, 4);
    const hubPt = { x: 92, y: H / 2 };
    const agNodes = buildAgentNodePositions(agList, 310, H);
    const rmNodes = buildAgentNodePositions(rmList, 540, H);

    for (const ag of agNodes) drawCurvedEdge(svg, hubPt.x + 28, hubPt.y, ag.x - 24, ag.y, ag.item.status === "online");
    for (const rm of rmNodes) {
        const src = agNodes.find((a) => (rm.item.members || []).includes(a.item.name)) || agNodes[0];
        if (src) drawCurvedEdge(svg, src.x + 24, src.y, rm.x - 26, rm.y, rm.item.kind === "group");
    }

    // Core Studio Node
    const core = svgEl("g", { transform: `translate(${hubPt.x}, ${hubPt.y})` });
    core.append(
        svgEl("circle", { r: "34", class: "topo-halo" }),
        svgEl("circle", { r: "26", class: "topo-node-core" }),
    );
    const coreTxt = svgEl("text", { y: "4", "text-anchor": "middle", class: "topo-core-label" });
    coreTxt.textContent = "M";
    const coreSub = svgEl("text", { y: "44", "text-anchor": "middle", class: "topo-sub-label" });
    coreSub.textContent = "MAJELIS CORE";
    core.append(coreTxt, coreSub);
    svg.append(core);

    // Agent Nodes (clickable -> Agents view)
    agNodes.forEach(({ item, x, y }) => {
        const g = svgEl("g", { transform: `translate(${x}, ${y})`, class: "topo-clickable" });
        g.append(
            svgEl("circle", { r: "22", class: item.status === "online" ? "topo-node-agent online" : "topo-node-agent" }),
        );
        const init = svgEl("text", { y: "4", "text-anchor": "middle", class: "topo-node-txt" });
        init.textContent = (item.name || "A").slice(0, 2).toUpperCase();
        const lbl = svgEl("text", { y: "36", "text-anchor": "middle", class: "topo-sub-label" });
        lbl.textContent = (item.name || "Agen").slice(0, 14);
        g.append(init, lbl);
        g.addEventListener("click", () => { app.selectedAgentId = item.id; app.switchView("agents"); });
        svg.append(g);
    });

    // Room Nodes (clickable -> Chat room)
    rmNodes.forEach(({ item, x, y }) => {
        const g = svgEl("g", { transform: `translate(${x}, ${y})`, class: "topo-clickable" });
        g.append(svgEl("rect", { x: "-34", y: "-16", width: "68", height: "32", rx: "10", class: "topo-node-room" }));
        const lbl = svgEl("text", { y: "4", "text-anchor": "middle", class: "topo-room-txt" });
        lbl.textContent = (item.name || "Room").slice(0, 10);
        g.append(lbl);
        g.addEventListener("click", () => { app.switchView("chat"); app.selectRoom(item.id); });
        svg.append(g);
    });

    stage.append(svg);
    const foot = app.el("div", "topo-foot");
    foot.append(
        app.el("small", "muted", "Klik node agen atau ruang untuk melompat langsung."),
        app.el("span", "mono topo-meta", `${accounts.length} AGEN · ${rmList.length} RUANG`),
    );
    card.append(top, stage, foot);
    return card;
}

function buildHeroTelemetryBento(app, d) {
    const pool = d.pool || {};
    const card = app.el("div", "bento-cell telemetry-card");
    const online = (d.accounts || []).filter((a) => a.status === "online").length;
    const total = (d.accounts || []).length;
    const big = app.el("div", "hero-stat-block");
    big.append(
        app.el("span", "mono drawer-eyebrow", "VM ONLINE"),
        app.el("div", "hero-num mono", `${online}/${total}`),
        app.el("small", "muted", `Pool siap ${pool.ready ?? 0}/${pool.total ?? 0} · ${d.rooms ?? 0} ruang aktif`),
    );
    const latWrap = app.el("div", "telemetry-spark-wrap");
    const latHead = app.el("div", "row-between");
    latHead.append(app.el("small", "muted", "Latensi rata-rata"), app.el("strong", "mono", `${pool.avg_latency_ms ?? 0} ms`));
    const latVals = (d.accounts || []).map((a) => Number(a.latency_ms || 0)).filter((v) => v > 0);
    latWrap.append(latHead, buildSparklineBars(latVals.length >= 4 ? latVals : [320, 480, 410, 620, 540, 720, 680, Number(pool.avg_latency_ms || 500)]));

    const miniRow = app.el("div", "telemetry-mini-grid");
    for (const [k, v] of [
        ["MANDOR", String(d.mandor ?? 0)],
        ["KARYAWAN", String(d.karyawan ?? 0)],
        ["ABNORMAL", String(pool.abnormal ?? 0)],
    ]) {
        const cell = app.el("div", "telemetry-mini-cell");
        cell.append(app.el("small", "mono muted", k), app.el("strong", "mono", v));
        miniRow.append(cell);
    }
    card.append(big, latWrap, miniRow);
    return card;
}

function renderDashboardAccounts(app, accounts) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Status Tim Agen"));
    if (!accounts.length) {
        card.append(app.el("p", "muted", "Belum ada akun muse.ai terhubung."));
        return card;
    }
    const list = app.el("div", "ledger-list");
    for (const a of accounts) {
        const row = app.el("div", "ledger-row");
        const main = app.el("div", "org-data-main");
        const full = app.accounts.find((x) => x.id === a.id);
        const idx = Math.max(0, app.accounts.findIndex((x) => x.id === a.id));
        if (full) main.append(app.avatarNode(full, idx, 32));
        const info = app.el("div", "org-data-meta");
        info.append(app.el("strong", "", a.name), app.el("small", "muted", `${a.desk_role || "Agen Muse"}${a.error ? " · " + a.error : ""}`));
        main.append(info);
        const tags = app.el("div", "org-pill-row");
        tags.append(makePill(app, a.org_role === "mandor" ? "Mandor" : "Karyawan"));
        if (a.proxy) tags.append(makePill(app, "Proxy"));
        tags.append(makePill(app, a.status || "idle", a.status === "online" ? "ok" : (a.status === "error" ? "danger" : "")));
        row.append(main, tags);
        list.append(row);
    }
    card.append(list);
    return card;
}

function renderDashboardStats(app, d) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Ringkasan Operasional"));
    const tasks = Object.entries(d.tasks || {});
    const decisions = Object.entries(d.decisions || {});
    const tRow = app.el("div", "org-pill-row");
    if (tasks.length) for (const [k, v] of tasks) tRow.append(makePill(app, `${k}: ${v}`, k === "done" ? "ok" : ""));
    else tRow.append(app.el("small", "muted", "Belum ada tugas aktif."));
    const dRow = app.el("div", "org-pill-row");
    if (decisions.length) for (const [k, v] of decisions) dRow.append(makePill(app, `${k}: ${v}`, k === "approved" ? "ok" : (k === "proposed" ? "warn" : "")));
    else dRow.append(app.el("small", "muted", "Belum ada keputusan menunggu."));
    const pool = d.pool || {};
    const pRow = app.el("div", "org-pill-row");
    pRow.append(
        makePill(app, `Siap ${pool.ready ?? 0}/${pool.total ?? 0}`, "ok"),
        makePill(app, `Cooldown ${pool.cooldown ?? 0}`, pool.cooldown ? "warn" : ""),
    );
    if (pool.highest_quota?.name) pRow.append(makePill(app, `Terlonggar: ${pool.highest_quota.name}`));
    card.append(
        app.el("span", "org-group-label mono", "TUGAS"), tRow,
        app.el("span", "org-group-label mono", "KEPUTUSAN MAJELIS"), dRow,
        app.el("span", "org-group-label mono", "KESEHATAN POOL"), pRow,
    );
    return card;
}

function buildCoordRoomList(app, rooms) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Ruang Aktif"));
    if (!rooms.length) {
        card.append(app.el("p", "muted", "Belum ada ruang kerja."));
        return card;
    }
    const list = app.el("div", "ledger-list");
    for (const r of rooms) {
        const row = app.el("button", "ledger-row clickable");
        row.type = "button";
        const info = app.el("div", "org-data-meta");
        info.append(app.el("strong", "", r.name), app.el("small", "muted", (r.members || []).join(", ") || "Tanpa anggota"));
        const tags = app.el("div", "org-pill-row");
        tags.append(makePill(app, r.kind === "direct" ? "1-on-1" : "Tim"), makePill(app, r.auto_mode || "none"));
        if (r.auto_allow) tags.append(makePill(app, "auto-approve", "ok"));
        row.append(info, tags);
        row.addEventListener("click", () => { app.switchView("chat"); app.selectRoom(r.id); });
        list.append(row);
    }
    card.append(list);
    return card;
}

function buildCoordPendingCard(app, tasks, decisions) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Tugas & Keputusan Terbuka"));
    if (!tasks.length && !decisions.length) {
        card.append(app.el("p", "muted", "Semua beres — tidak ada tugas terbuka atau keputusan menunggu."));
        return card;
    }
    const list = app.el("div", "ledger-list");
    for (const t of tasks.slice(0, 8)) {
        const row = app.el("div", "ledger-row");
        const info = app.el("div", "org-data-meta");
        info.append(app.el("strong", "", `${t.code || "#" + t.id} · ${t.title}`), app.el("small", "muted", t.assignee ? `PJ: ${t.assignee}` : "Belum ditugaskan"));
        row.append(info, makePill(app, t.status, t.status === "stuck" ? "danger" : "warn"));
        list.append(row);
    }
    for (const dec of decisions.slice(0, 5)) {
        const row = app.el("div", "ledger-row");
        const info = app.el("div", "org-data-meta");
        info.append(app.el("strong", "", dec.title), app.el("small", "muted", "Keputusan Majelis menunggu"));
        row.append(info, makePill(app, "menunggu", "warn"));
        list.append(row);
    }
    card.append(list);
    return card;
}

function buildCoordCreateCard(app) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Buat Ruang Koordinasi"));
    const nameIn = makeTextInput("Nama ruang koordinasi", "Koordinasi Tim", 64);
    const modeSel = document.createElement("select");
    modeSel.setAttribute("aria-label", "Mode koordinasi");
    for (const [v, label] of [["majelis", "Musyawarah Majelis 3 fase"], ["discuss", "Diskusi bebas"], ["relay", "Relay bergiliran"], ["none", "Manual (@tag)"]]) {
        const o = document.createElement("option");
        o.value = v; o.textContent = label; modeSel.append(o);
    }
    const memberBox = app.el("div", "coord-members");
    const checks = app.accounts.map((a) => {
        const lbl = app.el("label", "check-item");
        const cb = document.createElement("input");
        cb.type = "checkbox"; cb.checked = a.enabled !== 0; cb.value = a.id;
        lbl.append(cb, app.el("span", "", a.name));
        memberBox.append(lbl);
        return cb;
    });
    const createBtn = app.el("button", "btn primary sm btn-magnetic", "Buat Ruang Koordinasi");
    createBtn.type = "button";
    createBtn.addEventListener("click", async () => {
        const ids = checks.filter((c) => c.checked).map((c) => c.value);
        if (!nameIn.value.trim() || !ids.length) { app.toast("Isi nama ruang dan pilih minimal satu Muse.", true); return; }
        try {
            const r = await app.api("/api/rooms", {
                method: "POST",
                body: JSON.stringify({
                    name: nameIn.value.trim(), kind: "group", member_ids: ids, auto_mode: modeSel.value,
                    brief: "Ruang koordinasi antar Muse: berbagi ide, membagi tugas, melaporkan hasil. Pemilik menentukan arah.",
                }),
            });
            const newId = r.room?.id || r.id || r.room_id;
            if (newId) { app.switchView("chat"); await app.loadRooms(); await app.selectRoom(newId); }
        } catch (e) { app.toast(e.message, true); }
    });
    const diskusiBtn = app.el("button", "btn soft sm", "Buka Diskusi Cepat");
    diskusiBtn.type = "button";
    diskusiBtn.addEventListener("click", () => app.openDiskusiRoom());
    const acts = app.el("div", "row-gap");
    acts.append(createBtn, diskusiBtn);
    const grid = app.el("div", "org-form-row");
    grid.append(makeLabeledField(app, "Nama Ruang", nameIn), makeLabeledField(app, "Alur Kolaborasi", modeSel));
    card.append(grid, app.el("label", "", "Anggota Muse"), memberBox, acts);
    return card;
}

function buildCoordBroadcastCard(app) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", "Broadcast ke Semua Akun"), app.el("small", "muted", "Kirim satu pesan arahan ke seluruh ruang direct akun muse.ai sekaligus."));
    const bcIn = makeTextInput("Tulis pesan broadcast ke semua akun Muse…", "", 4000);
    const bcBtn = app.el("button", "btn soft sm", "Kirim Broadcast");
    bcBtn.type = "button";
    bcBtn.addEventListener("click", async () => {
        const text = bcIn.value.trim();
        if (!text) { app.toast("Isi pesan broadcast dulu.", true); return; }
        try {
            const r = await app.api("/api/broadcast", { method: "POST", body: JSON.stringify({ title: text }) });
            bcIn.value = "";
            app.toast(`Broadcast terkirim ke ${r.sent}/${r.accounts} ruang direct.`);
        } catch (e) { app.toast(`Broadcast gagal: ${e.message}`, true); }
    });
    const inline = app.el("div", "org-inline-submit");
    inline.append(bcIn, bcBtn);
    card.append(inline);
    return card;
}

function buildEmployeeHealthCard(app, h, idx, templates = null) {
    const card = app.el("div", "bento-cell org-section-card");
    const head = app.el("div", "row-between");
    const idWrap = app.el("div", "agent-card-left");
    const full = app.accounts.find((x) => x.id === h.id);
    if (full) idWrap.append(app.avatarNode(full, idx, 38));
    const meta = app.el("div", "org-data-meta");
    meta.append(app.el("strong", "", h.name), app.el("small", "muted", h.desk_role || "Agen Muse"));
    idWrap.append(meta);
    const score = Math.max(0, Math.min(100, Number(h.health_score ?? 0)));
    const scoreTone = score >= 80 ? "ok" : (score >= 50 ? "warn" : "danger");
    head.append(idWrap, app.el("span", `hero-score mono ${scoreTone}`, String(score)));
    const track = app.el("div", "quota-track");
    const fill = app.el("div", `quota-fill ${scoreTone}`);
    fill.style.width = `${score}%`;
    track.append(fill);
    const pills = app.el("div", "org-pill-row");
    pills.append(makePill(app, h.org_role === "mandor" ? "Mandor" : "Karyawan"));
    if (h.latency_ms) pills.append(makePill(app, `${h.latency_ms}ms`));
    if (h.quota_alert) pills.append(makePill(app, `Kuota ${h.quota_alert}`, "danger"));
    if (h.cooldown) pills.append(makePill(app, "Cooldown", "warn"));
    if (h.shared_proxy) pills.append(makePill(app, "Proxy bersama", "warn"));
    if (h.needs_login) pills.append(makePill(app, "Perlu login ulang", "danger"));
    const quickRole = typeof app.buildQuickRoleControls === "function"
        ? app.buildQuickRoleControls(h, templates)
        : null;
    card.append(head, track, pills, ...(quickRole ? [quickRole] : []));
    return card;
}

function buildCreatorReferralBar(app, savedReferrals) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(
        app.el("h3", "sub-heading", "Bonus Referral 48 Jam"),
        app.el("small", "muted", "Klaim kode invite milik akunmu yang lain di Settings → General dalam 48 jam setelah akun baru dibuat (~1B token bonus)."),
    );
    if (!savedReferrals.length) {
        card.append(app.el("small", "muted", "Belum ada kode referral tersimpan — simpan di menu Kuota & Referral."));
        return card;
    }
    const list = app.el("div", "ledger-list");
    for (const ref of savedReferrals) {
        const row = app.el("div", "ledger-row");
        const meta = app.el("div", "org-data-meta");
        meta.append(
            app.el("strong", "mono", ref.code),
            app.el("small", "muted", `Dari ${ref.name}${ref.uses_left !== null && ref.uses_left !== undefined ? " · " + ref.uses_left + " sisa" : ""}`),
        );
        const copyBtn = app.el("button", "btn soft sm", "Salin");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", async () => {
            await navigator.clipboard.writeText(ref.code).catch(() => {});
            copyBtn.textContent = "Tersalin ✓";
            setTimeout(() => { copyBtn.textContent = "Salin"; }, 1800);
        });
        row.append(meta, copyBtn);
        list.append(row);
    }
    card.append(list);
    return card;
}

function buildBatchImportCard(app, skills) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(
        app.el("h3", "sub-heading", "Batch Import Akun (label | cookie | email)"),
        app.el("small", "muted", "Satu akun per baris (maks. 20). Format: NamaAkun | hatch_sess=... atau tempel cookie mentah."),
    );
    const roleSel = document.createElement("select");
    roleSel.setAttribute("aria-label", "Peran organisasi");
    for (const [v, lbl] of [["karyawan", "Karyawan"], ["mandor", "Mandor"]]) {
        const o = document.createElement("option"); o.value = v; o.textContent = lbl; roleSel.append(o);
    }
    const skillSel = document.createElement("select");
    skillSel.setAttribute("aria-label", "Template skill");
    const emptyOpt = document.createElement("option"); emptyOpt.value = ""; emptyOpt.textContent = "Tanpa skill template"; skillSel.append(emptyOpt);
    for (const s of skills || []) {
        const o = document.createElement("option"); o.value = String(s.id); o.textContent = `${s.name} (${s.desk_role})`; skillSel.append(o);
    }
    const proxyIn = makeTextInput("socks5://user:pass@host:port (opsional)", "", 300);
    const linesIn = document.createElement("textarea");
    linesIn.rows = 5;
    linesIn.placeholder = "Muse-US-1 | hatch_sess=... | akun1@email.com\nMuse-US-2 | hatch_sess=...";
    const outBox = app.el("div", "ledger-list");
    outBox.hidden = true;

    const impBtn = app.el("button", "btn primary sm btn-magnetic", "Impor Batch & Enkripsi");
    impBtn.type = "button";
    impBtn.addEventListener("click", async () => {
        if (!linesIn.value.trim()) { app.toast("Tempel minimal satu baris cookie dulu.", true); return; }
        impBtn.disabled = true;
        impBtn.textContent = "Mengimpor…";
        try {
            const payload = {
                lines: linesIn.value,
                org_role: roleSel.value,
                proxy_url: proxyIn.value.trim(),
                skill_template_id: skillSel.value ? Number(skillSel.value) : null,
            };
            const r = await app.api("/api/accounts/batch-import", { method: "POST", body: JSON.stringify(payload) });
            outBox.hidden = false;
            outBox.replaceChildren();
            for (const item of r.results || []) {
                const row = app.el("div", "ledger-row");
                row.append(
                    app.el("strong", "", item.label),
                    makePill(app, item.ok ? "OK" : (item.error || "Gagal"), item.ok ? "ok" : "danger"),
                );
                outBox.append(row);
            }
            app.toast(`Batch selesai: ${r.imported}/${r.total} akun tersimpan.`, r.imported === 0);
            if (r.imported) { linesIn.value = ""; await app.loadAccounts(); }
        } catch (e) {
            app.toast(`Batch gagal: ${e.message}`, true);
        } finally {
            impBtn.disabled = false;
            impBtn.textContent = "Impor Batch & Enkripsi";
        }
    });

    const singleBtn = app.el("button", "btn soft sm", "Pakai Form Email / OTP");
    singleBtn.type = "button";
    singleBtn.addEventListener("click", () => app.openAgentFormDrawer(null));

    const metaRow = app.el("div", "org-form-row");
    metaRow.append(makeLabeledField(app, "Peran", roleSel), makeLabeledField(app, "Skill Template", skillSel));
    const acts = app.el("div", "row-gap");
    acts.append(impBtn, singleBtn);
    card.append(metaRow, makeLabeledField(app, "Proxy Default Slot (opsional)", proxyIn), makeLabeledField(app, "Daftar Cookie", linesIn), acts, outBox);
    return card;
}

function appSplit(app, left, right) {
    const wrap = app.el("div", "page-split-2");
    wrap.append(left, right);
    return wrap;
}

function appElRow(app, left, right) {
    const row = app.el("div", "row-between");
    row.append(left, right);
    return row;
}

function buildUpdateCheckBtn(app) {
    const updBtn = app.el("button", "btn soft sm", "Cek Pembaruan GitHub");
    updBtn.type = "button";
    updBtn.addEventListener("click", async () => {
        updBtn.disabled = true; updBtn.textContent = "Mengecek…";
        try {
            const u = await app.api("/api/admin/updates/check");
            if (!u.ok) app.toast(u.detail || "Gagal mengecek pembaruan.", true);
            else if (u.update_available) app.toast(`Tersedia versi baru: v${u.latest_version} (sekarang v${u.current_version}).`);
            else if (u.source === "commit") app.toast(`Versi v${u.current_version} aktif · commit main terbaru: ${u.latest_version}.`);
            else app.toast(`Sudah versi terbaru (v${u.current_version}).`);
        } catch (e) { app.toast(e.message, true); } finally { updBtn.disabled = false; updBtn.textContent = "Cek Pembaruan GitHub"; }
    });
    return updBtn;
}

function buildBackupRow(app, bk, kb) {
    const row = app.el("div", "ledger-row");
    const right = app.el("div", "row-gap");
    const resBtn = app.el("button", "btn soft sm", "Pulihkan");
    resBtn.type = "button";
    resBtn.addEventListener("click", async () => {
        if (!window.confirm(`Pulihkan database dari ${bk.file}? Backup pengaman otomatis dibuat dulu.`)) return;
        resBtn.disabled = true; resBtn.textContent = "Memulihkan…";
        try {
            const r = await app.api("/api/admin/db/restore", { method: "POST", body: JSON.stringify({ file: bk.file }) });
            app.toast(`Database dipulihkan dari ${r.restored_from}. Backup pengaman: ${r.safety_backup}`);
            await app.loadAccounts();
            await app.loadRooms();
            app.loadDevTools();
        } catch (e) { app.toast(e.message, true); } finally { resBtn.disabled = false; resBtn.textContent = "Pulihkan"; }
    });
    right.append(app.el("small", "muted mono", kb(bk.bytes)), resBtn);
    row.append(app.el("span", "mono", bk.file), right);
    return row;
}

async function downloadEncryptedBackup(app, pw, btn) {
    if (pw.length < 8) { app.toast("Passphrase minimal 8 karakter.", true); return; }
    btn.disabled = true;
    try {
        const res = await fetch("/api/admin/db/export-encrypted", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Requested-With": "MajelisStudio" },
            body: JSON.stringify({ passphrase: pw }),
        });
        if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || `HTTP ${res.status}`); }
        const url = URL.createObjectURL(await res.blob());
        const a = document.createElement("a");
        a.href = url; a.download = "majelis-backup.mjbak"; a.click();
        URL.revokeObjectURL(url);
        app.toast("Backup terenkripsi .mjbak berhasil diunduh.");
    } catch (e) { app.toast(e.message, true); } finally { btn.disabled = false; }
}

async function uploadEncryptedBackup(app, file, pw, btn) {
    if (!file || !window.confirm(`Pulihkan database & kunci dari ${file.name}?`)) return;
    const fd = new FormData(); fd.append("file", file); fd.append("passphrase", pw);
    btn.disabled = true;
    try {
        const r = await app.api("/api/admin/db/import-encrypted", { method: "POST", body: fd });
        app.toast(`Backup terenkripsi dipulihkan (schema v${r.user_version ?? "?"}).`);
        await app.loadAccounts(); await app.loadRooms(); app.loadDevTools();
    } catch (e) { app.toast(e.message, true); } finally { btn.disabled = false; }
}

function buildEncryptedBackupRow(app) {
    const wrap = app.el("div", "row-gap");
    const pwIn = document.createElement("input");
    pwIn.type = "password";
    pwIn.placeholder = "Passphrase backup (.mjbak, min 8)";
    pwIn.setAttribute("aria-label", "Passphrase backup terenkripsi");
    const expBtn = app.el("button", "btn soft sm", "Ekspor .mjbak");
    expBtn.type = "button";
    expBtn.addEventListener("click", () => downloadEncryptedBackup(app, pwIn.value, expBtn));
    const fileIn = document.createElement("input");
    fileIn.type = "file"; fileIn.accept = ".mjbak"; fileIn.hidden = true;
    const impBtn = app.el("button", "btn soft sm", "Impor .mjbak");
    impBtn.type = "button";
    impBtn.addEventListener("click", () => {
        if (pwIn.value.length < 8) { app.toast("Isi passphrase dulu sebelum impor .mjbak.", true); return; }
        fileIn.click();
    });
    fileIn.addEventListener("change", () => {
        const f = fileIn.files?.[0]; fileIn.value = "";
        uploadEncryptedBackup(app, f, pwIn.value, impBtn);
    });
    wrap.append(pwIn, expBtn, impBtn, fileIn);
    return wrap;
}

function buildDbHealthCard(app, dbh) {
    const card = app.el("div", "bento-cell org-section-card");
    const head = app.el("div", "row-between");
    head.append(
        app.el("h3", "sub-heading", "Kesehatan & Backup Database SQLite"),
        makePill(app, dbh.ok ? "SEHAT (OK)" : "PERLU CEK", dbh.ok ? "ok" : "danger"),
    );
    const kb = (n) => `${Math.round((Number(n) || 0) / 1024)} KB`;
    const meta = app.el("div", "org-pill-row");
    meta.append(
        makePill(app, `Mode: ${String(dbh.journal_mode || "-").toUpperCase()}`),
        makePill(app, `FK: ${dbh.foreign_keys ? "ON" : "OFF"}`, dbh.foreign_keys ? "ok" : "danger"),
        makePill(app, `DB: ${kb(dbh.db_bytes)}`),
        makePill(app, `WAL: ${kb(dbh.wal_bytes)}`),
        makePill(app, `Schema v${dbh.user_version ?? 0}`),
        makePill(app, `Backup: ${(dbh.backups || []).length}`),
    );
    const acts = app.el("div", "row-gap");
    const bkBtn = app.el("button", "btn primary sm", "Backup Online Sekarang");
    bkBtn.type = "button";
    bkBtn.addEventListener("click", async () => {
        bkBtn.disabled = true; bkBtn.textContent = "Mem-backup…";
        try {
            const r = await app.api("/api/admin/db/backup", { method: "POST" });
            app.toast(`Backup aman dibuat: ${r.file} (${kb(r.bytes)}, integrity ${r.integrity}).`);
            app.loadDevTools();
        } catch (e) { app.toast(e.message, true); } finally { bkBtn.disabled = false; bkBtn.textContent = "Backup Online Sekarang"; }
    });
    const mtBtn = app.el("button", "btn soft sm", "Rapikan & Optimasi");
    mtBtn.type = "button";
    mtBtn.addEventListener("click", async () => {
        mtBtn.disabled = true; mtBtn.textContent = "Merapikan…";
        try {
            const r = await app.api("/api/admin/db/maintain", { method: "POST" });
            const o = r.orphans || {};
            app.toast(`Selesai: ${o.released_proxies || 0} proxy dilepas, ${r.pruned_usage || 0} log lama dirapikan.`);
            app.loadDevTools();
        } catch (e) { app.toast(e.message, true); } finally { mtBtn.disabled = false; mtBtn.textContent = "Rapikan & Optimasi"; }
    });
    acts.append(bkBtn, mtBtn, buildUpdateCheckBtn(app));
    const bkList = app.el("div", "ledger-list");
    for (const bk of (dbh.backups || []).slice(0, 5)) bkList.append(buildBackupRow(app, bk, kb));
    card.append(head, meta, acts, buildEncryptedBackupRow(app), ...(bkList.childElementCount ? [bkList] : [app.el("small", "muted", "Belum ada file backup online.")]));
    return card;
}

const orgMethods = {
    orgCard(title, lines) {
        const box = document.getElementById("orgPanel");
        const card = this.el("div", "bento-cell org-section-card");
        card.append(this.el("h3", "sub-heading", title));
        for (const line of lines) card.append(this.el("small", "muted", line));
        box.replaceChildren(card);
        return card;
    },

    async loadDashboard() {
        setOrgTabActive(this, "dashboard");
        const box = document.getElementById("orgPanel");
        const [d, coord] = await Promise.all([this.api("/api/dashboard"), this.api("/api/coordination").catch(() => ({ rooms: [] }))]);
        const hero = this.el("div", "bento-hero-grid");
        hero.append(buildAgentTopologyCanvas(this, d.accounts || [], coord.rooms || this.rooms || []), buildHeroTelemetryBento(this, d));
        box.replaceChildren(hero, appSplit(this, renderDashboardAccounts(this, d.accounts || []), renderDashboardStats(this, d)));
    },

    async loadCoordination() {
        setOrgTabActive(this, "coordination");
        const box = document.getElementById("orgPanel");
        const d = await this.api("/api/coordination");
        const kpis = makeKpiGrid(this, [
            ["Ruang Aktif", d.rooms.length, ""],
            ["Tugas Terbuka", d.open_tasks.length, d.open_tasks.length ? "warn" : ""],
            ["Keputusan Menunggu", d.pending_decisions.length, d.pending_decisions.length ? "warn" : ""],
            ["Akun Muse", this.accounts.length, ""],
        ]);
        const left = this.el("div", "org-col");
        left.append(buildCoordRoomList(this, d.rooms || []), buildCoordPendingCard(this, d.open_tasks || [], d.pending_decisions || []));
        const right = this.el("div", "org-col");
        right.append(buildCoordCreateCard(this), buildCoordBroadcastCard(this));
        box.replaceChildren(kpis, appSplit(this, left, right));
    },

    async loadEmployees() {
        setOrgTabActive(this, "employees");
        const box = document.getElementById("orgPanel");
        const [d, templates] = await Promise.all([
            this.api("/api/employees"),
            typeof this.preloadRoleTemplates === "function" ? this.preloadRoleTemplates() : Promise.resolve([]),
        ]);
        const grid = this.el("div", "org-card-grid");
        if (!d.health?.length) { box.replaceChildren(this.el("p", "muted", "Belum ada karyawan terdaftar.")); return; }
        d.health.forEach((h, idx) => grid.append(buildEmployeeHealthCard(this, h, idx, templates)));
        const frag = [grid];
        if (d.employees?.length) {
            const profiles = this.el("div", "bento-cell org-section-card");
            profiles.append(this.el("h3", "sub-heading", "Handle Karyawan"));
            const pills = this.el("div", "org-pill-row");
            for (const e of d.employees) pills.append(makePill(this, `@${e.handle} → ${e.account_name} (${e.desk_role})`));
            profiles.append(pills);
            frag.push(profiles);
        }
        box.replaceChildren(...frag);
    },

    async loadSkillCenter() {
        setOrgTabActive(this, "skills");
        const box = document.getElementById("orgPanel");
        const d = await this.api("/api/skills/templates");
        const listCard = this.el("div", "bento-cell org-section-card");
        listCard.append(this.el("h3", "sub-heading", "Template Skill Siap Pakai"));
        for (const t of d.templates || []) {
            const row = this.el("div", "skill-row");
            const meta = this.el("div", "org-data-meta");
            meta.append(this.el("strong", "", t.name), this.el("small", "muted", `${t.category} · ${t.desk_role}`));
            const sel = document.createElement("select");
            for (const a of this.accounts) { const opt = document.createElement("option"); opt.value = a.id; opt.textContent = a.name; sel.append(opt); }
            const btn = this.el("button", "btn soft sm", "Terapkan");
            btn.type = "button";
            btn.addEventListener("click", async () => {
                if (!sel.value) return;
                await this.api(`/api/accounts/${encodeURIComponent(sel.value)}/apply-skill/${t.id}`, { method: "POST" });
                btn.textContent = "Diterapkan ✓";
                this.toast(`Skill ${t.name} diterapkan.`);
            });
            row.append(meta, sel, btn);
            listCard.append(row);
        }
        const createCard = this.el("div", "bento-cell org-section-card");
        createCard.append(this.el("h3", "sub-heading", "Buat Skill Kustom"));
        const nameIn = makeTextInput("Mis. Riset Kompetitor", "", 64);
        const promptIn = document.createElement("textarea");
        promptIn.rows = 4;
        promptIn.placeholder = "Instruksi peran & gaya kerja agen saat skill ini diterapkan…";
        const createBtn = this.el("button", "btn primary sm btn-magnetic", "Simpan Skill");
        createBtn.type = "button";
        createBtn.addEventListener("click", async () => {
            if (!nameIn.value.trim() || !promptIn.value.trim()) { this.toast("Isi nama skill dan instruksi peran.", true); return; }
            await this.api("/api/skills/templates", {
                method: "POST",
                body: JSON.stringify({ name: nameIn.value.trim(), category: "kustom", desk_role: nameIn.value.trim(), role_prompt: promptIn.value.trim() }),
            });
            this.toast(`Skill ${nameIn.value.trim()} tersimpan.`);
            this.loadSkillCenter();
        });
        const acts = this.el("div", "row-gap");
        acts.append(createBtn);
        createCard.append(makeLabeledField(this, "Nama Skill", nameIn), makeLabeledField(this, "Instruksi Peran", promptIn), acts);
        box.replaceChildren(appSplit(this, listCard, createCard));
    },

    async loadApprovals() {
        setOrgTabActive(this, "approvals");
        const box = document.getElementById("orgPanel");
        const d = await this.api("/api/approvals/history");
        const banner = this.el("div", "bento-cell org-section-card");
        const head = appElRow(this,
            this.el("strong", "", d.kill_switch ? "Kill Switch AKTIF — Auto-Allow dimatikan" : "Auto-Allow berjalan sesuai izin per akun"),
            makePill(this, d.kill_switch ? "NONAKTIF" : "AKTIF", d.kill_switch ? "danger" : "ok"));
        const toggleBtn = this.el("button", `btn ${d.kill_switch ? "primary btn-magnetic" : "danger"} sm`, d.kill_switch ? "Nyalakan Auto-Allow" : "Matikan Auto-Allow (Kill Switch)");
        toggleBtn.type = "button";
        toggleBtn.addEventListener("click", async () => {
            await this.api("/api/approvals/kill-switch", { method: "POST", body: JSON.stringify({ org_role: d.kill_switch ? "off" : "on" }) });
            this.loadApprovals();
        });
        const acts = this.el("div", "row-gap");
        acts.append(toggleBtn);
        banner.append(head, this.el("small", "muted", "Tindakan berisiko (bayar, kirim eksternal, hapus permanen) selalu ditolak otomatis."), acts);
        const hist = this.el("div", "bento-cell org-section-card");
        hist.append(this.el("h3", "sub-heading", "Riwayat Keputusan Auto-Allow"));
        if (!d.records?.length) { hist.append(this.el("p", "muted", "Belum ada catatan auto-allow.")); }
        else {
            const list = this.el("div", "ledger-list");
            for (const r of d.records.slice(0, 15)) {
                const row = this.el("div", "ledger-row");
                const info = this.el("div", "org-data-meta");
                info.append(this.el("strong", "mono", `${r.host}${r.path}`), this.el("small", "muted", r.created_at.slice(0, 16).replace("T", " ")));
                row.append(info, makePill(this, r.decision, r.decision.includes("allow") ? "ok" : "danger"));
                list.append(row);
            }
            hist.append(list);
        }
        box.replaceChildren(banner, hist);
    },

    async loadAccountCreator() {
        setOrgTabActive(this, "creator");
        const box = document.getElementById("orgPanel");
        const d = await this.api("/api/account-creator/plan");
        const grid = this.el("div", "org-stepper-grid");
        for (const s of d.steps || []) {
            const card = this.el("div", "bento-cell org-section-card org-step-card");
            card.append(this.el("span", "org-step-num mono", `0${s.step}`), this.el("strong", "", s.title), this.el("small", "muted", s.detail));
            if (s.url) {
                const a = this.el("a", "btn soft sm", "Buka muse.ai ↗");
                a.href = s.url; a.target = "_blank"; a.rel = "noopener noreferrer";
                card.append(a);
            } else if (s.step === 3) {
                const btn = this.el("button", "btn primary sm btn-magnetic", "+ Form Tunggal / OTP");
                btn.type = "button";
                btn.addEventListener("click", () => this.openAgentFormDrawer(null));
                card.append(btn);
            } else if (s.step === 4) {
                const btn = this.el("button", "btn soft sm", "Buka Tim Agen");
                btn.type = "button";
                btn.addEventListener("click", () => this.switchView("agents"));
                card.append(btn);
            }
            grid.append(card);
        }
        const split = appSplit(this, buildBatchImportCard(this, d.skill_templates || []), buildCreatorReferralBar(this, d.saved_referrals || []));
        box.replaceChildren(grid, split);
    },

    async loadDevTools() {
        setOrgTabActive(this, "devtools");
        const box = document.getElementById("orgPanel");
        const [d, dbh] = await Promise.all([
            this.api("/api/dev/info"),
            this.api("/api/admin/db/health").catch(() => null),
        ]);
        const tables = Object.entries(d.tables || {});
        const kpis = makeKpiGrid(this, [
            ["Versi", `v${d.version}`, ""],
            ["Gateway Routes", (d.gateway_routes || []).length, ""],
            ["Tabel DB", tables.length, ""],
            ["Total Akun", d.tables?.accounts ?? 0, ""],
        ]);
        const routeCard = this.el("div", "bento-cell org-section-card");
        routeCard.append(this.el("h3", "sub-heading", "Gateway Routes Terdaftar"));
        const rPills = this.el("div", "org-pill-row");
        for (const r of d.gateway_routes || []) rPills.append(makePill(this, r));
        routeCard.append(rPills);
        const tblCard = this.el("div", "bento-cell org-section-card");
        tblCard.append(this.el("h3", "sub-heading", "Jumlah Baris Tabel"));
        const list = this.el("div", "ledger-list");
        for (const [k, v] of tables) {
            const row = this.el("div", "ledger-row");
            row.append(this.el("span", "mono", k), this.el("strong", "mono", String(v ?? "-")));
            list.append(row);
        }
        tblCard.append(list);
        box.replaceChildren(kpis, ...(dbh ? [buildDbHealthCard(this, dbh)] : []), appSplit(this, routeCard, tblCard));
    },
};

export function attachOrgViews(AppClass) {
    Object.assign(AppClass.prototype, orgMethods);
}
