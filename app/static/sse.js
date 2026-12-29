// SSE Event Stream, Live Activity Steps & Reconciliation (extracted from app.js, v9.3.0)
// Safe DOM construction only.

import { renderMarkdownDOM } from "/static/markdown.js";

function handleTypingEvent(ev) {
    const { room_id, active, speaker, round, total_rounds } = JSON.parse(ev.data);
    if (room_id !== this.currentRoomId) return;
    const pill = document.getElementById("liveActivityPill");
    const stopBtn = document.getElementById("stopBtn");
    const roundPill = document.getElementById("roundPill");
    pill.hidden = !active;
    stopBtn.hidden = !active;
    if (active) {
        const rTag = total_rounds > 1 ? ` (Putaran ${round}/${total_rounds})` : "";
        pill.textContent = `${speaker || "Muse"} bekerja${rTag}…`;
        if (total_rounds > 1) {
            roundPill.textContent = `PUTARAN ${round}/${total_rounds}`;
            roundPill.hidden = false;
        }
    } else {
        roundPill.hidden = true;
    }
}

function appendActivityStep(app, msgId, step) {
    if (!step || !step.label) return;
    app._activityByMsg = app._activityByMsg || {};
    const list = app._activityByMsg[msgId] || (app._activityByMsg[msgId] = []);
    list.push(step);
    const bubble = document.querySelector(`[data-msg-id="${msgId}"] .msg-bubble`);
    if (!bubble) return;
    let details = bubble.querySelector(".msg-activity-timeline");
    if (!details) {
        details = app.el("details", "msg-activity-timeline");
        const sum = app.el("summary", "mono", "");
        const ol = app.el("ol", "activity-steps");
        details.append(sum, ol);
        const body = bubble.querySelector(".msg-text");
        if (body) bubble.insertBefore(details, body);
        else bubble.append(details);
    }
    const sumEl = details.querySelector("summary");
    const olEl = details.querySelector("ol");
    if (sumEl) sumEl.textContent = `Aktivitas agen (${list.length} langkah)`;
    if (olEl) olEl.append(app.el("li", "", `${step.kind ? `[${step.kind}] ` : ""}${step.label}`));
}

function _dpPhaseLabel(data) {
    if (data.phase === "discuss") return data.total_rounds > 1 ? `Diskusi ${data.round || 1}/${data.total_rounds}` : "Diskusi";
    if (data.phase === "execute") return `Eksekutor: ${data.executor || data.speaker || "-"}`;
    if (data.phase === "revise") return `Revisi 1×: ${data.executor || data.speaker || "-"}`;
    if (data.phase === "review") return `QC: menilai ${data.executor || "eksekutor"}`;
    return String(data.phase || "");
}

function _dpTurnText(data) {
    if (!data.speaker) return "";
    if (data.phase === "discuss") return data.next_speaker ? `${data.speaker} → berikutnya ${data.next_speaker}` : `Giliran ${data.speaker}`;
    if (data.phase === "review") return data.next_speaker ? `Penilai ${data.speaker} → ${data.next_speaker}` : `Penilai ${data.speaker}`;
    return "";
}

function _dpBuildChips(app, data) {
    const out = [];
    const voteEntries = Object.entries(data.votes || {});
    if (voteEntries.length) {
        const vWrap = app.el("span", "dp-chips");
        for (const [name, cnt] of voteEntries) vWrap.append(app.el("span", "dp-chip", `Vote ${name}: ${cnt}`));
        out.push(vWrap);
    }
    if (Array.isArray(data.verdicts) && data.verdicts.length) {
        const qWrap = app.el("span", "dp-chips");
        for (const v of data.verdicts) {
            const lbl = v.verdict === "lolos" ? "LOLOS" : (v.verdict === "revisi" ? "REVISI" : "?");
            qWrap.append(app.el("span", `dp-chip is-${v.verdict || "unknown"}`, `${v.name}: ${lbl}`));
        }
        out.push(qWrap);
    }
    return out;
}

function renderDiscussionProgress(app, data) {
    const bar = document.getElementById("discussionProgressBar");
    if (!bar) return;
    if (!data || !data.phase || data.phase === "idle") {
        bar.hidden = true;
        bar.replaceChildren();
        return;
    }
    const parts = [app.el("span", `dp-phase is-${data.phase}`, _dpPhaseLabel(data))];
    const flow = _dpTurnText(data);
    if (flow) parts.push(app.el("span", "dp-turn", flow));
    parts.push(..._dpBuildChips(app, data));
    bar.replaceChildren(...parts);
    bar.hidden = false;
}

function _roomMessagesChanged(prevById, fresh, prevCount) {
    if (fresh.length !== prevCount) return true;
    for (const fm of fresh) {
        const pm = prevById.get(fm.id);
        if (!pm) return true;
        const stillStreamingLocal = pm.status === "streaming" && fm.status === "streaming"
            && (pm.content || "").length >= (fm.content || "").length;
        if (stillStreamingLocal) continue;
        const attDiff = (pm.attachments?.length || 0) !== (fm.attachments?.length || 0);
        if (pm.status !== fm.status || pm.content !== fm.content || attDiff) return true;
    }
    return false;
}

