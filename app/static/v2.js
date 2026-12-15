// Majelis AI v2.0 frontend module — SSE realtime, @mention autocomplete,
// multi-account/Direct Muse settings, attachments, schedules, and seat binding.
// Uses strictly textContent and createElement (zero innerHTML).

export function initV2(app) {
    app.v2 = {
        sseConnected: false,
        accounts: [],
        schedules: [],
        attachments: [],
        loginSessionId: null,
    };

    connectSSE(app);
    bindMentionAutocomplete(app);
    bindAttachments(app);
    bindSchedules(app);
    bindMultiAccounts(app);
    bindRoomMode(app);
}

function connectSSE(app) {
    if (typeof EventSource === "undefined") return;
    let source = null;
    const start = () => {
        source = new EventSource("/api/events", { withCredentials: true });
        source.addEventListener("connected", () => { app.v2.sseConnected = true; });
        const onRoomEvent = () => { if (!document.hidden && !app.refreshing) app.refresh(); };
        source.addEventListener("message.created", onRoomEvent);
        source.addEventListener("task.updated", onRoomEvent);
        source.addEventListener("room.updated", async () => {
            await app.loadRooms();
            onRoomEvent();
        });
        source.addEventListener("accounts.changed", () => loadAccounts(app));
        source.addEventListener("seats.changed", () => app.loadSeats());
        source.addEventListener("schedules.changed", () => {
            // Never auto-open the schedule modal on background ticks (MuseHub 1.4.7 lesson).
            const modal = document.getElementById("scheduleModal");
            if (modal && modal.classList.contains("active")) loadSchedules(app);
        });
        source.onerror = () => {
            app.v2.sseConnected = false;
            source.close();
            setTimeout(start, 4000);
        };
    };
    start();
}

function bindMentionAutocomplete(app) {
    const input = document.getElementById("messageInput");
    const menu = document.getElementById("mentionMenu");
    if (!input || !menu) return;

    const close = () => { menu.hidden = true; menu.replaceChildren(); };
    input.addEventListener("input", () => {
        const caret = input.selectionStart || 0;
        const prefix = input.value.slice(0, caret);
        const match = prefix.match(/(?:^|\s)@([A-Za-z0-9_-]*)$/);
        if (!match) { close(); return; }
        const query = match[1].toLowerCase();
        const items = [
            { token: "all", label: "@all — Diskusi 2 putaran" },
            { token: "semua", label: "@semua — Panggil semua 1 putaran" },
            ...app.state.seats.map((s) => ({ token: s.name, label: `@${s.name} — ${s.role}` })),
        ].filter((it) => it.token.toLowerCase().startsWith(query));
        if (!items.length) { close(); return; }
        menu.replaceChildren();
        for (const it of items.slice(0, 8)) {
            const btn = app.el("button", "mention-item", it.label);
            btn.type = "button";
            btn.addEventListener("mousedown", (e) => {
                e.preventDefault();
                const startPos = caret - match[1].length - 1;
                input.value = input.value.slice(0, startPos) + `@${it.token} ` + input.value.slice(caret);
                input.focus();
                close();
            });
            menu.append(btn);
        }
        menu.hidden = false;
    });
    input.addEventListener("blur", () => setTimeout(close, 120));
}

function bindAttachments(app) {
    const btn = document.getElementById("attachBtn");
    const fileInput = document.getElementById("attachInput");
    const input = document.getElementById("messageInput");
    if (!btn || !fileInput) return;

    btn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
        for (const file of Array.from(fileInput.files || [])) {
            await uploadFile(app, file);
        }
        fileInput.value = "";
    });
    if (input) {
        input.addEventListener("paste", async (event) => {
            const items = Array.from(event.clipboardData?.items || []);
            for (const item of items) {
                if (item.kind === "file") {
                    const file = item.getAsFile();
                    if (file) await uploadFile(app, file);
                }
            }
        });
    }
}

