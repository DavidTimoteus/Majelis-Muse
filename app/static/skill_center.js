// Skill Center v2 Workbench: Search, Filter, Import (.md/.json/.txt/.zip), Edit, Delete & Bulk VM Apply (v9.4.0)
// Safe DOM construction only.

function makeInput(placeholder, value = "", maxLength = 64) {
    const inp = document.createElement("input");
    inp.type = "text";
    inp.maxLength = maxLength;
    inp.placeholder = placeholder;
    inp.value = value;
    return inp;
}

function makeField(app, labelText, ctrl) {
    const wrap = app.el("div", "field-wrap");
    wrap.append(app.el("label", "", labelText), ctrl);
    return wrap;
}

async function uploadSkillFile(app, file, titleEl, onImported) {
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    titleEl.textContent = `Mengimpor ${file.name}…`;
    try {
        const res = await app.api("/api/skills/templates/import", { method: "POST", body: fd });
        app.toast(`Berhasil mengimpor ${res.imported} skill dari ${file.name}.`);
        if (typeof onImported === "function") await onImported(res.templates?.[0]?.id || null);
    } catch (err) {
        app.toast(`Gagal impor skill: ${err.message}`, true);
    } finally {
        titleEl.textContent = "Import File Skill";
    }
}

function buildImportDropzone(app, onImported) {
    const dz = app.el("div", "skill-dropzone");
    const fileIn = document.createElement("input");
    fileIn.type = "file";
    fileIn.accept = ".md,.txt,.json,.zip";
    fileIn.hidden = true;
    const title = app.el("strong", "", "Import File Skill");
    const hint = app.el("small", "muted", "Tarik file .md / SKILL.md / .json / .txt / .zip ke sini, atau klik untuk memilih (maks. 2 MB)");

    dz.addEventListener("click", () => fileIn.click());
    fileIn.addEventListener("change", () => {
        const f = fileIn.files?.[0];
        fileIn.value = "";
        uploadSkillFile(app, f, title, onImported);
    });
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("is-dragover"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("is-dragover"));
    dz.addEventListener("drop", (e) => {
        e.preventDefault();
        dz.classList.remove("is-dragover");
        uploadSkillFile(app, e.dataTransfer?.files?.[0], title, onImported);
    });
    dz.append(title, hint, fileIn);
    return dz;
}

function buildSkillCatalogItem(app, tpl, activeId, onSelect) {
    const btn = app.el("button", `skill-item-card${tpl.id === activeId ? " active" : ""}`);
    btn.type = "button";
    const head = app.el("div", "skill-item-head");
    head.append(app.el("strong", "", tpl.name), app.el("span", "org-pill mono", tpl.category || "umum"));
    btn.append(
        head,
        app.el("small", "muted", tpl.desk_role || "Agen Muse"),
        app.el("div", "skill-item-snippet", (tpl.role_prompt || "").slice(0, 140)),
    );
    btn.addEventListener("click", () => onSelect(tpl));
    return btn;
}

async function applySkillToSelected(app, tpl, inputs, syncVm, btn) {
    const ids = inputs.filter((c) => c.checked).map((c) => c.value);
    if (!ids.length) { app.toast("Centang minimal 1 agen dulu.", true); return; }
    btn.disabled = true;
    btn.textContent = "Menerapkan…";
    try {
        const r = await app.api(`/api/skills/templates/${tpl.id}/apply-bulk`, {
            method: "POST",
            body: JSON.stringify({ account_ids: ids, sync_vm: syncVm }),
        });
        const vmNote = syncVm ? ` (${r.vm_synced}/${r.applied} ditanam ke VM)` : "";
        app.toast(`Skill ${tpl.name} diterapkan ke ${r.applied} agen${vmNote}.`);
        await app.loadAccounts();
    } catch (err) {
        app.toast(err.message, true);
    } finally {
        btn.disabled = false;
        btn.textContent = "Terapkan ke Agen Terpilih";
    }
}

