// Ctrl+K Command Palette for Majelis Muse Studio v6.10
// Strictly DOM nodes (no HTML string injection).

function buildBasePaletteItems(app) {
    return [
        { group: "Navigasi", label: "Chat & Ruang Kerja", hint: "Ruang & stream diskusi", run: () => app.switchView("chat") },
        { group: "Navigasi", label: "Agen muse.ai", hint: "Profil, VM, kuota & izin", run: () => app.switchView("agents") },
        { group: "Navigasi", label: "Kuota & Referral", hint: "Token, snapshot & kode invite", run: () => app.switchView("quota") },
        { group: "Navigasi", label: "Koordinasi & Tim", hint: "Dashboard, tugas & skill", run: () => app.switchView("org") },
        { group: "Navigasi", label: "Jaringan (Proxy & VPN)", hint: "Pool IP & WireGuard bridge", run: () => app.switchView("network") },
        { group: "Navigasi", label: "Keamanan Studio", hint: "Password & proteksi lokal", run: () => app.switchView("security") },
        { group: "Aksi Cepat", label: "Tambah Agen muse.ai Baru", hint: "Cookie atau Email/OTP", run: () => app.openAgentFormDrawer(null) },
        { group: "Aksi Cepat", label: "Buat Ruang Kerja Baru", hint: "Grup tim atau 1-on-1", run: () => { app.switchView("chat"); app.openNewRoom(); } },
        { group: "Aksi Cepat", label: "Buka Ruang Koordinasi", hint: "Pantau tugas lintas ruang", run: () => { app.switchView("org"); app.loadCoordination(); } },
        { group: "Aksi Cepat", label: "Muat Ulang Kuota", hint: "Snapshot & estimasi lokal", run: () => { app.switchView("quota"); app.loadUsage(false); } },
        { group: "Aksi Cepat", label: "Ganti Tema Daylight / Twilight", hint: "Circular View Transition", run: () => app.toggleTheme() },
        { group: "Mood Warna", label: "Mood: Amber (Warm Cozy)", hint: "Aksen default", run: () => app.setAccentMood("terracotta") },
        { group: "Mood Warna", label: "Mood: Sage (Forest Focus)", hint: "Aksen hijau tenang", run: () => app.setAccentMood("sage") },
        { group: "Mood Warna", label: "Mood: Cobalt (Midnight)", hint: "Aksen biru jernih", run: () => app.setAccentMood("cobalt") },
        { group: "Mood Warna", label: "Mood: Plum (Creative)", hint: "Aksen plum hangat", run: () => app.setAccentMood("plum") },
    ];
}

function buildDynamicPaletteItems(app) {
    const out = [];
    for (const r of app.rooms || []) {
        out.push({
            group: "Ruang Kerja",
            label: r.name,
            hint: r.kind === "direct" ? "Meja 1-on-1" : "Ruang Tim",
            run: () => { app.switchView("chat"); app.selectRoom(r.id); },
        });
    }
    for (const a of app.accounts || []) {
        out.push({
            group: "Agen",
            label: a.name,
            hint: `${a.linked_email ? a.linked_email + " · " : ""}${a.desk_role || "Agen"}${a.referral_code ? " · Ref " + a.referral_code : ""}`,
            run: () => { app.selectedAgentId = a.id; app.switchView("agents"); },
        });
        out.push({
            group: "Referral",
            label: `Kode Referral ${a.name}`,
            hint: a.referral_code || "Cek / simpan manual",
            run: () => { app.selectedAgentId = a.id; app.agentDetailTab = "quota"; app.switchView("agents"); },
        });
        out.push({
            group: "Talk to Muse",
            label: `Bicara dengan ${a.name}`,
            hint: "Suara asli Muse (TTS + Mic)",
            run: () => app.openTalkModal?.(a),
        });
    }
    return out;
}

function buildPaletteOption(app, it, idx, box) {
    const active = idx === app._paletteIndex;
    const btn = app.el("button", `palette-item${active ? " active" : ""}`);
    btn.type = "button";
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", String(active));
    btn.append(app.el("span", "palette-item-label", it.label));
    btn.append(app.el("small", "muted", it.hint));
    btn.addEventListener("mouseenter", () => {
        app._paletteIndex = idx;
        box.querySelectorAll(".palette-item").forEach((el, i) => {
            el.classList.toggle("active", i === idx);
            el.setAttribute("aria-selected", String(i === idx));
        });
    });
    btn.addEventListener("click", () => { app.closePalette(); it.run(); });
    return btn;
}

const paletteMethods = {
        paletteItems() {
            const q = (document.getElementById("paletteInput")?.value || "").trim().toLowerCase();
            const items = [...buildBasePaletteItems(this), ...buildDynamicPaletteItems(this)];
            if (!q) return items.slice(0, 14);
            return items.filter((it) => `${it.group} ${it.label} ${it.hint}`.toLowerCase().includes(q)).slice(0, 20);
        },

        renderPaletteList() {
            const box = document.getElementById("paletteList");
            if (!box) return;
            const items = this.paletteItems();
            this._paletteFiltered = items;
            this._paletteIndex = Math.max(0, Math.min(this._paletteIndex || 0, Math.max(0, items.length - 1)));
            box.replaceChildren();
            if (!items.length) {
                box.append(this.el("p", "muted palette-empty", "Tidak ada fitur, ruang, atau agen yang cocok."));
                return;
            }
            let lastGroup = "";
            items.forEach((it, idx) => {
                if (it.group !== lastGroup) {
                    lastGroup = it.group;
                    box.append(this.el("div", "palette-group mono", it.group));
                }
                box.append(buildPaletteOption(this, it, idx, box));
            });
        },

        openPalette() {
            const input = document.getElementById("paletteInput");
            if (!document.getElementById("paletteModal") || !input) return;
            this._paletteIndex = 0;
            input.value = "";
            this.openModal("paletteModal");
            this.renderPaletteList();
            setTimeout(() => input.focus(), 10);
        },

        closePalette() {
            this.closeModal("paletteModal");
        },

        handlePaletteKey(e) {
            const items = this._paletteFiltered || [];
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                if (!items.length) return;
                const step = e.key === "ArrowDown" ? 1 : -1;
                this._paletteIndex = ((this._paletteIndex || 0) + step + items.length) % items.length;
                this.renderPaletteList();
            } else if (e.key === "Enter") {
                e.preventDefault();
                const picked = items[this._paletteIndex || 0];
                if (picked) { this.closePalette(); picked.run(); }
            }
        },
};

export function attachPalette(AppClass) {
    Object.assign(AppClass.prototype, paletteMethods);
}
