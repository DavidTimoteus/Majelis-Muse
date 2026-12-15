// Majelis AI client — same-origin only. All model text is rendered with textContent.
import { initV2 } from "/static/v2.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function icon(pathData, size = 16) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", pathData);
    svg.append(path);
    return svg;
}

const CLOSE_ICON = "M6 6l12 12M18 6 6 18";
const PENCIL_ICON = "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z";

class MajelisApp {
    constructor() {
        this.state = {
            rooms: [], seats: [], providers: [], currentRoom: null,
            messages: [], notes: [], tasks: [], taskDetail: null,
            csrfToken: null, displayName: "Pemilik", sending: false,
        };
        this.lastFocus = null;
        this.loadedRoom = null;
        this.refreshing = false;
    }

    async init() {
        this.bindEvents();
        const session = await this.api("/api/session");
        if (session.setup_required) { window.location.href = "/setup"; return; }
        if (!session.authenticated) { window.location.href = "/login"; return; }
        this.state.displayName = session.display_name || "Pemilik";
        this.state.csrfToken = (await this.api("/api/csrf")).csrf_token;
        this.renderUser();

        await Promise.all([this.loadRooms(), this.loadSeats(), this.loadProviders(), this.loadCoreMemory()]);
        if (this.state.rooms.length) await this.selectRoom(this.state.rooms[0].name);
        initV2(this);
        this.pollTimer = setInterval(() => {
            if (!document.hidden && !this.refreshing && !(this.v2 && this.v2.sseConnected)) this.refresh();
        }, 1500);
    }

    async api(path, options = {}) {
        const headers = { ...(options.headers || {}) };
        if (options.body) headers["Content-Type"] = "application/json";
        if (options.mutate) headers["X-CSRF-Token"] = this.state.csrfToken || "";
        const response = await fetch(path, { credentials: "include", ...options, headers });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
        return data;
    }

    el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    renderUser() {
        document.getElementById("userName").textContent = this.state.displayName;
        document.getElementById("userInitial").textContent = (this.state.displayName || "?").trim().charAt(0).toUpperCase();
    }

