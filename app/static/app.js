// Majelis Muse Studio v4.0 — Pure muse.ai Living Workspace Client
// Uses strictly textContent, createElement, and SVG DOM (createElementNS).

import { MASCOT_CATALOG, createMascotSVG } from "/static/mascots.js";

const MODE_LABELS = {
    discuss: "Diskusi 2x",
    relay: "Estafet",
    all: "Giliran 1x",
    none: "Manual @tag",
};

class MuseStudioApp {
    constructor() {
        this.accounts = [];
        this.rooms = [];
        this.currentRoomId = null;
        this.messages = [];
        this.pendingAttachments = [];
        this.liveStates = {};      // account_id -> { state, snippet }
        this.selectedMascot = "cat";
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
        this.restoreTheme();
        this.renderWelcomeMascots();
        this.renderMascotPicker();
        this.bindEvents();
        await Promise.all([this.loadAccounts(), this.loadRooms()]);
        if (this.rooms.length) await this.selectRoom(this.rooms[0].id);
        this.connectSSE();
    }

    restoreTheme() {
        const saved = localStorage.getItem("muse_studio_theme") || "daylight";
        document.documentElement.setAttribute("data-theme", saved);
    }

    toggleTheme() {
        const cur = document.documentElement.getAttribute("data-theme") || "daylight";
        const next = cur === "daylight" ? "twilight" : "daylight";
        document.documentElement.setAttribute("data-theme", next);
        localStorage.setItem("muse_studio_theme", next);
    }

    renderWelcomeMascots() {
        const holder = document.getElementById("welcomeMascots");
        if (!holder) return;
        holder.replaceChildren();
        const showcase = [
            ["cat", "#e06d53", "idle"],
            ["fox", "#3b9b7a", "typing"],
            ["owl", "#4f6ef7", "thinking"],
            ["bot", "#d98a2b", "idle"],
        ];
        for (const [style, color, state] of showcase) {
            holder.append(createMascotSVG(style, color, state, 62));
        }
    }

    renderMascotPicker() {
        const holder = document.getElementById("mascotPicker");
        if (!holder) return;
        holder.replaceChildren();
        const palette = ["#e06d53", "#3b9b7a", "#4f6ef7", "#d98a2b", "#a855c7", "#2b9eb3"];
        MASCOT_CATALOG.forEach((m, idx) => {
            const btn = this.el("button", `mascot-opt${m.id === this.selectedMascot ? " selected" : ""}`);
            btn.type = "button";
            btn.append(createMascotSVG(m.id, palette[idx % palette.length], "idle", 38));
            btn.append(this.el("span", "", m.label));
            btn.addEventListener("click", () => {
                this.selectedMascot = m.id;
                this.renderMascotPicker();
            });
            holder.append(btn);
        });
    }

