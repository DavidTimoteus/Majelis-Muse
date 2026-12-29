// Unified Role & Team Preset UX (v8.7)
// Strictly safe DOM construction (zero dynamic HTML string assignment).

const FALLBACK_TEAM_PRESETS = [
    {
        id: "konten",
        name: "Tim Konten",
        auto_mode: "relay",
        mode_label: "Estafet Relay",
        brief: "Estafet produksi konten: riset ide → naskah & hook → review visual & kualitas sebelum tayang.",
    },
    {
        id: "audit",
        name: "Tim Audit & Riset",
        auto_mode: "majelis",
        mode_label: "Majelis 3 Fase",
        brief: "Musyawarah 3 fase: ajukan temuan berbasis bukti, kritik asumsi & celah, lalu sintesis keputusan final.",
    },
    {
        id: "dev",
        name: "Tim Software",
        auto_mode: "relay",
        mode_label: "Estafet Relay",
        brief: "Alur rekayasa: bedah kode & desain → implementasi minimal & rapi → verifikasi tes dan risiko.",
    },
    {
        id: "diskusi",
        name: "Brainstorming",
        auto_mode: "discuss",
        mode_label: "Diskusi 2x",
        brief: "Diskusi bebas 2 putaran antar agen untuk menggali sudut pandang, ide baru, dan opsi solusi konkret.",
    },
];

async function fetchTemplatesCached(app, force = false) {
    if (!force && Array.isArray(app._roleSkillTemplates) && app._roleSkillTemplates.length) {
        return app._roleSkillTemplates;
    }
    try {
        const res = await app.api("/api/skills/templates");
        app._roleSkillTemplates = res.templates || [];
    } catch {
        app._roleSkillTemplates = [];
    }
    return app._roleSkillTemplates;
}

async function fetchTeamPresetsCached(app) {
    if (Array.isArray(app._teamPresets) && app._teamPresets.length) return app._teamPresets;
    try {
        const res = await app.api("/api/rooms/presets");
        app._teamPresets = res.presets?.length ? res.presets : FALLBACK_TEAM_PRESETS;
    } catch {
        app._teamPresets = FALLBACK_TEAM_PRESETS;
    }
    return app._teamPresets;
}

const GEMINI_ROLE_PRESETS = [
    {
        name: "Saran & Penilai QC",
        desk_role: "Saran & Penilai (Gemini)",
        role_prompt: "Agen khusus Pemberi Saran & Penilai QC multimodal (tanpa akses VM Linux). Memberi saran tajam saat diskusi dan mengaudit kualitas hasil eksekutor muse.ai.",
    },
    {
        name: "Pemberi Saran",
        desk_role: "Pemberi Saran (Gemini)",
        role_prompt: "Agen khusus Pemberi Saran strategis & teknis (tanpa akses VM Linux). Fokus memberi masukan tajam, kritik ide, dan merekomendasikan agen VM muse.ai sebagai eksekutor.",
    },
    {
        name: "Penilai QC",
        desk_role: "Penilai QC (Gemini)",
        role_prompt: "Agen khusus Penilai Kualitas / QC Reviewer independen (tanpa akses VM Linux). Fokus mengaudit hasil teks, kode, gambar, dan dokumen karya eksekutor muse.ai secara objektif.",
    },
];