    bindEvents() {
        document.getElementById("composer").addEventListener("submit", (event) => {
            event.preventDefault();
            this.sendMessage();
        });
        const input = document.getElementById("messageInput");
        input.addEventListener("keydown", (event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
                event.preventDefault();
                this.sendMessage();
            }
        });
        input.addEventListener("input", () => {
            input.style.height = "auto";
            input.style.height = Math.min(input.scrollHeight, 180) + "px";
            const counter = document.getElementById("charCount");
            counter.textContent = `${input.value.length} / 12000`;
            counter.classList.toggle("near-limit", input.value.length > 10800);
        });
        document.getElementById("noteForm").addEventListener("submit", (event) => {
            event.preventDefault();
            this.addNote();
        });
        document.getElementById("saveCoreMemoryBtn").addEventListener("click", () => this.saveCoreMemory());
        document.getElementById("newRoomBtn").addEventListener("click", () => this.openModal("newRoomModal"));
        document.getElementById("settingsBtn").addEventListener("click", () => this.openSettings());
        document.getElementById("settingsLeftBtn").addEventListener("click", () => this.openSettings());
        document.getElementById("logoutBtn").addEventListener("click", () => this.logout());
        document.getElementById("createRoomBtn").addEventListener("click", () => this.createRoom());
        document.getElementById("saveSettingsBtn").addEventListener("click", () => this.saveSettings());
        document.getElementById("testMuseBtn").addEventListener("click", () => this.testProvider("muse"));
        document.getElementById("testGeminiBtn").addEventListener("click", () => this.testProvider("gemini"));
        document.getElementById("toggleAllSeats").addEventListener("click", () => this.toggleAllSeats());
        document.getElementById("renameRoomBtn").addEventListener("click", () => this.renameRoom());
        document.getElementById("manageRoomBtn").addEventListener("click", () => this.openRoomManager());
        document.getElementById("toggleRoomSeats").addEventListener("click", () => this.toggleRoomSeats());
        document.getElementById("saveRoomBtn").addEventListener("click", () => this.saveRoom());
        document.getElementById("deleteRoomBtn").addEventListener("click", () => this.deleteRoom());
        document.getElementById("testMuselinkBtn").addEventListener("click", () => this.testMuselink());
        document.querySelectorAll("[data-close]").forEach((button) => {
            button.addEventListener("click", () => this.closeModal(button.dataset.close));
        });
        document.querySelectorAll(".modal").forEach((modal) => {
            modal.addEventListener("keydown", (event) => this.trapFocus(event, modal));
            modal.addEventListener("mousedown", (event) => {
                if (event.target === modal) this.closeModal(modal.id);
            });
        });
    }

    // ---------- data loading ----------

    async loadRooms() {
        this.state.rooms = (await this.api("/api/rooms")).rooms;
        this.renderRooms();
    }

    async loadSeats() {
        this.state.seats = (await this.api("/api/seats")).seats;
        this.renderSeats();
        this.renderSeatCheckboxes();
    }

    async loadProviders() {
        this.state.providers = (await this.api("/api/providers")).providers;
        this.renderProviderPills();
        this.renderProviderStatus();
    }

    async loadCoreMemory() {
        this.state.coreMemory = (await this.api("/api/core-memory")).content;
        document.getElementById("coreMemoryInput").value = this.state.coreMemory;
    }

    async selectRoom(roomId) {
        this.state.currentRoom = roomId;
        this.state.messages = [];
        this.loadedRoom = null;
        document.getElementById("currentRoomName").textContent = roomId;
        this.renderRooms();
        await this.refresh(true);
    }

    async refresh(initial = false) {
        if (!this.state.currentRoom || this.refreshing) return;
        this.refreshing = true;
        const room = this.state.currentRoom;
        const full = this.loadedRoom !== room;
        const lastId = full ? null : (this.state.messages[this.state.messages.length - 1]?.id ?? null);
        const messagePath = `/api/rooms/${encodeURIComponent(room)}/messages${!full && lastId ? `?after_id=${lastId}` : ""}`;
        try {
            const [messages, notes, tasks, tools] = await Promise.all([
                this.api(messagePath),
                this.api(`/api/rooms/${encodeURIComponent(room)}/memory`),
                this.api(`/api/tasks?room_id=${encodeURIComponent(room)}`),
                this.api("/api/tools/requests"),
            ]);
            if (this.state.currentRoom !== room) return;
            const hadNewMessages = full || messages.messages.length > 0;
            if (full) this.state.messages = messages.messages;
            else if (messages.messages.length) this.state.messages = [...this.state.messages, ...messages.messages];
            this.loadedRoom = room;
            this.state.notes = notes.notes;
            this.state.tasks = tasks.tasks;
            this.state.tools = tools.requests;
            if (hadNewMessages) this.renderMessages();
            this.renderNotes();
            this.renderTaskList();
            this.renderToolRequests();

            const latest = this.state.tasks[this.state.tasks.length - 1];
            const id = latest ? latest.id : (initial ? null : this.state.taskDetail?.task?.id);
            if (id) {
                this.state.taskDetail = await this.api(`/api/tasks/${id}`);
            } else if (initial) {
                this.state.taskDetail = null;
            }
            this.renderTaskPanel();
        } catch (error) {
            console.error("Gagal memuat data:", error);
        } finally {
            this.refreshing = false;
        }
    }

    // ---------- rendering ----------

    renderProviderPills() {
        const holder = document.getElementById("providerPills");
        holder.replaceChildren();
        for (const type of ["muse", "gemini"]) {
            const setting = this.state.providers.find((p) => p.provider_type === type);
            const on = !!(setting && setting.enabled);
            const pill = this.el("span", `pill ${on ? "is-on" : "is-off"}`);
            pill.append(this.el("span", "pill-dot"));
            pill.append(this.el("span", "", `${type === "muse" ? "Muse" : "Gemini"}: ${on ? "aktif" : "nonaktif"}`));
            pill.title = on ? (setting.hint || "Tersambung") : "Buka pengaturan untuk mengaktifkan";
            holder.append(pill);
        }
        this.renderBanner();
    }

    renderBanner() {
        const banner = document.getElementById("providerBanner");
        const muse = this.state.providers.find((p) => p.provider_type === "muse");
        const gemini = this.state.providers.find((p) => p.provider_type === "gemini");
        banner.replaceChildren();
        if (!muse || !muse.enabled) {
            banner.hidden = false;
            banner.append(this.el("strong", "", "Muse belum aktif."));
            banner.append(this.el("span", "", " Klasifikasi dan sebagian besar kursi belum bisa merespons."));
            const button = this.el("button", "btn btn-secondary", "Buka pengaturan");
            button.type = "button";
            button.addEventListener("click", () => this.openSettings());
            banner.append(button);
        } else if (!gemini || !gemini.enabled) {
            banner.hidden = false;
            banner.append(this.el("strong", "", "Gemini belum aktif."));
            banner.append(this.el("span", "", " Pendapat kedua tidak akan dipanggil dalam pekerjaan."));
            const button = this.el("button", "btn btn-secondary", "Aktifkan");
            button.type = "button";
            button.addEventListener("click", () => this.openSettings());
            banner.append(button);
        } else {
            banner.hidden = true;
        }
    }

    renderRooms() {
        const list = document.getElementById("roomList");
        list.replaceChildren();
        if (!this.state.rooms.length) {
            list.append(this.el("p", "loading", "Belum ada ruang."));
            return;
        }
        for (const room of this.state.rooms) {
            const item = this.el("button", `room-item${room.name === this.state.currentRoom ? " active" : ""}`);
            item.type = "button";
            item.setAttribute("role", "listitem");
            const status = ROOM_STATUS[room.task_status] || "Siap";
            const badge = this.el("span", "room-badge", status);
            badge.dataset.state = room.task_status || "";
            const label = this.el("span", "room-name", room.name);
            if (room.is_system) label.append(this.el("span", "room-system", " · sistem"));
            item.append(label);
            item.append(badge);
            item.append(this.el("span", "room-meta", room.task_summary || "Belum ada pekerjaan"));
            item.addEventListener("click", () => this.selectRoom(room.name));
            list.append(item);
        }
    }

    renderSeats() {
        const list = document.getElementById("seatList");
        list.replaceChildren();
        for (const seat of this.state.seats) {
            const item = this.el("div", "seat-item");
            const top = this.el("div", "seat-top");
            const name = this.el("span", "seat-name", seat.name);
            const edit = this.el("button", "mini-btn");
            edit.type = "button";
            edit.setAttribute("aria-label", `Ubah nama ${seat.name}`);
            edit.append(icon(PENCIL_ICON, 13));
            edit.addEventListener("click", () => this.beginSeatEdit(name, seat));
            top.append(name);
            top.append(this.el("span", "seat-provider", seat.provider));
            top.append(edit);
            item.append(top);
            item.append(this.el("div", "seat-role", seat.role));
            list.append(item);
        }
    }

    beginSeatEdit(nameEl, seat) {
        const input = this.el("input", "seat-edit-input");
        input.value = seat.name;
        input.maxLength = 32;
        input.setAttribute("aria-label", `Nama baru untuk ${seat.name}`);
        nameEl.replaceWith(input);
        input.focus();
        input.select();
        let settled = false;
        const finish = async (save) => {
            if (settled) return;
            settled = true;
            const value = input.value.trim();
            if (!save || !value || value === seat.name) { this.renderSeats(); return; }
            if (value.includes(" ")) { window.alert("Nama kursi tidak boleh mengandung spasi."); this.renderSeats(); return; }
            try {
                await this.api(`/api/seats/${encodeURIComponent(seat.id)}`, {
                    method: "PUT", mutate: true, body: JSON.stringify({ display_name: value }),
                });
                await this.loadSeats();
                await this.refresh();
            } catch (error) {
                console.error(error);
                this.renderSeats();
            }
        };
        input.addEventListener("keydown", (event) => {
            if (event.key === "Enter") { event.preventDefault(); finish(true); }
            if (event.key === "Escape") { event.preventDefault(); finish(false); }
        });
        input.addEventListener("blur", () => finish(true));
    }

    async renameRoom() {
        if (!this.state.currentRoom) return;
        const nameEl = document.getElementById("currentRoomName");
        const input = this.el("input", "rename-input");
        input.value = this.state.currentRoom;
        input.maxLength = 64;
        input.setAttribute("aria-label", "Nama ruang baru");
        nameEl.replaceWith(input);
        input.focus();
        input.select();
        let settled = false;
        const finish = async (save) => {
            if (settled) return;
            settled = true;
            const oldName = this.state.currentRoom;
            const value = input.value.trim();
            if (!save || !value || value === oldName) { this.renderRoomName(oldName); return; }
            try {
                const detail = await this.api(`/api/rooms/${encodeURIComponent(oldName)}`);
                const seatIds = detail.members.map((member) => member.id || member.seat_id);
                await this.api(`/api/rooms/${encodeURIComponent(oldName)}`, {
                    method: "PUT", mutate: true,
                    body: JSON.stringify({ name: value, seat_ids: seatIds }),
                });
                await this.loadRooms();
                await this.selectRoom(value);
            } catch (error) {
                console.error(error);
                this.renderRoomName(oldName);
            }
        };
        input.addEventListener("keydown", (event) => {
            if (event.key === "Enter") { event.preventDefault(); finish(true); }
            if (event.key === "Escape") { event.preventDefault(); finish(false); }
        });
        input.addEventListener("blur", () => finish(true));
    }

    renderRoomName(name) {
        const holder = document.querySelector(".room-title-row");
        if (!holder) return;
        const existing = holder.querySelector(".rename-input");
        if (existing) existing.remove();
        if (!holder.querySelector("#currentRoomName")) holder.prepend(this.el("span", "topbar-room-name", name));
        holder.querySelector("#currentRoomName").textContent = name;
    }

    async openRoomManager() {
        if (!this.state.currentRoom) return;
        const error = document.getElementById("roomEditError");
        error.textContent = "";
        try {
            const detail = await this.api(`/api/rooms/${encodeURIComponent(this.state.currentRoom)}`);
            document.getElementById("roomEditName").value = detail.room.name;
            const modeSel = document.getElementById("roomEditMode");
            if (modeSel) modeSel.value = detail.room.auto_mode || "auto_pipeline";
            const holder = document.getElementById("roomEditSeats");
            holder.replaceChildren();
            const active = new Set(detail.members.map((member) => member.id || member.seat_id));
            for (const seat of this.state.seats) {
                const label = this.el("label", "seat-check");
                const checkbox = this.el("input");
                checkbox.type = "checkbox";
                checkbox.value = seat.id;
                checkbox.checked = active.has(seat.id);
                label.append(checkbox, this.el("span", "", seat.name));
                holder.append(label);
            }
            const system = !!detail.room.is_system;
            document.getElementById("deleteRoomBtn").hidden = system;
            document.getElementById("roomEditInfo").textContent = system
                ? "Ruang sistem tidak dapat dihapus. Nama dan anggota tetap dapat diubah."
                : "Menghapus ruang juga membatalkan pekerjaan aktif di dalamnya.";
            this.openModal("roomModal");
        } catch (err) {
            error.textContent = `Gagal memuat ruang: ${err.message}`;
        }
    }

    toggleRoomSeats() {
        const boxes = Array.from(document.querySelectorAll("#roomEditSeats input"));
        const check = boxes.some((box) => !box.checked);
        boxes.forEach((box) => { box.checked = check; });
        document.getElementById("toggleRoomSeats").textContent = check ? "Kosongkan" : "Pilih semua";
    }

    async saveRoom() {
        const error = document.getElementById("roomEditError");
        error.textContent = "";
        const oldName = this.state.currentRoom;
        const name = document.getElementById("roomEditName").value.trim();
        const seatIds = Array.from(document.querySelectorAll("#roomEditSeats input:checked")).map((node) => node.value);
        if (!name || !seatIds.length) {
            error.textContent = "Isi nama ruang dan pilih minimal satu anggota.";
            return;
        }
        try {
            await this.api(`/api/rooms/${encodeURIComponent(oldName)}`, {
                method: "PUT", mutate: true,
                body: JSON.stringify({ name, seat_ids: seatIds }),
            });
            this.closeModal("roomModal");
            await this.loadRooms();
            await this.selectRoom(name);
        } catch (err) {
            error.textContent = `Gagal menyimpan: ${err.message}`;
        }
    }

    async deleteRoom() {
        if (!window.confirm("Hapus ruang ini? Pekerjaan aktif akan dibatalkan.")) return;
        const error = document.getElementById("roomEditError");
        error.textContent = "";
        try {
            await this.api(`/api/rooms/${encodeURIComponent(this.state.currentRoom)}`, {
                method: "DELETE", mutate: true,
            });
            this.closeModal("roomModal");
            await this.loadRooms();
            await this.selectRoom(this.state.rooms[0]?.name || "");
        } catch (err) {
            error.textContent = `Gagal menghapus: ${err.message}`;
        }
    }

    renderSeatCheckboxes() {
        const holder = document.getElementById("seatCheckboxes");
        holder.replaceChildren();
        for (const seat of this.state.seats) {
            const label = this.el("label", "seat-check");
            const checkbox = this.el("input");
            checkbox.type = "checkbox";
            checkbox.value = seat.id;
            checkbox.checked = true;
            label.append(checkbox);
            label.append(this.el("span", "", seat.name));
            holder.append(label);
        }
    }

    renderMessages() {
        const holder = document.getElementById("chatMessages");
        holder.replaceChildren();
        if (!this.state.messages.length) {
            const empty = this.el("div", "empty-state");
            empty.append(this.el("h3", "", "Ruang ini masih kosong"));
            empty.append(this.el("p", "", "Tulis pesan pertama. Gunakan @nama untuk memanggil satu kursi, atau tulis permintaan kerja untuk memicu alur kerja."));
            holder.append(empty);
            return;
        }
        for (const message of this.state.messages) {
            const kind = message.kind === "user" ? "user" : (message.kind === "system" ? "system" : "assistant");
            const item = this.el("div", `message ${kind}`);
            const avatar = this.el("div", "message-avatar", (message.speaker_name || "?").charAt(0).toUpperCase());
            const body = this.el("div", "message-body");
            const meta = this.el("div", "message-meta");
            meta.append(this.el("span", "message-author", message.speaker_name));
            meta.append(document.createTextNode(` · ${formatTime(message.timestamp)}`));
            body.append(meta);
            body.append(this.el("div", "message-content", message.content));
            item.append(avatar);
            item.append(body);
            holder.append(item);
        }
        holder.scrollTop = holder.scrollHeight;
    }

    renderTaskPanel() {
        const panel = document.getElementById("taskPanel");
        panel.replaceChildren();
        const detail = this.state.taskDetail;
        if (!detail || !detail.task) { panel.hidden = true; return; }
        panel.hidden = false;
        const task = detail.task;
        const head = this.el("div", "task-head");
        head.append(this.el("span", "task-title", "Pekerjaan terakhir"));
        const stateLabel = TASK_STATUS[task.status] || task.status;
        const state = this.el("span", "task-state", stateLabel);
        state.dataset.state = task.status;
        head.append(state);
        panel.append(head);
        panel.append(this.el("div", "task-error", task.original_prompt));

        if (detail.steps && detail.steps.length) {
            const steps = this.el("div", "task-steps");
            for (const step of detail.steps) {
                const chip = this.el("span", "step-chip", `${step.seat_name}: ${STEP_STATUS[step.status] || step.status}`);
                chip.dataset.state = step.status;
                chip.title = step.error_message || step.artifact || "";
                steps.append(chip);
            }
            panel.append(steps);
        }
        if (task.error_message) {
            panel.append(this.el("div", "task-error", `Kendala: ${task.error_message}`));
        }
        const actions = this.el("div", "inline-actions");
        if (task.status === "queued" || task.status === "running") {
            const cancel = this.el("button", "btn btn-secondary", "Batalkan pekerjaan");
            cancel.type = "button";
            cancel.addEventListener("click", () => this.cancelTask(task.id));
            actions.append(cancel);
        } else if (task.status === "failed" || task.status === "cancelled") {
            const retry = this.el("button", "btn btn-secondary", "Ulangi dengan prompt sama");
            retry.type = "button";
            retry.addEventListener("click", () => this.retryTask(task.id));
            actions.append(retry);
        }
        if (actions.childElementCount) panel.append(actions);
    }

    async cancelTask(taskId) {
        try {
            await this.api(`/api/tasks/${taskId}/cancel`, { method: "POST", mutate: true });
            await this.refresh();
        } catch (error) {
            console.error(error);
        }
    }

    async retryTask(taskId) {
        try {
            await this.api(`/api/tasks/${taskId}/retry`, { method: "POST", mutate: true });
            await this.refresh();
        } catch (error) {
            console.error(error);
        }
    }

    renderTaskList() {
        const holder = document.getElementById("taskList");
        holder.replaceChildren();
        if (!this.state.tasks.length) {
            holder.append(this.el("p", "muted", "Belum ada pekerjaan."));
            return;
        }
        for (const task of this.state.tasks) {
            const row = this.el("div", "task-row");
            const top = this.el("div", "task-row-top");
            top.append(this.el("span", "task-row-prompt", task.original_prompt));
            const state = this.el("span", "task-row-state", TASK_STATUS[task.status] || task.status);
            state.dataset.state = task.status;
            top.append(state);
            row.append(top);
            holder.append(row);
        }
    }

    renderToolRequests() {
        const holder = document.getElementById("toolRequests");
        if (!holder) return;
        holder.replaceChildren();
        const pending = (this.state.tools || []).filter((item) => item.status === "pending");
        if (!pending.length) {
            holder.append(this.el("p", "muted", "Tidak ada permintaan."));
            return;
        }
        for (const item of pending) {
            const row = this.el("div", "tool-row");
            row.append(this.el("div", "tool-desc", `${item.seat_name}: ${item.operation} ${item.root_name}/${item.rel_path}`));
            const actions = this.el("div", "inline-actions");
            const approve = this.el("button", "btn btn-primary", "Izinkan");
            approve.type = "button";
            approve.addEventListener("click", () => this.resolveTool(item.id, "approve"));
            const deny = this.el("button", "btn btn-secondary", "Tolak");
            deny.type = "button";
            deny.addEventListener("click", () => this.resolveTool(item.id, "deny"));
            actions.append(approve, deny);
            row.append(actions);
            holder.append(row);
        }
    }

    async resolveTool(id, action) {
        try {
            const result = await this.api(`/api/tools/requests/${id}/${action}`, { method: "POST", mutate: true });
            if (result.error) window.alert(`Gagal: ${result.error}`);
            await this.refresh();
        } catch (error) {
            console.error(error);
        }
    }

    async testMuselink() {
        const node = document.getElementById("muselinkTestResult");
        node.textContent = "Menguji…";
        try {
            const body = {
                endpoint: document.getElementById("muselinkEndpoint").value.trim(),
                model_id: "muselink",
            };
            const credential = document.getElementById("muselinkCredential").value;
            if (credential) body.credential = credential;
            const result = await this.api("/api/providers/muselink/test", { method: "POST", mutate: true, body: JSON.stringify(body) });
            node.textContent = result.ok ? "Tersambung. Izin baca aktif." : `Gagal: ${result.error}`;
        } catch (error) {
            node.textContent = `Gagal: ${error.message}`;
        }
    }

    renderNotes() {
        const holder = document.getElementById("noteList");
        holder.replaceChildren();
        if (!this.state.notes.length) {
            holder.append(this.el("p", "muted", "Belum ada catatan ruang."));
            return;
        }
        for (const note of this.state.notes) {
            const item = this.el("div", "note-item");
            item.append(this.el("span", "note-text", note.content));
            const remove = this.el("button", "note-remove");
            remove.type = "button";
            remove.setAttribute("aria-label", `Hapus catatan: ${note.content}`);
            remove.append(icon(CLOSE_ICON, 14));
            remove.addEventListener("click", async () => {
                try {
                    await this.api(`/api/rooms/${encodeURIComponent(this.state.currentRoom)}/memory/${note.id}`, { method: "DELETE", mutate: true });
                    await this.refresh();
                } catch (error) {
                    console.error(error);
                }
            });
            item.append(remove);
            holder.append(item);
        }
    }

    renderProviderStatus() {
        const holder = document.getElementById("providerStatus");
        holder.replaceChildren();
        for (const type of ["muse", "gemini"]) {
            const setting = this.state.providers.find((p) => p.provider_type === type);
            const on = !!(setting && setting.enabled);
            const row = this.el("div", "provider-row");
            row.append(this.el("span", `pill-dot ${on ? "is-on-dot" : ""}`));
            row.append(this.el("span", "provider-row-name", type === "muse" ? "Muse" : "Gemini"));
            row.append(this.el("span", "provider-row-state", setting ? (on ? "aktif" : "nonaktif") : "belum dikonfigurasi"));
            row.append(this.el("span", "provider-row-hint", setting?.hint || "—"));
            holder.append(row);
        }
        document.getElementById("museDot").classList.toggle("is-on", this.state.providers.some((p) => p.provider_type === "muse" && p.enabled));
        document.getElementById("geminiDot").classList.toggle("is-on", this.state.providers.some((p) => p.provider_type === "gemini" && p.enabled));
    }

    // ---------- actions ----------

    async sendMessage() {
        const input = document.getElementById("messageInput");
        const error = document.getElementById("composerError");
        const button = document.getElementById("sendBtn");
        const text = input.value.trim();
        error.textContent = "";
        if (!text || !this.state.currentRoom || this.state.sending) return;
        this.state.sending = true;
        button.disabled = true;
        document.getElementById("composer").setAttribute("aria-busy", "true");
        try {
            await this.api("/api/messages", {
                method: "POST",
                mutate: true,
                body: JSON.stringify({ room_id: this.state.currentRoom, text }),
            });
            input.value = "";
            input.style.height = "auto";
            await this.refresh();
        } catch (err) {
            error.textContent = `Pesan gagal dikirim: ${err.message}`;
        } finally {
            this.state.sending = false;
            button.disabled = false;
            document.getElementById("composer").removeAttribute("aria-busy");
        }
    }

    async saveCoreMemory() {
        const status = document.getElementById("memoryStatus");
        status.textContent = "Menyimpan…";
        try {
            await this.api("/api/core-memory", {
                method: "PUT", mutate: true,
                body: JSON.stringify({ content: document.getElementById("coreMemoryInput").value }),
            });
            status.textContent = "Catatan tersimpan.";
        } catch (error) {
            status.textContent = `Gagal: ${error.message}`;
        }
    }

    async addNote() {
        const input = document.getElementById("noteInput");
        const content = input.value.trim();
        if (!content) return;
        try {
            await this.api(`/api/rooms/${encodeURIComponent(this.state.currentRoom)}/memory`, {
                method: "POST", mutate: true, body: JSON.stringify({ content }),
            });
            input.value = "";
            await this.refresh();
        } catch (error) {
            console.error(error);
        }
    }

    async openSettings() {
        await this.loadProviders();
        const muse = this.state.providers.find((p) => p.provider_type === "muse");
        const gemini = this.state.providers.find((p) => p.provider_type === "gemini");
        document.getElementById("museEndpoint").value = muse?.endpoint || "http://127.0.0.1:18610/v1";
        document.getElementById("museModelId").value = muse?.model_id || "";
        document.getElementById("museEnabled").checked = !!muse?.enabled;
        document.getElementById("geminiEndpoint").value = gemini?.endpoint || "https://generativelanguage.googleapis.com/v1beta/models";
        document.getElementById("geminiModelId").value = gemini?.model_id || "";
        document.getElementById("geminiEnabled").checked = !!gemini?.enabled;
        const link = this.state.providers.find((p) => p.provider_type === "muselink");
        document.getElementById("muselinkEndpoint").value = link?.endpoint || "";
        document.getElementById("muselinkEnabled").checked = !!link?.enabled;
        document.getElementById("muselinkCredential").value = "";
        document.getElementById("muselinkDot").classList.toggle("is-on", !!link?.enabled);
        document.getElementById("providerHint").value = muse?.hint || gemini?.hint || "";
        document.getElementById("museCredential").value = "";
        document.getElementById("geminiCredential").value = "";
        document.getElementById("settingsError").textContent = "";
        this.openModal("settingsModal");
    }

    async testProvider(type) {
        const resultNode = document.getElementById(`${type}TestResult`);
        resultNode.textContent = "Menguji…";
        try {
            const body = {
                endpoint: document.getElementById(`${type}Endpoint`).value.trim(),
                model_id: document.getElementById(`${type}ModelId`).value.trim(),
            };
            const credential = document.getElementById(`${type}Credential`).value;
            if (credential) body.credential = credential;
            const result = await this.api(`/api/providers/${type}/test`, { method: "POST", mutate: true, body: JSON.stringify(body) });
            resultNode.textContent = result.ok
                ? `Tersambung. Model: ${result.models.slice(0, 5).join(", ") || "(tidak ada)"}`
                : `Gagal: ${result.error}`;
        } catch (error) {
            resultNode.textContent = `Gagal: ${error.message}`;
        }
    }

    async saveSettings() {
        const error = document.getElementById("settingsError");
        error.textContent = "";
        try {
            for (const type of ["muse", "gemini"]) {
                const endpoint = document.getElementById(`${type}Endpoint`).value.trim();
                const model = document.getElementById(`${type}ModelId`).value.trim();
                const credential = document.getElementById(`${type}Credential`).value;
                const existing = this.state.providers.find((p) => p.provider_type === type);
                if ((!credential && !existing) || !endpoint || !model) continue;
                await this.api(`/api/providers/${type}`, {
                    method: "POST", mutate: true,
                    body: JSON.stringify({
                        endpoint, model_id: model,
                        credential: credential || undefined,
                        hint: document.getElementById("providerHint").value.trim(),
                        enabled: document.getElementById(`${type}Enabled`).checked,
                    }),
                });
            }
            const linkEndpoint = document.getElementById("muselinkEndpoint").value.trim();
            const linkCredential = document.getElementById("muselinkCredential").value;
            const linkExisting = this.state.providers.find((p) => p.provider_type === "muselink");
            if (linkEndpoint && (linkCredential || linkExisting)) {
                await this.api("/api/providers/muselink", {
                    method: "POST", mutate: true,
                    body: JSON.stringify({
                        endpoint: linkEndpoint, model_id: "muselink",
                        credential: linkCredential || undefined,
                        hint: "Alat baca lokal", enabled: document.getElementById("muselinkEnabled").checked,
                    }),
                });
            }
            await this.loadProviders();
            await this.refresh();
            this.closeModal("settingsModal");
        } catch (err) {
            error.textContent = `Pengaturan gagal disimpan: ${err.message}`;
        }
    }

    async createRoom() {
        const error = document.getElementById("roomError");
        error.textContent = "";
        const name = document.getElementById("newRoomName").value.trim();
        const seatIds = Array.from(document.querySelectorAll("#seatCheckboxes input:checked")).map((node) => node.value);
        if (!name || !seatIds.length) {
            error.textContent = "Isi nama ruang dan pilih minimal satu anggota.";
            return;
        }
        try {
            await this.api("/api/rooms", { method: "POST", mutate: true, body: JSON.stringify({ name, seat_ids: seatIds }) });
            document.getElementById("newRoomName").value = "";
            this.closeModal("newRoomModal");
            await this.loadRooms();
            await this.selectRoom(name);
        } catch (err) {
            error.textContent = `Ruang gagal dibuat: ${err.message}`;
        }
    }

    toggleAllSeats() {
        const boxes = Array.from(document.querySelectorAll("#seatCheckboxes input"));
        const shouldCheck = boxes.some((box) => !box.checked);
        boxes.forEach((box) => { box.checked = shouldCheck; });
        document.getElementById("toggleAllSeats").textContent = shouldCheck ? "Kosongkan" : "Pilih semua";
    }

    async logout() {
        try { await this.api("/api/logout", { method: "POST", mutate: true }); } catch (_) { /* session already gone */ }
        window.location.href = "/login";
    }

    // ---------- modal accessibility ----------

    openModal(id) {
        this.lastFocus = document.activeElement;
        const modal = document.getElementById(id);
        modal.classList.add("active");
        const target = modal.querySelector("input, button:not([data-close]), textarea");
        (target || modal.querySelector("button"))?.focus();
    }

    closeModal(id) {
        document.getElementById(id).classList.remove("active");
        if (this.lastFocus && typeof this.lastFocus.focus === "function") this.lastFocus.focus();
        this.lastFocus = null;
    }

    trapFocus(event, modal) {
        if (event.key === "Escape") {
            event.preventDefault();
            this.closeModal(modal.id);
            return;
        }
        if (event.key !== "Tab") return;
        const items = Array.from(modal.querySelectorAll("button:not([disabled]), input:not([disabled]), textarea:not([disabled])"))
            .filter((node) => node.offsetParent !== null);
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    }
}

const ROOM_STATUS = { queued: "Antrean", running: "Berjalan", completed: "Selesai", failed: "Gagal" };
const TASK_STATUS = { queued: "Antrean", running: "Berjalan", completed: "Selesai", failed: "Gagal", cancelled: "Dibatalkan" };
const STEP_STATUS = { running: "berjalan", completed: "selesai", failed: "gagal" };

function formatTime(iso) {
    try {
        return new Date(iso).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
    } catch (_) {
        return iso || "";
    }
}

document.addEventListener("DOMContentLoaded", () => {
    window.majelisApp = new MajelisApp();
    window.majelisApp.init();
});
