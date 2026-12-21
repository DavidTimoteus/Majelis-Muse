// Rooms list, selection, creation, settings & per-room role overrides (extracted from app.js, v9.3.0)
// Safe DOM construction only.

import { createIcon } from "/static/icons.js";

const MODE_LABELS = {
    majelis: "Majelis 3 Fase",
    discuss: "Diskusi 2×",
    relay: "Estafet",
    all: "Giliran 1×",
    none: "Manual @tag",
};

const roomsMethods = {
    async loadRooms() {
        this.rooms = (await this.api("/api/rooms")).rooms || [];
        this.renderRooms();
    },

    _formatRoomPreview(r) {
        if (!r.last_message) return r.members.map((m) => m.name).join(", ") || "Kosong";
        const content = String(r.last_message.content || "").trim();
        if (content.startsWith("[MAJELIS-QUOTA]")) return "Cek kuota langganan";
        if (content.startsWith("[MAJELIS-REFERRAL]")) return "Cek kode referral";
        if (content.startsWith("[MAJELIS-AVATAR]")) return "Ganti avatar agen";
        return `${r.last_message.sender_name}: ${content}`;
    },

    _buildRoomAvatar(r, idx, isGroup) {
        const wrap = this.el("div", `room-lead-wrap${isGroup ? " is-group" : " is-direct"}`);
        if (isGroup) {
            wrap.append(createIcon("users", 16));
            wrap.append(this.el("span", "room-group-count mono", String(r.members.length || 0)));
            return wrap;
        }
        const memberId = r.members[0]?.id;
        const acct = this.accounts.find((a) => a.id === memberId) || r.members[0];
        const sleeping = acct && acct.enabled === 0;
        if (sleeping) wrap.classList.add("is-sleeping");
        wrap.append(this.avatarNode(acct, idx, 32, { animated: !sleeping && acct?.status === "online", hoverAnimate: true }));
        if (!sleeping && acct?.status === "online") wrap.append(this.el("span", "room-online-dot"));
        return wrap;
    },

    _buildRoomRow(r, idx) {
        const isGroup = r.kind === "group";
        const active = r.id === this.currentRoomId;
        const directAcct = !isGroup ? (this.accounts.find((a) => a.id === r.members[0]?.id) || r.members[0]) : null;
        const isSleeping = Boolean(directAcct && directAcct.enabled === 0);
        const row = this.el("div", `room-row${active ? " active" : ""}${isGroup ? " is-group-row" : " is-direct-row"}${isSleeping ? " is-sleeping" : ""}`);
        const btn = this.el("button", "room-item");
        btn.type = "button";
        btn.dataset.roomId = r.id;
        btn.title = isGroup
            ? `Diskusi grup: ${r.name} (${r.members.length} agen)`
            : `Chat 1-on-1: ${r.name}${isSleeping ? " (Tidur)" : ""}`;
        if (active) btn.setAttribute("aria-current", "true");

        const info = this.el("div", "room-info");
        const top = this.el("div", "room-top");
        top.append(this.el("span", "room-name", r.name));
        if (isGroup) {
            top.append(this.el("span", "room-mode-tag is-group-tag", MODE_LABELS[r.auto_mode] || "Grup"));
        } else if (isSleeping) {
            top.append(this.el("span", "room-mode-tag", "Tidur"));
        }
        info.append(top, this.el("div", "room-preview", this._formatRoomPreview(r)));
        btn.append(this._buildRoomAvatar(r, idx, isGroup), info);
        btn.addEventListener("click", () => {
            this.toggleMobileRail(false);
            this.selectRoom(r.id);
        });

        const hoverActs = this.el("div", "room-hover-acts");
        const cfgBtn = this.el("button", "room-act-icon");
        cfgBtn.append(createIcon("settings", 13));
        cfgBtn.type = "button";
        cfgBtn.title = `Atur ruang ${r.name}`;
        cfgBtn.setAttribute("aria-label", cfgBtn.title);
        cfgBtn.addEventListener("click", async (e) => {
            e.stopPropagation();
            if (this.currentRoomId !== r.id) await this.selectRoom(r.id);
            this.openRoomSettings();
        });
        const delBtn = this.el("button", "room-act-icon danger");
        delBtn.append(createIcon("trash", 13));
        delBtn.type = "button";
        delBtn.title = `Hapus ruang ${r.name}`;
        delBtn.setAttribute("aria-label", delBtn.title);
        delBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            this.deleteRoom(r.id, r.name);
        });
        hoverActs.append(cfgBtn, delBtn);
        row.append(btn, hoverActs);
        return row;
    },

    renderRooms() {
        const list = document.getElementById("roomList");
        const q = document.getElementById("roomSearch").value.trim().toLowerCase();
        list.replaceChildren();
        const filtered = this.rooms.filter((r) => !q || r.name.toLowerCase().includes(q));
        if (!filtered.length) {
            list.append(this.el("p", "muted", "Belum ada ruang kerja. Klik + Baru di atas."));
            return;
        }
        const groups = filtered.filter((r) => r.kind === "group");
        const directs = filtered.filter((r) => r.kind !== "group");
        if (groups.length) {
            list.append(this.el("div", "room-group-label is-group", `DISKUSI TIM (${groups.length})`));
            groups.forEach((r, idx) => list.append(this._buildRoomRow(r, idx)));
        }
        if (directs.length) {
            list.append(this.el("div", "room-group-label is-direct", `CHAT 1-ON-1 (${directs.length})`));
            directs.forEach((r, idx) => list.append(this._buildRoomRow(r, idx)));
        }
    },

    currentRoom() { return this.rooms.find((r) => r.id === this.currentRoomId) || null; },

    async selectRoom(roomId) {
        this.currentRoomId = roomId;
        this.liveStates = {};
        this.pendingAttachments = [];
        this.replyTarget = null;
        this.closeEmojiPicker();
        this.renderAttachTray();
        this.renderReplyTray();
        document.getElementById("emptyState").hidden = true;
        document.getElementById("workspaceView").hidden = false;
        this.renderRooms();
        this.renderRoomHeader();
        this.renderStudioFloor();
        this.renderTaskAssigneeOptions();
        this.api(`/api/rooms/${encodeURIComponent(roomId)}/warm`, { method: "POST" }).catch(() => {});
        const room = this.currentRoom();
        document.getElementById("briefInput").value = room?.brief || "";
        this.syncDirectSessionsVisibility?.(room);
        this.syncNativeMusePane?.(room);
        this.messages = (await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages`)).messages || [];
        this.renderMessages(true);
        this.renderStudioFloor();
        this._ensureStreamWatch();
        const loaders = [this.loadTasks(), this.loadDecisions(), this.loadArtifacts(), this.loadSharedFiles(), this.loadSchedules()];
        if (room && room.kind === "direct") loaders.push(this.loadDirectSessions());
        await Promise.all(loaders);
    },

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
        const pWrap = document.getElementById("rPresetsWrap");
        if (pWrap) pWrap.hidden = document.getElementById("rKind")?.value === "direct";
        this.renderNewRoomPresets?.();
        this.openModal("newRoomModal");
    },

    async openDiskusiRoom() {
        const existing = this.rooms.find((r) => r.name === "Diskusi Antar Agent");
        if (existing) { await this.selectRoom(existing.id); return; }
        const ids = this.accounts.filter((a) => a.enabled).map((a) => a.id);
        if (!ids.length) return;
        const res = await this.api("/api/rooms", { method: "POST", body: JSON.stringify({
            name: "Diskusi Antar Agent", kind: "group", member_ids: ids,
            auto_mode: "majelis",
            brief: "Ruang khusus antar agent bertukar pesan dan berbagi ide. Usulan, kritik, sintesis. Bukan ruang eksekusi.",
        }) });
        await this.loadRooms();
        await this.selectRoom(res.room.id);
    },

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
    },

    openRoomSettings() {
        const room = this.currentRoom();
        if (!room) return;
        document.getElementById("editRoomErr").textContent = "";
        document.getElementById("editRoomName").value = room.name;
        document.getElementById("editRoomMode").value = room.auto_mode;
        const synthSel = document.getElementById("editSynthesizer");
        synthSel.replaceChildren();
        const auto = document.createElement("option");
        auto.value = ""; auto.textContent = "Otomatis (Mandor / member pertama)";
        synthSel.append(auto);
        for (const m of room.members) {
            const opt = document.createElement("option");
            opt.value = m.id; opt.textContent = m.name;
            synthSel.append(opt);
        }
        synthSel.value = room.synthesizer_id || "";
        document.getElementById("editMajelisBudget").value = room.majelis_budget || 0;
        document.getElementById("editAutoAllow").checked = Boolean(room.auto_allow);
        const revEl = document.getElementById("editAutoRevise");
        if (revEl) revEl.checked = room.auto_revise !== 0 && room.auto_revise !== false;
        const est = this.majelisEstimate(room);
        document.getElementById("majelisEstimate").textContent =
            `Estimasi Majelis: ${est.replies} balasan (${est.phases.join(" → ")})`;
        const activeSet = new Set(room.members.map((m) => m.id));
        this.editMemberOrder = [
            ...room.members.map((m) => ({
                id: m.id, name: m.name, checked: true,
                room_role: m.room_role || "", room_role_prompt: m.room_role_prompt || "",
                default_desk_role: m.default_desk_role || m.desk_role || "Agen Muse",
            })),
            ...this.accounts.filter((a) => !activeSet.has(a.id)).map((a) => ({
                id: a.id, name: a.name, checked: false,
                room_role: "", room_role_prompt: "", default_desk_role: a.desk_role || "Agen Muse",
            })),
        ];
        this.renderMemberOrderList();
        this.updateEditRoomSynthesizerHint?.();
        this.openModal("roomSettingsModal");
        if (typeof this.preloadRoleTemplates === "function") {
            this.preloadRoleTemplates().then(() => {
                if (document.getElementById("roomSettingsModal")?.classList.contains("open")) {
                    this.renderMemberOrderList();
                }
            }).catch(() => {});
        }
    },

    _buildMemberRoleEditor(item) {
        const roleRow = this.el("div", "member-role-row");
        const sel = document.createElement("select");
        sel.className = "quick-role-sel";
        sel.setAttribute("aria-label", `Preset peran ruang untuk ${item.name}`);
        const defOpt = document.createElement("option");
        defOpt.value = "";
        defOpt.textContent = `Default (${item.default_desk_role})`;
        sel.append(defOpt);
        const templates = this._roleSkillTemplates || [];
        for (const t of templates) {
            const o = document.createElement("option");
            o.value = String(t.id);
            o.textContent = `${t.name} (${t.desk_role})`;
            if (item.room_role && item.room_role.toLowerCase() === (t.desk_role || "").toLowerCase()) o.selected = true;
            sel.append(o);
        }
        const roleIn = document.createElement("input");
        roleIn.type = "text"; roleIn.maxLength = 48;
        roleIn.placeholder = `Jabatan khusus ruang (default: ${item.default_desk_role})`;
        roleIn.value = item.room_role || "";
        roleIn.addEventListener("input", () => { item.room_role = roleIn.value; });

        const promptIn = document.createElement("input");
        promptIn.type = "text"; promptIn.maxLength = 3000;
        promptIn.placeholder = "Instruksi peran khusus di ruang ini (kosong = pakai profil)…";
        promptIn.value = item.room_role_prompt || "";
        promptIn.addEventListener("input", () => { item.room_role_prompt = promptIn.value; });

        sel.addEventListener("change", () => {
            if (!sel.value) { item.room_role = ""; item.room_role_prompt = ""; roleIn.value = ""; promptIn.value = ""; return; }
            const tpl = templates.find((t) => String(t.id) === sel.value);
            if (!tpl) return;
            item.room_role = tpl.desk_role || tpl.name;
            item.room_role_prompt = tpl.role_prompt || "";
            roleIn.value = item.room_role;
            promptIn.value = item.room_role_prompt;
        });
        const resetBtn = this.el("button", "btn soft sm", "Reset Default");
        resetBtn.type = "button";
        resetBtn.title = "Kosongkan peran khusus ruang ini dan kembali ke profil default";
        resetBtn.addEventListener("click", () => {
            item.room_role = "";
            item.room_role_prompt = "";
            roleIn.value = "";
            promptIn.value = "";
            sel.value = "";
        });
        const top = this.el("div", "member-role-top");
        top.append(sel, roleIn, resetBtn);
        roleRow.append(top, promptIn);
        return roleRow;
    },

    renderMemberOrderList() {
        const box = document.getElementById("editMemberOrder");
        box.replaceChildren();
        this.editMemberOrder.forEach((item, idx) => {
            const card = this.el("div", "member-order-card");
            const row = this.el("div", "member-order-row");
            const lbl = this.el("label");
            const cb = document.createElement("input");
            cb.type = "checkbox";
            cb.checked = item.checked;
            cb.addEventListener("change", () => { item.checked = cb.checked; this.renderMemberOrderList(); });
            lbl.append(cb, this.el("span", "", `${idx + 1}. ${item.name}`));

            const btns = this.el("div", "row-gap");
            const up = this.el("button", "btn soft sm", "↑");
            up.type = "button"; up.disabled = idx === 0;
            up.setAttribute("aria-label", `Naikkan urutan ${item.name}`);
            up.addEventListener("click", () => {
                if (idx === 0) return;
                [this.editMemberOrder[idx - 1], this.editMemberOrder[idx]] = [this.editMemberOrder[idx], this.editMemberOrder[idx - 1]];
                this.renderMemberOrderList();
            });
            const down = this.el("button", "btn soft sm", "↓");
            down.type = "button"; down.disabled = idx === this.editMemberOrder.length - 1;
            down.setAttribute("aria-label", `Turunkan urutan ${item.name}`);
            down.addEventListener("click", () => {
                if (idx >= this.editMemberOrder.length - 1) return;
                [this.editMemberOrder[idx + 1], this.editMemberOrder[idx]] = [this.editMemberOrder[idx], this.editMemberOrder[idx + 1]];
                this.renderMemberOrderList();
            });
            btns.append(up, down);
            row.append(lbl, btns);
            card.append(row);
            if (item.checked) card.append(this._buildMemberRoleEditor(item));
            box.append(card);
        });
    },

    async saveRoomSettings() {
        const checked = this.editMemberOrder.filter((m) => m.checked);
        const memberIds = checked.map((m) => m.id);
        if (!memberIds.length) { document.getElementById("editRoomErr").textContent = "Pilih minimal 1 agen."; return; }
        const memberRoles = {};
        for (const m of checked) {
            memberRoles[m.id] = {
                room_role: (m.room_role || "").trim(),
                room_role_prompt: (m.room_role_prompt || "").trim(),
            };
        }
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({
                name: document.getElementById("editRoomName").value.trim(),
                auto_mode: document.getElementById("editRoomMode").value,
                member_ids: memberIds,
                member_roles: memberRoles,
                synthesizer_id: document.getElementById("editSynthesizer").value,
                majelis_budget: Number(document.getElementById("editMajelisBudget").value || 0),
                auto_allow: document.getElementById("editAutoAllow").checked,
                auto_revise: Boolean(document.getElementById("editAutoRevise")?.checked ?? true),
            }),
        });
        this.closeModal("roomSettingsModal");
        await this.loadRooms();
        this.renderRoomHeader();
        this.renderStudioFloor();
    },

    async deleteRoom(targetId = null, targetName = "") {
        const rid = targetId || this.currentRoomId;
        if (!rid) return;
        const label = targetName ? ` "${targetName}"` : "";
        if (!window.confirm(`Hapus ruang kerja${label} beserta seluruh riwayatnya?`)) return;
        await this.api(`/api/rooms/${encodeURIComponent(rid)}`, { method: "DELETE" });
        this.closeModal("roomSettingsModal");
        const deletedCurrent = rid === this.currentRoomId;
        if (deletedCurrent) this.currentRoomId = null;
        await this.loadRooms();
        if (deletedCurrent) {
            if (this.rooms.length) await this.selectRoom(this.rooms[0].id);
            else {
                document.getElementById("workspaceView").hidden = true;
                document.getElementById("emptyState").hidden = false;
            }
        }
    },
};

export function attachRoomsUI(AppClass) {
    Object.assign(AppClass.prototype, roomsMethods);
}
