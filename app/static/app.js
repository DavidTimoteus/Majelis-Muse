// Majelis Muse — Clean 2-Column Multi-Account muse.ai Hub client
// All content is rendered safely with textContent & createElement.

const MODE_LABELS = {
    discuss: "Diskusi 2x",
    relay: "Estafet",
    all: "Giliran 1x",
    none: "Manual @tag",
};

class MuseHubUI {
    constructor() {
        this.accounts = [];
        this.rooms = [];
        this.currentRoomId = null;
        this.messages = [];
        this.pendingAttachments = [];
        this.loginSessionId = null;
    }

    el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    async api(path, opts = {}) {
        const headers = { ...(opts.headers || {}) };
        if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
        const res = await fetch(path, { ...opts, headers });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        return data;
    }

    async init() {
        this.bindEvents();
        await Promise.all([this.loadAccounts(), this.loadRooms()]);
        if (this.rooms.length) await this.selectRoom(this.rooms[0].id);
        this.connectSSE();
    }

    connectSSE() {
        const es = new EventSource("/api/events");
        es.addEventListener("accounts.changed", () => this.loadAccounts());
        es.addEventListener("rooms.changed", async () => {
            await this.loadRooms();
            if (this.currentRoomId) this.renderChatHeader();
        });
        es.addEventListener("message.created", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.loadRooms();
            if (room_id === this.currentRoomId && message) {
                const idx = this.messages.findIndex((m) => m.id === message.id);
                if (idx >= 0) this.messages[idx] = message;
                else this.messages.push(message);
                this.renderMessages(true);
            }
        });
        es.addEventListener("message.delta", (ev) => {
            const { room_id, id, content } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const msg = this.messages.find((m) => m.id === id);
            if (msg) {
                msg.content = content;
                const node = document.querySelector(`[data-msg-id="${id}"] .msg-text`);
                if (node) node.textContent = content;
            }
        });
        es.addEventListener("message.updated", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.loadRooms();
            if (room_id === this.currentRoomId && message) {
                const idx = this.messages.findIndex((m) => m.id === message.id);
                if (idx >= 0) this.messages[idx] = message;
                else this.messages.push(message);
                this.renderMessages(true);
            }
        });
        es.addEventListener("typing", (ev) => {
            const { room_id, active, speaker } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const badge = document.getElementById("typingBadge");
            const stopBtn = document.getElementById("stopBtn");
            badge.hidden = !active;
            stopBtn.hidden = !active;
            if (active) badge.textContent = `${speaker || "Muse"} sedang menjawab…`;
        });
        es.onerror = () => {
            es.close();
            setTimeout(() => this.connectSSE(), 3000);
        };
    }

    bindEvents() {
        document.getElementById("accountsBtn").addEventListener("click", () => this.openAccounts());
        document.getElementById("statusBtn").addEventListener("click", () => this.openAccounts());
        document.getElementById("heroAddAccountBtn").addEventListener("click", () => this.openAccounts());
        document.getElementById("newRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("heroNewRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("roomSettingsBtn").addEventListener("click", () => this.openRoomSettings());
        document.getElementById("scheduleBtn").addEventListener("click", () => this.openSchedules());
        document.getElementById("roomSearch").addEventListener("input", () => this.renderRooms());

        document.querySelectorAll("[data-close]").forEach((btn) => {
            btn.addEventListener("click", () => this.closeModal(btn.dataset.close));
        });
        document.querySelectorAll(".modal").forEach((m) => {
            m.addEventListener("mousedown", (e) => { if (e.target === m) this.closeModal(m.id); });
        });
        document.querySelectorAll(".tab-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll(".tab-btn, .tab-pane").forEach((el) => el.classList.remove("active"));
                btn.classList.add("active");
                document.getElementById(btn.dataset.tab).classList.add("active");
            });
        });

        // Account forms
        document.getElementById("saveCookieBtn").addEventListener("click", () => this.saveCookieAccount());
        document.getElementById("startLoginBtn").addEventListener("click", () => this.startMuseLogin());
        document.getElementById("completeLoginBtn").addEventListener("click", () => this.completeMuseLogin());
        document.getElementById("saveExtBtn").addEventListener("click", () => this.saveExternalAccount());

        // Room modals
        document.getElementById("rKind").addEventListener("change", () => {
            document.getElementById("rModeWrap").hidden = document.getElementById("rKind").value === "direct";
        });
        document.getElementById("createRoomBtn").addEventListener("click", () => this.createRoom());
        document.getElementById("saveRoomBtn").addEventListener("click", () => this.saveRoomSettings());
        document.getElementById("deleteRoomBtn").addEventListener("click", () => this.deleteRoom());
        document.getElementById("saveSchedBtn").addEventListener("click", () => this.saveSchedule());

        // Composer
        const input = document.getElementById("composerInput");
        document.getElementById("composer").addEventListener("submit", (e) => { e.preventDefault(); this.sendMessage(); });
        input.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.sendMessage(); }
        });
        input.addEventListener("input", () => {
            input.style.height = "auto";
            input.style.height = Math.min(input.scrollHeight, 150) + "px";
            this.updateMentionMenu();
        });
        input.addEventListener("paste", async (e) => {
            for (const item of Array.from(e.clipboardData?.items || [])) {
                if (item.kind === "file") { const f = item.getAsFile(); if (f) await this.uploadFile(f); }
            }
        });
        document.getElementById("attachBtn").addEventListener("click", () => document.getElementById("fileInput").click());
        document.getElementById("fileInput").addEventListener("change", async (e) => {
            for (const f of Array.from(e.target.files || [])) await this.uploadFile(f);
            e.target.value = "";
        });
        document.getElementById("stopBtn").addEventListener("click", () => this.stopRoom());
        document.querySelectorAll(".mode-pill").forEach((pill) => {
            pill.addEventListener("click", () => this.setQuickMode(pill.dataset.mode));
        });
    }

    openModal(id) { document.getElementById(id).classList.add("open"); }
    closeModal(id) { document.getElementById(id).classList.remove("open"); }

    // ---------- Accounts ----------

    async loadAccounts() {
        this.accounts = (await this.api("/api/accounts")).accounts || [];
        this.renderStatusFooter();
        if (document.getElementById("accountsModal").classList.contains("open")) this.renderAccountList();
    }

    renderStatusFooter() {
        const muse = this.accounts.filter((a) => a.kind === "muse");
        const online = muse.filter((a) => a.status === "online").length;
        const dot = document.getElementById("statusDot");
        const txt = document.getElementById("statusText");
        dot.classList.toggle("online", online > 0 || this.accounts.length > 0);
        txt.textContent = muse.length
            ? `${muse.length} Akun Muse (${online} online) · Kelola`
            : "Belum ada akun Muse · Klik untuk tambah";
    }

    openAccounts() {
        document.getElementById("accountsMsg").textContent = "";
        this.renderAccountList();
        this.openModal("accountsModal");
    }

    renderAccountList() {
        const box = document.getElementById("accountList");
        box.replaceChildren();
        if (!this.accounts.length) {
            box.append(this.el("p", "muted", "Belum ada akun muse.ai terhubung. Tambahkan di bawah menggunakan Cookie atau Email/OTP."));
            return;
        }
        for (const a of this.accounts) {
            const card = this.el("div", "acct-card");
            const info = this.el("div", "acct-info");
            const av = this.el("div", "avatar", a.name.slice(0, 2).toUpperCase());
            av.style.background = a.color || "#6366f1";
            const meta = this.el("div", "acct-meta");
            meta.append(this.el("strong", "", `${a.name} (${a.kind === "muse" ? "muse.ai" : a.kind})`));
            const statusText = a.status === "online"
                ? `Online${a.vm_id ? ` · VM ${a.vm_id.slice(0, 8)}` : ""}`
                : (a.last_error ? `Error: ${a.last_error.slice(0, 60)}` : `Siap · ${a.hint || ""}`);
            meta.append(this.el("small", "", statusText));
            info.append(av, meta);

            const actions = this.el("div", "acct-actions");
            const chatBtn = this.el("button", "btn secondary sm", "Chat");
            chatBtn.type = "button";
            chatBtn.addEventListener("click", () => this.openDirectChat(a));
            const testBtn = this.el("button", "btn secondary sm", "Uji");
            testBtn.type = "button";
            testBtn.addEventListener("click", async () => {
                testBtn.textContent = "…";
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" });
                document.getElementById("accountsMsg").textContent = r.ok ? `${a.name}: ${r.detail}` : `${a.name} gagal: ${r.detail}`;
                testBtn.textContent = r.ok ? "OK" : "Gagal";
                await this.loadAccounts();
            });
            actions.append(chatBtn, testBtn);
            if (a.kind === "muse") {
                const wakeBtn = this.el("button", "btn secondary sm", "Wake");
                wakeBtn.type = "button";
                wakeBtn.addEventListener("click", async () => {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/wake`, { method: "POST" });
                    document.getElementById("accountsMsg").textContent = r.detail;
                });
                actions.append(wakeBtn);
            }
            const delBtn = this.el("button", "btn danger sm", "Hapus");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                if (!window.confirm(`Hapus akun ${a.name}?`)) return;
                await this.api(`/api/accounts/${encodeURIComponent(a.id)}`, { method: "DELETE" });
                await Promise.all([this.loadAccounts(), this.loadRooms()]);
            });
            actions.append(delBtn);
            card.append(info, actions);
            box.append(card);
        }
    }

    async saveCookieAccount() {
        const msg = document.getElementById("accountsMsg");
        try {
            const res = await this.api("/api/accounts", {
                method: "POST",
                body: JSON.stringify({
                    name: document.getElementById("cName").value.trim(),
                    kind: "muse",
                    role_prompt: document.getElementById("cRole").value.trim(),
                    secret: document.getElementById("cCookie").value.trim(),
                    proxy_url: document.getElementById("cProxy").value.trim(),
                }),
            });
            document.getElementById("cName").value = "";
            document.getElementById("cRole").value = "";
            document.getElementById("cCookie").value = "";
            msg.textContent = `Akun Muse tersimpan (${res.id}). Klik "Uji" untuk cek koneksi VM.`;
            await this.loadAccounts();
        } catch (err) {
            msg.textContent = `Gagal: ${err.message}`;
        }
    }

    async startMuseLogin() {
        const msg = document.getElementById("accountsMsg");
        msg.textContent = "Membuka sesi login headless muse.ai…";
        try {
            const r = await this.api("/api/muse/login/start", {
                method: "POST",
                body: JSON.stringify({ email: document.getElementById("eEmail").value.trim() }),
            });
            this.loginSessionId = r.session_id;
            document.getElementById("otpBox").hidden = false;
            msg.textContent = "Kode verifikasi dikirim. Cek email lalu masukkan kodenya di bawah.";
        } catch (err) {
            msg.textContent = `Gagal: ${err.message}`;
        }
    }

    async completeMuseLogin() {
        const msg = document.getElementById("accountsMsg");
        try {
            await this.api("/api/muse/login/complete", {
                method: "POST",
                body: JSON.stringify({
                    session_id: this.loginSessionId,
                    code: document.getElementById("eCode").value.trim(),
                    name: document.getElementById("eName").value.trim() || "Muse",
                    role_prompt: document.getElementById("eRole").value.trim(),
                }),
            });
            document.getElementById("otpBox").hidden = true;
            document.getElementById("eCode").value = "";
            msg.textContent = "Login berhasil dan Cookie tersimpan terenkripsi!";
            await this.loadAccounts();
        } catch (err) {
            msg.textContent = `Gagal: ${err.message}`;
        }
    }

    async saveExternalAccount() {
        const msg = document.getElementById("accountsMsg");
        try {
            await this.api("/api/accounts", {
                method: "POST",
                body: JSON.stringify({
                    name: document.getElementById("xName").value.trim(),
                    kind: document.getElementById("xKind").value,
                    endpoint: document.getElementById("xEndpoint").value.trim(),
                    model_id: document.getElementById("xModel").value.trim(),
                    secret: document.getElementById("xKey").value.trim(),
                }),
            });
            document.getElementById("xName").value = "";
            document.getElementById("xKey").value = "";
            msg.textContent = "AI eksternal tersimpan.";
            await this.loadAccounts();
        } catch (err) {
            msg.textContent = `Gagal: ${err.message}`;
        }
    }

    async openDirectChat(account) {
        const res = await this.api("/api/rooms", {
            method: "POST",
            body: JSON.stringify({ name: account.name, kind: "direct", member_ids: [account.id], auto_mode: "none" }),
        });
        this.closeModal("accountsModal");
        await this.loadRooms();
        await this.selectRoom(res.room.id);
    }

    // ---------- Rooms ----------

    async loadRooms() {
        this.rooms = (await this.api("/api/rooms")).rooms || [];
        this.renderRooms();
    }

    renderRooms() {
        const list = document.getElementById("roomList");
        const q = document.getElementById("roomSearch").value.trim().toLowerCase();
        list.replaceChildren();
        const filtered = this.rooms.filter((r) => !q || r.name.toLowerCase().includes(q));
        if (!filtered.length) {
            list.append(this.el("p", "muted", "Belum ada ruang. Klik ＋ untuk menghubungkan akun Muse."));
            return;
        }
        for (const r of filtered) {
            const btn = this.el("button", `room-item${r.id === this.currentRoomId ? " active" : ""}`);
            btn.type = "button";
            const av = this.el("div", "avatar", r.kind === "group" ? `${r.members.length}M` : r.name.slice(0, 2).toUpperCase());
            av.style.background = r.members[0]?.color || "#6366f1";
            const meta = this.el("div", "room-meta");
            const top = this.el("div", "room-top");
            top.append(this.el("span", "room-name", r.name));
            top.append(this.el("span", "room-tag", r.kind === "direct" ? "1-on-1" : (MODE_LABELS[r.auto_mode] || "Grup")));
            const preview = r.last_message ? `${r.last_message.sender_name}: ${r.last_message.content}` : `${r.members.map((m) => m.name).join(", ")}`;
            meta.append(top, this.el("div", "room-preview", preview));
            btn.append(av, meta);
            btn.addEventListener("click", () => this.selectRoom(r.id));
            list.append(btn);
        }
    }

    openNewRoom() {
        document.getElementById("newRoomErr").textContent = "";
        const box = document.getElementById("rMemberChecks");
        box.replaceChildren();
        if (!this.accounts.length) {
            box.append(this.el("p", "muted", "Tambahkan minimal 1 akun muse.ai terlebih dahulu di Kelola Akun."));
        } else {
            for (const a of this.accounts) {
                const lbl = this.el("label", "check-item");
                const cb = document.createElement("input");
                cb.type = "checkbox";
                cb.value = a.id;
                cb.checked = true;
                lbl.append(cb, this.el("span", "", a.name));
                box.append(lbl);
            }
        }
        this.openModal("newRoomModal");
    }

    async createRoom() {
        const err = document.getElementById("newRoomErr");
        const kind = document.getElementById("rKind").value;
        const memberIds = Array.from(document.querySelectorAll("#rMemberChecks input:checked")).map((n) => n.value);
        let name = document.getElementById("rName").value.trim();
        if (!memberIds.length) { err.textContent = "Pilih minimal satu akun Muse."; return; }
        if (!name) name = kind === "direct" ? (this.accounts.find((a) => a.id === memberIds[0])?.name || "Muse") : "Grup Muse";
        try {
            const res = await this.api("/api/rooms", {
                method: "POST",
                body: JSON.stringify({ name, kind, member_ids: memberIds, auto_mode: document.getElementById("rMode").value }),
            });
            document.getElementById("rName").value = "";
            this.closeModal("newRoomModal");
            await this.loadRooms();
            await this.selectRoom(res.room.id);
        } catch (e) {
            err.textContent = e.message;
        }
    }

    async selectRoom(roomId) {
        this.currentRoomId = roomId;
        this.pendingAttachments = [];
        this.renderAttachTray();
        document.getElementById("emptyState").hidden = true;
        document.getElementById("chatView").hidden = false;
        this.renderRooms();
        this.renderChatHeader();
        this.messages = (await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages`)).messages || [];
        this.renderMessages(true);
    }

    currentRoom() { return this.rooms.find((r) => r.id === this.currentRoomId) || null; }

    renderChatHeader() {
        const room = this.currentRoom();
        if (!room) return;
        document.getElementById("chatTitle").textContent = room.name;
        const membersText = room.members.map((m) => m.name).join(" · ") || "Belum ada anggota";
        document.getElementById("chatSubtitle").textContent = room.kind === "direct" ? `Chat 1-on-1 · ${membersText}` : `Terhubung: ${membersText}`;
        const bar = document.getElementById("modeBar");
        bar.hidden = room.kind !== "group";
        bar.querySelectorAll(".mode-pill").forEach((p) => p.classList.toggle("active", p.dataset.mode === room.auto_mode));
    }

    async setQuickMode(mode) {
        if (!this.currentRoomId) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({ auto_mode: mode }),
        });
        await this.loadRooms();
        this.renderChatHeader();
    }

    openRoomSettings() {
        const room = this.currentRoom();
        if (!room) return;
        document.getElementById("editRoomName").value = room.name;
        document.getElementById("editRoomMode").value = room.auto_mode;
        const active = new Set(room.members.map((m) => m.id));
        const box = document.getElementById("editMemberChecks");
        box.replaceChildren();
        for (const a of this.accounts) {
            const lbl = this.el("label", "check-item");
            const cb = document.createElement("input");
            cb.type = "checkbox";
            cb.value = a.id;
            cb.checked = active.has(a.id);
            lbl.append(cb, this.el("span", "", a.name));
            box.append(lbl);
        }
        this.openModal("roomSettingsModal");
    }

    async saveRoomSettings() {
        const err = document.getElementById("editRoomErr");
        const memberIds = Array.from(document.querySelectorAll("#editMemberChecks input:checked")).map((n) => n.value);
        if (!memberIds.length) { err.textContent = "Pilih minimal 1 akun."; return; }
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({
                name: document.getElementById("editRoomName").value.trim(),
                auto_mode: document.getElementById("editRoomMode").value,
                member_ids: memberIds,
            }),
        });
        this.closeModal("roomSettingsModal");
        await this.loadRooms();
        this.renderChatHeader();
    }

    async deleteRoom() {
        if (!window.confirm("Hapus ruang dan riwayat percakapannya?")) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, { method: "DELETE" });
        this.closeModal("roomSettingsModal");
        this.currentRoomId = null;
        await this.loadRooms();
        if (this.rooms.length) await this.selectRoom(this.rooms[0].id);
        else {
            document.getElementById("chatView").hidden = true;
            document.getElementById("emptyState").hidden = false;
        }
    }

    // ---------- Messages, Mentions, Upload & Stop ----------

    renderMessages(scroll = false) {
        const holder = document.getElementById("messageList");
        holder.replaceChildren();
        if (!this.messages.length) {
            holder.append(this.el("p", "muted", "Mulai percakapan. Di grup, kirim pesan untuk langsung memicu diskusi/estafet antar akun Muse, atau ketik @nama untuk panggil akun tertentu."));
            return;
        }
        const colors = Object.fromEntries(this.accounts.map((a) => [a.id, a.color]));
        for (const m of this.messages) {
            const row = this.el("div", `msg ${m.sender_kind === "user" ? "user" : "bot"}${m.status === "error" ? " error" : ""}`);
            row.dataset.msgId = String(m.id);
            const av = this.el("div", "avatar", (m.sender_name || "?").slice(0, 2).toUpperCase());
            av.style.background = m.sender_kind === "user" ? "#334155" : (colors[m.sender_id] || "#6366f1");
            const bubble = this.el("div", "msg-bubble");
            const head = this.el("div", "msg-head");
            head.append(this.el("span", "msg-author", m.sender_name));
            head.append(this.el("span", "msg-time", new Date(m.created_at).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })));
            const text = this.el("div", "msg-text", m.content || (m.status === "streaming" ? "Sedang berpikir…" : ""));
            bubble.append(head, text);
            if (m.attachments && m.attachments.length) {
                const atts = this.el("div", "msg-atts");
                for (const att of m.attachments) {
                    if ((att.mime_type || "").startsWith("image/")) {
                        const img = document.createElement("img");
                        img.src = att.url;
                        img.alt = att.filename;
                        atts.append(img);
                    } else {
                        const a = this.el("a", "msg-att-link", att.filename);
                        a.href = att.url;
                        a.target = "_blank";
                        atts.append(a);
                    }
                }
                bubble.append(atts);
            }
            row.append(av, bubble);
            holder.append(row);
        }
        if (scroll) holder.scrollTop = holder.scrollHeight;
    }

    updateMentionMenu() {
        const input = document.getElementById("composerInput");
        const menu = document.getElementById("mentionMenu");
        const room = this.currentRoom();
        const caret = input.selectionStart || 0;
        const m = input.value.slice(0, caret).match(/(?:^|\s)@([A-Za-z0-9_-]*)$/);
        if (!m || !room || room.kind !== "group") { menu.hidden = true; return; }
        const q = m[1].toLowerCase();
        const items = [
            { tok: "all", label: "@all — Semua akun Muse diskusi 2 putaran" },
            ...room.members.map((mb) => ({ tok: mb.name, label: `@${mb.name}` })),
        ].filter((i) => i.tok.toLowerCase().startsWith(q));
        menu.replaceChildren();
        for (const it of items) {
            const btn = this.el("button", "mention-item", it.label);
            btn.type = "button";
            btn.addEventListener("mousedown", (e) => {
                e.preventDefault();
                const start = caret - m[1].length - 1;
                input.value = input.value.slice(0, start) + `@${it.tok} ` + input.value.slice(caret);
                menu.hidden = true;
                input.focus();
            });
            menu.append(btn);
        }
        menu.hidden = !items.length;
    }

    async uploadFile(file) {
        if (!this.currentRoomId) return;
        const fd = new FormData();
        fd.append("file", file);
        try {
            const r = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/attachments`, { method: "POST", body: fd });
            this.pendingAttachments.push(r.attachment);
            this.renderAttachTray();
        } catch (err) {
            document.getElementById("composerError").textContent = err.message;
        }
    }

    renderAttachTray() {
        const tray = document.getElementById("attachTray");
        tray.replaceChildren();
        tray.hidden = !this.pendingAttachments.length;
        for (const att of this.pendingAttachments) {
            const chip = this.el("span", "attach-chip", att.filename);
            tray.append(chip);
        }
    }

    async sendMessage() {
        const input = document.getElementById("composerInput");
        const err = document.getElementById("composerError");
        err.textContent = "";
        const text = input.value.trim();
        if (!text || !this.currentRoomId) return;
        try {
            await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages`, {
                method: "POST",
                body: JSON.stringify({ text, attachments: this.pendingAttachments }),
            });
            input.value = "";
            input.style.height = "auto";
            this.pendingAttachments = [];
            this.renderAttachTray();
        } catch (e) {
            err.textContent = e.message;
        }
    }

    async stopRoom() {
        if (!this.currentRoomId) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/stop`, { method: "POST" });
    }

    // ---------- Schedules ----------

    async openSchedules() {
        if (!this.currentRoomId) return;
        await this.loadSchedules();
        this.openModal("scheduleModal");
    }

    async loadSchedules() {
        const list = document.getElementById("schedList");
        const data = await this.api(`/api/schedules?room_id=${encodeURIComponent(this.currentRoomId)}`);
        list.replaceChildren();
        if (!data.schedules.length) {
            list.append(this.el("p", "muted", "Belum ada jadwal untuk ruang ini."));
            return;
        }
        for (const s of data.schedules) {
            const row = this.el("div", "sched-item");
            row.append(this.el("span", "", `${s.name || "Jadwal"} (${s.schedule_type} ${s.time_hm}): ${s.prompt.slice(0, 40)}`));
            const acts = this.el("div", "row-gap");
            const run = this.el("button", "btn secondary sm", "Jalankan");
            run.type = "button";
            run.addEventListener("click", async () => {
                await this.api(`/api/schedules/${s.id}/run`, { method: "POST" });
                this.closeModal("scheduleModal");
            });
            const del = this.el("button", "btn danger sm", "Hapus");
            del.type = "button";
            del.addEventListener("click", async () => {
                await this.api(`/api/schedules/${s.id}`, { method: "DELETE" });
                await this.loadSchedules();
            });
            acts.append(run, del);
            row.append(acts);
            list.append(row);
        }
    }

    async saveSchedule() {
        const err = document.getElementById("schedErr");
        err.textContent = "";
        try {
            await this.api("/api/schedules", {
                method: "POST",
                body: JSON.stringify({
                    room_id: this.currentRoomId,
                    name: document.getElementById("sName").value.trim(),
                    prompt: document.getElementById("sPrompt").value.trim(),
                    schedule_type: document.getElementById("sType").value,
                    time_hm: document.getElementById("sTime").value.trim() || "09:00",
                    interval_minutes: Number(document.getElementById("sInterval").value || 60),
                }),
            });
            document.getElementById("sPrompt").value = "";
            await this.loadSchedules();
        } catch (e) {
            err.textContent = e.message;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    const app = new MuseHubUI();
    window.museHub = app;
    app.init();
});
