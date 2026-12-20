// Universal Drag & Drop for every chat (1-on-1 Main chat, Side chat, Diskusi Tim + sidebar room drop).
// Strictly safe DOM construction (zero HTML strings).

function hasDraggedFiles(ev) {
    return Array.from(ev.dataTransfer?.types || []).includes("Files");
}

function createUploadIconSVG(size = 28) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.9");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    for (const d of ["M12 16V4", "m7 9 5-5 5 5", "M4 20h16"]) {
        const path = document.createElementNS(ns, "path");
        path.setAttribute("d", d);
        svg.append(path);
    }
    return svg;
}

function buildDropOverlay(app) {
    const overlay = app.el("div", "chat-drop-overlay");
    overlay.id = "chatDropOverlay";
    overlay.hidden = true;
    const card = app.el("div", "chat-drop-card");
    const iconWrap = app.el("div", "chat-drop-icon");
    iconWrap.append(createUploadIconSVG(28));
    const title = app.el("strong", "", "Lepaskan untuk melampirkan media");
    title.id = "chatDropTitle";
    const sub = app.el("small", "muted", "Gambar · Video · Audio · Dokumen · Kode · maks. 25 MB (hingga 10 file)");
    card.append(iconWrap, title, sub);
    overlay.append(card);
    return overlay;
}

function bindCollabDropZone(app, zone, overlay) {
    let dragDepth = 0;
    const hide = () => {
        dragDepth = 0;
        overlay.hidden = true;
        zone.classList.remove("is-drop-active");
    };
    const show = () => {
        const room = app.currentRoom?.();
        const titleEl = document.getElementById("chatDropTitle");
        if (titleEl) {
            titleEl.textContent = room ? `Lepaskan untuk melampirkan ke ${room.name}` : "Lepaskan untuk melampirkan media";
        }
        overlay.hidden = false;
        zone.classList.add("is-drop-active");
    };
    zone.addEventListener("dragenter", (ev) => {
        if (!hasDraggedFiles(ev) || !app.currentRoomId) return;
        ev.preventDefault();
        dragDepth += 1;
        show();
    });
    zone.addEventListener("dragover", (ev) => {
        if (!hasDraggedFiles(ev) || !app.currentRoomId) return;
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "copy";
    });
    zone.addEventListener("dragleave", (ev) => {
        if (!hasDraggedFiles(ev)) return;
        dragDepth = Math.max(0, dragDepth - 1);
        if (dragDepth === 0) hide();
    });
    zone.addEventListener("drop", async (ev) => {
        if (!hasDraggedFiles(ev)) return;
        ev.preventDefault();
        hide();
        if (!app.currentRoomId) return;
        const files = Array.from(ev.dataTransfer?.files || []);
        if (files.length) await app.uploadFilesBatch(files);
    });
}

function bindSidebarRoomDrop(app) {
    const list = document.getElementById("roomList");
    if (!list) return;
    let activeTarget = null;
    const clearTarget = () => {
        if (activeTarget) activeTarget.classList.remove("is-drop-target");
        activeTarget = null;
    };
    list.addEventListener("dragover", (ev) => {
        if (!hasDraggedFiles(ev)) return;
        const btn = ev.target?.closest?.(".room-item[data-room-id]");
        if (!btn) { clearTarget(); return; }
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "copy";
        if (activeTarget !== btn) {
            clearTarget();
            activeTarget = btn;
            btn.classList.add("is-drop-target");
        }
    });
    list.addEventListener("dragleave", (ev) => {
        if (!list.contains(ev.relatedTarget)) clearTarget();
    });
    list.addEventListener("drop", async (ev) => {
        if (!hasDraggedFiles(ev)) return;
        const btn = ev.target?.closest?.(".room-item[data-room-id]");
        clearTarget();
        if (!btn) return;
        ev.preventDefault();
        const rid = btn.dataset.roomId;
        const files = Array.from(ev.dataTransfer?.files || []);
        if (!rid || !files.length) return;
        if (app.currentRoomId !== rid) await app.selectRoom(rid);
        await app.uploadFilesBatch(files);
    });
}

async function runUploadLoop(app, batch) {
    let uploaded = 0;
    app._uploadingCount = (app._uploadingCount || 0) + batch.length;
    app.renderAttachTray();
    try {
        for (const f of batch) {
            if (await app.uploadFile(f)) uploaded += 1;
            app._uploadingCount = Math.max(0, (app._uploadingCount || 1) - 1);
            app.renderAttachTray();
        }
    } finally {
        app._uploadingCount = 0;
        app.renderAttachTray();
    }
    return uploaded;
}

export function attachChatDrop(AppClass) {
    Object.assign(AppClass.prototype, {
        initChatDropUI() {
            if (this._chatDropBound) return;
            const zone = document.querySelector(".collab-col");
            if (!zone) return;
            this._chatDropBound = true;
            const overlay = buildDropOverlay(this);
            zone.append(overlay);
            bindCollabDropZone(this, zone, overlay);
            bindSidebarRoomDrop(this);
            window.addEventListener("dragover", (ev) => {
                if (this.activeView === "chat" && hasDraggedFiles(ev)) ev.preventDefault();
            });
            window.addEventListener("drop", (ev) => {
                if (this.activeView === "chat" && hasDraggedFiles(ev)) ev.preventDefault();
            });
        },

        async uploadFilesBatch(files) {
            if (!this.currentRoomId) {
                this.toast?.("Pilih ruang obrolan dulu sebelum melampirkan file.", true);
                return 0;
            }
            const list = Array.from(files || []).filter(Boolean);
            const slots = Math.max(0, 10 - (this.pendingAttachments || []).length);
            if (!list.length || slots === 0) {
                if (list.length) this.toast?.("Maksimal 10 lampiran per pesan.", true);
                return 0;
            }
            if (list.length > slots) {
                this.toast?.(`Maksimal 10 lampiran per pesan — mengambil ${slots} file pertama.`, true);
            }
            const uploaded = await runUploadLoop(this, list.slice(0, slots));
            if (uploaded > 0) {
                document.getElementById("composerInput")?.focus();
                this.toast?.(`${uploaded} file siap dikirim.`);
            }
            return uploaded;
        },
    });
}
