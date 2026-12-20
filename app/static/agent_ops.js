// Per-Agent Watchdog Diagnostics & Dual-Layer Scheduler UI (v9.5.0)
// Strictly safe DOM construction (zero HTML strings).

function fmtTimeShort(raw) {
    if (!raw) return "—";
    return String(raw).slice(0, 16).replace("T", " ");
}

function buildWatchdogKpis(app, d) {
    const grid = app.el("div", "watchdog-kpi-grid");
    const ab = d.account_breaker || {};
    const pb = d.proxy_breaker || {};
    const ka = d.last_keepalive || {};
    const items = [
        ["Tunnel & Runtime", `${d.tunnel_open ? "Terbuka" : "Idle"} · ${d.busy ? "Sibuk" : "Siap"}`, `Timeout ${d.watchdog_seconds || 240}s · ${d.enabled ? "Aktif" : "Tidur"}`],
        ["Breaker Akun", String(ab.state || "closed").toUpperCase(), `Streak ${ab.fail_streak || 0}${ab.last_domain ? ` · ${ab.last_domain}` : ""}`],
        ["Proxy & Exit IP", d.proxy ? (d.proxy.label || "Pool Proxy") : "Langsung", `${d.last_exit_ip || "—"}${d.last_exit_country ? ` (${d.last_exit_country})` : ""}${pb.state ? ` · ${pb.state}` : ""}`],
        ["Keepalive & Latensi", d.latency_ms ? `${d.latency_ms} ms` : "—", ka.at ? `Ping ${fmtTimeShort(ka.at)} (${ka.ok ? "OK" : "GAGAL"})` : "Menunggu ping perdana"],
    ];
    for (const [label, value, sub] of items) {
        const card = app.el("div", "kpi-chip watchdog-kpi");
        card.append(app.el("small", "muted", label), app.el("strong", "mono", value), app.el("small", "muted", sub));
        grid.append(card);
    }
    return grid;
}

function renderWatchdogResult(app, box, data) {
    box.replaceChildren();
    box.append(buildWatchdogKpis(app, data));
    const sysNote = data.system_session_id ? `Sesi sync khusus: ${data.system_session_id}` : "Sesi sync khusus: dibuat otomatis saat sync pertama";
    box.append(app.el("small", "muted mono", sysNote));
    if (data.last_error || data.account_breaker?.last_error) {
        box.append(app.el("p", "error-line", `Error terakhir: ${data.last_error || data.account_breaker.last_error}`));
    }
    if (data.vm_health || data.enrollment_health) {
        const pre = app.el("pre", "mono ops-json-out");
        pre.textContent = JSON.stringify({ health: data.vm_health, enrollment: data.enrollment_health }, null, 2).slice(0, 1200);
        const det = app.el("details", "quota-raw-details");
        det.append(app.el("summary", "", "Lihat detail VM Health"), pre);
        box.append(det);
    } else if (data.vm_error) {
        box.append(app.el("small", "muted", `VM health: ${data.vm_error}`));
    }
}