function buildSkillApplyBox(app, tpl) {
    const box = app.el("div", "detail-section");
    box.append(app.el("h4", "section-mini", "Terapkan ke Agen"));
    const checksWrap = app.el("div", "skill-apply-agents");
    const inputs = (app.accounts || []).map((a) => {
        const lbl = app.el("label", "check-item");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = a.id;
        lbl.append(cb, app.el("span", "", a.name));
        checksWrap.append(lbl);
        return cb;
    });
    if (!inputs.length) checksWrap.append(app.el("small", "muted", "Belum ada akun muse.ai terhubung."));
    const vmLbl = app.el("label", "check-item");
    const vmCb = document.createElement("input");
    vmCb.type = "checkbox";
    vmCb.checked = true;
    vmLbl.append(vmCb, app.el("span", "", "Sekalian tanam ke VM Muse (skills/<slug>/SKILL.md)"));

    const btn = app.el("button", "btn primary sm", "Terapkan ke Agen Terpilih");
    btn.type = "button";
    btn.addEventListener("click", () => applySkillToSelected(app, tpl, inputs, vmCb.checked, btn));
    box.append(checksWrap, vmLbl, btn);
    return box;
}

async function saveSkillForm(app, tpl, fields, onReload) {
    const name = fields.nameIn.value.trim();
    const prompt = fields.promptIn.value.trim();
    if (!name || !prompt) { app.toast("Isi nama skill dan instruksi peran.", true); return; }
    const body = JSON.stringify({
        name,
        category: fields.catIn.value.trim() || "kustom",
        desk_role: fields.roleIn.value.trim() || name,
        role_prompt: prompt,
    });
    try {
        if (!tpl) {
            const r = await app.api("/api/skills/templates", { method: "POST", body });
            app.toast(`Skill ${name} tersimpan.`);
            await onReload(r.template?.id || null);
        } else {
            await app.api(`/api/skills/templates/${tpl.id}`, { method: "PUT", body });
            app.toast(`Skill ${name} diperbarui.`);
            await onReload(tpl.id);
        }
    } catch (err) {
        app.toast(err.message, true);
    }
}

async function deleteSkillItem(app, tpl, onReload) {
    if (!window.confirm(`Hapus skill "${tpl.name}"?`)) return;
    try {
        await app.api(`/api/skills/templates/${tpl.id}`, { method: "DELETE" });
        app.toast(`Skill ${tpl.name} dihapus.`);
        await onReload(null);
    } catch (err) {
        app.toast(err.message, true);
    }
}

function buildSkillEditorPanel(app, tpl, onReload) {
    const card = app.el("div", "bento-cell org-section-card");
    card.append(app.el("h3", "sub-heading", tpl ? `Edit Skill — ${tpl.name}` : "Buat Skill Baru"));
    const fields = {
        nameIn: makeInput("Mis. Riset Kompetitor", tpl?.name || "", 64),
        catIn: makeInput("Mis. coding / desain / riset", tpl?.category || "kustom", 32),
        roleIn: makeInput("Mis. Software Engineer", tpl?.desk_role || "", 48),
        promptIn: document.createElement("textarea"),
    };
    fields.promptIn.rows = 6;
    fields.promptIn.maxLength = 3000;
    fields.promptIn.placeholder = "Instruksi peran & panduan kerja agen saat skill ini diterapkan…";
    fields.promptIn.value = tpl?.role_prompt || "";

    const metaRow = app.el("div", "org-form-row");
    metaRow.append(makeField(app, "Kategori", fields.catIn), makeField(app, "Jabatan Default", fields.roleIn));

    const acts = app.el("div", "row-gap");
    const saveBtn = app.el("button", "btn primary sm", tpl ? "Simpan Perubahan" : "Simpan Skill");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", () => saveSkillForm(app, tpl, fields, onReload));
    acts.append(saveBtn);
    if (tpl) {
        const delBtn = app.el("button", "btn danger sm", "Hapus Skill");
        delBtn.type = "button";
        delBtn.addEventListener("click", () => deleteSkillItem(app, tpl, onReload));
        acts.append(delBtn);
    }
    card.append(makeField(app, "Nama Skill", fields.nameIn), metaRow, makeField(app, "Instruksi Peran / SKILL.md", fields.promptIn), acts);
    if (tpl) card.append(buildSkillApplyBox(app, tpl));
    return card;
}