const sseMethods = {
    scheduleRoomsRefresh() {
        if (this._roomsTimer) return;
        this._roomsTimer = setTimeout(() => {
            this._roomsTimer = null;
            this.loadRooms();
        }, 450);
    },

    _ensureStreamWatch() {
        const hasStreaming = this.messages.some((m) => m.status === "streaming");
        if (!hasStreaming) {
            if (this._streamWatchTimer) {
                clearInterval(this._streamWatchTimer);
                this._streamWatchTimer = null;
            }
            return;
        }
        if (this._streamWatchTimer) return;
        this._streamWatchTimer = setInterval(() => {
            if (!this.currentRoomId || !this.messages.some((m) => m.status === "streaming")) {
                this._ensureStreamWatch();
                return;
            }
            this.reconcileActiveRoom();
        }, 8000);
    },

    async reconcileActiveRoom() {
        const rid = this.currentRoomId;
        if (!rid || this._reconciling) return;
        this._reconciling = true;
        try {
            const fresh = (await this.api(`/api/rooms/${encodeURIComponent(rid)}/messages`)).messages || [];
            if (rid !== this.currentRoomId) return;
            const prevById = new Map(this.messages.map((m) => [m.id, m]));
            if (_roomMessagesChanged(prevById, fresh, this.messages.length)) {
                this.messages = fresh;
                this.renderMessages(false);
                this.renderStudioFloor();
            }
            this._ensureStreamWatch();
        } catch (_) {
        } finally {
            this._reconciling = false;
        }
    },

    connectSSE() {
        if (this._es) this._es.close();
        const es = new EventSource("/api/events");
        this._es = es;
        es.onopen = () => {
            if (this._sseHasOpened) {
                this.loadAccounts();
                this.loadRooms();
                if (this.currentRoomId) this.reconcileActiveRoom();
            }
            this._sseHasOpened = true;
        };
        if (!this._visBound) {
            this._visBound = true;
            document.addEventListener("visibilitychange", () => {
                if (document.visibilityState === "visible" && this.currentRoomId) {
                    this.reconcileActiveRoom();
                }
            });
        }
        es.addEventListener("accounts.changed", () => this.loadAccounts());
        es.addEventListener("rooms.changed", async () => {
            await this.loadRooms();
            if (this.currentRoomId) {
                this.renderRoomHeader();
                this.renderStudioFloor();
            }
        });
        es.addEventListener("attachments.changed", () => { if (this.currentRoomId) this.loadSharedFiles(); });
        es.addEventListener("schedules.changed", () => { if (this.currentRoomId) this.loadSchedules(); });
        es.addEventListener("tasks.changed", () => { if (this.currentRoomId) this.loadTasks(); });
        es.addEventListener("decisions.changed", () => { if (this.currentRoomId) this.loadDecisions(); });
        es.addEventListener("usage.changed", () => {
            if (this.activeView === "quota" || this.activeView === "agents" || !document.getElementById("agentsDrawer").hidden) {
                this.loadUsage();
            }
        });
        es.addEventListener("artifacts.changed", () => { if (this.currentRoomId) this.loadArtifacts(); });

        es.addEventListener("media.ready", (ev) => {
            const { room_id, count, filenames } = JSON.parse(ev.data);
            const names = (filenames || []).slice(0, 2).join(", ");
            const text = `Media siap (${count}): ${names || "lampiran baru"}`;
            this.toast?.(text);
            this.notifyBrowser?.("Media Muse Siap", text);
            if (room_id === this.currentRoomId) this.reconcileActiveRoom();
        });

        es.addEventListener("agent.activity", (ev) => {
            const { room_id, message_id, step } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId || !message_id) return;
            appendActivityStep(this, message_id, step);
        });

        es.addEventListener("message.created", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.scheduleRoomsRefresh();
            if (room_id === this.currentRoomId && message) this.upsertMessage(message, true);
        });
        es.addEventListener("message.delta", (ev) => {
            const { room_id, id, content } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const msg = this.messages.find((m) => m.id === id);
            if (msg) msg.content = content;
            this._deltaBuf = this._deltaBuf || new Map();
            this._deltaBuf.set(id, content);
            if (!this._deltaRaf) {
                this._deltaRaf = requestAnimationFrame(() => {
                    this._deltaRaf = 0;
                    const entries = Array.from(this._deltaBuf.entries());
                    this._deltaBuf.clear();
                    for (const [mid, text] of entries) {
                        const node = document.querySelector(`[data-msg-id="${mid}"] .msg-text`);
                        if (node) {
                            node.classList.add("is-streaming");
                            node.replaceChildren(renderMarkdownDOM(text));
                        }
                    }
                });
            }
            this._ensureStreamWatch();
        });
        es.addEventListener("message.updated", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.scheduleRoomsRefresh();
            if (room_id === this.currentRoomId && message) {
                this.upsertMessage(message, true);
                this.renderStudioFloor();
                this._ensureStreamWatch();
            }
        });
        es.addEventListener("agent.state", (ev) => {
            const { room_id, account_id, state, snippet, round, total_rounds } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            if (!account_id) this.liveStates = {};
            else this.liveStates[account_id] = { state, snippet, round, total_rounds };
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
        es.addEventListener("typing", (ev) => handleTypingEvent.call(this, ev));
        es.addEventListener("discussion.progress", (ev) => {
            const data = JSON.parse(ev.data);
            if (data.room_id === this.currentRoomId) renderDiscussionProgress(this, data);
        });
        es.addEventListener("network.mesh_updated", (ev) => {
            const data = JSON.parse(ev.data);
            if (data.paired > 0 || data.failed > 0) {
                this.toast?.(`Muse Network: ${data.paired} koneksi baru, ${data.already_connected} sudah terhubung.`, data.failed > 0);
            }
            if (this.activeView === "network") this.loadMuseNetwork?.();
        });
        es.addEventListener("gemini.usage_changed", () => {
            if (this.activeView === "quota") this.loadGeminiConnectors?.();
        });
        es.onerror = () => {
            es.close();
            setTimeout(() => this.connectSSE(), 3000);
        };
    },
};

export function attachSSE(AppClass) {
    Object.assign(AppClass.prototype, sseMethods);
}
