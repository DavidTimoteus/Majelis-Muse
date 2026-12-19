// Ctrl+K Command Palette for Majelis Muse Studio v6.9
// Strictly DOM nodes (no HTML string injection).

export function attachPalette(AppClass) {
    Object.assign(AppClass.prototype, {
        paletteItems() {
            const q = (document.getElementById("paletteInput")?.value || "").trim().toLowerCase();
            const items = [
                { group: "Navigasi", label: "Chat & Ruang Kerja", hint: "Ruang & stream diskusi", run: () => this.switchView("chat") },
                { group: "Navigasi", label: "Agen muse.ai", hint: "Profil, VM, kuota & izin", run: () => this.switchView("agents") },
                { group: "Navigasi", label: "Kuota & Referral", hint: "Token, snapshot & kode invite", run: () => this.switchView("quota") },
                { group: "Navigasi", label: "Koordinasi & Tim", hint: "Dashboard, tugas & skill", run: () => this.switchView("org") },
                { group: "Navigasi", label: "Jaringan (Proxy & VPN)", hint: "Pool IP & WireGuard bridge", run: () => this.switchView("network") },
                { group: "Navigasi", label: "Keamanan Studio", hint: "Password & proteksi lokal", run: () => this.switchView("security") },
                { group: "Aksi Cepat", label: "Tambah Agen muse.ai Baru", hint: "Cookie atau Email/OTP", run: () => this.openAgentFormDrawer(null) },
                { group: "Aksi Cepat", label: "Buat Ruang Kerja Baru", hint: "Grup tim atau 1-on-1", run: () => { this.switchView("chat"); this.openNewRoom(); } },
                { group: "Aksi Cepat", label: "Buka Ruang Koordinasi", hint: "Pantau tugas lintas ruang", run: () => { this.switchView("org"); this.loadCoordination(); } },
                { group: "Aksi Cepat", label: "Muat Ulang Kuota", hint: "Snapshot & estimasi lokal", run: () => { this.switchView("quota"); this.loadUsage(false); } },
                { group: "Aksi Cepat", label: "Ganti Tema Daylight / Twilight", hint: "Tampilan studio", run: () => this.toggleTheme() },
            ];
            for (const r of this.rooms || []) {
                items.push({
                    group: "Ruang Kerja",
                    label: r.name,
                    hint: r.kind === "direct" ? "Meja 1-on-1" : "Ruang Tim",
                    run: () => { this.switchView("chat"); this.selectRoom(r.id); },
                });
            }
            for (const a of this.accounts || []) {
                items.push({
                    group: "Agen",
                    label: a.name,
                    hint: `${a.desk_role || "Agen"}${a.referral_code ? " · Ref " + a.referral_code : ""}`,
                    run: () => { this.selectedAgentId = a.id; this.switchView("agents"); },
                });
                items.push({
                    group: "Referral",
                    label: `Kode Referral ${a.name}`,
                    hint: a.referral_code ? a.referral_code : "Cek / simpan manual",
                    run: () => { this.selectedAgentId = a.id; this.agentDetailTab = "quota"; this.switchView("agents"); },
                });
            }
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
                const btn = this.el("button", `palette-item${idx === this._paletteIndex ? " active" : ""}`);
                btn.type = "button";
                btn.setAttribute("role", "option");
                btn.setAttribute("aria-selected", String(idx === this._paletteIndex));
                btn.append(this.el("span", "palette-item-label", it.label));
                btn.append(this.el("small", "muted", it.hint));
                btn.addEventListener("mouseenter", () => {
                    this._paletteIndex = idx;
                    box.querySelectorAll(".palette-item").forEach((el, i) => {
                        el.classList.toggle("active", i === idx);
                        el.setAttribute("aria-selected", String(i === idx));
                    });
                });
                btn.addEventListener("click", () => {
                    this.closePalette();
                    it.run();
                });
                box.append(btn);
            });
        },

        openPalette() {
            const modal = document.getElementById("paletteModal");
            const input = document.getElementById("paletteInput");
            if (!modal || !input) return;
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
            if (e.key === "ArrowDown") {
                e.preventDefault();
                if (!items.length) return;
                this._paletteIndex = ((this._paletteIndex || 0) + 1) % items.length;
                this.renderPaletteList();
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                if (!items.length) return;
                this._paletteIndex = ((this._paletteIndex || 0) - 1 + items.length) % items.length;
                this.renderPaletteList();
            } else if (e.key === "Enter") {
                e.preventDefault();
                const picked = items[this._paletteIndex || 0];
                if (picked) {
                    this.closePalette();
                    picked.run();
                }
            }
        },
    });
}
