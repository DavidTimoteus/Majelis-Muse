// 1-on-1 Direct Session Sidebar (mirrors muse.ai: Search, Main chat, Side chats +)
// Strictly safe DOM construction via createElement / textContent (zero HTML strings).

import { createIcon } from "/static/icons.js";

function sessionItemButton(app, s, activeSid, onPick, onDelete) {
    const row = app.el("div", `session-item-row${s.session_id === activeSid ? " active" : ""}${s.is_primary ? " is-primary" : ""}`);
    const btn = app.el("button", `session-item${s.session_id === activeSid ? " active" : ""}${s.is_primary ? " is-primary" : ""}`);
    btn.type = "button";
    btn.title = s.title || "Chat";
    const label = app.el("span", "session-item-title", s.is_primary ? "Main chat" : s.title || "Side chat");
    btn.append(label);
    if (s.is_system && !s.is_primary) {
        const badge = app.el("span", "session-sys-badge", "Sistem");
        badge.title = "Sesi khusus sync kuota & utilitas otomatis";
        btn.append(badge);
    }
    if (s.status === "running") {
        const runDot = app.el("span", "session-dot is-running");
        runDot.setAttribute("aria-label", "Sedang berjalan");
        btn.append(runDot);
    } else if (s.unread_count > 0 && !s.is_primary) {
        const dot = app.el("span", "session-dot is-unread");
        dot.setAttribute("aria-label", "Belum dibaca");
        btn.append(dot);
    }
    btn.addEventListener("click", () => onPick(s.session_id));
    row.append(btn);
    if (!s.is_primary && typeof onDelete === "function") {
        const del = app.el("button", "session-del-btn");
        del.type = "button";
        del.title = s.is_system ? "Hapus sesi sistem (dibuat ulang saat sync)" : "Hapus side chat";
        del.setAttribute("aria-label", `Hapus ${s.title || "side chat"}`);
        del.append(createIcon("trash", 13));
        del.addEventListener("click", (ev) => {
            ev.stopPropagation();
            onDelete(s);
        });
        row.append(del);
    }
    return row;
}