function filterSkillsList(all, cat, query) {
    const q = (query || "").trim().toLowerCase();
    return all.filter((t) => {
        const catOk = cat === "semua" || (t.category || "umum").toLowerCase() === cat;
        if (!catOk) return false;
        return !q || t.name.toLowerCase().includes(q) || (t.desk_role || "").toLowerCase().includes(q) || (t.role_prompt || "").toLowerCase().includes(q);
    });
}

function buildSkillToolbar(app, box) {
    const toolbar = app.el("div", "skill-toolbar");
    const searchIn = document.createElement("input");
    searchIn.type = "search";
    searchIn.placeholder = "Cari skill, jabatan, atau instruksi…";
    searchIn.value = app._skillSearch || "";
    searchIn.addEventListener("input", () => {
        app._skillSearch = searchIn.value;
        const pos = searchIn.selectionStart;
        app.renderSkillCenterWorkbench();
        const next = box.querySelector("input[type='search']");
        if (next) { next.focus(); next.setSelectionRange(pos, pos); }
    });
    const newBtn = app.el("button", "btn primary sm", "+ Buat Skill");
    newBtn.type = "button";
    newBtn.addEventListener("click", () => app.renderSkillCenterWorkbench(null));
    toolbar.append(searchIn, newBtn);
    return toolbar;
}

function buildSkillCatBar(app, all) {
    const cats = ["semua", ...Array.from(new Set(all.map((t) => (t.category || "umum").toLowerCase())))];
    const bar = app.el("div", "skill-cat-bar");
    for (const c of cats) {
        const chip = app.el("button", `role-chip${app._skillFilterCat === c ? " active" : ""}`, c);
        chip.type = "button";
        chip.addEventListener("click", () => { app._skillFilterCat = c; app.renderSkillCenterWorkbench(); });
        bar.append(chip);
    }
    return bar;
}

const skillCenterMethods = {
    async renderSkillCenterWorkbench(focusId = undefined) {
        const box = document.getElementById("orgPanel");
        if (!box) return;
        const all = (await this.api("/api/skills/templates")).templates || [];
        this._skillTemplates = all;
        this._skillFilterCat = this._skillFilterCat || "semua";
        this._skillSearch = this._skillSearch || "";
        if (focusId !== undefined) this._activeSkillId = focusId;
        if (this._activeSkillId === undefined && all.length) this._activeSkillId = all[0].id;

        const filtered = filterSkillsList(all, this._skillFilterCat, this._skillSearch);
        const left = this.el("div", "bento-cell org-section-card");
        left.append(this.el("h3", "sub-heading", `Katalog Skill (${filtered.length})`));
        const catalog = this.el("div", "skill-catalog");
        if (!filtered.length) catalog.append(this.el("p", "muted", "Tidak ada skill cocok dengan filter."));
        for (const t of filtered) {
            catalog.append(buildSkillCatalogItem(this, t, this._activeSkillId, (p) => this.renderSkillCenterWorkbench(p.id)));
        }
        left.append(catalog);

        const reload = async (id) => { await this.renderSkillCenterWorkbench(id); };
        const selected = this._activeSkillId === null ? null : all.find((t) => t.id === this._activeSkillId) || null;
        const right = this.el("div", "org-col");
        right.append(buildImportDropzone(this, reload), buildSkillEditorPanel(this, selected, reload));

        const split = this.el("div", "skill-split");
        split.append(left, right);
        const wrap = this.el("div", "skill-workbench");
        wrap.append(buildSkillToolbar(this, box), buildSkillCatBar(this, all), split);
        box.replaceChildren(wrap);
    },
};

export function attachSkillCenter(AppClass) {
    Object.assign(AppClass.prototype, skillCenterMethods);
}