function buildOrgRoleSegment(app, account, onChanged) {
    if ((account.kind || "muse") === "gemini") {
        const badge = app.el("span", "org-pill mono ok", "Khusus Saran & QC");
        badge.title = "Agen Gemini API tidak menjalankan eksekusi VM muse.ai";
        return badge;
    }
    const seg = app.el("div", "role-seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Level organisasi agen");
    const current = account.org_role === "mandor" ? "mandor" : "karyawan";
    for (const [val, label, title] of [
        ["karyawan", "Karyawan", "Eksekutor spesialis"],
        ["mandor", "Mandor", "Koordinator & penyintesis default Majelis"],
    ]) {
        const btn = app.el("button", `role-seg-btn${current === val ? " active" : ""}`, label);
        btn.type = "button";
        btn.title = title;
        btn.setAttribute("aria-pressed", String(current === val));
        btn.addEventListener("click", async () => {
            if (current === val) return;
            btn.disabled = true;
            try {
                await app.api(`/api/accounts/${encodeURIComponent(account.id)}/org-role`, {
                    method: "POST",
                    body: JSON.stringify({ org_role: val }),
                });
                account.org_role = val;
                app.toast(`${account.name} sekarang berlevel ${label}.`);
                await app.loadAccounts();
                if (onChanged) onChanged(val);
            } catch (e) {
                app.toast(e.message, true);
            } finally {
                btn.disabled = false;
            }
        });
        seg.append(btn);
    }
    return seg;
}

function renderGeminiPresetChips(app, container, deskIn, promptIn) {
    const curRole = (deskIn.value || "").trim().toLowerCase();
    for (const tpl of GEMINI_ROLE_PRESETS) {
        const active = curRole === tpl.desk_role.toLowerCase();
        const chip = app.el("button", `role-chip${active ? " active" : ""}`, tpl.name);
        chip.type = "button";
        chip.title = `${tpl.desk_role}: ${tpl.role_prompt}`;
        chip.addEventListener("click", () => {
            deskIn.value = tpl.desk_role;
            promptIn.value = tpl.role_prompt;
            container.querySelectorAll(".role-chip").forEach((c) => c.classList.remove("active"));
            chip.classList.add("active");
        });
        container.append(chip);
    }
}

function populatePresetChips(app, container, account, deskIn, promptIn) {
    container.replaceChildren();
    if ((account.kind || "muse") === "gemini") {
        renderGeminiPresetChips(app, container, deskIn, promptIn);
        return;
    }
    fetchTemplatesCached(app).then((templates) => {
        container.replaceChildren();
        if (!templates.length) {
            container.append(app.el("small", "muted", "Preset peran belum tersedia."));
            return;
        }
        const curRole = (deskIn.value || "").trim().toLowerCase();
        const isDef = (!curRole || curRole === "agen muse") && !(promptIn.value || "").trim();
        const defChip = app.el("button", `role-chip${isDef ? " active" : ""}`, "Default (Agen Muse)");
        defChip.type = "button";
        defChip.title = "Kembalikan jabatan ke Agen Muse dan kosongkan instruksi peran";
        defChip.addEventListener("click", () => {
            deskIn.value = "Agen Muse";
            promptIn.value = "";
            container.querySelectorAll(".role-chip").forEach((c) => c.classList.remove("active"));
            defChip.classList.add("active");
        });
        container.append(defChip);
        for (const tpl of templates) {
            const active = curRole && curRole === (tpl.desk_role || "").trim().toLowerCase();
            const chip = app.el("button", `role-chip${active ? " active" : ""}`, tpl.name);
            chip.type = "button";
            chip.title = `${tpl.desk_role}: ${tpl.role_prompt}`;
            chip.addEventListener("click", () => {
                deskIn.value = tpl.desk_role || tpl.name;
                promptIn.value = tpl.role_prompt || "";
                container.querySelectorAll(".role-chip").forEach((c) => c.classList.remove("active"));
                chip.classList.add("active");
            });
            container.append(chip);
        }
    });
}

