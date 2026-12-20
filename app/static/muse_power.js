// Muse VM Power Console (v8.1) — Edit SOUL/IDENTITY/AGENTS/MEMORY.md, Memory Export/Import ZIP,
// Real Sentinel Permissions & Auto-Approve, Authd Credentials Vault, 312+ Connectors, and Browser Takeover.
// Strictly safe DOM nodes only.

const VM_FILES = [
    "SOUL.md", "IDENTITY.md", "AGENTS.md", "USER.md",
    "MEMORY.md", "TOOLS.md", "HEARTBEAT.md", "PROACTIVE_PREFERENCES.md",
];

const POWER_SECTIONS = [
    ["files", "File VM (.md)"],
    ["memory", "Memory ZIP"],
    ["perms", "Permissions"],
    ["connectors", "Connectors"],
    ["vault", "Credentials"],
    ["browser", "Browser"],
];

async function renderFilesPane(app, a, pane) {
    pane.replaceChildren();
    let activeFile = app._powerFile || "SOUL.md";
    const pills = app.el("div", "row-gap power-file-pills");
    const status = app.el("small", "muted", "Pilih file lalu klik Muat untuk membaca langsung dari VM.");
    const editor = document.createElement("textarea");
    editor.className = "mono power-editor";
    editor.rows = 12;
    editor.placeholder = "Memuat isi file dari Muse VM…";

    const loadFile = async (fn) => {
        activeFile = fn;
        app._powerFile = fn;
        pills.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.fn === fn));
        status.textContent = `Membaca ${fn} dari VM ${a.name}…`;
        try {
            const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-file?path=${encodeURIComponent(fn)}`);
            editor.value = r.content || "";
            status.textContent = `${fn} dimuat (${editor.value.length} karakter).`;
        } catch (e) {
            editor.value = "";
            status.textContent = `Gagal membaca ${fn}: ${e.message}`;
        }
    };

    for (const fn of VM_FILES) {
        const b = app.el("button", `tab-pill${fn === activeFile ? " active" : ""}`, fn);
        b.type = "button";
        b.dataset.fn = fn;
        b.addEventListener("click", () => loadFile(fn));
        pills.append(b);
    }

    const acts = app.el("div", "row-gap");
    const reloadBtn = app.el("button", "btn soft sm", "Muat Ulang");
    reloadBtn.type = "button";
    reloadBtn.addEventListener("click", () => loadFile(activeFile));
    const saveBtn = app.el("button", "btn primary sm", "Simpan ke VM");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        saveBtn.textContent = "Menyimpan…";
        try {
            await app.api(`/api/accounts/${encodeURIComponent(a.id)}/vm-file`, {
                method: "PUT",
                body: JSON.stringify({ path: activeFile, content: editor.value, append: false }),
            });
            status.textContent = `${activeFile} tersimpan langsung di VM ${a.name}.`;
            app.toast(`${activeFile} berhasil diperbarui.`);
        } catch (e) {
            status.textContent = `Gagal simpan: ${e.message}`;
            app.toast(e.message, true);
        } finally {
            saveBtn.textContent = "Simpan ke VM";
        }
    });
    acts.append(reloadBtn, saveBtn);
    pane.append(pills, editor, acts, status);
    await loadFile(activeFile);
}

function renderMemoryPane(app, a, pane) {
    pane.replaceChildren();
    const expCard = app.el("div", "power-card");
    expCard.append(
        app.el("h4", "section-mini", "Unduh Backup Memory Muse (.zip)"),
        app.el("small", "muted", "Mengambil SOUL.md, IDENTITY.md, AGENTS.md, USER.md, MEMORY.md, dan seluruh log harian memory/*.md."),
    );
    const expLink = app.el("a", "btn primary sm", "Download Memory (.zip)");
    expLink.href = `/api/accounts/${encodeURIComponent(a.id)}/memory/export`;
    expLink.download = `${a.name}-memory.zip`;
    expCard.append(expLink);

    const impCard = app.el("div", "power-card");
    impCard.append(
        app.el("h4", "section-mini", "Import Memory ke Muse"),
        app.el("small", "muted", "Unggah file .zip backup atau .md, lalu otomatis menjalankan /memory/reindex."),
    );
    const row = app.el("div", "row-gap");
    const targetSel = document.createElement("select");
    for (const f of ["MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "AGENTS.md"]) {
        const o = document.createElement("option");
        o.value = f; o.textContent = f;
        targetSel.append(o);
    }
    const modeSel = document.createElement("select");
    for (const [v, l] of [["true", "Tambahkan (Append)"], ["false", "Timpa (Overwrite)"]]) {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        modeSel.append(o);
    }
    const fileIn = document.createElement("input");
    fileIn.type = "file";
    fileIn.accept = ".zip,.md,.txt";
    const status = app.el("small", "muted", "");
    const upBtn = app.el("button", "btn soft sm", "Upload & Import");
    upBtn.type = "button";
    upBtn.addEventListener("click", async () => {
        const f = fileIn.files?.[0];
        if (!f) { app.toast("Pilih file .zip atau .md dulu.", true); return; }
        const fd = new FormData();
        fd.append("file", f);
        fd.append("target", targetSel.value);
        fd.append("append", modeSel.value);
        upBtn.textContent = "Mengimpor…";
        try {
            const res = await fetch(`/api/accounts/${encodeURIComponent(a.id)}/memory/import-file`, {
                method: "POST", body: fd, credentials: "same-origin",
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
            status.textContent = `Berhasil menulis ${(data.written || []).length} file · reindex=${data.reindexed ? "OK" : "skip"}.`;
            app.toast("Memory berhasil diimpor ke Muse.");
        } catch (e) {
            status.textContent = `Gagal impor: ${e.message}`;
            app.toast(e.message, true);
        } finally {
            upBtn.textContent = "Upload & Import";
        }
    });
    const pasteIn = document.createElement("textarea");
    pasteIn.rows = 4;
    pasteIn.placeholder = "Atau tempel catatan memory baru di sini (Markdown)…";
    const pasteBtn = app.el("button", "btn soft sm", "Impor Teks & Reindex");
    pasteBtn.type = "button";
    pasteBtn.addEventListener("click", async () => {
        const txt = pasteIn.value.trim();
        if (!txt) return;
        try {
            const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/memory/import`, {
                method: "POST",
                body: JSON.stringify({ target: targetSel.value, content: `\n\n${txt}`, append: modeSel.value === "true" }),
            });
            pasteIn.value = "";
            status.textContent = `Tersimpan ke ${(data.written || []).join(", ")} · reindex=${data.reindexed ? "OK" : "skip"}.`;
            app.toast("Memory ditambahkan & diindeks.");
        } catch (e) { app.toast(e.message, true); }
    });
    row.append(targetSel, modeSel);
    impCard.append(row, fileIn, upBtn, pasteIn, pasteBtn, status);
    pane.append(expCard, impCard);
}