async function renderWatchdogSection(app, a, wrap) {
    const out = app.el("div", "ops-watchdog-body");
    out.append(app.el("small", "muted", "Memuat status watchdog agen…"));
    const acts = app.el("div", "row-gap");
    const checkBtn = app.el("button", "btn primary sm", "Cek Watchdog Sekarang");
    checkBtn.type = "button";
    checkBtn.addEventListener("click", async () => {
        checkBtn.textContent = "Mengecek…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/watchdog/check`, { method: "POST" });
            renderWatchdogResult(app, out, r);
            app.toast(`Watchdog ${a.name} selesai diperiksa.`);
        } catch (e) { app.toast(e.message, true); } finally { checkBtn.textContent = "Cek Watchdog Sekarang"; }
    });
    const resetBtn = app.el("button", "btn soft sm", "Reset Breaker");
    resetBtn.type = "button";
    resetBtn.addEventListener("click", async () => {
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/watchdog/reset`, { method: "POST" });
            renderWatchdogResult(app, out, r);
            app.toast(`Circuit breaker ${a.name} direset.`);
        } catch (e) { app.toast(e.message, true); }
    });
    const reconBtn = app.el("button", "btn soft sm", "Reconnect Tunnel");
    reconBtn.type = "button";
    reconBtn.addEventListener("click", async () => {
        reconBtn.textContent = "Menghubungkan…";
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/watchdog/reconnect`, { method: "POST" });
            app.toast(`Tunnel ${a.name}: ${r.warmed ? "siap" : "wake dikirim"}.`);
            const st = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/watchdog`);
            renderWatchdogResult(app, out, st);
        } catch (e) { app.toast(e.message, true); } finally { reconBtn.textContent = "Reconnect Tunnel"; }
    });
    const foBtn = app.el("button", "btn soft sm", "Auto-Failover Proxy");
    foBtn.type = "button";
    foBtn.addEventListener("click", async () => {
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/proxy/failover`, { method: "POST" });
            app.toast(r.ok ? `Proxy ${a.name} dipindah ke ${r.new_proxy_label}.` : (r.detail || "Tidak ada proxy standby."), !r.ok);
            await app.loadAccounts();
        } catch (e) { app.toast(e.message, true); }
    });
    acts.append(checkBtn, resetBtn, reconBtn, foBtn);
    wrap.replaceChildren(app.el("h4", "section-mini", "Cek Watchdog & Pemulihan (0 Token)"), out, acts);
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/watchdog`);
        renderWatchdogResult(app, out, data);
    } catch (e) {
        out.replaceChildren(app.el("p", "error-line", e.message));
    }
}

function buildVmTaskRow(app, a, t, reloadFn) {
    const jid = String(t.job_id || t.id || "");
    const row = app.el("div", "org-data-row");
    const meta = app.el("div", "org-data-meta");
    const title = t.name || t.title || jid || "Task VM";
    const sub = [t.status || t.state || "active", t.schedule || t.cron || ""].filter(Boolean).join(" · ");
    meta.append(app.el("strong", "", title), app.el("small", "muted mono", sub));
    const btns = app.el("div", "row-gap");
    const paused = String(t.status || t.state || "").toLowerCase() === "paused" || t.enabled === false;
    for (const [act, lbl, cls] of [
        ["run", "Jalankan", "primary"],
        [paused ? "resume" : "pause", paused ? "Resume" : "Pause", "soft"],
        ["delete", "Hapus", "danger"],
    ]) {
        const b = app.el("button", `btn sm ${cls}`, lbl);
        b.type = "button";
        b.addEventListener("click", async () => {
            if (act === "delete" && !window.confirm(`Hapus cron VM "${title}"?`)) return;
            try {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-tasks/${encodeURIComponent(jid)}/${act}`, { method: "POST" });
                app.toast(`Job "${title}": ${act} berhasil.`);
                reloadFn();
            } catch (e) { app.toast(e.message, true); }
        });
        btns.append(b);
    }
    row.append(meta, btns);
    return row;
}