function buildResetRoleButton(app, account, deskIn, promptIn) {
    const resetBtn = app.el("button", "btn soft sm", "Reset ke Default");
    resetBtn.type = "button";
    resetBtn.title = "Kembalikan peran, level organisasi, override ruang, dan bersihkan blok AGENTS.md di VM";
    resetBtn.addEventListener("click", async () => {
        resetBtn.disabled = true;
        resetBtn.textContent = "Mereset…";
        try {
            await app.api(`/api/accounts/${encodeURIComponent(account.id)}/role/reset`, {
                method: "POST",
                body: JSON.stringify({ clear_room_overrides: true, reset_org_role: true, sync_vm: true }),
            });
            deskIn.value = "Agen Muse";
            promptIn.value = "";
            app.toast(`Peran ${account.name} dikembalikan ke Default (Agen Muse).`);
            await app.loadAccounts();
            await app.loadRooms?.();
        } catch (e) {
            app.toast(e.message, true);
        } finally {
            resetBtn.disabled = false;
            resetBtn.textContent = "Reset ke Default";
        }
    });
    return resetBtn;
}

function buildQuickOrgSelect(app, h) {
    if ((h.kind || "muse") === "gemini") {
        const badge = app.el("span", "org-pill mono ok", "Khusus Saran & QC");
        badge.title = "Agen Gemini API dikunci khusus sebagai Pemberi Saran / Penilai QC";
        return badge;
    }
    const orgSel = document.createElement("select");
    orgSel.className = "quick-role-sel";
    orgSel.setAttribute("aria-label", `Level organisasi ${h.name}`);
    for (const [val, lbl] of [["karyawan", "Karyawan"], ["mandor", "Mandor"]]) {
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = lbl;
        if ((h.org_role || "karyawan") === val) opt.selected = true;
        orgSel.append(opt);
    }
    orgSel.addEventListener("change", async () => {
        orgSel.disabled = true;
        try {
            await app.api(`/api/accounts/${encodeURIComponent(h.id)}/org-role`, {
                method: "POST",
                body: JSON.stringify({ org_role: orgSel.value }),
            });
            app.toast(`${h.name} → ${orgSel.value === "mandor" ? "Mandor" : "Karyawan"}.`);
            await app.loadAccounts();
            if (app.activeView === "org") await app.loadEmployees();
        } catch (e) {
            app.toast(e.message, true);
        } finally {
            orgSel.disabled = false;
        }
    });
    return orgSel;
}

function buildQuickSkillSelect(app, h, templates) {
    const skillSel = document.createElement("select");
    skillSel.className = "quick-role-sel";
    skillSel.setAttribute("aria-label", `Preset peran ${h.name}`);
    const defOpt = document.createElement("option");
    defOpt.value = "__default__";
    defOpt.textContent = "Default (Agen Muse)";
    const isDefaultRole = ((h.desk_role || "Agen Muse").trim().toLowerCase() === "agen muse") && !(h.role_prompt || "").trim();
    if (isDefaultRole) defOpt.selected = true;
    skillSel.append(defOpt);
    for (const t of (templates || app._roleSkillTemplates || [])) {
        const opt = document.createElement("option");
        opt.value = String(t.id);
        opt.textContent = `${t.name} (${t.desk_role})`;
        if (!isDefaultRole && (h.desk_role || "").toLowerCase() === (t.desk_role || "").toLowerCase()) opt.selected = true;
        skillSel.append(opt);
    }
    skillSel.addEventListener("change", () => applyQuickSkillChange(app, h, skillSel));
    return skillSel;
}

async function applyQuickSkillChange(app, h, skillSel) {
    if (!skillSel.value) return;
    skillSel.disabled = true;
    try {
        if (skillSel.value === "__default__") {
            await app.api(`/api/accounts/${encodeURIComponent(h.id)}/role/reset`, {
                method: "POST",
                body: JSON.stringify({ clear_room_overrides: true, reset_org_role: false, sync_vm: false }),
            });
            app.toast(`Peran ${h.name} dikembalikan ke Default (Agen Muse).`);
            await app.loadAccounts();
            await app.loadRooms?.();
        } else {
            const r = await app.api(
                `/api/accounts/${encodeURIComponent(h.id)}/apply-skill/${encodeURIComponent(skillSel.value)}`,
                { method: "POST" },
            );
            app.toast(`Preset ${r.template} diterapkan ke ${h.name}.`);
            await app.loadAccounts();
        }
        if (app.activeView === "org") await app.loadEmployees();
    } catch (e) {
        app.toast(e.message, true);
    } finally {
        skillSel.disabled = false;
    }
}

