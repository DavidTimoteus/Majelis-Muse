// Muse Trusted Network UI (v10.1.0)
// Internal Majelis accounts: 1-click Auto-Pair & Auto-Mesh (no manual accept).
// External Muse users (outside Majelis): manual invite link & manual accept/confirm.
// Strictly safe DOM construction (zero unsafe markup).

function fillAccountOptions(selectEl, accounts, selectedId = "") {
    if (!selectEl) return;
    const prev = selectedId || selectEl.value;
    selectEl.replaceChildren();
    for (const a of accounts || []) {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.textContent = a.name;
        if (a.id === prev) opt.selected = true;
        selectEl.append(opt);
    }
}

function fillGroupRoomOptions(selectEl, rooms) {
    if (!selectEl) return;
    const prev = selectEl.value;
    selectEl.replaceChildren();
    const groups = (rooms || []).filter((r) => r.kind === "group");
    if (!groups.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "(Belum ada ruang diskusi)";
        selectEl.append(opt);
        return;
    }
    for (const r of groups) {
        const opt = document.createElement("option");
        opt.value = r.id;
        opt.textContent = `${r.name} (${r.members?.length || 0} agen)`;
        if (r.id === prev) opt.selected = true;
        selectEl.append(opt);
    }
}

function buildAccountNetRow(app, info) {
    const row = app.el("div", "muse-net-acct-pill");
    const head = app.el("div", "muse-net-acct-head");
    const dot = app.el("span", `status-dot${info.availability === "enabled" ? " online" : ""}`);
    const title = app.el("strong", "", info.name || info.account_id);
    const badge = app.el("span", "mono muted", info.availability === "enabled" ? `${info.peers?.length || 0} peer` : (info.availability || "err"));
    head.append(dot, title, badge);
    row.append(head);
    const sub = info.error
        ? `Kendala: ${info.error}`
        : (info.muse_id ? `${info.muse_id.slice(0, 22)}…${info.muse_id.slice(-8)}` : "muse_id belum siap");
    row.append(app.el("small", "mono muted", sub));
    if (info.peers?.length) {
        const names = info.peers.slice(0, 4).map((p) => `${p.display_name} (${p.status})`).join(", ");
        row.append(app.el("small", "muted", `Terhubung: ${names}`));
    }
    return row;
}

function buildInboxSection(app, accounts) {
    const box = document.getElementById("museNetInboxBox");
    if (!box) return;
    box.replaceChildren();
    let count = 0;
    for (const acct of accounts || []) {
        for (const item of acct.inbox || []) {
            count += 1;
            const did = item.delivery_id || item.id || "";
            const row = app.el("div", "ledger-row");
            row.append(app.el("small", "", `Undangan luar masuk ke ${acct.name} (${item.sender_display_name || "Eksternal"})`));
            if (did) {
                const btn = app.el("button", "btn soft sm", "Terima Manual");
                btn.type = "button";
                btn.addEventListener("click", () => acceptExternalInboxItem(app, acct.account_id, did));
                row.append(btn);
            }
            box.append(row);
        }
    }
    if (!count) box.append(app.el("small", "muted", "Tidak ada undangan eksternal menunggu di inbox."));
}

async function acceptExternalInboxItem(app, accountId, deliveryId) {
    try {
        await app.api(`/api/muse-network/accounts/${encodeURIComponent(accountId)}/inbox/${encodeURIComponent(deliveryId)}/accept`, { method: "POST" });
        app.toast?.("Undangan eksternal diterima.");
        await app.loadMuseNetwork();
    } catch (e) {
        app.toast?.(`Gagal terima undangan: ${e.message}`, true);
    }
}

function populateSpacesBox(app, accounts) {
    const selHost = document.getElementById("museNetSpaceHost");
    const selRoom = document.getElementById("museNetSpaceRoom");
    fillAccountOptions(selHost, app.accounts);
    fillGroupRoomOptions(selRoom, app.rooms);
    const list = document.getElementById("museNetSpacesList");
    if (!list) return;
    list.replaceChildren();
    const sharedCount = (accounts || []).reduce((acc, a) => acc + (a.shared_with_me?.length || 0), 0);
    const ownedCount = (accounts || []).reduce((acc, a) => acc + (a.spaces?.length || 0), 0);
    list.append(app.el("small", "muted", `${ownedCount} Space dimiliki · ${sharedCount} dibagikan lintas-VM`));
}

function bindMuseNetworkEvents(app) {
    if (app._museNetBound) return;
    app._museNetBound = true;
    document.getElementById("museNetRefreshBtn")?.addEventListener("click", () => app.loadMuseNetwork());
    document.getElementById("museNetPairBtn")?.addEventListener("click", () => app.autoPairSelectedAccounts());
    document.getElementById("museNetMeshBtn")?.addEventListener("click", () => app.autoMeshSelectedRoom());
    document.getElementById("museNetCreateInviteBtn")?.addEventListener("click", () => app.createExternalMuseInvite());
    document.getElementById("museNetAcceptExtBtn")?.addEventListener("click", () => app.acceptExternalMuseInvite());
    document.getElementById("museNetShareSpaceBtn")?.addEventListener("click", () => app.shareSpaceToSelectedRoom());
}