async function renderVmTasksSection(app, a, wrap) {
    const listBox = app.el("div", "org-row-list");
    const load = async () => {
        listBox.replaceChildren(app.el("small", "muted", "Membaca scheduler bawaan VM Muse…"));
        try {
            const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-tasks`);
            const raw = data.tasks;
            const items = Array.isArray(raw) ? raw : (raw?.tasks || raw?.jobs || raw?.items || []);
            listBox.replaceChildren();
            if (!items.length) {
                listBox.append(app.el("p", "muted", "Belum ada cron/task bawaan aktif di VM Muse ini."));
                return;
            }
            for (const t of items) listBox.append(buildVmTaskRow(app, a, t, load));
        } catch (e) {
            listBox.replaceChildren(app.el("small", "error-line", e.message));
        }
    };
    const head = app.el("div", "row-between");
    const rf = app.el("button", "btn soft sm", "Muat Ulang");
    rf.type = "button";
    rf.addEventListener("click", load);
    head.append(app.el("h4", "section-mini", "Scheduler Bawaan VM Muse (0 Token)"), rf);
    wrap.replaceChildren(head, listBox);
    await load();
}

function buildLocalScheduleRow(app, s, reloadFn) {
    const row = app.el("div", "org-data-row");
    const meta = app.el("div", "org-data-meta");
    const badges = [
        s.isolated ? "Sesi Khusus" : s.room_name || "Ruang",
        s.schedule_type === "interval" ? `tiap ${s.interval_minutes}m` : `${s.schedule_type} ${s.time_hm}`,
        s.next_run_at ? `next ${fmtTimeShort(s.next_run_at)}` : "nonaktif",
    ].join(" · ");
    meta.append(app.el("strong", "", s.name || s.prompt.slice(0, 48)), app.el("small", "muted mono", badges));
    if (s.last_status) meta.append(app.el("small", s.last_status === "error" ? "error-line" : "muted", `Terakhir: ${s.last_status}${s.last_error ? ` (${s.last_error})` : ""}`));
    const btns = app.el("div", "row-gap");
    const tog = app.el("button", `btn sm ${s.enabled ? "soft" : "primary"}`, s.enabled ? "Pause" : "Aktifkan");
    tog.type = "button";
    tog.addEventListener("click", async () => {
        try {
            await app.api(`/api/schedules/${s.id}/toggle`, { method: "PATCH", body: JSON.stringify({ enabled: !s.enabled }) });
            reloadFn();
        } catch (e) { app.toast(e.message, true); }
    });
    const runBtn = app.el("button", "btn soft sm", "Jalankan");
    runBtn.type = "button";
    runBtn.addEventListener("click", async () => {
        try {
            await app.api(`/api/schedules/${s.id}/run`, { method: "POST" });
            app.toast("Jadwal dijalankan.");
        } catch (e) { app.toast(e.message, true); }
    });
    const delBtn = app.el("button", "btn danger sm", "Hapus");
    delBtn.type = "button";
    delBtn.addEventListener("click", async () => {
        try {
            await app.api(`/api/schedules/${s.id}`, { method: "DELETE" });
            reloadFn();
        } catch (e) { app.toast(e.message, true); }
    });
    btns.append(tog, runBtn, delBtn);
    row.append(meta, btns);
    return row;
}

function buildQuickScheduleForm(app, a, rooms, reloadFn) {
    const form = app.el("div", "power-card ops-sched-form");
    form.append(app.el("h4", "section-mini", "Tambah Jadwal Agen Ini"));
    const nameIn = document.createElement("input");
    nameIn.type = "text"; nameIn.placeholder = "Nama jadwal (mis. Rekap Harian)";
    const promptIn = document.createElement("textarea");
    promptIn.rows = 2; promptIn.placeholder = "Instruksi yang dijalankan terjadwal…";
    const row = app.el("div", "row-gap");
    const typeSel = document.createElement("select");
    for (const [v, l] of [["daily", "Harian"], ["weekdays", "Hari Kerja"], ["weekly", "Mingguan"], ["interval", "Interval (menit)"]]) {
        const o = document.createElement("option"); o.value = v; o.textContent = l; typeSel.append(o);
    }
    const timeIn = document.createElement("input");
    timeIn.type = "time"; timeIn.value = "09:00";
    const intIn = document.createElement("input");
    intIn.type = "number"; intIn.min = "5"; intIn.max = "1440"; intIn.value = "60"; intIn.hidden = true;
    typeSel.addEventListener("change", () => {
        const isInt = typeSel.value === "interval";
        timeIn.hidden = isInt;
        intIn.hidden = !isInt;
    });
    const roomSel = document.createElement("select");
    const defOpt = document.createElement("option");
    defOpt.value = ""; defOpt.textContent = "Ruang 1-on-1 agen ini";
    roomSel.append(defOpt);
    for (const r of rooms || []) {
        if (r.kind === "direct") continue;
        const o = document.createElement("option"); o.value = r.id; o.textContent = `Grup: ${r.name}`; roomSel.append(o);
    }
    row.append(typeSel, timeIn, intIn, roomSel);
    const isoWrap = app.el("label", "emoji-notify-row");
    const isoChk = document.createElement("input");
    isoChk.type = "checkbox"; isoChk.checked = true;
    isoWrap.append(isoChk, app.el("span", "", "Jalankan di sesi khusus (tidak mengotori Main chat)"));
    const saveBtn = app.el("button", "btn primary sm", "Simpan Jadwal");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        const prompt = promptIn.value.trim();
        if (!prompt) { app.toast("Isi instruksi jadwal dulu.", true); return; }
        try {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/schedules`, {
                method: "POST",
                body: JSON.stringify({
                    room_id: roomSel.value,
                    name: nameIn.value.trim(),
                    prompt,
                    schedule_type: typeSel.value,
                    time_hm: timeIn.value || "09:00",
                    interval_minutes: Number(intIn.value || 60),
                    isolated: isoChk.checked,
                }),
            });
            nameIn.value = ""; promptIn.value = "";
            app.toast("Jadwal agen tersimpan.");
            reloadFn();
        } catch (e) { app.toast(e.message, true); }
    });
    form.append(nameIn, promptIn, row, isoWrap, saveBtn);
    return form;
}

async function renderLocalSchedulesSection(app, a, wrap) {
    const listBox = app.el("div", "org-row-list");
    const formHost = app.el("div", "");
    const load = async () => {
        try {
            const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/schedules`);
            const items = data.schedules || [];
            listBox.replaceChildren();
            if (!items.length) {
                listBox.append(app.el("p", "muted", "Belum ada jadwal lokal Majelis untuk agen ini."));
            } else {
                for (const s of items) listBox.append(buildLocalScheduleRow(app, s, load));
            }
            if (!formHost.children.length) {
                formHost.append(buildQuickScheduleForm(app, a, data.rooms || [], load));
            }
        } catch (e) {
            listBox.replaceChildren(app.el("small", "error-line", e.message));
        }
    };
    wrap.replaceChildren(app.el("h4", "section-mini", "Jadwal Majelis untuk Agen Ini"), listBox, formHost);
    await load();
}

export function attachAgentOps(AppClass) {
    Object.assign(AppClass.prototype, {
        fillDetailOps(body, a) {
            const wdSec = this.el("div", "detail-section ops-card");
            const vmSec = this.el("div", "detail-section ops-card");
            const localSec = this.el("div", "detail-section ops-card");
            body.append(wdSec, vmSec, localSec);
            renderWatchdogSection(this, a, wdSec);
            renderVmTasksSection(this, a, vmSec);
            renderLocalSchedulesSection(this, a, localSec);
        },
    });
}