function buildRoleActionRow(app, account, deskIn, promptIn) {
    const acts = app.el("div", "row-gap");
    const saveBtn = app.el("button", "btn primary sm", "Simpan Peran");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        saveBtn.textContent = "Menyimpan…";
        try {
            await app.api(`/api/accounts/${encodeURIComponent(account.id)}/role`, {
                method: "PUT",
                body: JSON.stringify({
                    desk_role: deskIn.value.trim() || "Agen Muse",
                    role_prompt: promptIn.value.trim(),
                }),
            });
            app.toast(`Peran ${account.name} tersimpan.`);
            await app.loadAccounts();
        } catch (e) {
            app.toast(e.message, true);
        } finally {
            saveBtn.disabled = false;
            saveBtn.textContent = "Simpan Peran";
        }
    });

    const syncBtn = app.el("button", "btn soft sm", "Tanam ke AGENTS.md VM");
    syncBtn.type = "button";
    syncBtn.title = "Tulis jabatan dan instruksi peran ini langsung ke AGENTS.md di VM muse.ai agen";
    syncBtn.addEventListener("click", async () => {
        syncBtn.disabled = true;
        syncBtn.textContent = "Menulis VM…";
        try {
            // Simpan dulu jika user mengubah input sebelum klik Tanam ke VM
            await app.api(`/api/accounts/${encodeURIComponent(account.id)}/role`, {
                method: "PUT",
                body: JSON.stringify({
                    desk_role: deskIn.value.trim() || "Agen Muse",
                    role_prompt: promptIn.value.trim(),
                }),
            });
            const r = await app.api(`/api/accounts/${encodeURIComponent(account.id)}/role/sync-vm`, {
                method: "POST",
            });
            app.toast(`Peran ${account.name} ditanam ke ${r.path} (${r.bytes} B).`);
        } catch (e) {
            app.toast(e.message, true);
        } finally {
            syncBtn.disabled = false;
            syncBtn.textContent = "Tanam ke AGENTS.md VM";
        }
    });

    acts.append(saveBtn, syncBtn, buildResetRoleButton(app, account, deskIn, promptIn));
    return acts;
}

function resolveAutoSynthesizer(members) {
    if (!members.length) return null;
    return members.find((m) => m.org_role === "mandor") || members[0];
}