export function attachDirectSessions(Cls) {
    const proto = Cls.prototype;

    proto.initDirectSessionsUI = function () {
        const search = document.getElementById("sessionSearchInput");
        const newBtn = document.getElementById("newSideChatBtn");
        const refreshBtn = document.getElementById("refreshSessionsBtn");
        const toggleBtn = document.getElementById("toggleSessionsBtn");
        const closeBtn = document.getElementById("closeSessionsBtn");
        const panel = document.getElementById("sessionSidebar");

        search?.addEventListener("input", () => {
            this._sessionQuery = (search.value || "").trim().toLowerCase();
            this.renderDirectSessions();
        });
        newBtn?.addEventListener("click", () => this.createSideChat());
        refreshBtn?.addEventListener("click", () => this.loadDirectSessions());
        toggleBtn?.addEventListener("click", () => {
            panel?.classList.toggle("force-open");
        });
        closeBtn?.addEventListener("click", () => {
            panel?.classList.remove("force-open");
        });
    };

    proto.syncDirectSessionsVisibility = function (room) {
        const panel = document.getElementById("sessionSidebar");
        const toggleBtn = document.getElementById("toggleSessionsBtn");
        const isDirect = Boolean(room && room.kind === "direct" && (room.members?.[0]?.kind || "muse") === "muse");
        if (panel) {
            panel.hidden = !isDirect;
            panel.classList.remove("force-open");
        }
        if (toggleBtn) toggleBtn.hidden = !isDirect;
        if (!isDirect) {
            this._directSessions = [];
            this._activeDirectSessionId = "";
            this._vmHistoryNote = false;
        }
    };

    proto.loadDirectSessions = async function () {
        const room = this.currentRoom();
        if (!room || room.kind !== "direct" || (room.members?.[0]?.kind || "muse") !== "muse") return;
        const listEl = document.getElementById("sessionList");
        if (listEl && !(this._directSessions || []).length) {
            listEl.replaceChildren(this.el("p", "muted session-empty", "Memuat chat Muse…"));
        }
        try {
            const data = await this.api(`/api/rooms/${encodeURIComponent(room.id)}/sessions`);
            if (this.currentRoomId !== room.id) return;
            this._directSessions = data.sessions || [];
            this._activeDirectSessionId = data.active_session_id || "";
            this.renderDirectSessions();
        } catch (e) {
            if (listEl) {
                listEl.replaceChildren(this.el("p", "muted session-empty", e.message || "Gagal memuat sesi VM."));
            }
        }
    };

    proto.renderDirectSessions = function () {
        const mainEl = document.getElementById("mainChatSlot");
        const listEl = document.getElementById("sessionList");
        if (!mainEl || !listEl) return;
        const sessions = this._directSessions || [];
        const activeSid = this._activeDirectSessionId || "";
        const q = this._sessionQuery || "";

        const pick = (sid) => this.selectDirectSession(sid);
        const remove = (sess) => this.deleteSideChat(sess);
        mainEl.replaceChildren();
        const primary = sessions.find((s) => s.is_primary);
        if (primary) {
            mainEl.append(sessionItemButton(this, primary, activeSid, pick, null));
        }

        const sides = sessions
            .filter((s) => !s.is_primary)
            .filter((s) => !q || (s.title || "").toLowerCase().includes(q) || (s.snippet || "").toLowerCase().includes(q));

        listEl.replaceChildren();
        if (!sides.length) {
            listEl.append(this.el("p", "muted session-empty", q ? "Tidak ada hasil." : "Belum ada side chat."));
            return;
        }
        for (const s of sides) {
            listEl.append(sessionItemButton(this, s, activeSid, pick, remove));
        }
    };

    proto.selectDirectSession = async function (sessionId) {
        const room = this.currentRoom();
        if (!room || room.kind !== "direct" || !sessionId) return;
        this._activeDirectSessionId = sessionId;
        this.replyTarget = null;
        this.closeEmojiPicker?.();
        this.renderReplyTray?.();
        this.renderDirectSessions();
        document.getElementById("sessionSidebar")?.classList.remove("force-open");
        try {
            const res = await this.api(`/api/rooms/${encodeURIComponent(room.id)}/sessions/select`, {
                method: "POST",
                body: JSON.stringify({ session_id: sessionId }),
            });
            if (this.currentRoomId !== room.id) return;
            this._activeDirectSessionId = res.active_session_id || sessionId;
            this.messages = res.messages || [];
            this.renderMessages(true);
            this.renderDirectSessions();
        } catch (e) {
            this.toast?.(`Gagal membuka chat: ${e.message}`, true);
        }
    };

    proto.createSideChat = async function () {
        const room = this.currentRoom();
        if (!room || room.kind !== "direct" || (room.members?.[0]?.kind || "muse") !== "muse") return;
        try {
            const res = await this.api(`/api/rooms/${encodeURIComponent(room.id)}/sessions`, { method: "POST" });
            if (this.currentRoomId !== room.id) return;
            this._directSessions = res.sessions || [];
            this._activeDirectSessionId = res.active_session_id || "";
            this.messages = [];
            this.replyTarget = null;
            this.renderReplyTray?.();
            this.renderDirectSessions();
            this.renderMessages(false);
            document.getElementById("composerInput")?.focus();
            this.toast?.("Side chat baru siap digunakan.");
        } catch (e) {
            this.toast?.(`Gagal membuat side chat: ${e.message}`, true);
        }
    };

    proto.deleteSideChat = async function (session) {
        const room = this.currentRoom();
        if (!room || room.kind !== "direct" || !session || session.is_primary) return;
        const label = session.title || "side chat ini";
        const extra = session.is_system ? " (sesi sistem akan dibuat ulang otomatis saat sync berikutnya)" : "";
        if (!window.confirm(`Hapus "${label}" dari Muse VM${extra}?`)) return;
        try {
            const res = await this.api(
                `/api/rooms/${encodeURIComponent(room.id)}/sessions/${encodeURIComponent(session.session_id)}`,
                { method: "DELETE" },
            );
            if (this.currentRoomId !== room.id) return;
            this._directSessions = res.sessions || [];
            if (res.switched_to_primary) {
                this._activeDirectSessionId = res.active_session_id || "";
                this.messages = res.messages || [];
                this.replyTarget = null;
                this.renderReplyTray?.();
                this.renderMessages(true);
            }
            this.renderDirectSessions();
            const modeTxt = res.mode === "archive" ? "diarsipkan" : "dihapus";
            this.toast?.(`Side chat "${label}" ${modeTxt}.`);
        } catch (e) {
            this.toast?.(`Gagal menghapus side chat: ${e.message}`, true);
        }
    };
}