    connectSSE() {
        const es = new EventSource("/api/events");
        es.addEventListener("accounts.changed", () => this.loadAccounts());
        es.addEventListener("rooms.changed", async () => {
            await this.loadRooms();
            if (this.currentRoomId) {
                this.renderRoomHeader();
                this.renderStudioFloor();
            }
        });
        es.addEventListener("attachments.changed", () => {
            if (this.currentRoomId) this.loadSharedFiles();
        });
        es.addEventListener("schedules.changed", () => {
            if (this.currentRoomId) this.loadSchedules();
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
        es.addEventListener("agent.state", (ev) => {
            const { room_id, account_id, state, snippet } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            if (!account_id) {
                this.liveStates = {};
            } else {
                this.liveStates[account_id] = { state, snippet };
            }
            this.renderStudioFloor();
        });
        es.addEventListener("agent.relay", (ev) => {
            const { room_id, from_id, to_id } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const fromName = this.accounts.find((a) => a.id === from_id)?.name || "Muse";
            const toName = this.accounts.find((a) => a.id === to_id)?.name || "Muse";
            const banner = document.getElementById("relayBanner");
            banner.textContent = `Estafet: ${fromName} → ${toName}`;
            banner.hidden = false;
            setTimeout(() => { banner.hidden = true; }, 4500);
        });
        es.addEventListener("typing", (ev) => {
            const { room_id, active, speaker } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const pill = document.getElementById("liveActivityPill");
            const stopBtn = document.getElementById("stopBtn");
            pill.hidden = !active;
            stopBtn.hidden = !active;
            if (active) pill.textContent = `${speaker || "Muse"} sedang mengetik…`;
        });
        es.onerror = () => {
            es.close();
            setTimeout(() => this.connectSSE(), 3000);
        };
    }

    bindEvents() {
        document.getElementById("themeToggleBtn").addEventListener("click", () => this.toggleTheme());
        document.getElementById("openAgentsBtn").addEventListener("click", () => this.openDrawer());
        document.getElementById("statusBtn").addEventListener("click", () => this.openDrawer());
        document.getElementById("heroAddAgentBtn").addEventListener("click", () => this.openDrawer());
        document.getElementById("closeAgentsBtn").addEventListener("click", () => this.closeDrawer());
        document.getElementById("agentsBackdrop").addEventListener("click", () => this.closeDrawer());

        document.getElementById("newRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("heroNewRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("roomSettingsBtn").addEventListener("click", () => this.openRoomSettings());
        document.getElementById("toggleDeskBtn").addEventListener("click", () => {
            const desk = document.getElementById("workspaceDesk");
            if (window.innerWidth <= 1080) desk.classList.toggle("force-open");
            else desk.hidden = !desk.hidden;
        });
        document.getElementById("roomSearch").addEventListener("input", () => this.renderRooms());

        document.querySelectorAll("[data-close]").forEach((btn) => {
            btn.addEventListener("click", () => this.closeModal(btn.dataset.close));
        });
        document.querySelectorAll(".modal").forEach((m) => {
            m.addEventListener("mousedown", (e) => { if (e.target === m) this.closeModal(m.id); });
        });
        document.querySelectorAll(".tab-pill").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll(".tab-pill, .tab-pane").forEach((el) => el.classList.remove("active"));
                btn.classList.add("active");
                document.getElementById(btn.dataset.tab).classList.add("active");
            });
        });

        document.getElementById("saveCookieBtn").addEventListener("click", () => this.saveCookieAccount());
        document.getElementById("startLoginBtn").addEventListener("click", () => this.startMuseLogin());
        document.getElementById("completeLoginBtn").addEventListener("click", () => this.completeMuseLogin());

        document.getElementById("rKind").addEventListener("change", () => {
            document.getElementById("rModeWrap").hidden = document.getElementById("rKind").value === "direct";
        });
        document.getElementById("createRoomBtn").addEventListener("click", () => this.createRoom());
        document.getElementById("saveRoomBtn").addEventListener("click", () => this.saveRoomSettings());
        document.getElementById("deleteRoomBtn").addEventListener("click", () => this.deleteRoom());
        document.getElementById("saveBriefBtn").addEventListener("click", () => this.saveBrief());
        document.getElementById("saveSchedBtn").addEventListener("click", () => this.saveSchedule());

