// Majelis Muse Studio v6.0 — Pure muse.ai Living Workspace Client
// Strictly safe DOM construction via createElement, createElementNS, textContent.

import { MASCOT_CATALOG, createMascotSVG } from "/static/mascots.js";
import { renderMarkdownDOM } from "/static/markdown.js";
import { attachUsage } from "/static/usage.js";

const MODE_LABELS = {
    majelis: "Majelis 3 Fase",
    discuss: "Diskusi 2x",
    relay: "Estafet",
    all: "Giliran 1x",
    none: "Manual @tag",
};

const AVATAR_TOKENS = ["--av-1", "--av-2", "--av-3", "--av-4", "--av-5", "--av-6"];

class MuseStudioApp {
    constructor() {
        this.accounts = [];
        this.usageById = {};
        this.rooms = [];
        this.currentRoomId = null;
        this.messages = [];
        this.tasks = [];
        this.artifacts = [];
        this.pendingAttachments = [];
        this.liveStates = {};      // account_id -> { state, snippet, round, total_rounds }
        this.selectedMascot = "cat";
        this.editingAccountId = null;
        this.loginSessionId = null;
        this.editMemberOrder = []; // [{ id, name, checked }]
        this._roomsTimer = null;
        this._lastFocus = null;
    }

    el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    themeColor(idx) {
        const val = getComputedStyle(document.documentElement).getPropertyValue(AVATAR_TOKENS[idx % AVATAR_TOKENS.length]).trim();
        return val || "var(--accent)";
    }

    async api(path, opts = {}) {
        const headers = { "X-Requested-With": "MajelisStudio", ...(opts.headers || {}) };
        if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
        const res = await fetch(path, { ...opts, headers });
        const data = await res.json().catch(() => ({}));
        if (res.status === 428 && path !== "/api/auth/setup") {
            this.openModal("setupModal");
            throw new Error(data.detail || "Buat password studio dulu.");
        }
        if (res.status === 401 && path !== "/api/auth/login") {
            this.openModal("unlockModal");
            throw new Error(data.detail || "Studio terkunci.");
        }
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        return data;
    }

    async init() {
        this.restoreTheme();
        this.renderWelcomeMascots();
        this.renderMascotPicker();
        this.bindEvents();
        const auth = await this.api("/api/auth/status").catch(() => ({ enabled: false, unlocked: true }));
        this.updateLockBadge(Boolean(auth.enabled));
        if (auth.setup_required) {
            this.openModal("setupModal");
            return;
        }
        if (auth.enabled && !auth.unlocked) {
            this.openModal("unlockModal");
            return;
        }
        await this.bootWorkspace();
    }

    async bootWorkspace() {
        await Promise.all([this.loadAccounts(), this.loadRooms(), this.loadUsage(false)]);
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
        this.renderWelcomeMascots();
        this.renderMascotPicker();
    }

    avatarNode(account, idx, size) {
        if (account?.avatar_image) {
            const img = document.createElement("img");
            img.src = account.avatar_image;
            img.alt = account.name || "avatar";
            img.className = "avatar-img";
            img.width = size; img.height = size;
            return img;
        }
        return createMascotSVG(account?.avatar_style || "cat", account?.color || this.themeColor(idx),
                               account?.status === "error" ? "error" : "idle", size);
    }

    renderWelcomeMascots() {
        const holder = document.getElementById("welcomeMascots");
        if (!holder) return;
        holder.replaceChildren();
        const showcase = [["cat", 0, "idle"], ["fox", 1, "typing"], ["owl", 2, "thinking"], ["bot", 3, "idle"]];
        for (const [style, idx, state] of showcase) {
            holder.append(createMascotSVG(style, this.themeColor(idx), state, 62));
        }
    }

    renderMascotPicker() {
        const holder = document.getElementById("mascotPicker");
        if (!holder) return;
        holder.replaceChildren();
        MASCOT_CATALOG.forEach((m, idx) => {
            const btn = this.el("button", `mascot-opt${m.id === this.selectedMascot ? " selected" : ""}`);
            btn.type = "button";
            btn.setAttribute("aria-pressed", String(m.id === this.selectedMascot));
            btn.append(createMascotSVG(m.id, this.themeColor(idx), "idle", 36));
            btn.append(this.el("span", "", m.label));
            btn.addEventListener("click", () => {
                this.selectedMascot = m.id;
                this.renderMascotPicker();
            });
            holder.append(btn);
        });
    }

    scheduleRoomsRefresh() {
        if (this._roomsTimer) return;
        this._roomsTimer = setTimeout(() => {
            this._roomsTimer = null;
            this.loadRooms();
        }, 450);
    }

