// Global Approval Inbox across all awake muse.ai accounts (v9.3.0)
// Safe DOM construction only.

function notifyUser(title, body) {
    try {
        if (localStorage.getItem("majelis.webNotif") !== "1") return;
        if (!("Notification" in window) || Notification.permission !== "granted") return;
        new Notification(title, { body, icon: "/static/icon.svg" });
    } catch (_) {}
}

function updateNotifBtnLabel() {
    const btn = document.getElementById("notifOptInBtn");
    if (!btn) return;
    const enabled = localStorage.getItem("majelis.webNotif") === "1"
        && "Notification" in window
        && Notification.permission === "granted";
    btn.textContent = enabled ? "Notifikasi Browser: AKTIF" : "Aktifkan Notifikasi Browser";
    btn.setAttribute("aria-pressed", String(enabled));
}

function updateInboxBadge(count) {
    const badge = document.getElementById("approvalInboxBadge");
    if (!badge) return;
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.hidden = count <= 0;
}

function buildApprovalCard(app, item) {
    const card = app.el("div", "agent-card approval-inbox-item");
    const head = app.el("div", "row-between");
    const titleWrap = app.el("div", "org-data-meta");
    titleWrap.append(
        app.el("strong", "", `${item.account_name} · ${item.summary}`),
        app.el("small", "mono muted", `${item.host || "-"}${item.path || ""}`),
    );
    const riskCls = item.risk === "high" ? "danger" : (item.risk === "medium" ? "warn" : "ok");
    head.append(titleWrap, app.el("span", `org-pill mono ${riskCls}`, item.risk || "normal"));

    const acts = app.el("div", "row-gap");
    for (const [decision, label, cls] of [
        ["allow_once", "Izinkan Sekali", "btn primary sm"],
        ["allow_always", "Selalu Izinkan", "btn soft sm"],
        ["deny", "Tolak", "btn danger sm"],
    ]) {
        const b = app.el("button", cls, label);
        b.type = "button";
        b.addEventListener("click", async () => {
            b.disabled = true;
            try {
                await app.api(
                    `/api/accounts/${encodeURIComponent(item.account_id)}/approvals/${encodeURIComponent(item.approval_id)}/decide`,
                    { method: "POST", body: JSON.stringify({ decision }) },
                );
                app.toast(`${label}: ${item.account_name}`);
                await app.refreshApprovalInbox(true);
            } catch (e) {
                app.toast(e.message, true);
                b.disabled = false;
            }
        });
        acts.append(b);
    }
    card.append(head, acts);
    return card;
}

const approvalInboxMethods = {
    notifyBrowser(title, body) {
        notifyUser(title, body);
    },

    initApprovalInbox() {
        updateNotifBtnLabel();
        document.getElementById("approvalInboxBtn")?.addEventListener("click", () => this.openApprovalInbox());
        document.getElementById("approvalInboxRefreshBtn")?.addEventListener("click", () => this.refreshApprovalInbox(true));
        document.getElementById("notifOptInBtn")?.addEventListener("click", () => this.toggleBrowserNotifications());
        this.refreshApprovalInbox(false);
        clearInterval(this._approvalPollTimer);
        this._approvalPollTimer = setInterval(() => this.refreshApprovalInbox(false), 30000);
    },

    async toggleBrowserNotifications() {
        if (!("Notification" in window)) {
            this.toast("Browser ini tidak mendukung Web Notification.", true);
            return;
        }
        const currentlyOn = localStorage.getItem("majelis.webNotif") === "1" && Notification.permission === "granted";
        if (currentlyOn) {
            localStorage.setItem("majelis.webNotif", "0");
            updateNotifBtnLabel();
            this.toast("Notifikasi browser dimatikan.");
            return;
        }
        const perm = await Notification.requestPermission().catch(() => "denied");
        if (perm === "granted") {
            localStorage.setItem("majelis.webNotif", "1");
            this.toast("Notifikasi browser aktif untuk media siap & izin menunggu.");
        } else {
            localStorage.setItem("majelis.webNotif", "0");
            this.toast("Izin notifikasi ditolak browser.", true);
        }
        updateNotifBtnLabel();
    },

    async openApprovalInbox() {
        this.openModal("approvalInboxModal");
        await this.refreshApprovalInbox(true);
    },

    async refreshApprovalInbox(renderModal = false) {
        const prev = Number(this._lastApprovalCount || 0);
        let data;
        try {
            data = await this.api("/api/approvals/pending");
        } catch (_) {
            return;
        }
        const items = data.items || [];
        this._pendingApprovals = items;
        this._lastApprovalCount = items.length;
        updateInboxBadge(items.length);
        if (!renderModal && items.length > prev) {
            notifyUser("Izin Agen Menunggu", `${items.length} permintaan izin Sentinel menunggu keputusanmu.`);
        }
        const list = document.getElementById("approvalInboxList");
        const note = document.getElementById("approvalInboxNote");
        if (note) {
            note.textContent = data.kill_switch
                ? "Kill Switch Auto-Allow aktif — semua izin ditinjau manual."
                : `${items.length} permintaan menunggu across semua akun terjaga.`;
        }
        if (!list) return;
        list.replaceChildren();
        if (!items.length) {
            list.append(this.el("p", "muted", "Tidak ada permintaan izin menunggu saat ini."));
            return;
        }
        for (const item of items) list.append(buildApprovalCard(this, item));
    },
};

export function attachApprovalInbox(AppClass) {
    Object.assign(AppClass.prototype, approvalInboxMethods);
}