        const input = document.getElementById("composerInput");
        document.getElementById("composer").addEventListener("submit", (e) => { e.preventDefault(); this.sendMessage(); });
        input.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.sendMessage(); }
        });
        input.addEventListener("input", () => {
            input.style.height = "auto";
            input.style.height = Math.min(input.scrollHeight, 140) + "px";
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
        document.querySelectorAll(".mode-chip").forEach((chip) => {
            chip.addEventListener("click", () => this.setQuickMode(chip.dataset.mode));
        });
    }

    openDrawer() {
        document.getElementById("drawerStatus").textContent = "";
        this.renderAgentCards();
        document.getElementById("agentsBackdrop").hidden = false;
        document.getElementById("agentsDrawer").hidden = false;
    }

    closeDrawer() {
        document.getElementById("agentsBackdrop").hidden = true;
        document.getElementById("agentsDrawer").hidden = true;
    }

    openModal(id) { document.getElementById(id).classList.add("open"); }
    closeModal(id) { document.getElementById(id).classList.remove("open"); }

    // ---------- Pure muse.ai Accounts ----------

    async loadAccounts() {
        this.accounts = (await this.api("/api/accounts")).accounts || [];
        this.renderSidebarAgents();
        this.renderStatusFooter();
        if (!document.getElementById("agentsDrawer").hidden) this.renderAgentCards();
        if (this.currentRoomId) this.renderStudioFloor();
    }

    renderStatusFooter() {
        const total = this.accounts.length;
        const online = this.accounts.filter((a) => a.status === "online").length;
        document.getElementById("statusDot").classList.toggle("online", online > 0 || total > 0);
        document.getElementById("statusText").textContent = total
            ? `${total} Agen muse.ai (${online} VM online)`
            : "Belum ada agen muse.ai · Tambah";
    }

    renderSidebarAgents() {
        const holder = document.getElementById("sidebarAgents");
        holder.replaceChildren();
        if (!this.accounts.length) {
            holder.append(this.el("p", "muted", "Klik + Kelola untuk menambah akun muse.ai."));
            return;
        }
        for (const a of this.accounts) {
            const btn = this.el("button", "mini-agent");
            btn.type = "button";
            btn.append(createMascotSVG(a.avatar_style || "cat", a.color || "#e06d53", a.status === "error" ? "error" : "idle", 28));
            const meta = this.el("div", "mini-agent-meta");
            meta.append(this.el("strong", "", a.name), this.el("small", "", a.desk_role || "Agen Muse"));
            const dot = this.el("span", `status-dot${a.status === "online" ? " online" : ""}`);
            btn.append(meta, dot);
            btn.addEventListener("click", () => this.openDirectChat(a));
            holder.append(btn);
        }
    }

    renderAgentCards() {
        const box = document.getElementById("agentCards");
        box.replaceChildren();
        if (!this.accounts.length) {
            box.append(this.el("p", "muted", "Belum ada akun muse.ai. Tambahkan di bawah lewat Cookie atau Email/OTP."));
            return;
        }
        for (const a of this.accounts) {
            const card = this.el("div", "agent-card");
            const left = this.el("div", "agent-card-left");
            left.append(createMascotSVG(a.avatar_style || "cat", a.color || "#e06d53", a.status === "error" ? "error" : "idle", 42));
            const info = this.el("div");
            info.append(this.el("strong", "", a.name));
            const statusLine = a.status === "online"
                ? `${a.desk_role || "Agen"} · VM ${(a.vm_id || "").slice(0, 8)}`
                : (a.last_error ? `Kendala: ${a.last_error.slice(0, 48)}` : `${a.desk_role || "Agen"} · ${a.hint || "siap"}`);
            info.append(this.el("small", "", statusLine));
            left.append(info);

            const acts = this.el("div", "agent-card-acts");
            const testBtn = this.el("button", "btn soft sm", "Uji VM");
            testBtn.type = "button";
            testBtn.addEventListener("click", async () => {
                testBtn.textContent = "…";
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" });
                document.getElementById("drawerStatus").textContent = r.ok ? `${a.name}: ${r.detail}` : `${a.name}: ${r.detail}`;
                testBtn.textContent = r.ok ? "OK" : "Gagal";
                await this.loadAccounts();
            });
            const wakeBtn = this.el("button", "btn soft sm", "Wake");
            wakeBtn.type = "button";
            wakeBtn.addEventListener("click", async () => {
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/wake`, { method: "POST" });
                document.getElementById("drawerStatus").textContent = r.detail;
            });
            const delBtn = this.el("button", "btn danger sm", "Hapus");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                if (!window.confirm(`Hapus agen ${a.name}?`)) return;
                await this.api(`/api/accounts/${encodeURIComponent(a.id)}`, { method: "DELETE" });
                await Promise.all([this.loadAccounts(), this.loadRooms()]);
            });
            acts.append(testBtn, wakeBtn, delBtn);
            card.append(left, acts);
            box.append(card);
        }
    }

    setDrawerStatus(text, isError = false) {
        const el = document.getElementById("drawerStatus");
        el.textContent = text;
        el.className = isError ? "error-line" : "status-mini";
    }

    async saveCookieAccount() {
        try {
            await this.api("/api/accounts", {
                method: "POST",
                body: JSON.stringify({
                    name: document.getElementById("cName").value.trim(),
                    desk_role: document.getElementById("cDeskRole").value.trim() || "Agen Muse",
                    role_prompt: document.getElementById("cRolePrompt").value.trim(),
                    avatar_style: this.selectedMascot,
                    secret: document.getElementById("cCookie").value.trim(),
                    proxy_url: document.getElementById("cProxy").value.trim(),
                }),
            });
            document.getElementById("cName").value = "";
            document.getElementById("cDeskRole").value = "";
            document.getElementById("cRolePrompt").value = "";
            document.getElementById("cCookie").value = "";
            this.setDrawerStatus("Agen muse.ai berhasil ditambahkan! Klik Uji VM untuk cek koneksi.");
            await this.loadAccounts();
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async startMuseLogin() {
        this.setDrawerStatus("Menghubungi halaman login muse.ai…");
        try {
            const r = await this.api("/api/muse/login/start", {
                method: "POST",
                body: JSON.stringify({ email: document.getElementById("eEmail").value.trim() }),
            });
            this.loginSessionId = r.session_id;
            document.getElementById("otpBox").hidden = false;
            this.setDrawerStatus(r.stage === "password" ? "Masukkan password muse.ai kamu." : "Kode verifikasi terkirim! Cek email lalu masukkan di bawah.");
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async completeMuseLogin() {
        this.setDrawerStatus("Memverifikasi kode dengan muse.ai…");
        try {
            await this.api("/api/muse/login/complete", {
                method: "POST",
                body: JSON.stringify({
                    session_id: this.loginSessionId,
                    code: document.getElementById("eCode").value.trim(),
                    name: document.getElementById("eName").value.trim() || "Muse",
                    desk_role: document.getElementById("eDeskRole").value.trim() || "Agen Muse",
                    avatar_style: this.selectedMascot,
                }),
            });
            document.getElementById("otpBox").hidden = true;
            document.getElementById("eCode").value = "";
            this.setDrawerStatus("Login muse.ai berhasil! Agen siap dipakai di studio.");
            await this.loadAccounts();
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async openDirectChat(account) {
        const res = await this.api("/api/rooms", {
            method: "POST",
            body: JSON.stringify({ name: account.name, kind: "direct", member_ids: [account.id], auto_mode: "none" }),
        });
        this.closeDrawer();
        await this.loadRooms();
        await this.selectRoom(res.room.id);
    }

    // ---------- Workspace Rooms & Living Studio Floor ----------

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
            list.append(this.el("p", "muted", "Belum ada ruang kerja. Klik + di atas."));
            return;
        }
        for (const r of filtered) {
            const btn = this.el("button", `room-item${r.id === this.currentRoomId ? " active" : ""}`);
            btn.type = "button";
            const badge = this.el("div", "room-badge-icon", r.kind === "group" ? `${r.members.length}M` : r.name.slice(0, 2).toUpperCase());
            badge.style.background = r.members[0]?.color || "#e06d53";
            const info = this.el("div", "room-info");
            const top = this.el("div", "room-top");
            top.append(this.el("span", "room-name", r.name));
            top.append(this.el("span", "room-mode-tag", r.kind === "direct" ? "1-on-1" : (MODE_LABELS[r.auto_mode] || "Tim")));
            const preview = r.last_message ? `${r.last_message.sender_name}: ${r.last_message.content}` : (r.members.map((m) => m.name).join(", ") || "Kosong");
            info.append(top, this.el("div", "room-preview", preview));
            btn.append(badge, info);
            btn.addEventListener("click", () => this.selectRoom(r.id));
            list.append(btn);
        }
    }

    currentRoom() { return this.rooms.find((r) => r.id === this.currentRoomId) || null; }

    async selectRoom(roomId) {
        this.currentRoomId = roomId;
        this.liveStates = {};
        this.pendingAttachments = [];
        this.renderAttachTray();
        document.getElementById("emptyState").hidden = true;
        document.getElementById("workspaceView").hidden = false;
        this.renderRooms();
        this.renderRoomHeader();
        this.renderStudioFloor();
        const room = this.currentRoom();
        document.getElementById("briefInput").value = room?.brief || "";
        this.messages = (await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages`)).messages || [];
        this.renderMessages(true);
        await Promise.all([this.loadSharedFiles(), this.loadSchedules()]);
    }

    renderRoomHeader() {
        const room = this.currentRoom();
        if (!room) return;
        document.getElementById("roomTitle").textContent = room.name;
        document.getElementById("roomMeta").textContent = room.kind === "direct"
            ? "MEJA 1-ON-1 MUSE.AI"
            : `${room.members.length} AGEN MUSE · ${MODE_LABELS[room.auto_mode] || room.auto_mode}`;
        const bar = document.getElementById("modeBar");
        bar.hidden = room.kind !== "group";
        bar.querySelectorAll(".mode-chip").forEach((c) => c.classList.toggle("active", c.dataset.mode === room.auto_mode));
    }

    renderStudioFloor() {
        const room = this.currentRoom();
        const stage = document.getElementById("deskStage");
        stage.replaceChildren();
        if (!room || !room.members.length) {
            stage.append(this.el("p", "muted", "Belum ada agen muse.ai di ruang ini."));
            return;
        }
        for (const m of room.members) {
            const live = this.liveStates[m.id];
            let mood = "idle";
            let label = m.status === "online" ? "Siap di meja" : "Stanby";
            if (live && (live.state === "thinking" || live.state === "typing")) {
                mood = live.state;
                label = live.state === "typing" ? "Mengetik…" : "Berpikir…";
            } else if (live && live.state === "error") {
                mood = "error";
                label = "Kendala VM";
            } else if (m.status === "error") {
                mood = "sleeping";
                label = "VM Tidur / Zzz";
            }

            const desk = this.el("button", `agent-desk${mood === "thinking" || mood === "typing" ? " is-active" : ""}${mood === "error" ? " is-error" : ""}${m.status === "online" ? " is-online" : ""}`);
            desk.type = "button";
            if (live && live.snippet && (live.state === "thinking" || live.state === "typing")) {
                desk.append(this.el("div", "speech-bubble", live.snippet));
            }
            desk.append(this.el("span", "desk-lamp"));
            desk.append(createMascotSVG(m.avatar_style || "cat", m.color || "#e06d53", mood, 64));
            const surface = this.el("div", "desk-surface");
            surface.append(
                this.el("span", "desk-name", m.name),
                this.el("span", "desk-role", m.desk_role || "Agen Muse"),
                this.el("span", "desk-state-pill", label),
            );
            desk.append(surface);
            desk.addEventListener("click", () => {
                const input = document.getElementById("composerInput");
                input.value = `@${m.name} ` + input.value;
                input.focus();
            });
            stage.append(desk);
        }
    }

    async setQuickMode(mode) {
        if (!this.currentRoomId) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({ auto_mode: mode }),
        });
        await this.loadRooms();
        this.renderRoomHeader();
    }

    openNewRoom() {
        document.getElementById("newRoomErr").textContent = "";
        const box = document.getElementById("rMemberChecks");
        box.replaceChildren();
        if (!this.accounts.length) {
            box.append(this.el("p", "muted", "Hubungkan minimal 1 akun muse.ai dulu di tombol + Kelola."));
        } else {
            for (const a of this.accounts) {
                const lbl = this.el("label", "check-item");
                const cb = document.createElement("input");
                cb.type = "checkbox"; cb.value = a.id; cb.checked = true;
                lbl.append(cb, this.el("span", "", `${a.name} (${a.desk_role || "Agen"})`));
                box.append(lbl);
            }
        }
        this.openModal("newRoomModal");
    }

    async createRoom() {
        const err = document.getElementById("newRoomErr");
        const kind = document.getElementById("rKind").value;
        const memberIds = Array.from(document.querySelectorAll("#rMemberChecks input:checked")).map((n) => n.value);
        if (!memberIds.length) { err.textContent = "Pilih minimal 1 agen muse.ai."; return; }
        let name = document.getElementById("rName").value.trim();
        if (!name) name = kind === "direct" ? (this.accounts.find((a) => a.id === memberIds[0])?.name || "Muse") : "Studio Tim Muse";
        try {
            const res = await this.api("/api/rooms", {
                method: "POST",
                body: JSON.stringify({
                    name, kind, member_ids: memberIds,
                    auto_mode: document.getElementById("rMode").value,
                    brief: document.getElementById("rBrief").value.trim(),
                }),
            });
            document.getElementById("rName").value = "";
            document.getElementById("rBrief").value = "";
            this.closeModal("newRoomModal");
            await this.loadRooms();
            await this.selectRoom(res.room.id);
        } catch (e) {
            err.textContent = e.message;
        }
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
            cb.type = "checkbox"; cb.value = a.id; cb.checked = active.has(a.id);
            lbl.append(cb, this.el("span", "", a.name));
            box.append(lbl);
        }
        this.openModal("roomSettingsModal");
    }

    async saveRoomSettings() {
        const memberIds = Array.from(document.querySelectorAll("#editMemberChecks input:checked")).map((n) => n.value);
        if (!memberIds.length) { document.getElementById("editRoomErr").textContent = "Pilih minimal 1 agen."; return; }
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
        this.renderRoomHeader();
        this.renderStudioFloor();
    }

    async deleteRoom() {
        if (!window.confirm("Hapus ruang kerja beserta riwayatnya?")) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, { method: "DELETE" });
        this.closeModal("roomSettingsModal");
        this.currentRoomId = null;
        await this.loadRooms();
        if (this.rooms.length) await this.selectRoom(this.rooms[0].id);
        else {
            document.getElementById("workspaceView").hidden = true;
            document.getElementById("emptyState").hidden = false;
        }
    }

    // ---------- Brief, Shared Files & Schedules ----------

    async saveBrief() {
        if (!this.currentRoomId) return;
        const st = document.getElementById("briefStatus");
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({ brief: document.getElementById("briefInput").value }),
        });
        st.textContent = "Brief ruang tersimpan untuk semua agen.";
        setTimeout(() => { st.textContent = ""; }, 2500);
        await this.loadRooms();
    }

    async loadSharedFiles() {
        const holder = document.getElementById("sharedFiles");
        const data = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/attachments`);
        holder.replaceChildren();
        if (!data.attachments.length) {
            holder.append(this.el("p", "muted", "Belum ada lampiran di ruang ini."));
            return;
        }
        for (const f of data.attachments) {
            const link = this.el("a", "file-row", f.filename);
            link.href = f.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            holder.append(link);
        }
    }

    async loadSchedules() {
        const list = document.getElementById("schedList");
        const data = await this.api(`/api/schedules?room_id=${encodeURIComponent(this.currentRoomId)}`);
        list.replaceChildren();
        if (!data.schedules.length) {
            list.append(this.el("p", "muted", "Belum ada jadwal rutin."));
            return;
        }
        for (const s of data.schedules) {
            const item = this.el("div", "sched-item");
            item.append(this.el("strong", "", `${s.name || "Rutin"} (${s.schedule_type} ${s.time_hm})`));
            item.append(this.el("span", "muted", s.prompt));
            const acts = this.el("div", "row-gap");
            const run = this.el("button", "btn soft sm", "Jalankan");
            run.type = "button";
            run.addEventListener("click", () => this.api(`/api/schedules/${s.id}/run`, { method: "POST" }));
            const del = this.el("button", "btn danger sm", "Hapus");
            del.type = "button";
            del.addEventListener("click", async () => {
                await this.api(`/api/schedules/${s.id}`, { method: "DELETE" });
                await this.loadSchedules();
            });
            acts.append(run, del);
            item.append(acts);
            list.append(item);
        }
    }

    async saveSchedule() {
        const prompt = document.getElementById("sPrompt").value.trim();
        if (!prompt || !this.currentRoomId) return;
        await this.api("/api/schedules", {
            method: "POST",
            body: JSON.stringify({
                room_id: this.currentRoomId,
                name: document.getElementById("sName").value.trim(),
                prompt,
                schedule_type: document.getElementById("sType").value,
                time_hm: document.getElementById("sTime").value.trim() || "09:00",
            }),
        });
        document.getElementById("sPrompt").value = "";
        await this.loadSchedules();
    }

    // ---------- Messages, Mentions & Upload ----------

    renderMessages(scroll = false) {
        const holder = document.getElementById("messageList");
        holder.replaceChildren();
        if (!this.messages.length) {
            holder.append(this.el("p", "muted", "Ruang kerja siap. Tulis arahan untuk tim agen muse.ai di bawah, atau klik karakter di meja studio untuk @tag langsung."));
            return;
        }
        const byId = Object.fromEntries(this.accounts.map((a) => [a.id, a]));
        for (const m of this.messages) {
            const isUser = m.sender_kind === "user";
            const row = this.el("div", `msg ${isUser ? "user" : "bot"}${m.status === "error" ? " error" : ""}`);
            row.dataset.msgId = String(m.id);
            const av = this.el("div", "msg-av");
            if (isUser) {
                av.textContent = "K";
            } else {
                const acct = byId[m.sender_id];
                av.append(createMascotSVG(acct?.avatar_style || "cat", acct?.color || "#e06d53", "idle", 30));
            }
            const bubble = this.el("div", "msg-bubble");
            const head = this.el("div", "msg-head");
            head.append(
                this.el("span", "msg-author", m.sender_name),
                this.el("span", "msg-time mono", new Date(m.created_at).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })),
            );
            const body = this.el("div", "msg-text", m.content || (m.status === "streaming" ? "Sedang menyusun jawaban…" : ""));
            bubble.append(head, body);
            if (m.attachments && m.attachments.length) {
                const atts = this.el("div", "msg-atts");
                for (const att of m.attachments) {
                    if ((att.mime_type || "").startsWith("image/")) {
                        const img = document.createElement("img");
                        img.src = att.url; img.alt = att.filename;
                        atts.append(img);
                    } else {
                        const a = this.el("a", "msg-att-link", att.filename);
                        a.href = att.url; a.target = "_blank";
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
            { tok: "all", label: "@all — Seluruh tim agen muse.ai diskusi 2 putaran" },
            ...room.members.map((mb) => ({ tok: mb.name, label: `@${mb.name} — ${mb.desk_role || "Agen"}` })),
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
        for (const att of this.pendingAttachments) tray.append(this.el("span", "attach-chip", att.filename));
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
}

document.addEventListener("DOMContentLoaded", () => {
    const app = new MuseStudioApp();
    window.museStudio = app;
    app.init();
});