    connectSSE() {
        if (this._es) this._es.close();
        const es = new EventSource("/api/events");
        this._es = es;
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
        es.addEventListener("usage.changed", () => { if (!document.getElementById("agentsDrawer").hidden) this.loadUsage(); });
        es.addEventListener("artifacts.changed", () => { if (this.currentRoomId) this.loadArtifacts(); });

        es.addEventListener("message.created", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.scheduleRoomsRefresh();
            if (room_id === this.currentRoomId && message) this.upsertMessage(message, true);
        });
        es.addEventListener("message.delta", (ev) => {
            const { room_id, id, content } = JSON.parse(ev.data);
            if (room_id !== this.currentRoomId) return;
            const msg = this.messages.find((m) => m.id === id);
            if (msg) {
                msg.content = content;
                const node = document.querySelector(`[data-msg-id="${id}"] .msg-text`);
                if (node) {
                    node.replaceChildren(renderMarkdownDOM(content));
                }
            }
        });
        es.addEventListener("message.updated", (ev) => {
            const { room_id, message } = JSON.parse(ev.data);
            this.scheduleRoomsRefresh();
            if (room_id === this.currentRoomId && message) this.upsertMessage(message, true);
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
        es.addEventListener("typing", (ev) => {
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
        });
        es.onerror = () => {
            es.close();
            setTimeout(() => this.connectSSE(), 3000);
        };
    }

    bindEvents() {
        document.getElementById("themeToggleBtn").addEventListener("click", () => this.toggleTheme());
        document.getElementById("openAgentsBtn").addEventListener("click", () => this.openDrawer("agen"));
        document.getElementById("statusBtn").addEventListener("click", () => this.openDrawer("keamanan"));
        document.getElementById("heroAddAgentBtn").addEventListener("click", () => this.openDrawer("agen"));
        document.getElementById("closeAgentsBtn").addEventListener("click", () => this.closeDrawer());
        document.getElementById("refreshUsageBtn").addEventListener("click", () => this.loadUsage());
        document.getElementById("autoApproveAllOnBtn")?.addEventListener("click", () => this.setAllAutoApprove(true));
        document.getElementById("autoApproveAllOffBtn")?.addEventListener("click", () => this.setAllAutoApprove(false));
        document.getElementById("dashboardBtn").addEventListener("click", () => this.loadDashboard());
        document.getElementById("coordinationBtn")?.addEventListener("click", () => this.loadCoordination());
        document.getElementById("addProxyBtn").addEventListener("click", () => this.addProxy());
        document.getElementById("importWgBtn")?.addEventListener("click", () => this.importWireGuard());
        document.getElementById("reloadWgBtn")?.addEventListener("click", () => this.reloadWireGuard());
        document.getElementById("skillCenterBtn").addEventListener("click", () => this.loadSkillCenter());
        document.getElementById("accountCreatorBtn").addEventListener("click", () => this.loadAccountCreator());
        document.getElementById("devToolsBtn").addEventListener("click", () => this.loadDevTools());
        document.getElementById("employeesBtn").addEventListener("click", () => this.loadEmployees());
        document.getElementById("approvalsBtn").addEventListener("click", () => this.loadApprovals());
        document.getElementById("agentsBackdrop").addEventListener("click", () => this.closeDrawer());
        document.getElementById("cancelEditAgentBtn").addEventListener("click", () => this.resetAgentForm());

        document.getElementById("mobileRailBtn").addEventListener("click", () => this.toggleMobileRail(true));
        document.getElementById("emptyMobileRailBtn")?.addEventListener("click", () => this.toggleMobileRail(true));
        document.getElementById("sidebarCollapseBtn")?.addEventListener("click", () => {
            document.querySelector(".studio-shell").classList.add("rail-collapsed");
        });
        document.getElementById("sidebarExpandBtn")?.addEventListener("click", () => {
            document.querySelector(".studio-shell").classList.remove("rail-collapsed");
        });
        document.getElementById("deskRefreshUsageBtn")?.addEventListener("click", () => this.loadUsage(false));
        document.getElementById("railBackdrop").addEventListener("click", () => this.toggleMobileRail(false));
        document.getElementById("deskBackdrop")?.addEventListener("click", () => this.setDeskOpen(false));
        document.getElementById("closeDeskBtn")?.addEventListener("click", () => this.setDeskOpen(false));

        document.getElementById("newRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("diskusiBtn").addEventListener("click", () => this.openDiskusiRoom());
        document.getElementById("heroNewRoomBtn").addEventListener("click", () => this.openNewRoom());
        document.getElementById("roomMoreBtn")?.addEventListener("click", (e) => {
            e.stopPropagation();
            const menu = document.getElementById("roomMoreMenu");
            const next = !menu.hidden;
            this.closeAllPopovers();
            menu.hidden = next;
            e.currentTarget.setAttribute("aria-expanded", String(!next));
        });
        document.addEventListener("click", (e) => {
            if (!e.target.closest(".popover-wrap")) this.closeAllPopovers();
        });
        document.getElementById("roomSettingsBtn").addEventListener("click", () => { this.closeAllPopovers(); this.openRoomSettings(); });
        document.getElementById("exportRoomBtn").addEventListener("click", () => { this.closeAllPopovers(); this.exportRoomMarkdown(); });
        document.getElementById("resetSessionsBtn").addEventListener("click", () => { this.closeAllPopovers(); this.resetRoomSessions(); });
        document.getElementById("toggleDeskBtn").addEventListener("click", () => this.toggleDeskPanel());
        document.getElementById("roomSearch").addEventListener("input", () => this.renderRooms());

        document.querySelectorAll("[data-close]").forEach((btn) => {
            btn.addEventListener("click", () => this.closeModal(btn.dataset.close));
        });
        document.querySelectorAll(".modal").forEach((m) => {
            m.addEventListener("mousedown", (e) => {
                if (e.target === m && m.id !== "unlockModal" && m.id !== "setupModal") this.closeModal(m.id);
            });
        });
        document.addEventListener("keydown", (e) => {
            if (e.key === "Tab") {
                const drawer = document.getElementById("agentsDrawer");
                if (!drawer.hidden) { this.trapFocus(drawer, e); return; }
                const modal = document.querySelector(".modal.open");
                if (modal) this.trapFocus(modal, e);
                return;
            }
            if (e.key !== "Escape") return;
            this.closeAllPopovers();
            if (!document.getElementById("agentsDrawer").hidden) { this.closeDrawer(); return; }
            if (document.getElementById("workspaceDesk").classList.contains("force-open")) { this.setDeskOpen(false); return; }
            this.toggleMobileRail(false);
            for (const id of ["newRoomModal", "roomSettingsModal"]) this.closeModal(id);
        });

        document.querySelectorAll(".tab-pill[data-tab]").forEach((btn) => {
            btn.addEventListener("click", () => this.activateDrawerTab(btn.dataset.tab));
        });
        document.querySelectorAll(".desk-tab").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll(".desk-tab").forEach((t) => {
                    const active = t === btn;
                    t.classList.toggle("active", active);
                    t.setAttribute("aria-selected", String(active));
                });
                document.querySelectorAll(".desk-tab-pane").forEach((p) => p.classList.toggle("active", p.id === btn.dataset.deskTab));
            });
        });

        document.getElementById("saveCookieBtn").addEventListener("click", () => this.saveCookieAccount());
        document.getElementById("startLoginBtn").addEventListener("click", () => this.startMuseLogin());
        document.getElementById("completeLoginBtn").addEventListener("click", () => this.completeMuseLogin());
        document.getElementById("saveLockBtn").addEventListener("click", () => this.saveStudioLock());
        document.getElementById("setupBtn").addEventListener("click", () => this.setupStudioPassword());
        document.getElementById("setupPwConfirm").addEventListener("keydown", (e) => { if (e.key === "Enter") this.setupStudioPassword(); });
        document.getElementById("unlockBtn").addEventListener("click", () => this.unlockStudio());
        document.getElementById("unlockPwInput").addEventListener("keydown", (e) => { if (e.key === "Enter") this.unlockStudio(); });

        document.getElementById("rKind").addEventListener("change", () => {
            document.getElementById("rModeWrap").hidden = document.getElementById("rKind").value === "direct";
        });
        document.getElementById("createRoomBtn").addEventListener("click", () => this.createRoom());
        document.getElementById("saveRoomBtn").addEventListener("click", () => this.saveRoomSettings());
        document.getElementById("deleteRoomBtn").addEventListener("click", () => this.deleteRoom());
        document.getElementById("deleteRoomTopBtn").addEventListener("click", () => { this.closeAllPopovers(); this.deleteRoom(); });
        document.getElementById("saveBriefBtn").addEventListener("click", () => this.saveBrief());
        document.getElementById("addTaskBtn").addEventListener("click", () => this.addTask());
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
        document.getElementById("modeSelect")?.addEventListener("change", (e) => this.setQuickMode(e.target.value));
    }

    closeAllPopovers() {
        document.querySelectorAll(".popover-menu").forEach((m) => { m.hidden = true; });
        document.querySelectorAll("[aria-haspopup='menu']").forEach((b) => b.setAttribute("aria-expanded", "false"));
    }

    setDeskOpen(open) {
        const desk = document.getElementById("workspaceDesk");
        const bd = document.getElementById("deskBackdrop");
        const btn = document.getElementById("toggleDeskBtn");
        if (window.innerWidth <= 1120) {
            desk.classList.toggle("force-open", open);
            if (bd) bd.hidden = !open;
        } else {
            desk.hidden = !open;
            if (bd) bd.hidden = true;
        }
        btn?.setAttribute("aria-pressed", String(open));
    }

    toggleDeskPanel() {
        const desk = document.getElementById("workspaceDesk");
        const currentlyOpen = window.innerWidth <= 1120 ? desk.classList.contains("force-open") : !desk.hidden;
        this.setDeskOpen(!currentlyOpen);
    }

    toggleMobileRail(open) {
        document.getElementById("studioRail").classList.toggle("mobile-open", open);
        document.getElementById("railBackdrop").hidden = !open;
    }

    activateDrawerTab(tabId) {
        document.querySelectorAll(".tab-pill[data-tab], .tab-pane").forEach((el) => el.classList.remove("active"));
        document.querySelector(`.tab-pill[data-tab="${tabId}"]`)?.classList.add("active");
        document.getElementById(tabId)?.classList.add("active");
    }

    applyDrawerSectionTab(body, tab) {
        body.querySelectorAll("[data-drawer-tab]").forEach((b) =>
            b.classList.toggle("active", b.dataset.drawerTab === tab));
        for (const child of body.children) {
            if (!child.dataset.drawerSection) continue;
            child.hidden = tab !== "semua" && child.dataset.drawerSection !== tab;
        }
    }

    setupDrawerTabs() {
        const body = document.querySelector(".drawer-body");
        if (!body || body.dataset.tabsReady) return;
        body.dataset.tabsReady = "1";
        let current = "agen";
        for (const child of body.children) {
            if (child.classList.contains("drawer-tabs") || child.id === "drawerStatus") continue;
            const text = child.textContent || "";
            if (child.id === "usagePanel" || text.includes("Token per Akun")) current = "kuota";
            else if (child.id === "orgPanel" || text.startsWith("Organisasi AI")) current = "org";
            else if (text.includes("Tambah Agen") || text.includes("Edit Agen")) current = "agen";
            else if (text.includes("Kunci Password") || text.includes("Studio Password")) current = "keamanan";
            child.dataset.drawerSection = current;
        }
        body.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
            btn.addEventListener("click", () => this.applyDrawerSectionTab(body, btn.dataset.drawerTab));
        });
        this.applyDrawerSectionTab(body, "agen");
    }

    trapFocus(container, event) {
        const items = [...container.querySelectorAll(
            "button, input, select, textarea, a[href], [tabindex]")]
            .filter((el) => !el.disabled && el.offsetParent !== null);
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault(); last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault(); first.focus();
        }
    }

    openDrawer(tab = "agen") {
        this._lastFocus = document.activeElement;
        document.getElementById("drawerStatus").textContent = "";
        this.setupDrawerTabs();
        const body = document.querySelector(".drawer-body");
        if (body) this.applyDrawerSectionTab(body, tab);
        this.renderAgentCards();
        this.loadUsage();
        this.loadProxies();
        this.loadWireGuard();
        document.getElementById("agentsBackdrop").hidden = false;
        document.getElementById("agentsDrawer").hidden = false;
        document.getElementById("closeAgentsBtn").focus();
    }

    closeDrawer() {
        document.getElementById("agentsBackdrop").hidden = true;
        document.getElementById("agentsDrawer").hidden = true;
        if (this._lastFocus && typeof this._lastFocus.focus === "function") this._lastFocus.focus();
    }

    openModal(id) {
        this._lastFocus = document.activeElement;
        const m = document.getElementById(id);
        m.classList.add("open");
        const firstInput = m.querySelector("input, select, button");
        if (firstInput) firstInput.focus();
    }

    closeModal(id) {
        document.getElementById(id).classList.remove("open");
        if (this._lastFocus && typeof this._lastFocus.focus === "function") this._lastFocus.focus();
    }

    // ---------- Optional Studio Lock ----------

    updateLockBadge(enabled) {
        const badge = document.getElementById("lockBadge");
        if (badge) badge.textContent = enabled ? "AKTIF" : "NONAKTIF";
    }

    async setAllAutoApprove(on) {
        const msg = on
            ? "Aktifkan Auto-Approve tindakan rutin untuk SEMUA akun? (bayar/kirim/hapus tetap ditolak)"
            : "Matikan Auto-Approve untuk SEMUA akun?";
        if (!window.confirm(msg)) return;
        try {
            const r = await this.api("/api/accounts/auto-allow-all", { method: "POST", body: JSON.stringify({ on }) });
            this.setDrawerStatus(`Auto-Approve ${on ? "diaktifkan" : "dimatikan"} untuk ${r.accounts} akun.`);
            await this.loadAccounts();
        } catch (e) {
            this.setDrawerStatus(e.message, true);
        }
    }

    async saveStudioLock() {
        const pw = document.getElementById("studioLockPw").value;
        try {
            const r = await this.api("/api/auth/setup", { method: "POST", body: JSON.stringify({ password: pw }) });
            document.getElementById("studioLockPw").value = "";
            this.updateLockBadge(Boolean(r.enabled));
            this.setDrawerStatus(r.enabled ? "Kunci password studio diaktifkan." : "Kunci password studio dinonaktifkan.");
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async setupStudioPassword() {
        const pw = document.getElementById("setupPwInput").value;
        const confirmPw = document.getElementById("setupPwConfirm").value;
        const err = document.getElementById("setupErr");
        err.textContent = "";
        if (pw.length < 8) {
            err.textContent = "Password minimal 8 karakter.";
            return;
        }
        if (pw !== confirmPw) {
            err.textContent = "Konfirmasi password tidak cocok.";
            return;
        }
        try {
            await this.api("/api/auth/setup", { method: "POST", body: JSON.stringify({ password: pw }) });
            document.getElementById("setupPwInput").value = "";
            document.getElementById("setupPwConfirm").value = "";
            this.updateLockBadge(true);
            this.closeModal("setupModal");
            await this.bootWorkspace();
        } catch (e) {
            err.textContent = e.message;
        }
    }

    async unlockStudio() {
        const pw = document.getElementById("unlockPwInput").value;
        const remember = Boolean(document.getElementById("rememberDevice")?.checked);
        const err = document.getElementById("unlockErr");
        err.textContent = "";
        try {
            await this.api("/api/auth/login", { method: "POST", body: JSON.stringify({ password: pw, remember_device: remember }) });
            document.getElementById("unlockPwInput").value = "";
            this.closeModal("unlockModal");
            await this.bootWorkspace();
        } catch (e) {
            err.textContent = e.message;
        }
    }

    // ---------- Pure muse.ai Accounts + In-Place Edit ----------

    async loadAccounts() {
        this.accounts = (await this.api("/api/accounts")).accounts || [];
        this.renderSidebarAgents();
        this.renderStatusFooter();
        this.renderTaskAssigneeOptions();
        if (!document.getElementById("agentsDrawer").hidden) { this.renderAgentCards(); this.loadUsage(); }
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
        this.accounts.forEach((a, idx) => {
            const btn = this.el("button", "mini-agent");
            btn.type = "button";
            btn.setAttribute("aria-label", `Buka meja 1-on-1 dengan ${a.name}`);
            btn.append(this.avatarNode(a, idx, 28));
            const meta = this.el("div", "mini-agent-meta");
            meta.append(this.el("strong", "", a.name), this.el("small", "", a.desk_role || "Agen Muse"));
            const u = this.usageById?.[a.id];
            if (u) meta.append(this.buildMiniQuotaEl(u));
            const dot = this.el("span", `status-dot${a.status === "online" ? " online" : ""}`);
            btn.append(meta, dot);
            btn.addEventListener("click", () => this.openDirectChat(a));
            holder.append(btn);
        });
    }

    buildMiniQuotaEl(u) {
        const wrap = this.el("div", "mini-quota-wrap");
        const q = u.quota;
        if (q && (q.weekly_used_pct !== null || q.additional_left)) {
            const pct = Math.max(0, Math.min(100, Number(q.weekly_used_pct ?? 0)));
            const track = this.el("div", "mini-quota-track");
            const fill = this.el("div", `mini-quota-fill${pct >= 85 ? " crit" : (pct >= 60 ? " warn" : "")}`);
            fill.style.width = `${pct}%`;
            track.append(fill);
            const left = q.additional_left ? ` · ${q.additional_left}` : "";
            wrap.append(track, this.el("span", "mini-quota-text mono", `Kuota ${pct}%${left}`));
            return wrap;
        }
        wrap.append(this.el("span", "mini-quota-text mono", `Hari ini ≈${this.fmtTokens(u.today?.est_tokens || 0)}`));
        return wrap;
    }

    startEditAccount(acct) {
        this.editingAccountId = acct.id;
        this.selectedMascot = acct.avatar_style || "cat";
        this.renderMascotPicker();
        this.activateDrawerTab("tabCookie");
        document.getElementById("agentFormHeading").textContent = `Edit Agen: ${acct.name}`;
        document.getElementById("cancelEditAgentBtn").hidden = false;
        document.getElementById("cName").value = acct.name || "";
        document.getElementById("cDeskRole").value = acct.desk_role || "";
        document.getElementById("cRolePrompt").value = acct.role_prompt || "";
        document.getElementById("cProxy").value = acct.proxy_url || "";
        document.getElementById("cCookie").value = "";
        document.getElementById("cCookieLabel").textContent = "Cookie muse.ai Baru (opsional — kosongkan agar cookie lama tetap aman)";
        document.getElementById("saveCookieBtn").textContent = "Simpan Perubahan Agen";
        document.getElementById("cName").focus();
    }

    resetAgentForm() {
        this.editingAccountId = null;
        document.getElementById("agentFormHeading").textContent = "Tambah Agen muse.ai Baru";
        document.getElementById("cancelEditAgentBtn").hidden = true;
        document.getElementById("cName").value = "";
        document.getElementById("cDeskRole").value = "";
        document.getElementById("cRolePrompt").value = "";
        document.getElementById("cProxy").value = "";
        document.getElementById("cCookie").value = "";
        document.getElementById("cCookieLabel").textContent = "Cookie muse.ai (DevTools hatch_sess=…, JSON, atau cookies.txt)";
        document.getElementById("saveCookieBtn").textContent = "Simpan & Tempatkan di Studio";
    }

    formatProxyTestMsg(name, r) {
        const ipTag = r.exit_ip ? `IP ${r.exit_ip}${r.country ? ` (${r.country})` : ""} · ${r.latency_ms}ms · ${r.dns_mode}` : "";
        const advice = r.region_advice ? ` · ⚠ ${r.region_advice}` : "";
        const warn = r.same_ip_warning ? ` · ⚠ IP sama dengan: ${(r.shared_with || []).join(", ")}` : "";
        return r.ok
            ? `${name} proxy OK · ${ipTag} · wss:// ter-proxy${advice}${warn}`
            : `${name} proxy gagal${ipTag ? ` (${ipTag})` : ""}: ${r.detail || "gagal"}${advice}`;
    }

    async runAgentProxyTest(a) {
        if (!a.proxy_url) { this.startEditAccount(a); return; }
        this.setDrawerStatus(`Menguji Exit IP & rute proxy ${a.name}…`);
        try {
            const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/proxy-test`, { method: "POST" });
            const isWarn = !r.ok || r.same_ip_warning || r.is_datacenter || !r.rollout_supported;
            this.setDrawerStatus(this.formatProxyTestMsg(a.name, r), isWarn);
            await Promise.all([this.loadAccounts(), this.loadProxies()]);
        } catch (err) {
            this.setDrawerStatus(`${a.name} proxy gagal: ${err.message}`, true);
        }
    }

    buildAgentMoreMenu(a) {
        const wrap = this.el("div", "popover-wrap");
        const moreBtn = this.el("button", "icon-btn", "⋯");
        moreBtn.type = "button";
        moreBtn.title = `Aksi lain untuk ${a.name}`;
        moreBtn.setAttribute("aria-haspopup", "menu");
        moreBtn.setAttribute("aria-expanded", "false");

        const menu = this.el("div", "popover-menu glass");
        menu.setAttribute("role", "menu");
        menu.hidden = true;

        const wakeItem = this.el("button", "popover-item", "Bangunkan VM (Wake)");
        wakeItem.type = "button";
        wakeItem.addEventListener("click", async () => {
            this.closeAllPopovers();
            const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/wake`, { method: "POST" });
            this.setDrawerStatus(r.detail, !r.ok);
        });

        const proxyItem = this.el("button", "popover-item", a.proxy_url ? "Tes Rute Proxy" : "Atur Proxy…");
        proxyItem.type = "button";
        proxyItem.addEventListener("click", () => { this.closeAllPopovers(); this.runAgentProxyTest(a); });

        const delItem = this.el("button", "popover-item danger", "Hapus Agen");
        delItem.type = "button";
        delItem.addEventListener("click", async () => {
            this.closeAllPopovers();
            if (!window.confirm(`Hapus agen ${a.name}?`)) return;
            await this.api(`/api/accounts/${encodeURIComponent(a.id)}`, { method: "DELETE" });
            if (this.editingAccountId === a.id) this.resetAgentForm();
            await Promise.all([this.loadAccounts(), this.loadRooms()]);
        });

        menu.append(wakeItem, proxyItem, this.el("div", "popover-sep"), delItem);
        moreBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            const next = !menu.hidden;
            this.closeAllPopovers();
            menu.hidden = next;
            moreBtn.setAttribute("aria-expanded", String(!next));
        });
        wrap.append(moreBtn, menu);
        return wrap;
    }

    renderAgentCards() {
        const box = document.getElementById("agentCards");
        box.replaceChildren();
        if (!this.accounts.length) {
            box.append(this.el("p", "muted", "Belum ada akun muse.ai. Tambahkan di bawah lewat Cookie atau Email/OTP."));
            return;
        }
        this.accounts.forEach((a, idx) => {
            const card = this.el("div", "agent-card");
            const left = this.el("div", "agent-card-left");
            left.append(this.avatarNode(a, idx, 42));
            const info = this.el("div");
            info.append(this.el("strong", "", a.name));
            const vmTag = a.vm_id ? `VM ${a.vm_id.slice(0, 8)}` : "VM siap";
            const statusLine = a.status === "online"
                ? `${a.desk_role || "Agen"} · ${vmTag}`
                : (a.last_error ? `Kendala: ${a.last_error.slice(0, 48)}` : `${a.desk_role || "Agen"} · ${a.hint || "siap"}`);
            info.append(this.el("small", "", statusLine));
            left.append(info);

            const acts = this.el("div", "agent-card-acts");
            const editBtn = this.el("button", "btn soft sm", "Edit");
            editBtn.type = "button";
            editBtn.addEventListener("click", () => this.startEditAccount(a));

            const testBtn = this.el("button", "btn soft sm", "Uji VM");
            testBtn.type = "button";
            testBtn.addEventListener("click", async () => {
                testBtn.textContent = "…";
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" });
                this.setDrawerStatus(`${a.name}: ${r.detail}`, !r.ok);
                testBtn.textContent = r.ok ? "OK" : "Gagal";
                await this.loadAccounts();
            });

            acts.append(editBtn, testBtn, this.buildAgentMoreMenu(a));
            const featOut = this.el("div", "agent-feature-out");
            featOut.hidden = true;
            const featRow = this.el("div", "row-gap");
            for (const [action, label] of [["quota", "Kuota"], ["referral", "Referral"], ["avatar", "Avatar"], ["status", "Status"], ["goals", "Goal"], ["schedules", "Jadwal"], ["health", "VM"]]) {
                const b = this.el("button", "btn soft sm", label);
                b.type = "button";
                b.title = `Tampilkan ${label.toLowerCase()} ${a.name} langsung di bawah ini`;
                b.addEventListener("click", () => {
                    featRow.querySelectorAll("button").forEach((x) => x.classList.toggle("active-feat", x === b));
                    this.runFeature(a, action, featOut);
                });
                featRow.append(b);
            }
            const topRow = this.el("div", "agent-card-top");
            topRow.append(left, acts);
            card.append(topRow, featRow, this.buildAgentSecondaryRow(a, featOut), featOut);
            box.append(card);
        });
    }

    openCredentialBoxForm(account, box) {
        box.hidden = false;
        const form = this.el("div", "cred-inline-form");
        const input = document.createElement("input");
        input.type = "text";
        input.maxLength = 64;
        input.placeholder = "Nama connector (mis. Gmail, GitHub)";
        const send = this.el("button", "btn primary sm", "Buka Kotak");
        send.type = "button";
        send.addEventListener("click", async () => {
            const connector = input.value.trim();
            if (!connector) { this.setDrawerStatus("Isi nama connector dulu.", true); return; }
            try {
                await this.api(`/api/accounts/${encodeURIComponent(account.id)}/credential-box`, {
                    method: "POST", body: JSON.stringify({ connector }),
                });
                box.hidden = true;
                this.setDrawerStatus(`Permintaan kotak kredensial ${connector} terkirim ke ${account.name}.`);
            } catch (e) {
                this.setDrawerStatus(e.message, true);
            }
        });
        form.append(input, send);
        box.replaceChildren(
            this.renderFeatureBoxHeader(box, `${account.name} — Kotak Kredensial`),
            this.el("small", "muted", "Agen membuka kotak aman resmi Muse; jangan kirim password di chat."),
            form,
        );
        input.focus();
    }

    buildAgentSecondaryRow(a, featOut) {
        const row = this.el("div", "row-gap agent-sec-row");
        const aaBtn = this.el("button", `btn sm ${a.auto_allow ? "primary" : "soft"}`, a.auto_allow ? "Auto-Approve: ON" : "Auto-Approve: OFF");
        aaBtn.type = "button";
        aaBtn.title = "Auto-approve tindakan rutin akun ini saja (bayar/kirim/hapus tetap ditolak)";
        aaBtn.addEventListener("click", async () => {
            try {
                await this.api(`/api/accounts/${encodeURIComponent(a.id)}/auto-allow`, {
                    method: "POST", body: JSON.stringify({ on: !a.auto_allow }),
                });
                await this.loadAccounts();
            } catch (e) { this.setDrawerStatus(e.message, true); }
        });
        const credBtn = this.el("button", "btn soft sm", "Kotak Kredensial");
        credBtn.type = "button";
        credBtn.title = "Minta akun ini membuka kotak keamanan kredensial untuk connector pilihan";
        credBtn.addEventListener("click", () => this.openCredentialBoxForm(a, featOut));
        const upBtn = this.el("button", "btn soft sm", "Foto Avatar");
        upBtn.type = "button";
        upBtn.title = "Pasang foto/gambar referensi sebagai wajah avatar akun ini";
        upBtn.addEventListener("click", () => this.pickAvatarFile(a));
        row.append(aaBtn, credBtn, upBtn);
        return row;
    }

    pickAvatarFile(a) {
        const input = document.createElement("input");
        input.type = "file";
        input.accept = "image/png,image/jpeg,image/webp,image/gif";
        input.addEventListener("change", async () => {
            const file = input.files?.[0];
            if (!file) return;
            if (file.size > 650_000) { this.setDrawerStatus("Foto avatar maks 650 KB.", true); return; }
            try {
                const dataUrl = await new Promise((resolve, reject) => {
                    const r = new FileReader();
                    r.onload = () => resolve(String(r.result || ""));
                    r.onerror = () => reject(new Error("Gagal membaca file gambar."));
                    r.readAsDataURL(file);
                });
                await this.api(`/api/accounts/${encodeURIComponent(a.id)}/avatar-image`, {
                    method: "POST", body: JSON.stringify({ data_url: dataUrl }),
                });
                this.setDrawerStatus(`Foto avatar ${a.name} diperbarui.`);
                await this.loadAccounts();
            } catch (e) {
                this.setDrawerStatus(e.message, true);
            }
        });
        input.click();
    }

    setDrawerStatus(text, isError = false) {
        const el = document.getElementById("drawerStatus");
        el.textContent = text;
        el.className = isError ? "error-line" : "status-mini";
    }

    async saveCookieAccount() {
        try {
            const payload = {
                id: this.editingAccountId || null,
                name: document.getElementById("cName").value.trim(),
                desk_role: document.getElementById("cDeskRole").value.trim() || "Agen Muse",
                role_prompt: document.getElementById("cRolePrompt").value.trim(),
                avatar_style: this.selectedMascot,
                secret: document.getElementById("cCookie").value.trim() || null,
                proxy_url: document.getElementById("cProxy").value.trim(),
            };
            await this.api("/api/accounts", { method: "POST", body: JSON.stringify(payload) });
            const wasEdit = Boolean(this.editingAccountId);
            this.resetAgentForm();
            this.setDrawerStatus(wasEdit ? "Perubahan agen berhasil disimpan!" : "Agen muse.ai berhasil ditambahkan! Klik Uji VM untuk cek koneksi.");
            await Promise.all([this.loadAccounts(), this.loadRooms()]);
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async startMuseLogin() {
        this.setDrawerStatus("Menghubungi halaman login muse.ai…");
        try {
            const r = await this.api("/api/muse/login/start", {
                method: "POST",
                body: JSON.stringify({
                    email: document.getElementById("eEmail").value.trim(),
                    proxy_url: (document.getElementById("eProxy")?.value || "").trim(),
                    region: document.getElementById("eProxyRegion")?.value || "US",
                }),
            });
            this.loginSessionId = r.session_id;
            document.getElementById("otpBox").hidden = false;
            document.getElementById("otpLabel").textContent = r.stage === "totp"
                ? "Kode 6 Digit Authenticator App (2FA)"
                : (r.stage === "password" ? "Password Akun muse.ai" : "Kode Verifikasi 6 Digit");
            this.setDrawerStatus(r.stage === "password" ? "Masukkan password muse.ai kamu." : "Kode verifikasi siap! Cek email lalu masukkan di bawah.");
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        }
    }

    async completeMuseLogin() {
        this.setDrawerStatus("Memverifikasi kode dengan muse.ai…");
        try {
            const r = await this.api("/api/muse/login/complete", {
                method: "POST",
                body: JSON.stringify({
                    session_id: this.loginSessionId,
                    code: document.getElementById("eCode").value.trim(),
                    name: document.getElementById("eName").value.trim() || "Muse",
                    desk_role: document.getElementById("eDeskRole").value.trim() || "Agen Muse",
                    avatar_style: this.selectedMascot,
                    proxy_url: (document.getElementById("eProxy")?.value || "").trim(),
                }),
            });
            if (r.needs_more) {
                this.loginSessionId = r.session_id || this.loginSessionId;
                document.getElementById("eCode").value = "";
                document.getElementById("otpLabel").textContent = r.stage === "totp"
                    ? "Langkah 2 — Kode 6 Digit Authenticator App (2FA)"
                    : "Langkah 2 — Password Akun muse.ai";
                this.setDrawerStatus(r.prompt || "Masukkan kode 2FA tambahan di bawah.");
                document.getElementById("eCode").focus();
                return;
            }
            document.getElementById("otpBox").hidden = true;
            document.getElementById("eCode").value = "";
            this.loginSessionId = null;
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
        this.toggleMobileRail(false);
        await this.loadRooms();
        await this.selectRoom(res.room.id);
    }

    // ---------- Workspace Rooms & 2-Zone Living Studio Floor ----------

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
            list.append(this.el("p", "muted", "Belum ada ruang kerja. Klik + Baru di atas."));
            return;
        }
        filtered.forEach((r, idx) => {
            const active = r.id === this.currentRoomId;
            const row = this.el("div", `room-row${active ? " active" : ""}`);
            const btn = this.el("button", "room-item");
            btn.type = "button";
            if (active) btn.setAttribute("aria-current", "true");
            const badge = this.el("div", "room-badge-icon", r.kind === "group" ? `${r.members.length}M` : r.name.slice(0, 2).toUpperCase());
            badge.style.background = r.members[0]?.color || this.themeColor(idx);
            const info = this.el("div", "room-info");
            const top = this.el("div", "room-top");
            top.append(this.el("span", "room-name", r.name));
            top.append(this.el("span", "room-mode-tag", r.kind === "direct" ? "1-on-1" : (MODE_LABELS[r.auto_mode] || "Tim")));
            const preview = r.last_message ? `${r.last_message.sender_name}: ${r.last_message.content}` : (r.members.map((m) => m.name).join(", ") || "Kosong");
            info.append(top, this.el("div", "room-preview", preview));
            btn.append(badge, info);
            btn.addEventListener("click", () => {
                this.toggleMobileRail(false);
                this.selectRoom(r.id);
            });

            const hoverActs = this.el("div", "room-hover-acts");
            const cfgBtn = this.el("button", "room-act-icon", "⚙");
            cfgBtn.type = "button";
            cfgBtn.title = `Atur ruang ${r.name}`;
            cfgBtn.setAttribute("aria-label", cfgBtn.title);
            cfgBtn.addEventListener("click", async (e) => {
                e.stopPropagation();
                if (this.currentRoomId !== r.id) await this.selectRoom(r.id);
                this.openRoomSettings();
            });
            const delBtn = this.el("button", "room-act-icon danger", "🗑");
            delBtn.type = "button";
            delBtn.title = `Hapus ruang ${r.name}`;
            delBtn.setAttribute("aria-label", delBtn.title);
            delBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                this.deleteRoom(r.id, r.name);
            });
            hoverActs.append(cfgBtn, delBtn);

            row.append(btn, hoverActs);
            list.append(row);
        });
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
        this.renderTaskAssigneeOptions();
        const room = this.currentRoom();
        document.getElementById("briefInput").value = room?.brief || "";
        this.messages = (await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages`)).messages || [];
        this.renderMessages(true);
        await Promise.all([this.loadTasks(), this.loadDecisions(), this.loadArtifacts(), this.loadSharedFiles(), this.loadSchedules()]);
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
        const modeSel = document.getElementById("modeSelect");
        if (modeSel) modeSel.value = room.auto_mode || "discuss";
        const estEl = document.getElementById("composerEstimate");
        if (estEl) {
            const show = room.auto_mode === "majelis" && room.kind === "group";
            estEl.hidden = !show;
            if (show) {
                const est = this.majelisEstimate(room);
                const synth = room.members.find((m) => m.id === room.synthesizer_id) || room.members[0];
                estEl.textContent = `Majelis: ≈${est.replies} balasan (${est.phases.join(" → ")}) · penyintesis ${synth ? synth.name : "-"}`;
            }
        }
    }

    resolveDeskMood(m, live, isLounge) {
        if (live && (live.state === "thinking" || live.state === "typing")) {
            return { mood: live.state, label: live.state === "typing" ? "Mengetik…" : "Berpikir…" };
        }
        if (live && live.state === "error") return { mood: "error", label: "Kendala VM" };
        if (isLounge) return { mood: "sleeping", label: "VM Tidur / Zzz" };
        return { mood: "idle", label: m.status === "online" ? "Siap di meja" : "Stanby" };
    }

    renderStudioFloor() {
        const room = this.currentRoom();
        const stage = document.getElementById("deskStage");
        if (!stage) return;
        stage.replaceChildren();
        if (!room || !room.members.length) {
            stage.append(this.el("span", "muted", "Belum ada agen muse.ai di ruang ini."));
            return;
        }
        room.members.forEach((m, idx) => {
            const live = this.liveStates[m.id];
            const isWorking = live && (live.state === "thinking" || live.state === "typing");
            const isErr = (live && live.state === "error") || (!isWorking && m.status === "error");
            const mood = isWorking ? live.state : (isErr ? "error" : "idle");
            const stateText = isWorking ? (live.state === "typing" ? "Mengetik…" : "Berpikir…") : (isErr ? "Tidur" : "Siap");
            const cls = ["member-chip", isWorking ? "is-active" : "", isErr ? "is-error" : "", m.status === "online" ? "is-online" : ""].filter(Boolean).join(" ");
            const chip = this.el("button", cls);
            chip.type = "button";
            chip.title = `Klik untuk @${m.name} (${m.desk_role || "Agen Muse"})`;
            chip.append(
                this.avatarNode(m, idx, 22),
                this.el("span", "", m.name),
                this.el("span", "member-chip-state", stateText),
            );
            chip.addEventListener("click", () => {
                const input = document.getElementById("composerInput");
                input.value = `@${m.name} ` + input.value;
                input.focus();
            });
            stage.append(chip);
        });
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

    async resetRoomSessions() {
        if (!this.currentRoomId) return;
        if (!window.confirm("Reset sesi memori VM Muse untuk semua agen di ruang ini? Riwayat chat lokal tetap aman.")) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/reset-sessions`, { method: "POST" });
        const st = document.getElementById("briefStatus");
        if (st) { st.textContent = "Sesi VM Muse direset — pesan berikutnya mulai thread segar."; setTimeout(() => { st.textContent = ""; }, 3000); }
    }

    exportRoomMarkdown() {
        if (!this.currentRoomId) return;
        window.open(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/export`, "_blank", "noopener");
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
        document.getElementById("editRoomErr").textContent = "";
        document.getElementById("editRoomName").value = room.name;
        document.getElementById("editRoomMode").value = room.auto_mode;
        const synthSel = document.getElementById("editSynthesizer");
        synthSel.replaceChildren();
        const auto = document.createElement("option");
        auto.value = ""; auto.textContent = "Otomatis (member pertama)";
        synthSel.append(auto);
        for (const m of room.members) {
            const opt = document.createElement("option");
            opt.value = m.id; opt.textContent = m.name;
            synthSel.append(opt);
        }
        synthSel.value = room.synthesizer_id || "";
        document.getElementById("editMajelisBudget").value = room.majelis_budget || 0;
        document.getElementById("editAutoAllow").checked = Boolean(room.auto_allow);
        const est = this.majelisEstimate(room);
        document.getElementById("majelisEstimate").textContent =
            `Estimasi Majelis: ${est.replies} balasan (${est.phases.join(" → ")})`;
        const memberIds = room.members.map((m) => m.id);
        const activeSet = new Set(memberIds);
        const ordered = [
            ...room.members.map((m) => ({ id: m.id, name: m.name, checked: true })),
            ...this.accounts.filter((a) => !activeSet.has(a.id)).map((a) => ({ id: a.id, name: a.name, checked: false })),
        ];
        this.editMemberOrder = ordered;
        this.renderMemberOrderList();
        this.openModal("roomSettingsModal");
    }

    renderMemberOrderList() {
        const box = document.getElementById("editMemberOrder");
        box.replaceChildren();
        this.editMemberOrder.forEach((item, idx) => {
            const row = this.el("div", "member-order-row");
            const lbl = this.el("label");
            const cb = document.createElement("input");
            cb.type = "checkbox";
            cb.checked = item.checked;
            cb.addEventListener("change", () => { item.checked = cb.checked; });
            lbl.append(cb, this.el("span", "", `${idx + 1}. ${item.name}`));

            const btns = this.el("div", "row-gap");
            const up = this.el("button", "btn soft sm", "↑");
            up.type = "button";
            up.disabled = idx === 0;
            up.setAttribute("aria-label", `Naikkan urutan ${item.name}`);
            up.addEventListener("click", () => {
                if (idx === 0) return;
                [this.editMemberOrder[idx - 1], this.editMemberOrder[idx]] = [this.editMemberOrder[idx], this.editMemberOrder[idx - 1]];
                this.renderMemberOrderList();
            });
            const down = this.el("button", "btn soft sm", "↓");
            down.type = "button";
            down.disabled = idx === this.editMemberOrder.length - 1;
            down.setAttribute("aria-label", `Turunkan urutan ${item.name}`);
            down.addEventListener("click", () => {
                if (idx >= this.editMemberOrder.length - 1) return;
                [this.editMemberOrder[idx + 1], this.editMemberOrder[idx]] = [this.editMemberOrder[idx], this.editMemberOrder[idx + 1]];
                this.renderMemberOrderList();
            });
            btns.append(up, down);
            row.append(lbl, btns);
            box.append(row);
        });
    }

    async saveRoomSettings() {
        const memberIds = this.editMemberOrder.filter((m) => m.checked).map((m) => m.id);
        if (!memberIds.length) { document.getElementById("editRoomErr").textContent = "Pilih minimal 1 agen."; return; }
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}`, {
            method: "PUT",
            body: JSON.stringify({
                name: document.getElementById("editRoomName").value.trim(),
                auto_mode: document.getElementById("editRoomMode").value,
                member_ids: memberIds,
                synthesizer_id: document.getElementById("editSynthesizer").value,
                majelis_budget: Number(document.getElementById("editMajelisBudget").value || 0),
                auto_allow: document.getElementById("editAutoAllow").checked,
            }),
        });
        this.closeModal("roomSettingsModal");
        await this.loadRooms();
        this.renderRoomHeader();
        this.renderStudioFloor();
    }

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
    }

    // ---------- Brief, Deliverables Tasks, Artifacts, Shared Files & Schedules ----------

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

    renderTaskAssigneeOptions() {
        const sel = document.getElementById("taskAssigneeSelect");
        if (!sel) return;
        sel.replaceChildren();
        const optAll = document.createElement("option");
        optAll.value = "";
        optAll.textContent = "Seluruh Tim Ruang";
        sel.append(optAll);
        const room = this.currentRoom();
        const pool = room ? room.members : this.accounts;
        for (const a of pool) {
            const opt = document.createElement("option");
            opt.value = a.id;
            opt.textContent = `@${a.name}`;
            sel.append(opt);
        }
    }

    majelisEstimate(room) {
        const n = (room.members || []).filter((m) => m.enabled).length;
        if (!n) return { replies: 0, phases: [] };
        if (n === 1) return { replies: 2, phases: ["Usulan", "Sintesis"] };
        const budget = Number(room.majelis_budget || 0);
        if (!budget || budget >= 2 * n + 1) return { replies: 2 * n + 1, phases: ["Usulan", "Kritik", "Sintesis"] };
        if (budget >= n + 1) return { replies: n + 1, phases: ["Usulan", "Sintesis"] };
        return { replies: 2, phases: ["Usulan", "Sintesis"] };
    }

    orgCard(title, lines) {
        const box = document.getElementById("orgPanel");
        const card = this.el("div", "agent-card");
        const info = this.el("div");
        info.append(this.el("strong", "", title));
        for (const line of lines) info.append(this.el("small", "", line));
        card.append(info);
        box.replaceChildren(card);
        return info;
    }

    buildProxyCard(p) {
        const row = this.el("div", "agent-card");
        const owner = this.accounts.find((a) => a.id === p.assigned_account_id);
        const health = [];
        if (p.last_status === "ok") health.push(`OK · ${p.last_latency_ms}ms`);
        else if (p.last_status === "error") health.push("Gagal");
        if (p.last_ip) health.push(`${p.last_ip}${p.last_country ? ` (${p.last_country})` : ""}`);
        row.append(this.el("strong", "", `${p.label} · ${p.region}`));
        row.append(this.el("small", "muted",
            (owner ? `Dipakai ${owner.name}` : "Bebas") + (health.length ? ` · ${health.join(" · ")}` : "")));
        const acts = this.el("div", "row-gap");
        const testBtn = this.el("button", "btn soft sm", "Tes IP");
        testBtn.type = "button";
        testBtn.addEventListener("click", () => this.testPoolProxy(p));
        const sel = document.createElement("select");
        for (const a of this.accounts) {
            const opt = document.createElement("option");
            opt.value = a.id; opt.textContent = a.name; sel.append(opt);
        }
        const assign = this.el("button", "btn soft sm", "Pasang ke Akun");
        assign.type = "button";
        assign.addEventListener("click", async () => {
            await this.api(`/api/accounts/${encodeURIComponent(sel.value)}/assign-proxy`,
                { method: "POST", body: JSON.stringify({ proxy_id: p.id }) });
            this.setDrawerStatus(`Proxy ${p.label} dipasang & tunnel akun di-reset.`);
            await Promise.all([this.loadAccounts(), this.loadProxies()]);
        });
        const del = this.el("button", "btn danger sm", "Hapus");
        del.type = "button";
        del.addEventListener("click", async () => {
            await this.api(`/api/proxies/${encodeURIComponent(p.id)}`, { method: "DELETE" });
            await this.loadProxies();
        });
        acts.append(testBtn, sel, assign, del);
        row.append(acts);
        return row;
    }

    async testPoolProxy(p) {
        this.setDrawerStatus(`Mengecek Exit IP ${p.label}…`);
        try {
            const r = await this.api(`/api/proxies/${encodeURIComponent(p.id)}/test`, { method: "POST" });
            const advice = r.region_advice ? ` · ⚠ ${r.region_advice}` : "";
            const txt = r.ok
                ? `${p.label}: IP ${r.exit_ip} (${r.country || "?"}) · ${r.latency_ms}ms · ${r.dns_mode}${advice}`
                : `${p.label} gagal: ${r.error || "tidak terjangkau"}`;
            this.setDrawerStatus(txt, !r.ok || r.is_datacenter || !r.rollout_supported);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Tes ${p.label} gagal: ${err.message}`, true);
        }
    }

    buildWgCard(t) {
        const card = this.el("div", "agent-card");
        card.append(this.el("strong", "", `${t.label} · ${t.region} · 127.0.0.1:${t.local_port}`));
        card.append(this.el("small", "muted", `Endpoint: ${t.endpoint} → otomatis masuk Pool Proxy (socks5h)`));
        const del = this.el("button", "btn danger sm", "Hapus Tunnel");
        del.type = "button";
        del.addEventListener("click", async () => {
            await this.api(`/api/wireguard/${encodeURIComponent(t.id)}`, { method: "DELETE" });
            await Promise.all([this.loadWireGuard(), this.loadProxies()]);
        });
        card.append(del);
        return card;
    }

    async loadWireGuard() {
        const box = document.getElementById("wgPanel");
        const statusEl = document.getElementById("wgStatusLine");
        if (!box || !statusEl) return;
        const data = await this.api("/api/wireguard").catch(() => ({ tunnels: [], bridge: {} }));
        const b = data.bridge || {};
        statusEl.textContent = b.running
            ? `sing-box AKTIF (PID ${b.pid}) · ${b.tunnel_count} tunnel fail-closed`
            : (b.binary_found
                ? `sing-box siap (${b.binary_path}) · belum ada tunnel aktif`
                : "Binary sing-box belum terpasang — taruh sing-box.exe di bin/sing-box.exe lalu klik Reload.");
        box.replaceChildren();
        for (const t of data.tunnels || []) box.append(this.buildWgCard(t));
    }

    async importWireGuard() {
        const label = (document.getElementById("wgLabel")?.value || "").trim();
        const region = document.getElementById("wgRegion")?.value || "US";
        const conf = (document.getElementById("wgConf")?.value || "").trim();
        if (!label || !conf) { this.setDrawerStatus("Isi label dan tempel konfigurasi .conf WireGuard dulu.", true); return; }
        try {
            const r = await this.api("/api/wireguard/import", {
                method: "POST",
                body: JSON.stringify({ label, region, conf }),
            });
            document.getElementById("wgLabel").value = "";
            document.getElementById("wgConf").value = "";
            this.setDrawerStatus(r.bridge?.detail || `Tunnel ${label} aktif di ${r.socks_url}`, !r.bridge?.ok);
            await Promise.all([this.loadWireGuard(), this.loadProxies()]);
        } catch (err) {
            this.setDrawerStatus(`Impor WireGuard gagal: ${err.message}`, true);
        }
    }

    async reloadWireGuard() {
        try {
            const r = await this.api("/api/wireguard/reload", { method: "POST" });
            this.setDrawerStatus(r.detail || "Bridge WireGuard dimuat ulang.", !r.ok);
            await this.loadWireGuard();
        } catch (err) {
            this.setDrawerStatus(`Reload sing-box gagal: ${err.message}`, true);
        }
    }

    async loadProxies() {
        const box = document.getElementById("proxyPanel");
        if (!box) return;
        const data = await this.api("/api/proxies").catch(() => ({ proxies: [], collisions: {} }));
        box.replaceChildren();
        if (data.collisions?.has_collision) {
            const warnCard = this.el("div", "agent-card");
            const pairs = Object.entries(data.collisions.shared || {})
                .map(([ip, who]) => `${ip} (${who.join(", ")})`)
                .join(" · ");
            warnCard.append(this.el("strong", "", `⚠ Tabrakan Exit IP terdeteksi (batas aman ≤${data.collisions.cap} akun/IP)`));
            warnCard.append(this.el("small", "error-line", pairs));
            box.append(warnCard);
        }
        if (!data.proxies.length) {
            box.append(this.el("p", "muted", "Pool kosong. Tambahkan proxy pertama di atas."));
            return;
        }
        for (const p of data.proxies) box.append(this.buildProxyCard(p));
    }

    async addProxy() {
        const label = document.getElementById("proxyLabel").value.trim();
        const url = document.getElementById("proxyUrl").value.trim();
        const region = document.getElementById("proxyRegion")?.value || "US";
        if (!label || !url) { this.setDrawerStatus("Isi label dan alamat proxy dulu.", true); return; }
        try {
            await this.api("/api/proxies", { method: "POST",
                body: JSON.stringify({ label, url, region }) });
            document.getElementById("proxyLabel").value = "";
            document.getElementById("proxyUrl").value = "";
            this.setDrawerStatus(`Proxy ${label} (${region}) tersimpan terenkripsi.`);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Gagal menambah proxy: ${err.message}`, true);
        }
    }

    async loadDashboard() {
        const d = await this.api("/api/dashboard");
        const lines = [
            `Pool: ${d.pool.ready}/${d.pool.total} siap, ${d.pool.abnormal} abnormal, ${d.pool.cooldown} cooldown, latensi rata-rata ${d.pool.avg_latency_ms}ms` +
            (d.pool.highest_quota ? `, kuota tertinggi ${d.pool.highest_quota.name}` : ""),
            `${d.mandor} mandor · ${d.karyawan} karyawan · ${d.rooms} ruang`,
            `Tugas: ${Object.entries(d.tasks||{}).map(([k,v])=>`${k} ${v}`).join(" · ")||"-"} · Keputusan: ${Object.entries(d.decisions||{}).map(([k,v])=>`${k} ${v}`).join(" · ")||"-"}`,
            ...d.accounts.map((a) => `${a.org_role === "mandor" ? "👑" : "🧑‍💼"} ${a.name} (${a.desk_role}) — ${a.status}${a.proxy ? " · proxy" : ""}${a.error ? " · " + a.error : ""}`),
        ];
        this.orgCard("Dashboard Monitoring", lines);
    }

    async loadCoordination() {
        const d = await this.api("/api/coordination");
        const lines = [
            `${d.rooms.length} ruang · ${d.open_tasks.length} tugas terbuka · ${d.pending_decisions.length} keputusan menunggu`,
            ...d.rooms.map((r) => `🏠 ${r.name} (${r.kind}/${r.auto_mode || "none"}${r.auto_allow ? ", auto-approve" : ""}): ${r.members.join(", ") || "-"}`),
            ...d.open_tasks.slice(0, 10).map((t) => `📋 ${t.code || "#" + t.id} ${t.title} — ${t.status}${t.assignee ? " · " + t.assignee : ""}`),
            ...d.pending_decisions.map((x) => `⚖️ Keputusan menunggu: ${x.title}`),
        ];
        const info = this.orgCard("Ruang Koordinasi Antar Muse", lines);
        const form = this.el("div", "coord-form");
        const nameIn = document.createElement("input");
        nameIn.placeholder = "Nama ruang koordinasi"; nameIn.value = "Koordinasi Tim";
        const modeSel = document.createElement("select");
        for (const [v, label] of [["majelis", "Musyawarah Majelis 3 fase"], ["discuss", "Diskusi bebas"],
                                  ["relay", "Relay bergiliran"], ["none", "Manual (@tag)"]]) {
            const o = document.createElement("option"); o.value = v; o.textContent = label; modeSel.append(o);
        }
        const memberBox = this.el("div", "coord-members");
        const checks = this.accounts.map((a) => {
            const label = this.el("label", "remember-row");
            const cb = document.createElement("input");
            cb.type = "checkbox"; cb.checked = a.enabled !== 0; cb.value = a.id;
            label.append(cb, this.el("span", "", a.name));
            memberBox.append(label);
            return cb;
        });
        const createBtn = this.el("button", "btn primary sm", "Buat Ruang Koordinasi");
        createBtn.type = "button";
        createBtn.addEventListener("click", async () => {
            const ids = checks.filter((c) => c.checked).map((c) => c.value);
            if (!nameIn.value.trim() || !ids.length) {
                this.setDrawerStatus("Isi nama ruang dan pilih minimal satu Muse.", true); return;
            }
            try {
                const r = await this.api("/api/rooms", { method: "POST", body: JSON.stringify({
                    name: nameIn.value.trim(), kind: "group", member_ids: ids, auto_mode: modeSel.value,
                    brief: "Ruang koordinasi antar Muse: berbagi ide, membagi tugas, melaporkan hasil. Pemilik menentukan arah.",
                }) });
                const newId = r.room?.id || r.id || r.room_id;
                if (newId) {
                    this.closeDrawer();
                    await this.loadRooms();
                    await this.selectRoom(newId);
                }
            } catch (e) {
                this.setDrawerStatus(e.message, true);
            }
        });
        const bcIn = document.createElement("input");
        bcIn.placeholder = "Pesan broadcast ke semua akun Muse";
        const bcBtn = this.el("button", "btn soft sm", "Broadcast ke Semua");
        bcBtn.type = "button";
        bcBtn.addEventListener("click", async () => {
            const text = bcIn.value.trim();
            if (!text) return;
            try {
                const r = await this.api("/api/broadcast", { method: "POST", body: JSON.stringify({ title: text }) });
                bcIn.value = "";
                this.setDrawerStatus(`Broadcast terkirim ke ${r.sent}/${r.accounts} ruang direct.`);
            } catch (e) {
                this.setDrawerStatus(`Broadcast gagal: ${e.message}`, true);
            }
        });
        const diskusiBtn = this.el("button", "btn soft sm", "Diskusi Antar Agent");
        diskusiBtn.type = "button";
        diskusiBtn.addEventListener("click", () => this.openDiskusiRoom());
        form.append(nameIn, modeSel, memberBox, createBtn, bcIn, bcBtn, diskusiBtn);
        info.append(form);
    }

    async loadSkillCenter() {
        const d = await this.api("/api/skills/templates");
        const info = this.orgCard("Skill Center + Skill Builder", []);
        for (const t of d.templates) {
            const row = this.el("div", "skill-row");
            row.append(this.el("small", "", `${t.name} · ${t.category} · ${t.desk_role}`));
            const sel = document.createElement("select");
            for (const a of this.accounts) {
                const opt = document.createElement("option");
                opt.value = a.id; opt.textContent = a.name; sel.append(opt);
            }
            const btn = this.el("button", "btn soft sm", "Terapkan");
            btn.type = "button";
            btn.addEventListener("click", async () => {
                await this.api(`/api/accounts/${encodeURIComponent(sel.value)}/apply-skill/${t.id}`, { method: "POST" });
                btn.textContent = "Diterapkan ✓";
            });
            row.append(sel, btn);
            info.append(row);
        }
        const name = document.createElement("input");
        name.placeholder = "Nama skill baru";
        const prompt = document.createElement("input");
        prompt.placeholder = "Instruksi peran skill";
        const create = this.el("button", "btn primary sm", "Buat Skill");
        create.type = "button";
        create.addEventListener("click", async () => {
            await this.api("/api/skills/templates", { method: "POST",
                body: JSON.stringify({ name: name.value, category: "kustom",
                    desk_role: name.value, role_prompt: prompt.value }) });
            this.loadSkillCenter();
        });
        info.append(name, prompt, create);
    }

    async loadAccountCreator() {
        const d = await this.api("/api/account-creator/plan");
        this.orgCard("Account Creator", d.steps.map((s) => `${s.step}. ${s.title} — ${s.detail}`));
    }

    async loadDevTools() {
        const d = await this.api("/api/dev/info");
        this.orgCard(`Developer Tools v${d.version}`, [
            `Gateway routes: ${d.gateway_routes.join(", ")}`,
            `Tabel: ${Object.entries(d.tables||{}).map(([k,v])=>`${k} ${v}`).join(" · ")}`,
        ]);
    }

    async loadEmployees() {
        const d = await this.api("/api/employees");
        const lines = d.health.map((h) =>
            `${h.org_role === "mandor" ? "👑" : "🧑‍💼"} ${h.name} — health ${h.health_score}` +
            `${h.quota_alert ? " · kuota " + h.quota_alert : ""}${h.cooldown ? " · cooldown" : ""}` +
            `${h.shared_proxy ? " · proxy bersama ⚠" : ""}${h.needs_login ? " · perlu login ulang" : ""}${h.latency_ms ? " · " + h.latency_ms + "ms" : ""}`);
        for (const e of d.employees) lines.push(`@${e.handle} → ${e.account_name} (${e.desk_role})`);
        this.orgCard("Karyawan + Health Score", lines.length ? lines : ["Belum ada karyawan."]);
    }

    async loadApprovals() {
        const d = await this.api("/api/approvals/history");
        const info = this.orgCard("Riwayat Auto-Allow", [
            `Kill switch: ${d.kill_switch ? "AKTIF (auto-allow mati)" : "mati"}`,
            ...d.records.slice(0, 10).map((r) => `${r.created_at.slice(0, 16)} ${r.decision} ${r.host}${r.path}`),
        ]);
        const btn = this.el("button", "text-action", d.kill_switch ? "Nyalakan Auto-Allow" : "Matikan Auto-Allow (Kill Switch)");
        btn.type = "button";
        btn.addEventListener("click", async () => {
            await this.api("/api/approvals/kill-switch", { method: "POST",
                body: JSON.stringify({ org_role: d.kill_switch ? "off" : "on" }) });
            this.loadApprovals();
        });
        info.append(btn);
    }

    async loadDecisions() {
        if (!this.currentRoomId) return;
        const box = document.getElementById("decisionList");
        if (!box) return;
        const decisions = (await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/decisions`)).decisions || [];
        box.replaceChildren();
        if (!decisions.length) {
            box.append(this.el("p", "muted", "Belum ada keputusan. Jalankan mode Majelis 3 Fase."));
            return;
        }
        const labels = { proposed: "MENUNGGU PERSETUJUAN", approved: "DISETUJUI", rejected: "DITOLAK" };
        for (const d of decisions) {
            const card = this.el("div", `task-card${d.status === "approved" ? " done" : ""}`);
            const top = this.el("div", "row-between");
            top.append(this.el("strong", "task-title", d.title));
            top.append(this.el("span", "room-mode-tag mono", labels[d.status] || d.status));
            card.append(top);
            card.append(this.el("div", "artifact-body", d.content));
            if (d.open_questions) card.append(this.el("p", "muted", `Pertanyaan terbuka: ${d.open_questions}`));
            if (d.next_steps) card.append(this.el("p", "muted", `Langkah berikutnya: ${d.next_steps}`));
            if (d.dissent) card.append(this.el("p", "muted", `Disent: ${d.dissent}`));
            if (d.status === "proposed") {
                const acts = this.el("div", "row-gap");
                const okBtn = this.el("button", "btn soft sm", "Setujui");
                okBtn.type = "button";
                okBtn.addEventListener("click", async () => {
                    await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/decisions/${d.id}/approve`, { method: "POST" });
                    await Promise.all([this.loadDecisions(), this.loadTasks()]);
                });
                const noBtn = this.el("button", "btn danger sm", "Tolak");
                noBtn.type = "button";
                noBtn.addEventListener("click", async () => {
                    await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/decisions/${d.id}/reject`, { method: "POST" });
                    await this.loadDecisions();
                });
                acts.append(okBtn, noBtn);
                card.append(acts);
            }
            box.append(card);
        }
    }

    async loadTasks() {
        if (!this.currentRoomId) return;
        this.tasks = (await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/tasks`)).tasks || [];
        const box = document.getElementById("taskList");
        box.replaceChildren();
        if (!this.tasks.length) {
            box.append(this.el("p", "muted", "Belum ada tugas. Tambahkan deliverable agar agen langsung mengerjakannya."));
            return;
        }
        const byId = Object.fromEntries(this.accounts.map((a) => [a.id, a.name]));
        for (const t of this.tasks) {
            const card = this.el("div", `task-card${t.status === "done" ? " done" : ""}`);
            const top = this.el("div", "row-between");
            top.append(this.el("strong", "task-title", t.title));
            top.append(this.el("span", "room-mode-tag mono", t.status.toUpperCase()));
            card.append(top);
            if (t.assignee_id && byId[t.assignee_id]) {
                card.append(this.el("span", "muted", `Penanggung jawab: @${byId[t.assignee_id]}`));
            }
            const acts = this.el("div", "row-gap");
            const runBtn = this.el("button", "btn soft sm", t.status === "running" ? "Berjalan…" : "Jalankan");
            runBtn.type = "button";
            runBtn.disabled = t.status === "running";
            runBtn.addEventListener("click", () => this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/tasks/${t.id}/run`, { method: "POST" }));

            const toggleBtn = this.el("button", "btn soft sm", t.status === "done" ? "Buka" : "Selesai");
            toggleBtn.type = "button";
            toggleBtn.addEventListener("click", async () => {
                await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/tasks/${t.id}`, {
                    method: "PUT",
                    body: JSON.stringify({ status: t.status === "done" ? "todo" : "done" }),
                });
                await this.loadTasks();
            });

            const delBtn = this.el("button", "btn danger sm", "Hapus");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/tasks/${t.id}`, { method: "DELETE" });
                await this.loadTasks();
            });
            acts.append(runBtn, toggleBtn, delBtn);
            card.append(acts);
            box.append(card);
        }
    }

    async addTask() {
        const input = document.getElementById("taskTitleInput");
        const title = input.value.trim();
        if (!title || !this.currentRoomId) return;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/tasks`, {
            method: "POST",
            body: JSON.stringify({ title, assignee_id: document.getElementById("taskAssigneeSelect").value }),
        });
        input.value = "";
        await this.loadTasks();
    }

    async loadArtifacts() {
        if (!this.currentRoomId) return;
        this.artifacts = (await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/artifacts`)).artifacts || [];
        const box = document.getElementById("artifactList");
        box.replaceChildren();
        if (!this.artifacts.length) {
            box.append(this.el("p", "muted", "Belum ada artefak yang di-pin."));
            return;
        }
        for (const a of this.artifacts) {
            const card = this.el("div", "artifact-card");
            const top = this.el("div", "row-between");
            top.append(this.el("strong", "", a.title));
            const del = this.el("button", "msg-act-btn", "Hapus");
            del.type = "button";
            del.addEventListener("click", async () => {
                await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/artifacts/${a.id}`, { method: "DELETE" });
                await this.loadArtifacts();
            });
            top.append(del);
            card.append(top, this.el("div", "artifact-body", a.content));
            box.append(card);
        }
    }

    async pinMessageAsArtifact(msg) {
        if (!this.currentRoomId || !msg.content) return;
        const title = `${msg.sender_name}: ${msg.content.split("\n")[0].slice(0, 60)}`;
        await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/artifacts`, {
            method: "POST",
            body: JSON.stringify({ title, content: msg.content, source_sender: msg.sender_name }),
        });
        await this.loadArtifacts();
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

    // ---------- Incremental Safe-DOM Messages, Markdown & Actions ----------

    buildPullMediaBtn(msgId) {
        const btn = this.el("button", "msg-act-btn", "Tarik Media");
        btn.type = "button";
        btn.title = "Tarik video/gambar yang baru selesai dirender di VM Muse tanpa kirim prompt baru";
        btn.addEventListener("click", async () => {
            btn.textContent = "Mengecek…";
            try {
                const r = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages/${msgId}/pull-media`, { method: "POST" });
                btn.textContent = r.count ? `+${r.count} Media` : "Belum ada";
            } catch {
                btn.textContent = "Gagal";
            }
            setTimeout(() => { btn.textContent = "Tarik Media"; }, 2200);
        });
        return btn;
    }

    buildMessageActions(m, isUser) {
        const actions = this.el("div", "msg-actions");
        if (m.content) {
            const copyBtn = this.el("button", "msg-act-btn", "Salin");
            copyBtn.type = "button";
            copyBtn.addEventListener("click", async () => {
                try {
                    await navigator.clipboard.writeText(m.content);
                    copyBtn.textContent = "OK";
                    setTimeout(() => { copyBtn.textContent = "Salin"; }, 1400);
                } catch {}
            });
            actions.append(copyBtn);
        }
        if (!isUser && m.content && m.status !== "streaming") {
            const pinBtn = this.el("button", "msg-act-btn", "Pin");
            pinBtn.type = "button";
            pinBtn.addEventListener("click", async () => {
                await this.pinMessageAsArtifact(m);
                pinBtn.textContent = "Terpin";
                setTimeout(() => { pinBtn.textContent = "Pin"; }, 1500);
            });
            const retryBtn = this.el("button", "msg-act-btn", "Ulangi");
            retryBtn.type = "button";
            retryBtn.addEventListener("click", () => {
                this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages/${m.id}/retry`, { method: "POST" });
            });
            actions.append(pinBtn, this.buildPullMediaBtn(m.id), retryBtn);
        }
        return actions;
    }

    buildMessageAttachments(attachments) {
        const atts = this.el("div", "msg-atts");
        for (const att of attachments) {
            const mime = att.mime_type || "";
            if (mime.startsWith("image/")) {
                const img = document.createElement("img");
                img.src = att.url; img.alt = att.filename; img.loading = "lazy";
                atts.append(img);
            } else if (mime.startsWith("video/")) {
                const vid = document.createElement("video");
                vid.src = att.url; vid.controls = true;
                atts.append(vid);
            } else {
                const a = this.el("a", "msg-att-link", att.filename);
                a.href = att.url; a.target = "_blank"; a.rel = "noopener noreferrer";
                atts.append(a);
            }
        }
        return atts;
    }

    buildMessageNode(m, byId) {
        const isUser = m.sender_kind === "user";
        const row = this.el("div", `msg ${isUser ? "user" : "bot"}${m.status === "error" ? " error" : ""}`);
        row.dataset.msgId = String(m.id);

        const av = this.el("div", "msg-av");
        if (isUser) av.textContent = "K";
        else {
            const acct = byId[m.sender_id];
            av.append(this.avatarNode(acct, 0, 30));
        }

        const bubble = this.el("div", "msg-bubble");
        const head = this.el("div", "msg-head");
        const headLeft = this.el("div", "msg-head-left");
        headLeft.append(
            this.el("span", "msg-author", m.sender_name),
            this.el("span", "msg-time mono", new Date(m.created_at).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })),
        );
        head.append(headLeft, this.buildMessageActions(m, isUser));

        const body = this.el("div", "msg-text");
        if (m.content) body.append(renderMarkdownDOM(m.content));
        else body.textContent = m.status === "streaming" ? "Sedang menyusun jawaban…" : "";
        bubble.append(head, body);

        if (m.attachments && m.attachments.length) bubble.append(this.buildMessageAttachments(m.attachments));
        row.append(av, bubble);
        return row;
    }

    upsertMessage(message, scroll = false) {
        const idx = this.messages.findIndex((m) => m.id === message.id);
        if (idx >= 0) this.messages[idx] = message;
        else this.messages.push(message);

        const holder = document.getElementById("messageList");
        const emptyHint = holder.querySelector(".empty-msg-hint");
        if (emptyHint) emptyHint.remove();

        const byId = Object.fromEntries(this.accounts.map((a) => [a.id, a]));
        const fresh = this.buildMessageNode(message, byId);
        const existing = holder.querySelector(`[data-msg-id="${message.id}"]`);
        if (existing) existing.replaceWith(fresh);
        else holder.append(fresh);

        if (scroll) holder.scrollTop = holder.scrollHeight;
    }

    renderMessages(scroll = false) {
        const holder = document.getElementById("messageList");
        holder.replaceChildren();
        if (!this.messages.length) {
            holder.append(this.el("p", "muted empty-msg-hint", "Ruang kerja siap. Tulis arahan untuk tim agen muse.ai di bawah, atau klik karakter di meja studio untuk @tag langsung."));
            return;
        }
        const byId = Object.fromEntries(this.accounts.map((a) => [a.id, a]));
        const frag = document.createDocumentFragment();
        for (const m of this.messages) frag.append(this.buildMessageNode(m, byId));
        holder.append(frag);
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
        if (file.size > 25 * 1024 * 1024) {
            document.getElementById("composerError").textContent =
                `File ${(file.size / (1024 * 1024)).toFixed(1)} MB melebihi batas lampiran Muse 25 MB.`;
            return;
        }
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
            const chip = this.el("span", "attach-chip");
            const mime = att.mime_type || "";
            if (mime.startsWith("image/")) {
                const img = document.createElement("img");
                img.src = att.url; img.alt = att.filename; img.className = "attach-thumb";
                chip.append(img);
            } else if (mime.startsWith("video/")) {
                const vid = document.createElement("video");
                vid.src = att.url; vid.className = "attach-thumb"; vid.muted = true;
                chip.append(vid);
            }
            const mb = ((att.size_bytes || 0) / (1024 * 1024)).toFixed(1);
            chip.append(this.el("span", "", `${att.filename} · ${mb} MB / 25 MB`));
            const del = this.el("button", "attach-del", "✕");
            del.type = "button";
            del.title = `Hapus lampiran ${att.filename}`;
            del.setAttribute("aria-label", del.title);
            del.addEventListener("click", async () => {
                await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/attachments/${encodeURIComponent(att.id)}`,
                    { method: "DELETE" }).catch(() => {});
                this.pendingAttachments = this.pendingAttachments.filter((a) => a.id !== att.id);
                this.renderAttachTray();
            });
            chip.append(del);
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
}

attachUsage(MuseStudioApp);

document.addEventListener("DOMContentLoaded", () => {
    const app = new MuseStudioApp();
    window.museStudio = app;
    app.init();
});

if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
}
