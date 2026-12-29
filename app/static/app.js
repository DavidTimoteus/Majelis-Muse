// Majelis Muse Studio v6.0 — Pure muse.ai Living Workspace Client
// Strictly safe DOM construction via createElement, createElementNS, textContent.

import { MASCOT_CATALOG, createMascotSVG } from "/static/mascots.js";
import { renderMarkdownDOM } from "/static/markdown.js";
import { attachUsage } from "/static/usage.js";
import { attachViews } from "/static/views.js";
import { attachPalette } from "/static/palette.js";
import { attachOrgViews } from "/static/org.js";
import { attachMotion } from "/static/motion.js";
import { attachVoice } from "/static/voice.js";
import { attachMusePower } from "/static/muse_power.js";
import { attachDirectSessions } from "/static/sessions.js";
import { attachFilePreview, classifyAttachment, isSelectableGallery, formatFileSize } from "/static/preview.js";
import { attachRoles } from "/static/roles.js";
import { attachHandoff } from "/static/handoff.js";
import { attachSSE } from "/static/sse.js";
import { attachRoomsUI } from "/static/rooms_ui.js";
import { attachNetworkUI } from "/static/network_ui.js";
import { attachApprovalInbox } from "/static/approvals_inbox.js";
import { attachAgentsMatrix } from "/static/matrix.js";
import { attachSkillCenter } from "/static/skill_center.js";
import { attachAgentOps } from "/static/agent_ops.js";
import { attachChatDrop } from "/static/chat_drop.js";
import { attachDesktopWebview } from "/static/desktop_webview.js";
import { attachMuseNetwork } from "/static/muse_network_ui.js";
import { attachGeminiConnectors } from "/static/gemini_ui.js";
import { createIcon, setBtnIconLabel } from "/static/icons.js";

const AVATAR_VIDEO_PRIORITY = {
    light: {
        working: ["working", "making_something", "dark_working", "idle", "dark_idle"],
        making: ["making_something", "working", "dark_making_something", "idle", "dark_idle"],
        react: ["waking", "making_something", "working", "idle", "dark_idle"],
        call_idle: ["call_idle", "idle", "dark_idle"],
        idle: ["idle", "dark_idle", "waking"],
    },
    dark: {
        working: ["dark_working", "working", "dark_making_something", "making_something", "dark_idle", "idle"],
        making: ["dark_making_something", "making_something", "dark_working", "working", "dark_idle", "idle"],
        react: ["waking", "dark_making_something", "making_something", "dark_working", "dark_idle", "idle"],
        call_idle: ["call_idle", "dark_idle", "idle"],
        idle: ["dark_idle", "idle", "waking"],
    },
};