const roleMethods = {
    async preloadRoleTemplates(force = false) {
        return fetchTemplatesCached(this, force);
    },

    buildRoleEditorCard(account) {
        const card = this.el("div", "role-editor-card");
        const head = this.el("div", "role-editor-head");
        const titleWrap = this.el("div", "role-editor-title");
        titleWrap.append(
            this.el("h4", "section-mini", "Peran & Keahlian"),
            this.el("small", "muted", "Pilih level, klik preset cepat, atau sesuaikan instruksi peran."),
        );
        head.append(titleWrap, buildOrgRoleSegment(this, account));

        const chips = this.el("div", "role-preset-chips");
        const form = this.el("div", "role-editor-fields");
        const deskField = this.el("div", "org-field");
        const deskIn = document.createElement("input");
        deskIn.type = "text";
        deskIn.maxLength = 48;
        deskIn.placeholder = "Mis. Video Editor · Analis Riset";
        deskIn.value = account.desk_role || "Agen Muse";
        deskField.append(this.el("label", "", "Jabatan Workspace"), deskIn);

        const promptField = this.el("div", "org-field");
        const promptIn = document.createElement("textarea");
        promptIn.rows = 3;
        promptIn.maxLength = 3000;
        promptIn.placeholder = "Instruksi fokus kerja agen saat berdiskusi atau mengerjakan tugas…";
        promptIn.value = account.role_prompt || "";
        promptField.append(this.el("label", "", "Instruksi Peran"), promptIn);

        form.append(deskField, promptField);
        populatePresetChips(this, chips, account, deskIn, promptIn);

        card.append(head, chips, form, buildRoleActionRow(this, account, deskIn, promptIn));
        return card;
    },

    buildQuickRoleControls(h, templates = null) {
        const wrap = this.el("div", "quick-role-row");
        wrap.append(buildQuickOrgSelect(this, h), buildQuickSkillSelect(this, h, templates));
        return wrap;
    },

    async renderNewRoomPresets() {
        const box = document.getElementById("rPresetsRow");
        if (!box) return;
        const presets = await fetchTeamPresetsCached(this);
        box.replaceChildren();
        const kindSel = document.getElementById("rKind");
        const modeSel = document.getElementById("rMode");
        const nameIn = document.getElementById("rName");
        const briefIn = document.getElementById("rBrief");

        for (const p of presets) {
            const btn = this.el("button", "team-preset-btn");
            btn.type = "button";
            btn.dataset.presetId = p.id;
            btn.append(
                this.el("strong", "", p.name),
                this.el("small", "mono", p.mode_label || p.auto_mode),
            );
            btn.title = p.brief || p.name;
            btn.addEventListener("click", () => {
                if (kindSel) { kindSel.value = "group"; }
                const wrap = document.getElementById("rModeWrap");
                if (wrap) wrap.hidden = false;
                if (nameIn) nameIn.value = p.name;
                if (modeSel) modeSel.value = p.auto_mode;
                if (briefIn) briefIn.value = p.brief || "";
                box.querySelectorAll(".team-preset-btn").forEach((n) => n.classList.remove("active"));
                btn.classList.add("active");
                this.updateNewRoomSynthesizerHint();
            });
            box.append(btn);
        }
        this.updateNewRoomSynthesizerHint();
    },

    updateNewRoomSynthesizerHint() {
        const hint = document.getElementById("rSynthesizerHint");
        const kind = document.getElementById("rKind")?.value || "group";
        const mode = document.getElementById("rMode")?.value || "none";
        if (!hint) return;
        if (kind === "direct" || mode !== "majelis") {
            hint.hidden = true;
            return;
        }
        const checkedIds = Array.from(document.querySelectorAll("#rMemberChecks input:checked")).map((n) => n.value);
        const members = checkedIds
            .map((id) => this.accounts.find((a) => a.id === id))
            .filter(Boolean);
        const synth = resolveAutoSynthesizer(members);
        hint.hidden = false;
        if (!synth) {
            hint.textContent = "Pilih anggota ruang untuk menentukan Penyintesis Fase 3.";
            return;
        }
        const why = synth.org_role === "mandor" ? "Mandor" : "anggota pertama";
        hint.textContent = `Penyintesis Fase 3 (otomatis): ${synth.name} (${why}) — dapat diganti di Pengaturan Ruang.`;
    },

    updateEditRoomSynthesizerHint() {
        const hint = document.getElementById("editSynthHint");
        if (!hint) return;
        const mode = document.getElementById("editRoomMode")?.value || "none";
        if (mode !== "majelis") {
            hint.hidden = true;
            return;
        }
        const chosenId = document.getElementById("editSynthesizer")?.value || "";
        const room = this.currentRoom?.();
        const members = (room?.members || []).map((m) => this.accounts.find((a) => a.id === m.id) || m);
        const picked = chosenId ? members.find((m) => m.id === chosenId) : resolveAutoSynthesizer(members);
        hint.hidden = false;
        hint.textContent = picked
            ? `Fase 3 akan dirangkum oleh ${picked.name}${chosenId ? " (dipilih manual)" : (picked.org_role === "mandor" ? " (Mandor otomatis)" : " (anggota pertama)")}.`
            : "Fase 3 otomatis memakai Mandor atau anggota pertama.";
    },
};

export function attachRoles(AppClass) {
    Object.assign(AppClass.prototype, roleMethods);
}