const museNetworkMethods = {
    async loadMuseNetwork() {
        bindMuseNetworkEvents(this);
        fillAccountOptions(document.getElementById("museNetPairA"), this.accounts);
        fillAccountOptions(document.getElementById("museNetPairB"), this.accounts, this.accounts?.[1]?.id || "");
        fillAccountOptions(document.getElementById("museNetExtAcct"), this.accounts);
        fillGroupRoomOptions(document.getElementById("museNetRoomSel"), this.rooms);
        const statusEl = document.getElementById("museNetStatusLine");
        if (statusEl) statusEl.textContent = "Memeriksa status Trusted Network semua akun muse.ai…";
        try {
            const res = await this.api("/api/muse-network/overview");
            const accts = res.accounts || [];
            this._museNetState = accts;
            const enabled = accts.filter((a) => a.availability === "enabled").length;
            if (statusEl) statusEl.textContent = `${enabled}/${accts.length} akun Muse Network aktif · internal auto-accept, eksternal manual.`;
            const box = document.getElementById("museNetAccounts");
            if (box) box.replaceChildren(...accts.map((info) => buildAccountNetRow(this, info)));
            buildInboxSection(this, accts);
            populateSpacesBox(this, accts);
        } catch (e) {
            if (statusEl) statusEl.textContent = `Gagal memuat Muse Network: ${e.message}`;
        }
    },

    async autoPairSelectedAccounts() {
        const aId = document.getElementById("museNetPairA")?.value || "";
        const bId = document.getElementById("museNetPairB")?.value || "";
        if (!aId || !bId || aId === bId) { this.toast?.("Pilih 2 akun internal berbeda.", true); return; }
        this.toast?.("Menghubungkan 2 akun internal (auto-accept)…");
        try {
            const r = await this.api("/api/muse-network/pair", {
                method: "POST", body: JSON.stringify({ account_a_id: aId, account_b_id: bId, preset_id: "trusted" }),
            });
            this.toast?.(r.already_connected ? `${r.a} ↔ ${r.b} sudah terhubung.` : `${r.a} ↔ ${r.b} berhasil terhubung otomatis!`);
            await this.loadMuseNetwork();
        } catch (e) { this.toast?.(`Gagal auto-pair: ${e.message}`, true); }
    },

    async autoMeshSelectedRoom(roomIdOverride = "") {
        const rid = roomIdOverride || document.getElementById("museNetRoomSel")?.value || "";
        if (!rid) { this.toast?.("Pilih ruang diskusi terlebih dahulu.", true); return; }
        this.toast?.("Auto-mesh anggota internal ruang diskusi…");
        try {
            const r = await this.api(`/api/muse-network/rooms/${encodeURIComponent(rid)}/mesh`, { method: "POST" });
            this.toast?.(`Mesh selesai: ${r.paired} baru, ${r.already_connected} sudah terhubung, ${r.failed} gagal.`, r.failed > 0);
            if (this.activeView === "network") await this.loadMuseNetwork();
        } catch (e) { this.toast?.(`Gagal auto-mesh: ${e.message}`, true); }
    },

    async createExternalMuseInvite() {
        const aid = document.getElementById("museNetExtAcct")?.value || "";
        if (!aid) return;
        const out = document.getElementById("museNetInviteOut");
        try {
            const r = await this.api(`/api/muse-network/accounts/${encodeURIComponent(aid)}/invite`, {
                method: "POST", body: JSON.stringify({ preset_id: "restricted", label: "Majelis External" }),
            });
            if (out) {
                out.value = r.url || r.fragment || "";
                out.hidden = false;
            }
            if (r.url) await navigator.clipboard?.writeText(r.url).catch(() => {});
            this.toast?.("Link undangan eksternal dibuat & disalin (pihak luar terima manual).");
        } catch (e) { this.toast?.(`Gagal membuat link undangan: ${e.message}`, true); }
    },

    async acceptExternalMuseInvite() {
        const aid = document.getElementById("museNetExtAcct")?.value || "";
        const inp = document.getElementById("museNetExtLinkInput");
        const val = (inp?.value || "").trim();
        if (!aid || !val) { this.toast?.("Tempel link/fragment undangan eksternal (pc1.…).", true); return; }
        try {
            await this.api(`/api/muse-network/accounts/${encodeURIComponent(aid)}/accept-external`, {
                method: "POST", body: JSON.stringify({ invite_input: val }),
            });
            if (inp) inp.value = "";
            this.toast?.("Undangan eksternal diterima (manual).");
            await this.loadMuseNetwork();
        } catch (e) { this.toast?.(`Gagal menerima link: ${e.message}`, true); }
    },

    async shareSpaceToSelectedRoom() {
        const hostId = document.getElementById("museNetSpaceHost")?.value || "";
        const roomId = document.getElementById("museNetSpaceRoom")?.value || "";
        const slug = (document.getElementById("museNetSpaceSlug")?.value || "").trim();
        if (!hostId || !roomId || !slug) { this.toast?.("Isi akun host, slug Space, dan ruang diskusi.", true); return; }
        try {
            const r = await this.api("/api/muse-network/spaces/share", {
                method: "POST", body: JSON.stringify({ host_account_id: hostId, slug, room_id: roomId }),
            });
            this.toast?.(`Space "${r.slug}" dibagikan ke: ${(r.shared_with || []).join(", ") || "0 agen"}.`, !r.ok);
        } catch (e) { this.toast?.(`Gagal bagikan Space: ${e.message}`, true); }
    },
};

export function attachMuseNetwork(AppClass) {
    Object.assign(AppClass.prototype, museNetworkMethods);
}