async function uploadFile(app, file) {
    if (!app.state.currentRoom) return;
    const status = document.getElementById("composerError");
    const form = new FormData();
    form.append("file", file);
    try {
        const res = await fetch(`/api/rooms/${encodeURIComponent(app.state.currentRoom)}/attachments`, {
            method: "POST",
            credentials: "include",
            headers: { "X-CSRF-Token": app.state.csrfToken || "" },
            body: form,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        const bar = document.getElementById("attachmentBar");
        if (bar && data.attachment) {
            bar.hidden = false;
            const link = app.el("a", "attach-chip", data.attachment.filename);
            link.href = data.attachment.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            bar.append(link);
        }
    } catch (err) {
        if (status) status.textContent = `Gagal unggah: ${err.message}`;
    }
}

function bindSchedules(app) {
    const openBtn = document.getElementById("scheduleBtn");
    const saveBtn = document.getElementById("saveScheduleBtn");
    if (openBtn) {
        openBtn.addEventListener("click", async () => {
            await loadSchedules(app);
            app.openModal("scheduleModal");
        });
    }
    if (saveBtn) {
        saveBtn.addEventListener("click", async () => {
            const err = document.getElementById("scheduleError");
            err.textContent = "";
            const prompt = document.getElementById("schedPrompt").value.trim();
            if (!prompt) { err.textContent = "Prompt jadwal wajib diisi."; return; }
            try {
                await app.api("/api/schedules", {
                    method: "POST", mutate: true,
                    body: JSON.stringify({
                        room_id: app.state.currentRoom,
                        name: document.getElementById("schedName").value.trim(),
                        prompt,
                        schedule_type: document.getElementById("schedType").value,
                        time_hm: document.getElementById("schedTime").value || "09:00",
                        interval_minutes: Number(document.getElementById("schedInterval").value || 60),
                        window_start: document.getElementById("schedWinStart").value.trim(),
                        window_end: document.getElementById("schedWinEnd").value.trim(),
                    }),
                });
                document.getElementById("schedPrompt").value = "";
                await loadSchedules(app);
            } catch (e) {
                err.textContent = `Gagal simpan jadwal: ${e.message}`;
            }
        });
    }
}

async function loadSchedules(app) {
    if (!app.state.currentRoom) return;
    const holder = document.getElementById("scheduleList");
    if (!holder) return;
    const data = await app.api(`/api/schedules?room_id=${encodeURIComponent(app.state.currentRoom)}`);
    app.v2.schedules = data.schedules || [];
    holder.replaceChildren();
    if (!app.v2.schedules.length) {
        holder.append(app.el("p", "muted", "Belum ada jadwal untuk ruang ini."));
        return;
    }
    for (const s of app.v2.schedules) {
        const row = app.el("div", "sched-row");
        row.append(app.el("div", "sched-title", `${s.name || "Jadwal"} (${s.schedule_type} ${s.time_hm})`));
        row.append(app.el("div", "muted", s.prompt));
        const actions = app.el("div", "inline-actions");
        const runNow = app.el("button", "btn btn-secondary", "Jalankan sekarang");
        runNow.type = "button";
        runNow.addEventListener("click", async () => {
            await app.api(`/api/schedules/${s.id}/run`, { method: "POST", mutate: true });
            app.closeModal("scheduleModal");
        });
        const del = app.el("button", "btn btn-danger", "Hapus");
        del.type = "button";
        del.addEventListener("click", async () => {
            await app.api(`/api/schedules/${s.id}`, { method: "DELETE", mutate: true });
            await loadSchedules(app);
        });
        actions.append(runNow, del);
        row.append(actions);
        holder.append(row);
    }
}

function bindMultiAccounts(app) {
    const addBtn = document.getElementById("addAccountBtn");
    const settingsBtn = document.getElementById("settingsBtn");
    const settingsLeftBtn = document.getElementById("settingsLeftBtn");
    if (settingsBtn) settingsBtn.addEventListener("click", () => loadAccounts(app));
    if (settingsLeftBtn) settingsLeftBtn.addEventListener("click", () => loadAccounts(app));

    if (addBtn) {
        addBtn.addEventListener("click", async () => {
            const err = document.getElementById("settingsError");
            err.textContent = "";
            try {
                await app.api("/api/accounts", {
                    method: "POST", mutate: true,
                    body: JSON.stringify({
                        name: document.getElementById("acctName").value.trim(),
                        kind: document.getElementById("acctKind").value,
                        endpoint: document.getElementById("acctEndpoint").value.trim(),
                        model_id: document.getElementById("acctModel").value.trim(),
                        secret: document.getElementById("acctSecret").value.trim(),
                        enabled: true,
                    }),
                });
                document.getElementById("acctName").value = "";
                document.getElementById("acctSecret").value = "";
                await loadAccounts(app);
            } catch (e) {
                err.textContent = `Gagal menambah akun: ${e.message}`;
            }
        });
    }
}

async function loadAccounts(app) {
    const holder = document.getElementById("accountList");
    if (!holder) return;
    try {
        const data = await app.api("/api/accounts");
        app.v2.accounts = data.accounts || [];
        holder.replaceChildren();
        if (!app.v2.accounts.length) {
            holder.append(app.el("p", "muted", "Belum ada akun multi-provider v2."));
            return;
        }
        for (const a of app.v2.accounts) {
            const row = app.el("div", "provider-row");
            row.append(app.el("span", `pill-dot ${a.enabled ? "is-on-dot" : ""}`));
            row.append(app.el("span", "provider-row-name", `${a.name} (${a.kind})`));
            row.append(app.el("span", "provider-row-state", a.status || "siap"));
            const testBtn = app.el("button", "btn btn-secondary", "Uji");
            testBtn.type = "button";
            testBtn.addEventListener("click", async () => {
                testBtn.textContent = "…";
                const res = await app.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST", mutate: true });
                testBtn.textContent = res.ok ? "OK" : "Gagal";
                await loadAccounts(app);
            });
            const delBtn = app.el("button", "btn btn-danger", "Hapus");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                await app.api(`/api/accounts/${encodeURIComponent(a.id)}`, { method: "DELETE", mutate: true });
                await loadAccounts(app);
            });
            row.append(testBtn, delBtn);
            holder.append(row);
        }
    } catch (_) {
        // non-blocking
    }
}

function bindRoomMode(app) {
    const saveBtn = document.getElementById("saveRoomBtn");
    const modeSelect = document.getElementById("roomEditMode");
    if (!saveBtn || !modeSelect) return;
    saveBtn.addEventListener("click", async () => {
        if (!app.state.currentRoom) return;
        try {
            await app.api(`/api/rooms/${encodeURIComponent(app.state.currentRoom)}/mode`, {
                method: "PUT", mutate: true,
                body: JSON.stringify({ auto_mode: modeSelect.value }),
            });
        } catch (_) {
            // room save handles main feedback
        }
    });
}