async function renderPermsPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Membaca status nyata SERVICE_SENTINEL…"));
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions`);
        const perms = data.permissions || {};
        const pending = data.approvals?.pending_approvals || data.approvals?.pending || [];
        pane.replaceChildren();

        const ledger = app.el("div", "ledger-list");
        for (const [k, v] of [
            ["HITL Mode (Sentinel)", String(perms.hitl_mode || "-")],
            ["Network Default", String(perms.network_default || "-")],
            ["Connector Default", String(perms.connector_default || "-")],
            ["Auto-Allow Majelis (2.5s)", a.auto_allow ? "AKTIF" : "NONAKTIF"],
            ["Approval Tertunda", String(pending.length)],
        ]) {
            const r = app.el("div", "ledger-row");
            r.append(app.el("small", "muted", k), app.el("span", "org-pill mono", v));
            ledger.append(r);
        }

        const acts = app.el("div", "row-gap");
        const autoBtn = app.el("button", "btn primary sm", "Auto-Approve Pending Sekarang");
        autoBtn.type = "button";
        autoBtn.addEventListener("click", async () => {
            try {
                const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/approvals/auto-run`, { method: "POST" });
                app.toast(`${r.count || 0} approval aman langsung disetujui di Sentinel.`);
                renderPermsPane(app, a, pane);
            } catch (e) { app.toast(e.message, true); }
        });
        const modeSel = document.createElement("select");
        for (const m of ["full", "balanced", "strict"]) {
            const o = document.createElement("option");
            o.value = m; o.textContent = `HITL: ${m}`;
            o.selected = perms.hitl_mode === m;
            modeSel.append(o);
        }
        const applyModeBtn = app.el("button", "btn soft sm", "Terapkan Mode");
        applyModeBtn.type = "button";
        applyModeBtn.addEventListener("click", async () => {
            try {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/permissions/mode`, {
                    method: "POST", body: JSON.stringify({ mode: modeSel.value }),
                });
                app.toast(`Mode HITL diubah ke ${modeSel.value}.`);
                renderPermsPane(app, a, pane);
            } catch (e) { app.toast(e.message, true); }
        });
        acts.append(autoBtn, modeSel, applyModeBtn);
        pane.append(ledger, acts);

        if (pending.length) {
            const list = app.el("div", "org-row-list");
            for (const p of pending) {
                const row = app.el("div", "org-data-row");
                const meta = app.el("div", "org-data-meta");
                meta.append(
                    app.el("strong", "", `${p.host || "VM"} ${p.path || ""}`),
                    app.el("small", "muted", p.purpose_summary || p.short_explanation || p.approval_id || ""),
                );
                const btns = app.el("div", "row-gap");
                for (const [dec, lbl] of [["allow_once", "Allow"], ["deny", "Deny"]]) {
                    const b = app.el("button", `btn sm ${dec === "deny" ? "danger" : "soft"}`, lbl);
                    b.type = "button";
                    b.addEventListener("click", async () => {
                        await app.api(`/api/accounts/${encodeURIComponent(a.id)}/approvals/${encodeURIComponent(p.approval_id)}/decide`, {
                            method: "POST", body: JSON.stringify({ decision: dec }),
                        });
                        renderPermsPane(app, a, pane);
                    });
                    btns.append(b);
                }
                row.append(meta, btns);
                list.append(row);
            }
            pane.append(list);
        }
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

async function renderConnectorsPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Memuat daftar connector asli muse.ai…"));
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/connectors`);
        const all = data.connectors || [];
        const search = document.createElement("input");
        search.type = "search";
        search.placeholder = `Cari dari ${all.length} connector muse.ai…`;
        const list = app.el("div", "org-row-list power-scroll");
        const draw = () => {
            const q = search.value.trim().toLowerCase();
            const shown = all.filter((c) => !q || String(c.name || c.id || "").toLowerCase().includes(q) || String(c.description || "").toLowerCase().includes(q)).slice(0, 40);
            list.replaceChildren();
            for (const c of shown) {
                const row = app.el("div", "org-data-row");
                const meta = app.el("div", "org-data-meta");
                meta.append(app.el("strong", "", c.name || c.id), app.el("small", "muted", c.description || c.id));
                const isConn = Boolean(c.connected || c.status === "connected");
                const act = isConn ? "disconnect" : "connect";
                const btn = app.el("button", `btn sm ${isConn ? "danger" : "soft"}`, isConn ? "Putus" : "Hubungkan");
                btn.type = "button";
                btn.addEventListener("click", async () => {
                    btn.textContent = "…";
                    try {
                        const r = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/connectors/${encodeURIComponent(c.id)}/${act}`, { method: "POST" });
                        const url = r.auth_url || r.result?.auth_url || r.result?.url || "";
                        if (url && url.startsWith("http")) {
                            const existing = row.parentElement?.querySelector(".oauth-link-banner");
                            if (existing) existing.remove();
                            const banner = app.el("div", "sync-notice oauth-link-banner");
                            const link = app.el("a", "btn primary sm", `Lanjutkan OAuth ${c.name}`);
                            link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer";
                            banner.append(app.el("small", "muted", `Autentikasi ${c.name}: `), link);
                            row.after(banner);
                            app.toast(`Link OAuth ${c.name} siap dibuka.`);
                            window.open(url, "_blank", "noopener,noreferrer");
                            return;
                        }
                        app.toast(`${c.name}: ${act} selesai.`);
                        renderConnectorsPane(app, a, pane);
                    } catch (err) {
                        app.toast(err.message, true);
                    } finally {
                        btn.textContent = isConn ? "Putus" : "Hubungkan";
                    }
                });
                row.append(meta, btn);
                list.append(row);
            }
        };
        search.addEventListener("input", draw);
        pane.replaceChildren(search, list);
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

        // Add / Edit custom credential form (write-only secret, never leaks back)
        const formCard = app.el("div", "power-card");
        const heading = app.el("h4", "section-mini", "Tambah / Edit Kredensial Custom");
        const nameIn = document.createElement("input");
        nameIn.type = "text"; nameIn.placeholder = "Nama (mis. my.api_key)";
        const domIn = document.createElement("input");
        domIn.type = "text"; domIn.placeholder = "Domains dipisah koma (mis. api.example.com)";
        const placeRow = app.el("div", "row-gap");
        const placeSel = document.createElement("select");
        for (const [v, l] of [["bearer_header", "Bearer Header"], ["custom_header", "Custom Header"], ["query_param", "Query Param"]]) {
            const o = document.createElement("option"); o.value = v; o.textContent = l; placeSel.append(o);
        }
        const headerIn = document.createElement("input");
        headerIn.type = "text"; headerIn.placeholder = "Nama Header/Param (mis. X-API-Key)"; headerIn.hidden = true;
        placeSel.addEventListener("change", () => { headerIn.hidden = placeSel.value === "bearer_header"; });
        placeRow.append(placeSel, headerIn);
        const valIn = document.createElement("input");
        valIn.type = "password"; valIn.placeholder = "Nilai secret / API key / Bearer token baru";
        const formActs = app.el("div", "row-gap");
        const saveBtn = app.el("button", "btn primary sm", "Simpan ke Vault");
        saveBtn.type = "button";
        saveBtn.addEventListener("click", async () => {
            const name = nameIn.value.trim();
            const domains = domIn.value.split(",").map((s) => s.trim()).filter(Boolean);
            const value = valIn.value.trim();
            if (!name || !domains.length || !value) {
                app.toast("Isi nama, minimal 1 domain, dan nilai secret.", true);
                return;
            }
            saveBtn.textContent = "Menyimpan…";
            try {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}/credentials`, {
                    method: "POST",
                    body: JSON.stringify({
                        name, domains, value, placement: placeSel.value,
                        header_or_param: headerIn.value.trim(),
                        key_name: placeSel.value === "bearer_header" ? "Authorization" : (headerIn.value.trim() || "api_key"),
                    }),
                });
                app.toast(`Kredensial ${name} tersimpan di Authd vault.`);
                renderVaultPane(app, a, pane);
            } catch (e) { app.toast(e.message, true); } finally { saveBtn.textContent = "Simpan ke Vault"; }
        });
        formActs.append(saveBtn);
        formCard.append(heading, nameIn, domIn, placeRow, valIn, formActs);
        pane.append(formCard);

        if (!creds.length) {
            pane.append(app.el("p", "muted", "Belum ada kredensial tersimpan di vault Muse VM ini."));
            return;
        }
        const list = app.el("div", "org-row-list");
        for (const c of creds) {
            const row = app.el("div", "org-data-row");
            const meta = app.el("div", "org-data-meta");
            const isOAuth = c.source === "dynamic_credential";
            meta.append(
                app.el("strong", "mono", c.name || "-"),
                app.el("small", "muted", `${(c.domains || []).slice(0, 4).join(", ") || "-"} · ${isOAuth ? "OAuth Connector" : (c.source || "vault")}`),
            );
            const btns = app.el("div", "row-gap");
            if (isOAuth) {
                const badge = app.el("span", "org-pill mono", "OAuth");
                const goConn = app.el("button", "btn soft sm", "Connectors");
                goConn.type = "button";
                goConn.addEventListener("click", () => {
                    app._powerSection = "connectors";
                    app.renderAgentsView();
                });
                btns.append(badge, goConn);
            } else {
                const editBtn = app.el("button", "btn soft sm", "Edit");
                editBtn.type = "button";
                editBtn.addEventListener("click", () => {
                    nameIn.value = c.name || "";
                    domIn.value = (c.domains || []).join(", ");
                    valIn.value = "";
                    valIn.placeholder = `Masukkan secret baru untuk ${c.name}…`;
                    heading.textContent = `Edit Kredensial: ${c.name}`;
                    valIn.focus();
                });
                btns.append(editBtn);
            }
            const del = app.el("button", "btn danger sm", "Hapus");
            del.type = "button";
            del.addEventListener("click", async () => {
                try {
                    await app.api(`/api/accounts/${encodeURIComponent(a.id)}/credentials/${encodeURIComponent(c.name)}`, { method: "DELETE" });
                    app.toast(`Kredensial ${c.name} dihapus.`);
                    renderVaultPane(app, a, pane);
                } catch (e) { app.toast(e.message, true); }
            });
            btns.append(del);
            row.append(meta, btns);
            list.append(row);
        }
        pane.append(list);
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

async function renderBrowserPane(app, a, pane) {
    pane.replaceChildren(app.el("small", "muted", "Memeriksa browser/computer task aktif milik Muse…"));
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/browser`);
        const tasks = [...(data.tasks || []), ...(data.computer_control_tasks || [])];
        pane.replaceChildren();
        if (!tasks.length) {
            pane.append(app.el("p", "muted", "Tidak ada browser task aktif saat ini. Saat agen membuka browser di Muse VM, kontrol Take Over / Release / Stop muncul di sini."));
            const openWeb = app.el("a", "btn soft sm", "Buka muse.ai Web");
            openWeb.href = "https://muse.ai";
            openWeb.target = "_blank";
            openWeb.rel = "noopener noreferrer";
            pane.append(openWeb);
            return;
        }
        const list = app.el("div", "org-row-list");
        for (const t of tasks) {
            const tid = t.task_id || t.id || "";
            const row = app.el("div", "org-data-row");
            const meta = app.el("div", "org-data-meta");
            meta.append(app.el("strong", "", t.title || tid || "Browser Task"), app.el("small", "muted mono", `${t.status || "active"} · ${tid}`));
            const btns = app.el("div", "row-gap");
            for (const [act, lbl] of [["takeover", "Take Over"], ["release", "Release"], ["stop", "Stop"]]) {
                const b = app.el("button", `btn sm ${act === "stop" ? "danger" : (act === "takeover" ? "primary" : "soft")}`, lbl);
                b.type = "button";
                b.addEventListener("click", async () => {
                    try {
                        await app.api(`/api/accounts/${encodeURIComponent(a.id)}/browser/${encodeURIComponent(tid)}/${act}`, { method: "POST" });
                        app.toast(`Browser task ${tid}: ${act} berhasil.`);
                        renderBrowserPane(app, a, pane);
                    } catch (e) { app.toast(e.message, true); }
                });
                btns.append(b);
            }
            row.append(meta, btns);
            list.append(row);
        }
        pane.append(list);
    } catch (e) {
        pane.replaceChildren(app.el("p", "error-line", e.message));
    }
}

export function attachMusePower(AppClass) {
    Object.assign(AppClass.prototype, {
        fillDetailPower(body, a) {
            let active = this._powerSection || "files";
            const nav = this.el("div", "row-gap power-subnav");
            const pane = this.el("div", "power-pane");
            const loadSection = (id) => {
                active = id;
                this._powerSection = id;
                nav.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.sec === id));
                if (id === "files") renderFilesPane(this, a, pane);
                else if (id === "memory") renderMemoryPane(this, a, pane);
                else if (id === "perms") renderPermsPane(this, a, pane);
                else if (id === "connectors") renderConnectorsPane(this, a, pane);
                else if (id === "vault") renderVaultPane(this, a, pane);
                else renderBrowserPane(this, a, pane);
            };
            for (const [id, label] of POWER_SECTIONS) {
                const b = this.el("button", `tab-pill${id === active ? " active" : ""}`, label);
                b.type = "button";
                b.dataset.sec = id;
                b.addEventListener("click", () => loadSection(id));
                nav.append(b);
            }
            body.append(nav, pane);
            loadSection(active);
        },
    });
}