const MODE_LABELS = {
    majelis: "Majelis 3 Fase (Bergantian)",
    discuss: "Diskusi Bergantian 2×",
    relay: "Estafet Relay",
    all: "Giliran 1× Bergantian",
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
        this.replyTarget = null;
        this._openPickerEl = null;
        this.liveStates = {};      // account_id -> { state, snippet, round, total_rounds }
        this.selectedMascot = "cat";
        this.editingAccountId = null;
        this.loginSessionId = null;
        this.activeView = "chat";
        this.selectedAgentId = null;
        this.agentDetailTab = "profile";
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

    _formatApiError(detail, status) {
        if (typeof detail === "string" && detail.trim()) return detail;
        if (Array.isArray(detail) && detail.length) {
            return detail.map((d) => (d && typeof d === "object" ? (d.msg || JSON.stringify(d)) : String(d))).join("; ");
        }
        return `HTTP ${status}`;
    }

    async api(path, opts = {}) {
        const headers = { "X-Requested-With": "MajelisStudio", ...(opts.headers || {}) };
        if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
        const res = await fetch(path, { ...opts, headers });
        const data = await res.json().catch(() => ({}));
        if (res.status === 428 && path !== "/api/auth/setup") {
            this.openModal("setupModal");
            throw new Error(this._formatApiError(data.detail, res.status) || "Buat password studio dulu.");
        }
        if (res.status === 401 && path !== "/api/auth/login") {
            this.openModal("unlockModal");
            throw new Error(this._formatApiError(data.detail, res.status) || "Studio terkunci.");
        }
        if (!res.ok) throw new Error(this._formatApiError(data.detail, res.status));
        return data;
    }

    async init() {
        this.restoreTheme();
        this.initMotionLayer();
        this.renderWelcomeMascots();
        this.renderMascotPicker();
        this.bindEvents();
        this.initDirectSessionsUI?.();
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
        this.initApprovalInbox?.();
        this.initAgentsMatrix?.();
        this.api("/api/dev/info").then((d) => {
            const lbl = document.getElementById("pwaCacheLabel");
            if (lbl && d.sw_cache) lbl.textContent = d.sw_cache;
        }).catch(() => {});
        this.connectSSE();
    }

    _avatarStateKey(state) {
        if (state === "typing" || state === "thinking" || state === "working") return "working";
        if (state === "making_something") return "making";
        if (state === "waking" || state === "wave" || state === "react") return "react";
        return state === "call_idle" ? "call_idle" : "idle";
    }

    _pickAvatarVideoUrl(account, state = "idle") {
        const vids = account?.avatar_videos;
        if (!vids || typeof vids !== "object") return "";
        const pal = (document.documentElement.dataset.theme || "daylight") === "twilight" ? AVATAR_VIDEO_PRIORITY.dark : AVATAR_VIDEO_PRIORITY.light;
        const keys = pal[this._avatarStateKey(state)] || pal.idle;
        return keys.map((k) => vids[k]).find(Boolean) || "";
    }

    _swapAvatarVidSrc(el, url) {
        if (!url || el.tagName !== "VIDEO" || el.getAttribute("src") === url) return;
        el.src = url;
        el.play?.().catch(() => {});
    }

    _bindAvatarReaction(el, account, baseState) {
        if (!el || !account) return;
        el.addEventListener("click", (ev) => {
            if (!el.isConnected) return;
            ev.stopPropagation();
            el.classList.remove("is-reacting");
            void el.offsetWidth;
            el.classList.add("is-reacting");
            this._swapAvatarVidSrc(el, this._pickAvatarVideoUrl(account, "react"));
            clearTimeout(el._reactTimer);
            el._reactTimer = setTimeout(() => {
                el.classList.remove("is-reacting");
                if (el.isConnected) this._swapAvatarVidSrc(el, this._pickAvatarVideoUrl(account, baseState));
            }, 2600);
        });
    }

    _makeAvatarVideo(src, poster, size, alt, account = null, state = "idle", interactive = true) {
        const vid = document.createElement("video");
        vid.src = src;
        if (poster) vid.poster = poster;
        vid.className = "avatar-img avatar-video has-live-avatar";
        vid.width = size;
        vid.height = size;
        vid.muted = true;
        vid.loop = true;
        vid.autoplay = true;
        vid.playsInline = true;
        vid.preload = "metadata";
        vid.setAttribute("aria-label", alt);
        if (account?.id) vid.dataset.accountId = String(account.id);
        vid.dataset.avatarState = state;
        vid.dataset.avatarSize = String(size);
        vid.addEventListener("canplay", () => { vid.play?.().catch(() => {}); }, { once: true });
        vid.addEventListener("error", () => {
            if (poster) {
                const img = document.createElement("img");
                img.src = poster; img.alt = alt; img.className = "avatar-img avatar-alive"; img.width = size; img.height = size;
                vid.replaceWith(img);
            }
        });
        if (interactive && account) this._bindAvatarReaction(vid, account, state);
        return vid;
    }

    refreshAvatarThemes() {
        const vids = document.querySelectorAll("video.avatar-video[data-account-id]");
        for (const vid of vids) {
            const acct = (this.accounts || []).find((a) => a.id === vid.dataset.accountId);
            if (!acct) continue;
            const nextUrl = this._pickAvatarVideoUrl(acct, vid.dataset.avatarState || "idle");
            if (nextUrl && vid.getAttribute("src") !== nextUrl) {
                vid.src = nextUrl;
                vid.play?.().catch(() => {});
            }
        }
    }

    _makeAvatarImg(account, size, alt, videoUrl, state, opts, interactive) {
        const img = document.createElement("img");
        img.src = account.avatar_image;
        img.alt = alt;
        img.className = `avatar-img avatar-alive${videoUrl ? " has-live-avatar" : ""}`;
        img.width = size; img.height = size;
        const wantHover = opts.hoverAnimate !== undefined ? opts.hoverAnimate : true;
        if (videoUrl && wantHover) {
            img.addEventListener("mouseenter", () => {
                if (!img.isConnected) return;
                const v = this._makeAvatarVideo(videoUrl, account.avatar_image, size, alt, account, state, interactive);
                v.addEventListener("mouseleave", () => { if (v.isConnected) v.replaceWith(img); });
                img.replaceWith(v);
            });
        } else if (interactive) {
            this._bindAvatarReaction(img, account, state);
        }
        return img;
    }

    avatarNode(account, idx, size, opts = {}) {
        const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        const alt = account?.name || "avatar";
        const state = opts.state || "idle";
        const interactive = opts.interactive !== false && !reduced;
        const videoUrl = !reduced ? this._pickAvatarVideoUrl(account, state) : "";
        const wantsLive = opts.animated !== undefined ? opts.animated : size >= 28;
        if (videoUrl && wantsLive) {
            return this._makeAvatarVideo(videoUrl, account?.avatar_image || "", size, alt, account, state, interactive);
        }
        if (account?.avatar_image) {
            return this._makeAvatarImg(account, size, alt, videoUrl, state, opts, interactive);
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

    bindEvents() {
        document.getElementById("themeToggleBtn").addEventListener("click", () => this.toggleTheme());
        document.querySelectorAll("[data-view]").forEach((btn) => {
            btn.addEventListener("click", () => this.switchView(btn.dataset.view));
        });
        document.getElementById("openTalkRailBtn")?.addEventListener("click", () => this.openTalkModal?.());
        document.getElementById("roomTalkBtn")?.addEventListener("click", () => {
            const room = this.rooms.find((r) => r.id === this.currentRoomId);
            const first = room?.members?.[0] || null;
            this.openTalkModal?.(first);
        });
        document.getElementById("paletteBtn")?.addEventListener("click", () => this.openPalette());
        document.getElementById("mobilePaletteBtn")?.addEventListener("click", () => this.openPalette());
        document.getElementById("paletteInput")?.addEventListener("input", () => { this._paletteIndex = 0; this.renderPaletteList(); });
        document.getElementById("paletteInput")?.addEventListener("keydown", (e) => this.handlePaletteKey(e));
        document.getElementById("openAgentsBtn").addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); this.switchView("agents"); });
        document.getElementById("addAgentBtn")?.addEventListener("click", () => this.openAgentFormDrawer(null));
        document.getElementById("statusBtn").addEventListener("click", () => this.switchView("security"));
        document.getElementById("heroAddAgentBtn").addEventListener("click", () => this.openAgentFormDrawer(null));
        document.getElementById("closeAgentsBtn").addEventListener("click", () => this.closeDrawer());
        document.getElementById("refreshUsageBtn").addEventListener("click", () => this.loadUsage(false));
        document.getElementById("syncAllUsageBtn")?.addEventListener("click", () => this.loadUsage(true));
        document.getElementById("syncAllReferralsBtn")?.addEventListener("click", (e) => this.syncAllReferrals?.(e.currentTarget));
        document.getElementById("autoApproveAllOnBtn")?.addEventListener("click", () => this.setAllAutoApprove(true));
        document.getElementById("syncAllNamesBtn")?.addEventListener("click", async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true; btn.textContent = "Menyinkron…";
            try {
                const r = await this.api("/api/accounts/sync-names", { method: "POST" });
                this.toast(`Nama tersinkron: ${r.changed} diubah dari ${r.synced}/${r.total} VM.`);
                await Promise.all([this.loadAccounts(), this.loadRooms()]);
            } catch (err) { this.toast(err.message, true); } finally { btn.disabled = false; btn.textContent = "Sync Nama Muse"; }
        });
        document.getElementById("syncAllAvatarsBtn")?.addEventListener("click", async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true; btn.textContent = "Menyinkron…";
            try {
                const r = await this.api("/api/accounts/sync-avatars", { method: "POST" });
                this.toast(`Avatar & animasi Muse tersinkron: ${r.synced || 0} akun.`);
                await Promise.all([this.loadAccounts(), this.loadRooms()]);
            } catch (err) { this.toast(err.message, true); } finally { btn.disabled = false; btn.textContent = "Sync Avatar Muse"; }
        });
        document.getElementById("autoApproveAllOffBtn")?.addEventListener("click", () => this.setAllAutoApprove(false));
        document.getElementById("dashboardBtn").addEventListener("click", () => this.loadDashboard());
        document.getElementById("coordinationBtn")?.addEventListener("click", () => this.loadCoordination());
        document.getElementById("addProxyBtn").addEventListener("click", () => this.addProxy());
        document.getElementById("checkAllProxiesBtn")?.addEventListener("click", () => this.checkAllProxies());
        document.getElementById("leakTestBtn")?.addEventListener("click", () => this.runLeakTest());
        document.getElementById("pruneProxiesBtn")?.addEventListener("click", () => this.pruneDeadProxies());
        document.getElementById("importWgBtn")?.addEventListener("click", () => this.importWireGuard());
        document.getElementById("importXrayBtn")?.addEventListener("click", () => this.importXrayUri());
        document.getElementById("reloadWgBtn")?.addEventListener("click", () => this.reloadWireGuard());
        document.getElementById("installSingBoxBtn")?.addEventListener("click", () => this.installSingBox());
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
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
                e.preventDefault();
                const pm = document.getElementById("paletteModal");
                if (pm?.classList.contains("open")) this.closePalette();
                else this.openPalette();
                return;
            }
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
            for (const id of ["newRoomModal", "roomSettingsModal", "paletteModal", "approvalInboxModal"]) this.closeModal(id);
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

        document.getElementById("createInstantSlotBtn")?.addEventListener("click", () => this.createInstantAccountSlot());
        document.getElementById("saveCookieBtn").addEventListener("click", () => this.saveCookieAccount());
        document.getElementById("startLoginBtn").addEventListener("click", () => this.startMuseLogin());
        document.getElementById("completeLoginBtn").addEventListener("click", () => this.completeMuseLogin());
        document.getElementById("resendLoginBtn")?.addEventListener("click", () => this.resendMuseLoginCode());
        document.getElementById("eCode")?.addEventListener("keydown", (e) => {
            if (e.key === "Enter") { e.preventDefault(); this.completeMuseLogin(); }
        });
        document.getElementById("saveLockBtn").addEventListener("click", () => this.saveStudioLock());
        document.getElementById("setupBtn").addEventListener("click", () => this.setupStudioPassword());
        document.getElementById("setupPwConfirm").addEventListener("keydown", (e) => { if (e.key === "Enter") this.setupStudioPassword(); });
        document.getElementById("unlockBtn").addEventListener("click", () => this.unlockStudio());
        document.getElementById("unlockPwInput").addEventListener("keydown", (e) => { if (e.key === "Enter") this.unlockStudio(); });

        document.getElementById("rKind").addEventListener("change", () => {
            const isDirect = document.getElementById("rKind").value === "direct";
            document.getElementById("rModeWrap").hidden = isDirect;
            const pWrap = document.getElementById("rPresetsWrap");
            if (pWrap) pWrap.hidden = isDirect;
            this.updateNewRoomSynthesizerHint?.();
        });
        document.getElementById("rMode")?.addEventListener("change", () => this.updateNewRoomSynthesizerHint?.());
        document.getElementById("rMemberChecks")?.addEventListener("change", () => this.updateNewRoomSynthesizerHint?.());
        document.getElementById("editRoomMode")?.addEventListener("change", () => this.updateEditRoomSynthesizerHint?.());
        document.getElementById("editSynthesizer")?.addEventListener("change", () => this.updateEditRoomSynthesizerHint?.());
        document.getElementById("roomHandoffBtn")?.addEventListener("click", () => this.openHandoffModal?.());
        document.getElementById("hoSubmitBtn")?.addEventListener("click", () => this.submitHandoff?.());
        document.getElementById("createRoomBtn").addEventListener("click", () => this.createRoom());
        document.getElementById("saveRoomBtn").addEventListener("click", () => this.saveRoomSettings());
        document.getElementById("deleteRoomBtn").addEventListener("click", () => this.deleteRoom());
        document.getElementById("roomAutoMeshBtn")?.addEventListener("click", () => {
            this.closeAllPopovers();
            if (this.currentRoomId) this.autoMeshSelectedRoom?.(this.currentRoomId);
        });
        document.getElementById("deleteRoomTopBtn").addEventListener("click", () => { this.closeAllPopovers(); this.deleteRoom(); });
        document.getElementById("saveBriefBtn").addEventListener("click", () => this.saveBrief());
        document.getElementById("addTaskBtn").addEventListener("click", () => this.addTask());
        document.getElementById("saveSchedBtn").addEventListener("click", () => this.saveSchedule());

        const input = document.getElementById("composerInput");
        document.getElementById("composer").addEventListener("submit", (e) => { e.preventDefault(); this.sendMessage(); });
        input.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.sendMessage(); }
            else if (e.key === "Escape" && this.replyTarget) { this.clearReplyTarget(); }
        });
        input.addEventListener("focus", () => this.maybeWarmActiveGroupRoom());
        input.addEventListener("input", () => {
            input.style.height = "auto";
            input.style.height = Math.min(input.scrollHeight, 140) + "px";
            this.updateMentionMenu();
            this.maybeWarmActiveGroupRoom();
        });
        input.addEventListener("paste", async (e) => {
            const files = [];
            for (const item of Array.from(e.clipboardData?.items || [])) {
                if (item.kind === "file") { const f = item.getAsFile(); if (f) files.push(f); }
            }
            if (files.length) await this.uploadFilesBatch(files);
        });
        document.getElementById("attachBtn").addEventListener("click", () => document.getElementById("fileInput").click());
        document.getElementById("fileInput").addEventListener("change", async (e) => {
            const files = Array.from(e.target.files || []);
            e.target.value = "";
            if (files.length) await this.uploadFilesBatch(files);
        });
        this.initChatDropUI?.();
        document.getElementById("stopBtn").addEventListener("click", () => this.stopRoom());
        document.getElementById("modeSelect")?.addEventListener("change", (e) => this.setQuickMode(e.target.value));
        document.getElementById("quickExecSelect")?.addEventListener("change", (e) => {
            const aid = e.target.value;
            e.target.value = "";
            if (aid) this.forceExecuteRoom(aid);
        });
        document.getElementById("quickSummaryBtn")?.addEventListener("click", () => this.requestRoomSummary());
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
        const map = { agen: "agents", kuota: "quota", org: "org", jaringan: "network", keamanan: "security", semua: "agents" };
        this.switchView(map[tab] || "agents");
    }

    openAgentFormDrawer(acct = null) {
        this._lastFocus = document.activeElement;
        const st = document.getElementById("drawerStatus");
        if (st) st.textContent = "";
        if (!acct) {
            this.resetAgentForm();
            this.activateDrawerTab("tabInstant");
        }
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
        if (this.activeView === "agents") this.renderAgentsView();
        if (this.activeView === "quota") this.renderReferralOverview();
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
            const sleeping = a.enabled === 0;
            const btn = this.el("button", `mini-agent${sleeping ? " is-sleeping" : ""}`);
            btn.type = "button";
            btn.setAttribute("aria-label", `Buka meja 1-on-1 dengan ${a.name}${sleeping ? " (Tidur)" : ""}`);
            btn.append(this.avatarNode(a, idx, 28));
            const meta = this.el("div", "mini-agent-meta");
            meta.append(this.el("strong", "", a.name), this.el("small", "", sleeping ? "Tidur · Hemat RAM" : (a.desk_role || "Agen Muse")));
            const u = this.usageById?.[a.id];
            if (u) meta.append(this.buildMiniQuotaEl(u));
            const dot = this.el("span", `status-dot${!sleeping && a.status === "online" ? " online" : ""}`);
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
            const shortLeft = q.additional_left_short || q.additional_left || "";
            const left = shortLeft ? ` · ${shortLeft}` : "";
            wrap.append(track, this.el("span", "mini-quota-text mono", `Kuota ${pct}%${left}`));
            return wrap;
        }
        wrap.append(this.el("span", "mini-quota-text mono", `Hari ini ≈${this.fmtTokens(u.today?.est_tokens || 0)}`));
        return wrap;
    }

    startEditAccount(acct) {
        this.openAgentFormDrawer(acct);
        this.editingAccountId = acct.id;
        this.selectedMascot = acct.avatar_style || "cat";
        this.renderMascotPicker();
        this.activateDrawerTab("tabCookie");
        document.getElementById("agentFormHeading").textContent = `Edit Agen: ${acct.name}`;
        document.getElementById("cancelEditAgentBtn").hidden = false;
        document.getElementById("cName").value = acct.name || "";
        const cEmail = document.getElementById("cEmail");
        if (cEmail) cEmail.value = acct.linked_email || "";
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
        const cEmail = document.getElementById("cEmail");
        if (cEmail) cEmail.value = "";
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
        if (el) {
            el.textContent = text;
            el.className = isError ? "error-line" : "status-mini";
        }
        const drawer = document.getElementById("agentsDrawer");
        if ((!drawer || drawer.hidden) && typeof this.toast === "function") {
            this.toast(text, isError);
        }
    }

    async saveCookieAccount() {
        try {
            const payload = {
                id: this.editingAccountId || null,
                name: document.getElementById("cName").value.trim(),
                linked_email: document.getElementById("cEmail")?.value.trim() ?? "",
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

    async createInstantAccountSlot() {
        const btn = document.getElementById("createInstantSlotBtn");
        if (btn) { btn.disabled = true; btn.textContent = "Membuat slot…"; }
        const emailVal = (document.getElementById("iEmail")?.value || "").trim();
        try {
            const r = await this.api("/api/accounts/slot", {
                method: "POST",
                body: JSON.stringify({
                    name: (document.getElementById("iName")?.value || "").trim(),
                    linked_email: emailVal,
                    desk_role: (document.getElementById("iDeskRole")?.value || "").trim() || "Agen Muse",
                    avatar_style: this.selectedMascot,
                    proxy_url: (document.getElementById("iProxy")?.value || "").trim(),
                }),
            });
            ["iName", "iEmail", "iDeskRole", "iProxy"].forEach((id) => {
                const el = document.getElementById(id);
                if (el) el.value = "";
            });
            await Promise.all([this.loadAccounts(), this.loadRooms()]);
            if (window.majelisDesktop?.isDesktop) {
                localStorage.setItem("majelis.nativeMode", "1");
                this.closeDrawer();
                this.switchView?.("chat");
                await this.selectRoom(r.room_id);
                this.toast?.(`Slot ${r.name} siap — silakan login di layar muse.ai!`);
            } else {
                const eEmail = document.getElementById("eEmail");
                const eName = document.getElementById("eName");
                if (eEmail && emailVal) eEmail.value = emailVal;
                if (eName) eName.value = r.name;
                this.api("/api/desktop/launch", { method: "POST" }).catch(() => {});
                this.closeDrawer();
                this.switchView?.("chat");
                await this.selectRoom(r.room_id);
                this.toast?.(`Slot ${r.name} dibuat — jendela Desktop dibuka untuk login langsung.`);
            }
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = "Buat Slot & Buka Login muse.ai"; }
        }
    }

    async resendMuseLoginCode() {
        if (!this.loginSessionId) return;
        const btn = document.getElementById("resendLoginBtn");
        if (btn) btn.disabled = true;
        try {
            const r = await this.api("/api/muse/login/resend", {
                method: "POST",
                body: JSON.stringify({ session_id: this.loginSessionId }),
            });
            const codeIn = document.getElementById("eCode");
            if (codeIn) { codeIn.value = ""; codeIn.focus(); }
            this.setDrawerStatus(r.message || "Kode baru dikirim ke email.");
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    async startMuseLogin() {
        const btn = document.getElementById("startLoginBtn");
        if (btn?.disabled) return;
        if (btn) { btn.disabled = true; btn.textContent = "Mengirim…"; }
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
            document.getElementById("eCode")?.focus();
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = "Kirim Kode"; }
        }
    }

    async completeMuseLogin() {
        const btn = document.getElementById("completeLoginBtn");
        if (btn?.disabled) return;
        if (btn) { btn.disabled = true; btn.textContent = "Memverifikasi…"; }
        this.setDrawerStatus("Memverifikasi kode dengan muse.ai…");
        try {
            const r = await this.api("/api/muse/login/complete", {
                method: "POST",
                body: JSON.stringify({
                    session_id: this.loginSessionId,
                    code: document.getElementById("eCode").value.trim(),
                    name: document.getElementById("eName").value.trim(),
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
            await Promise.all([this.loadAccounts(), this.loadRooms()]);
        } catch (err) {
            this.setDrawerStatus(`Gagal: ${err.message}`, true);
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = "Selesaikan"; }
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

    _geminiDutyShort(m) {
        if ((m?.kind || "muse") !== "gemini") return "";
        const d = m.agent_duty || "advisor_reviewer";
        if (d === "advisor") return "Pemberi Saran";
        if (d === "reviewer") return "Penilai QC";
        return "Saran & QC";
    }

    _syncRoomHeaderControls(room) {
        const isDirectMuse = room.kind === "direct" && (room.members?.[0]?.kind || "muse") === "muse";
        const strip = document.querySelector(".studio-floor.member-strip");
        if (strip) strip.hidden = room.kind === "direct";
        const hoBtn = document.getElementById("roomHandoffBtn");
        if (hoBtn) hoBtn.hidden = !isDirectMuse;
        const talkBtn = document.getElementById("roomTalkBtn");
        if (talkBtn) talkBtn.hidden = room.kind === "direct" && !isDirectMuse;
        const meshBtn = document.getElementById("roomAutoMeshBtn");
        if (meshBtn) meshBtn.hidden = room.kind !== "group";
    }

    renderRoomHeader() {
        const room = this.currentRoom();
        if (!room) return;
        document.getElementById("roomTitle").textContent = room.name;
        const firstMember = room.members?.[0];
        const directDuty = this._geminiDutyShort(firstMember);
        document.getElementById("roomMeta").textContent = room.kind === "direct"
            ? (directDuty ? `1-on-1 · ${directDuty}` : "1-on-1")
            : `${room.members.length} agen · ${MODE_LABELS[room.auto_mode] || room.auto_mode}`;
        this._syncRoomHeaderControls(room);
        const bar = document.getElementById("modeBar");
        bar.hidden = room.kind !== "group";
        const modeSel = document.getElementById("modeSelect");
        if (modeSel) modeSel.value = room.auto_mode || "discuss";
        const execSel = document.getElementById("quickExecSelect");
        if (execSel) {
            execSel.replaceChildren();
            const ph = document.createElement("option");
            ph.value = "";
            ph.textContent = "Tunjuk Eksekutor…";
            execSel.append(ph);
            for (const m of (room.members || []).filter((x) => (x.kind || "muse") === "muse")) {
                const o = document.createElement("option");
                o.value = m.id;
                o.textContent = `Eksekutor: ${m.name}`;
                execSel.append(o);
            }
        }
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

    _floorChipState(acct, live, isWorking, isSleeping, isErr) {
        if (isWorking) {
            const typing = live?.state === "typing";
            return { mood: typing ? "typing" : "thinking", stateText: typing ? "Mengetik…" : "Bekerja…", cls: "member-chip is-active" };
        }
        if (isSleeping) return { mood: "idle", stateText: "Tidur", cls: "member-chip is-sleeping" };
        if (isErr) return { mood: "error", stateText: "Kendala", cls: "member-chip is-error" };
        return { mood: "idle", stateText: "Siap", cls: acct.status === "online" ? "member-chip is-online" : "member-chip" };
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
        const streamingIds = new Set(
            this.messages.filter((msg) => msg.status === "streaming").map((msg) => msg.sender_id),
        );
        room.members.forEach((m, idx) => {
            const acct = this.accounts.find((a) => a.id === m.id) || m;
            const live = this.liveStates[m.id];
            const isStreaming = streamingIds.has(m.id);
            const isWorking = isStreaming || (live && (live.state === "thinking" || live.state === "typing"));
            const isSleeping = acct.enabled === 0;
            const isErr = !isWorking && !isSleeping && ((live && live.state === "error") || acct.status === "error");
            const { mood, stateText, cls } = this._floorChipState(acct, live, isWorking, isSleeping, isErr);
            const chip = this.el("button", cls);
            chip.type = "button";
            const errHint = isErr && acct.last_error ? ` · ${acct.last_error}` : "";
            const roleNote = m.room_role ? `${m.desk_role} · khusus ruang` : (m.desk_role || "Agen Muse");
            chip.title = `Klik untuk @${m.name} (${roleNote})${errHint}`;
            const chipRole = m.room_role || this._geminiDutyShort(acct);
            chip.append(
                this.avatarNode(acct, idx, 22, { state: mood, animated: Boolean(isWorking), hoverAnimate: true }),
                this.el("span", "", m.name),
                ...(chipRole ? [this.el("span", "member-chip-role", chipRole)] : []),
                ...(isWorking ? [this.el("span", "member-work-dot")] : []),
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

    maybeWarmActiveGroupRoom() {
        const room = this.currentRoom();
        if (!room || room.kind !== "group") return;
        this._lastWarmAtByRoom = this._lastWarmAtByRoom || {};
        const now = Date.now();
        if ((now - (this._lastWarmAtByRoom[room.id] || 0)) < 45_000) return;
        this._lastWarmAtByRoom[room.id] = now;
        this.api(`/api/rooms/${encodeURIComponent(room.id)}/warm`, { method: "POST" }).catch(() => {});
    }

    async forceExecuteRoom(accountId) {
        if (!this.currentRoomId || !accountId) return;
        try {
            await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/force-execute`, {
                method: "POST",
                body: JSON.stringify({ account_id: accountId }),
            });
            this.toast?.("Eksekutor tunggal ditunjuk — mulai eksekusi & QC.");
        } catch (e) {
            this.toast?.(e.message, true);
        }
    }

    async requestRoomSummary() {
        if (!this.currentRoomId) return;
        try {
            await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/summarize`, { method: "POST" });
            this.toast?.("Meminta rangkuman keputusan diskusi…");
        } catch (e) {
            this.toast?.(e.message, true);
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

    _buildSharedFileRow(f, imgItems) {
        const kind = classifyAttachment(f);
        const row = this.el("div", "shared-file-row");
        const btn = this.el("button", "file-row shared-file-btn");
        btn.type = "button";
        const sz = formatFileSize(f.size_bytes);
        const badge = kind === "markdown" ? "MD" : kind.slice(0, 3).toUpperCase();
        btn.append(
            this.el("span", `msg-file-badge is-${kind} mono`, badge),
            this.el("span", "shared-file-name", f.filename),
            ...(sz ? [this.el("small", "muted mono", sz)] : []),
        );
        btn.addEventListener("click", () => {
            this.openFilePreview(f, null, kind === "image" ? imgItems : null, kind === "image" ? imgItems.indexOf(f) : 0);
        });
        const dl = this.el("a", "icon-btn sm shared-file-dl");
        dl.href = `${f.url}${f.url.includes("?") ? "&" : "?"}download=1`;
        dl.download = f.filename || "file";
        dl.title = `Unduh ${f.filename}`;
        dl.setAttribute("aria-label", dl.title);
        dl.append(createIcon("download", 13));
        row.append(btn, dl);
        return row;
    }

    async loadSharedFiles() {
        const holder = document.getElementById("sharedFiles");
        const data = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/attachments`);
        holder.replaceChildren();
        if (!data.attachments.length) {
            holder.append(this.el("p", "muted", "Belum ada lampiran di ruang ini."));
            return;
        }
        const imgItems = data.attachments.filter((a) => classifyAttachment(a) === "image");
        for (const f of data.attachments) holder.append(this._buildSharedFileRow(f, imgItems));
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

    buildReplyBtn(m) {
        const btn = this.el("button", "msg-act-btn");
        btn.type = "button";
        btn.title = "Balas pesan ini";
        btn.setAttribute("aria-label", "Balas pesan ini");
        setBtnIconLabel(btn, "reply", "", 13);
        btn.addEventListener("click", () => this.setReplyTarget(m));
        return btn;
    }

    buildReactBtn(m) {
        const btn = this.el("button", "msg-act-btn");
        btn.type = "button";
        btn.title = "Beri reaksi emoticon";
        btn.setAttribute("aria-label", "Beri reaksi emoticon");
        setBtnIconLabel(btn, "smile", "", 13);
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            this.openEmojiPicker(m, btn);
        });
        return btn;
    }

    buildMessageActions(m, isUser) {
        const actions = this.el("div", "msg-actions");
        const isVmOnly = m.source === "vm" || (typeof m.id === "string" && m.id.startsWith("vm-"));
        if (m.status !== "streaming") {
            actions.append(this.buildReplyBtn(m));
            if (!isVmOnly) actions.append(this.buildReactBtn(m));
        }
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
        if (!isUser && !isVmOnly && m.content && m.status !== "streaming") {
            if (m.sender_id && typeof this.playMuseVoice === "function") {
                const speakBtn = this.el("button", "msg-act-btn");
                speakBtn.type = "button";
                speakBtn.title = "Putar dengan suara asli Muse";
                speakBtn.setAttribute("aria-label", "Putar dengan suara asli Muse");
                setBtnIconLabel(speakBtn, "volume", "", 13);
                speakBtn.addEventListener("click", () => this.playMuseVoice(m.sender_id, m.content, speakBtn));
                actions.append(speakBtn);
            }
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

    _bindImgSelBar(bar, imgs, selected, msg, syncBar) {
        const isBot = Boolean(msg && msg.sender_kind !== "user" && msg.sender_id);
        const barInfo = this.el("small", "muted mono", "");
        const sendPickBtn = this.el("button", "btn primary sm", "Kirim Pilihan");
        sendPickBtn.type = "button";
        const avatarBtn = this.el("button", "btn soft sm", "Jadikan Avatar");
        avatarBtn.type = "button";
        const clearBtn = this.el("button", "btn soft sm", "Batal");
        clearBtn.type = "button";
        bar.append(barInfo, sendPickBtn, ...(isBot ? [avatarBtn] : []), clearBtn);
        sendPickBtn.addEventListener("click", async () => {
            const picks = [];
            imgs.forEach((im, i) => { if (selected.has(i)) picks.push(`#${i + 1} (${im.filename || "gambar"})`); });
            if (!picks.length || !this.currentRoomId) return;
            const text = picks.length === 1
                ? `Saya pilih gambar ${picks[0]} yang tadi kamu kirim.`
                : `Saya pilih gambar ${picks.join(", ")} yang tadi kamu kirim.`;
            selected.clear();
            syncBar();
            await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages`, {
                method: "POST", body: JSON.stringify({ text, attachments: [] }),
            });
            this.toast?.("Pilihan gambar dikirim ke ruang chat.");
        });
        avatarBtn.addEventListener("click", async () => {
            const att = imgs[[...selected][0]];
            if (!att || !isBot) return;
            await this.setAvatarFromMedia(msg.sender_id, att, msg.sender_name);
            selected.clear();
            syncBar();
        });
        clearBtn.addEventListener("click", () => { selected.clear(); syncBar(); });
        return { barInfo, avatarBtn };
    }

    _isSelectableGallery(imgs, msg) {
        return isSelectableGallery(imgs, msg);
    }

    _attachSelectableControls(tile, pickBtn, imgs, idx, selected, msg, syncBar) {
        pickBtn.addEventListener("click", () => {
            if (selected.has(idx)) selected.delete(idx);
            else selected.add(idx);
            syncBar();
        });
        const badge = this.el("span", "msg-att-badge mono", String(idx + 1));
        const zoomBtn = this.el("button", "icon-btn msg-att-zoom");
        zoomBtn.type = "button";
        zoomBtn.title = "Perbesar gambar";
        zoomBtn.setAttribute("aria-label", "Perbesar gambar");
        zoomBtn.append(createIcon("maximize", 13));
        zoomBtn.addEventListener("click", (e) => { e.stopPropagation(); this.openImageLightbox(imgs, idx, msg, true); });
        tile.append(pickBtn, badge, zoomBtn);
    }

    _buildImgTile(att, imgs, idx, selected, msg, syncBar, selectable) {
        const tile = this.el("div", `msg-att-tile${selectable && selected.has(idx) ? " is-selected" : ""}`);
        tile.dataset.idx = String(idx);
        const pickBtn = this.el("button", "msg-att-img-link");
        pickBtn.type = "button";
        const label = selectable ? `Pilih gambar #${idx + 1}` : `Lihat gambar: ${att.filename || "Muse"}`;
        pickBtn.title = label;
        pickBtn.setAttribute("aria-label", label);
        const img = document.createElement("img");
        img.src = att.url; img.alt = att.filename || "Gambar dari Muse"; img.loading = "lazy";
        pickBtn.append(img);
        if (!selectable) {
            pickBtn.style.cursor = "zoom-in";
            pickBtn.addEventListener("click", () => this.openImageLightbox(imgs, idx, msg, false));
            tile.append(pickBtn);
            return tile;
        }
        this._attachSelectableControls(tile, pickBtn, imgs, idx, selected, msg, syncBar);
        return tile;
    }

    _syncImgSelBar(atts, bar, imgs, selected, isBot, selectable, refs) {
        const picked = imgs.filter((_, i) => selected.has(i));
        bar.hidden = !selectable || picked.length === 0;
        if (refs) {
            refs.barInfo.textContent = `${picked.length} dipilih`;
            refs.avatarBtn.hidden = !(isBot && picked.length === 1);
        }
        atts.querySelectorAll(".msg-att-tile").forEach((tile) => {
            tile.classList.toggle("is-selected", selected.has(Number(tile.dataset.idx)));
        });
    }

    buildMessageAttachments(attachments, msg = null) {
        const imgs = attachments.filter((a) => classifyAttachment(a) === "image");
        const selectable = this._isSelectableGallery(imgs, msg);
        const wrap = this.el("div", "msg-atts-wrap");
        const atts = this.el("div", `msg-atts${imgs.length >= 2 ? " msg-atts-grid" : ""}`);
        const isBot = Boolean(msg && msg.sender_kind !== "user" && msg.sender_id);
        const selKey = msg ? String(msg.id) : "";
        if (!this._selectedImgs) this._selectedImgs = {};
        if (!this._selectedImgs[selKey]) this._selectedImgs[selKey] = new Set();
        const selected = this._selectedImgs[selKey];

        const bar = this.el("div", "img-sel-bar");
        bar.hidden = true;
        let refs = null;
        const syncBar = () => this._syncImgSelBar(atts, bar, imgs, selected, isBot, selectable, refs);
        if (selectable) refs = this._bindImgSelBar(bar, imgs, selected, msg, syncBar);

        for (const att of attachments) {
            const kind = classifyAttachment(att);
            if (kind === "image") {
                atts.append(this._buildImgTile(att, imgs, imgs.indexOf(att), selected, msg, syncBar, selectable));
            } else if (kind === "video") {
                atts.append(this.buildVideoTile(att));
            } else {
                atts.append(this.buildFileCard(att, msg));
            }
        }
        wrap.append(atts);
        if (selectable) wrap.append(bar);
        if (selectable && selected.size) syncBar();
        return wrap;
    }

    async setAvatarFromMedia(accountId, att, name = "agen") {
        try {
            await this.api(`/api/accounts/${encodeURIComponent(accountId)}/avatar/from-media/${encodeURIComponent(att.id)}`, {
                method: "POST",
            });
            await this.loadAccounts();
            this.toast?.(`Avatar ${name} berhasil diperbarui!`);
        } catch (e) {
            this.toast?.(`Gagal mengganti avatar: ${e.message}`, true);
        }
    }

    openImageLightbox(items, startIdx = 0, msg = null, selectable = false) {
        const modal = document.getElementById("imgLightbox");
        if (!modal || !items?.length) return;
        this._lbItems = items;
        this._lbMsg = msg;
        this._lbSelectable = Boolean(selectable);
        this._lbIndex = Math.max(0, Math.min(items.length - 1, startIdx));
        if (!this._lbBound) {
            this._lbBound = true;
            document.getElementById("lbCloseBtn")?.addEventListener("click", () => this.closeImageLightbox());
            document.getElementById("lbPrevBtn")?.addEventListener("click", () => this.stepImageLightbox(-1));
            document.getElementById("lbNextBtn")?.addEventListener("click", () => this.stepImageLightbox(1));
            document.getElementById("lbPickBtn")?.addEventListener("click", async () => {
                const item = this._lbItems?.[this._lbIndex];
                if (!item || !this.currentRoomId) return;
                const text = `Saya pilih gambar #${this._lbIndex + 1} (${item.filename || "gambar"}) yang tadi kamu kirim.`;
                await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages`, {
                    method: "POST", body: JSON.stringify({ text, attachments: [] }),
                });
                this.closeImageLightbox();
                this.toast?.(`Pilihan gambar #${this._lbIndex + 1} dikirim ke ruang chat.`);
            });
            document.getElementById("lbAvatarBtn")?.addEventListener("click", async () => {
                const item = this._lbItems?.[this._lbIndex];
                const m = this._lbMsg;
                if (!item || !m?.sender_id) return;
                await this.setAvatarFromMedia(m.sender_id, item, m.sender_name);
                this.closeImageLightbox();
            });
            modal.addEventListener("click", (e) => { if (e.target === modal) this.closeImageLightbox(); });
            document.addEventListener("keydown", (e) => {
                if (!modal.classList.contains("open")) return;
                if (e.key === "Escape") this.closeImageLightbox();
                else if (e.key === "ArrowLeft") this.stepImageLightbox(-1);
                else if (e.key === "ArrowRight") this.stepImageLightbox(1);
            });
        }
        this.renderImageLightbox();
        modal.classList.add("open");
    }

    stepImageLightbox(delta) {
        if (!this._lbItems?.length) return;
        this._lbIndex = (this._lbIndex + delta + this._lbItems.length) % this._lbItems.length;
        this.renderImageLightbox();
    }

    renderImageLightbox() {
        const item = this._lbItems?.[this._lbIndex];
        if (!item) return;
        const img = document.getElementById("lbImage");
        const title = document.getElementById("lbCaption");
        const dl = document.getElementById("lbDownloadLink");
        const prev = document.getElementById("lbPrevBtn");
        const next = document.getElementById("lbNextBtn");
        const avBtn = document.getElementById("lbAvatarBtn");
        const pickBtn = document.getElementById("lbPickBtn");
        if (img) { img.src = item.url; img.alt = item.filename || "Gambar Muse"; }
        if (title) title.textContent = `${this._lbIndex + 1} / ${this._lbItems.length} · ${item.filename || "Gambar"}`;
        if (dl) {
            dl.href = `${item.url}${item.url.includes("?") ? "&" : "?"}download=1`;
            dl.download = item.filename || "muse-image";
        }
        if (pickBtn) pickBtn.hidden = !(this._lbSelectable || (this._lbMsg && this._lbMsg.sender_kind !== "user"));
        if (avBtn) avBtn.hidden = !(this._lbMsg && this._lbMsg.sender_kind !== "user" && this._lbMsg.sender_id);
        const multi = this._lbItems.length > 1;
        if (prev) prev.hidden = !multi;
        if (next) next.hidden = !multi;
    }

    closeImageLightbox() {
        const modal = document.getElementById("imgLightbox");
        if (modal) modal.classList.remove("open");
    }

    setReplyTarget(msg) {
        this.replyTarget = msg || null;
        this.renderReplyTray();
        if (msg) document.getElementById("composerInput")?.focus();
    }

    clearReplyTarget() {
        this.replyTarget = null;
        this.renderReplyTray();
    }

    renderReplyTray() {
        const tray = document.getElementById("replyTray");
        if (!tray) return;
        tray.replaceChildren();
        const t = this.replyTarget;
        if (!t) { tray.hidden = true; return; }
        tray.hidden = false;
        const icon = createIcon("reply", 14, "reply-tray-icon");
        const meta = this.el("div", "reply-tray-meta");
        const author = this.el("strong", "", `Membalas ${t.sender_name || "Pesan"}`);
        const raw = String(t.content || "").trim();
        const snippetText = raw ? (raw.length > 110 ? `${raw.slice(0, 107)}…` : raw) : "(lampiran media)";
        const snippet = this.el("span", "muted reply-tray-snippet", snippetText);
        meta.append(author, snippet);
        const closeBtn = this.el("button", "icon-btn sm reply-tray-close");
        closeBtn.type = "button";
        closeBtn.title = "Batal membalas";
        closeBtn.setAttribute("aria-label", "Batal membalas");
        closeBtn.append(createIcon("x", 13));
        closeBtn.addEventListener("click", () => this.clearReplyTarget());
        tray.append(icon, meta, closeBtn);
    }

    jumpToMessage(msgId) {
        const target = document.querySelector(`[data-msg-id="${msgId}"]`);
        if (!target) { this.toast?.("Pesan asal tidak ada di tampilan saat ini."); return; }
        target.scrollIntoView({ behavior: "smooth", block: "center" });
        target.classList.remove("is-jump-highlight");
        void target.offsetWidth;
        target.classList.add("is-jump-highlight");
        setTimeout(() => target.classList.remove("is-jump-highlight"), 1500);
    }

    buildReplyQuote(m) {
        const rp = m.reply_preview;
        if (!rp) return null;
        const btn = this.el("button", "msg-reply-quote");
        btn.type = "button";
        btn.title = "Lompat ke pesan yang dibalas";
        const icon = createIcon("reply", 12);
        const who = this.el("span", "msg-reply-author", rp.sender_name || "Pesan");
        const text = (rp.content || "").trim() || (rp.has_attachments ? "(lampiran media)" : "(pesan kosong)");
        const snippet = this.el("span", "msg-reply-snippet", text);
        btn.append(icon, who, snippet);
        btn.addEventListener("click", () => this.jumpToMessage(rp.id));
        return btn;
    }

    async toggleReaction(msgId, emoji) {
        if (!this.currentRoomId || !emoji) return;
        try {
            const notifyAgent = localStorage.getItem("majelis.reactNotify") !== "0";
            const res = await this.api(
                `/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages/${msgId}/reactions`,
                { method: "POST", body: JSON.stringify({ emoji, notify_agent: notifyAgent }) },
            );
            if (res.message) this.upsertMessage(res.message, false);
            if (res.notified_agent) this.toast?.(`Reaksi ${emoji} dikirim ke agen…`);
        } catch (e) {
            this.toast?.(`Gagal memberi reaksi: ${e.message}`, true);
        }
    }

    closeEmojiPicker() {
        if (this._openPickerEl) {
            this._openPickerEl.remove();
            this._openPickerEl = null;
        }
        if (this._pickerDismissFn) {
            document.removeEventListener("click", this._pickerDismissFn);
            this._pickerDismissFn = null;
        }
    }

    _buildEmojiPickerPop(msg, quick) {
        const pop = this.el("div", "emoji-picker-pop");
        pop.dataset.msgId = String(msg.id);
        pop.setAttribute("role", "dialog");
        pop.setAttribute("aria-label", "Pilih emoticon reaksi");
        const grid = this.el("div", "emoji-quick-grid");
        for (const em of quick) {
            const b = this.el("button", "emoji-pick-btn", em);
            b.type = "button";
            b.setAttribute("aria-label", `Reaksi ${em}`);
            b.addEventListener("click", (e) => {
                e.stopPropagation();
                this.closeEmojiPicker();
                this.toggleReaction(msg.id, em);
            });
            grid.append(b);
        }
        const customRow = this.el("form", "emoji-custom-row");
        const customInput = document.createElement("input");
        customInput.type = "text";
        customInput.maxLength = 12;
        customInput.placeholder = "Emoticon lain…";
        customInput.className = "emoji-custom-input";
        const send = this.el("button", "btn soft sm", "Pilih");
        send.type = "submit";
        customRow.append(customInput, send);
        customRow.addEventListener("submit", (e) => {
            e.preventDefault();
            e.stopPropagation();
            const val = customInput.value.trim();
            if (!val) return;
            this.closeEmojiPicker();
            this.toggleReaction(msg.id, val);
        });
        const notifyRow = this.el("label", "emoji-notify-row");
        const notifyCb = document.createElement("input");
        notifyCb.type = "checkbox";
        notifyCb.checked = localStorage.getItem("majelis.reactNotify") !== "0";
        notifyCb.addEventListener("change", () => localStorage.setItem("majelis.reactNotify", notifyCb.checked ? "1" : "0"));
        notifyRow.append(notifyCb, this.el("span", "", "Beri tahu agen (respon reaksi)"));
        pop.append(grid, customRow, notifyRow);
        pop.addEventListener("click", (e) => e.stopPropagation());
        return pop;
    }

    _positionFloatingPop(pop, anchorBtn) {
        const rect = anchorBtn.getBoundingClientRect();
        const pw = pop.offsetWidth || 260;
        const ph = pop.offsetHeight || 110;
        const left = Math.max(8, Math.min(window.innerWidth - pw - 8, rect.left - pw / 2 + rect.width / 2));
        const top = rect.bottom + ph + 8 < window.innerHeight ? rect.bottom + 6 : Math.max(8, rect.top - ph - 6);
        pop.style.left = `${left}px`;
        pop.style.top = `${top}px`;
    }

    openEmojiPicker(msg, anchorBtn) {
        if (this._openPickerEl && this._openPickerEl.dataset.msgId === String(msg.id)) {
            this.closeEmojiPicker();
            return;
        }
        this.closeEmojiPicker();
        const quick = ["👍", "❤️", "😂", "🔥", "👏", "😮", "😢", "🙏", "🎉", "🤔"];
        const pop = this._buildEmojiPickerPop(msg, quick);
        document.body.append(pop);
        this._positionFloatingPop(pop, anchorBtn);
        this._openPickerEl = pop;
        this._pickerDismissFn = () => this.closeEmojiPicker();
        setTimeout(() => document.addEventListener("click", this._pickerDismissFn), 0);
    }

    buildMessageReactions(m) {
        const map = m.reactions && typeof m.reactions === "object" ? m.reactions : {};
        const entries = Object.entries(map).filter(([, actors]) => Array.isArray(actors) && actors.length > 0);
        if (!entries.length) return null;
        const row = this.el("div", "msg-reactions");
        for (const [emoji, actors] of entries) {
            const mine = actors.includes("user");
            const pill = this.el("button", `reaction-pill${mine ? " is-active" : ""}`);
            pill.type = "button";
            const who = actors.map((a) => (a === "user" ? "Kamu" : a)).join(", ");
            pill.title = `${emoji} oleh ${who} — klik untuk ${mine ? "hapus" : "tambah"}`;
            pill.append(this.el("span", "reaction-emoji", emoji), this.el("span", "reaction-count mono", String(actors.length)));
            pill.addEventListener("click", () => this.toggleReaction(m.id, emoji));
            row.append(pill);
        }
        const addBtn = this.el("button", "reaction-pill reaction-add-btn");
        addBtn.type = "button";
        addBtn.title = "Tambah reaksi emoticon";
        addBtn.setAttribute("aria-label", "Tambah reaksi emoticon");
        addBtn.append(createIcon("smile", 12));
        addBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            this.openEmojiPicker(m, addBtn);
        });
        row.append(addBtn);
        return row;
    }

    _buildSysPromptNode(content) {
        const labels = {
            "[MAJELIS-QUOTA]": "Cek kuota langganan Muse",
            "[MAJELIS-REFERRAL]": "Cek kode referral akun",
            "[MAJELIS-AVATAR]": "Permintaan ganti avatar agen",
        };
        const marker = Object.keys(labels).find((k) => content.trim().startsWith(k));
        if (!marker) return null;
        const wrap = this.el("div", "sys-prompt-chip");
        const row = this.el("div", "row-between");
        row.append(this.el("span", "sys-prompt-label", labels[marker]));
        const raw = this.el("pre", "sys-prompt-raw mono", content);
        raw.hidden = true;
        const toggle = this.el("button", "msg-act-btn", "Detail");
        toggle.type = "button";
        toggle.addEventListener("click", () => {
            raw.hidden = !raw.hidden;
            toggle.textContent = raw.hidden ? "Detail" : "Tutup";
        });
        row.append(toggle);
        wrap.append(row, raw);
        return wrap;
    }

    _buildActivityTimeline(m, isUser) {
        const acts = (!isUser && (this._activityByMsg?.[m.id] || m.activities)) || [];
        if (!acts.length) return null;
        const det = this.el("details", "msg-activity-timeline");
        const sum = this.el("summary", "mono", `Aktivitas agen (${acts.length} langkah)`);
        const ol = this.el("ol", "activity-steps");
        for (const s of acts) ol.append(this.el("li", "", `${s.kind ? `[${s.kind}] ` : ""}${s.label || s}`));
        det.append(sum, ol);
        return det;
    }

    _extractMuseOptions(content) {
        const raw = String(content || "");
        const options = [];
        const clean = raw
            .replace(/\[PILIHAN-MUSE\]([\s\S]*?)\[\/PILIHAN-MUSE\]/gi, (_m, inner) => {
                for (const ln of String(inner || "").split(/\r?\n/)) {
                    const item = ln.trim().replace(/^[-•*]\s*/, "").trim();
                    if (item && !options.includes(item)) options.push(item);
                }
                return "";
            })
            .replace(/\[\[hatch_widget:[^\]]+\]\]/g, "")
            .replace(/\n{3,}/g, "\n\n")
            .trim();
        return { cleanText: clean, options };
    }

    _buildMuseOptionsBox(m, options) {
        const wrap = this.el("div", "muse-options-wrap");
        wrap.append(this.el("div", "muse-options-label", "Pilihan cepat:"));
        for (const optText of options) {
            const btn = this.el("button", "muse-option-btn", optText);
            btn.type = "button";
            btn.addEventListener("click", () => this.sendQuickOption(m, optText, wrap, btn));
            wrap.append(btn);
        }
        return wrap;
    }

    _numericReplyId(rawId) {
        if (typeof rawId === "number" && Number.isInteger(rawId) && rawId > 0) return rawId;
        if (typeof rawId === "string" && /^\d+$/.test(rawId)) return Number(rawId);
        return null;
    }

    async sendQuickOption(m, optText, wrap, btn) {
        if (!this.currentRoomId || btn.disabled) return;
        wrap.querySelectorAll(".muse-option-btn").forEach((b) => {
            b.disabled = true;
            b.classList.add("is-disabled");
        });
        btn.classList.add("is-selected");
        const room = this.currentRoom();
        const needsTag = room && room.kind === "group" && room.auto_mode === "none" && m.sender_name;
        const text = needsTag ? `@${m.sender_name} ${optText}` : optText;
        const replyId = this._numericReplyId(m.id);
        const payload = replyId ? { text, reply_to_id: replyId } : { text };
        try {
            const res = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages`, {
                method: "POST",
                body: JSON.stringify(payload),
            });
            if (res.message) this.upsertMessage(res.message, true);
        } catch (e) {
            wrap.querySelectorAll(".muse-option-btn").forEach((b) => {
                b.disabled = false;
                b.classList.remove("is-disabled");
            });
            btn.classList.remove("is-selected");
            this.toast?.(`Gagal mengirim pilihan: ${e.message}`, true);
        }
    }

    _buildMessageBody(m, isUser, isStreaming) {
        const sysChip = isUser && m.content ? this._buildSysPromptNode(m.content) : null;
        const parsed = (!isUser && m.content) ? this._extractMuseOptions(m.content) : { cleanText: m.content || "", options: [] };
        const body = this.el("div", `msg-text${isStreaming && parsed.cleanText ? " is-streaming" : ""}`);
        if (sysChip) body.append(sysChip);
        else if (parsed.cleanText) body.append(renderMarkdownDOM(parsed.cleanText));
        else if (isStreaming) {
            const liveTip = this.liveStates[m.sender_id]?.snippet || "Sedang menyusun jawaban…";
            const wRow = this.el("div", "msg-working-row");
            const dots = this.el("span", "typing-dots");
            dots.setAttribute("aria-hidden", "true");
            dots.append(this.el("i"), this.el("i"), this.el("i"));
            wRow.append(dots, this.el("span", "", liveTip));
            body.append(wRow);
        }
        return { body, options: parsed.options };
    }

    buildMessageNode(m, byId) {
        const isUser = m.sender_kind === "user";
        const row = this.el("div", `msg ${isUser ? "user" : "bot"}${m.status === "error" ? " error" : ""}`);
        row.dataset.msgId = String(m.id);

        const av = this.el("div", "msg-av");
        if (isUser) av.textContent = (m.sender_name || "B").trim().slice(0, 1).toUpperCase();
        else {
            const acct = byId[m.sender_id];
            const isLatestBot = m.id === this.messages[this.messages.length - 1]?.id;
            av.append(this.avatarNode(acct, 0, 30, {
                state: m.status === "streaming" ? "working" : "idle",
                animated: m.status === "streaming" || isLatestBot,
                hoverAnimate: true,
            }));
        }

        const bubble = this.el("div", "msg-bubble");
        const head = this.el("div", "msg-head");
        const headLeft = this.el("div", "msg-head-left");
        const isStreaming = m.status === "streaming";
        headLeft.append(
            this.el("span", "msg-author", m.sender_name),
            this.el("span", "msg-time mono", new Date(m.created_at).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })),
        );
        if (isStreaming) {
            const wPill = this.el("span", "msg-working-pill");
            wPill.append(this.el("span", "member-work-dot"), this.el("span", "", "Bekerja…"));
            headLeft.append(wPill);
        }
        head.append(headLeft, this.buildMessageActions(m, isUser));

        const quote = this.buildReplyQuote(m);
        const { body, options } = this._buildMessageBody(m, isUser, isStreaming);
        bubble.append(head);
        if (quote) bubble.append(quote);
        const timeline = this._buildActivityTimeline(m, isUser);
        if (timeline) bubble.append(timeline);
        bubble.append(body);
        if (!isUser && options.length) bubble.append(this._buildMuseOptionsBox(m, options));

        if (m.attachments && m.attachments.length) bubble.append(this.buildMessageAttachments(m.attachments, m));
        const reactions = this.buildMessageReactions(m);
        if (reactions) bubble.append(reactions);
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

        this._ensureStreamWatch();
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
        if (!this.currentRoomId) return false;
        if (file.size > 25 * 1024 * 1024) {
            const msg = `${file.name}: ${(file.size / (1024 * 1024)).toFixed(1)} MB melebihi batas lampiran 25 MB.`;
            document.getElementById("composerError").textContent = msg;
            this.toast?.(msg, true);
            return false;
        }
        const fd = new FormData();
        fd.append("file", file);
        try {
            const r = await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/attachments`, { method: "POST", body: fd });
            this.pendingAttachments.push(r.attachment);
            this.renderAttachTray();
            return true;
        } catch (err) {
            const msg = `${file.name}: ${err.message}`;
            document.getElementById("composerError").textContent = msg;
            this.toast?.(msg, true);
            return false;
        }
    }

    _attachKindLabel(mime, filename) {
        if (mime.startsWith("audio/")) return "AUDIO";
        if (mime === "application/pdf") return "PDF";
        const ext = String(filename || "").split(".").pop()?.toUpperCase() || "";
        return (ext && ext !== String(filename || "").toUpperCase()) ? ext.slice(0, 5) : "FILE";
    }

    _buildAttachChip(att) {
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
        } else {
            chip.append(this.el("span", "attach-kind-badge mono", this._attachKindLabel(mime, att.filename)));
        }
        const mb = ((att.size_bytes || 0) / (1024 * 1024)).toFixed(1);
        chip.append(this.el("span", "", `${att.filename} · ${mb} MB`));
        const del = this.el("button", "attach-del");
        del.append(createIcon("x", 13));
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
        return chip;
    }

    renderAttachTray() {
        const tray = document.getElementById("attachTray");
        tray.replaceChildren();
        const uploading = this._uploadingCount || 0;
        tray.hidden = !this.pendingAttachments.length && uploading <= 0;
        for (const att of this.pendingAttachments) tray.append(this._buildAttachChip(att));
        if (uploading > 0) tray.append(this.el("span", "attach-chip is-uploading", `Mengunggah ${uploading} file…`));
    }

    async sendMessage() {
        const input = document.getElementById("composerInput");
        const err = document.getElementById("composerError");
        err.textContent = "";
        let text = input.value.trim();
        if (!this.currentRoomId || (!text && !this.pendingAttachments.length)) return;
        if (!text && this.pendingAttachments.length) {
            const names = this.pendingAttachments.map((a) => a.filename).slice(0, 3).join(", ");
            text = `Tolong lihat lampiran ini: ${names}`;
        }
        try {
            const payload = { text, attachments: this.pendingAttachments };
            if (typeof this.replyTarget?.id === "number") payload.reply_to_id = this.replyTarget.id;
            else if (this.replyTarget?.source === "vm") {
                const quote = String(this.replyTarget.content || "").trim().slice(0, 140);
                payload.text = `[Membalas pesan: "${quote}"]\n${text}`;
            }
            await this.api(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/messages`, {
                method: "POST",
                body: JSON.stringify(payload),
            });
            input.value = "";
            input.style.height = "auto";
            this.pendingAttachments = [];
            this.replyTarget = null;
            this.renderAttachTray();
            this.renderReplyTray();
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
attachViews(MuseStudioApp);
attachPalette(MuseStudioApp);
attachOrgViews(MuseStudioApp);
attachMotion(MuseStudioApp);
attachVoice(MuseStudioApp);
attachMusePower(MuseStudioApp);
attachDirectSessions(MuseStudioApp);
attachFilePreview(MuseStudioApp);
attachRoles(MuseStudioApp);
attachHandoff(MuseStudioApp);
attachSSE(MuseStudioApp);
attachRoomsUI(MuseStudioApp);
attachNetworkUI(MuseStudioApp);
attachApprovalInbox(MuseStudioApp);
attachAgentsMatrix(MuseStudioApp);
attachSkillCenter(MuseStudioApp);
attachAgentOps(MuseStudioApp);
attachChatDrop(MuseStudioApp);
attachDesktopWebview(MuseStudioApp);
attachMuseNetwork(MuseStudioApp);
attachGeminiConnectors(MuseStudioApp);

document.addEventListener("DOMContentLoaded", () => {
    const app = new MuseStudioApp();
    window.museStudio = app;
    app.init();
});

if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
}
