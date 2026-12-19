// Full-Stage App Shell Views + Master-Detail Agent Hub + 3-Layer Referral Card (v6.9)
// Strictly safe DOM construction (no HTML string injection).

const VIEW_PAGES = ["agents", "quota", "org", "network", "security"];

function showToast(app, msg, isError = false) {
    const el = document.getElementById("studioToast");
    if (!el || !msg) return;
    el.textContent = msg;
    el.classList.toggle("error", Boolean(isError));
    el.hidden = false;
    clearTimeout(app._toastTimer);
    app._toastTimer = setTimeout(() => { el.hidden = true; }, 4200);
}

function buildProbeTable(app, probeData) {
    const wrap = app.el("div", "probe-list");
    const region = probeData.region || "US";
    wrap.append(app.el("small", "muted", `Diagnostik read-only (region ${region}) — tidak membocorkan cookie:`));
    for (const p of probeData.probes || []) {
        const row = app.el("div", "probe-row mono");
        const statusCls = p.matched_code ? "probe-ok" : (p.status === 200 ? "probe-warn" : "probe-muted");
        row.append(app.el("span", "probe-path", p.path));
        row.append(app.el("span", statusCls, p.status ? `${p.status}` : "ERR"));
        row.append(app.el("small", "muted", p.note || p.content_type || "-"));
        wrap.append(row);
    }
    return wrap;
}

export function attachViews(AppClass) {
    Object.assign(AppClass.prototype, {
        toast(msg, isError = false) {
            showToast(this, msg, isError);
        },

        switchView(viewId = "chat") {
            const valid = viewId === "chat" || VIEW_PAGES.includes(viewId) ? viewId : "chat";
            this.activeView = valid;
            document.querySelectorAll("[data-view]").forEach((btn) => {
                const active = btn.dataset.view === valid;
                btn.classList.toggle("active", active);
                btn.setAttribute("aria-current", active ? "page" : "false");
            });

            const rail = document.getElementById("studioRail");
            const empty = document.getElementById("emptyState");
            const ws = document.getElementById("workspaceView");
            const pages = document.getElementById("studioPages");
            const shell = document.querySelector(".studio-shell");
            if (shell) shell.dataset.activeView = valid;
            this.toggleMobileRail(false);

            if (valid === "chat") {
                if (rail) rail.hidden = false;
                if (pages) pages.hidden = true;
                const hasRoom = Boolean(this.currentRoomId && this.rooms.some((r) => r.id === this.currentRoomId));
                if (empty) empty.hidden = hasRoom;
                if (ws) ws.hidden = !hasRoom;
                return;
            }

            if (rail) rail.hidden = true;
            if (empty) empty.hidden = true;
            if (ws) ws.hidden = true;
            if (pages) pages.hidden = false;
            for (const name of VIEW_PAGES) {
                const pane = document.getElementById(`page-${name}`);
                if (pane) pane.hidden = name !== valid;
            }

            if (valid === "agents") this.renderAgentsView();
            if (valid === "quota") { this.loadUsage(false); this.renderReferralOverview(); }
            if (valid === "network") { this.loadProxies(); this.loadWireGuard(); }
            if (valid === "org" && !document.getElementById("orgPanel")?.childElementCount) {
                this.loadDashboard().catch(() => {});
            }
        },

        renderAgentsView() {
            this.renderAgentCards();
        },

        renderAgentCards() {
            const listCol = document.getElementById("agentsListCol");
            const detailCol = document.getElementById("agentDetailCol");
            const countBadge = document.getElementById("agentsCountBadge");
            if (!listCol || !detailCol) return;

            if (countBadge) {
                const online = this.accounts.filter((a) => a.status === "online").length;
                countBadge.textContent = this.accounts.length
                    ? `${this.accounts.length} akun · ${online} VM online`
                    : "Belum ada akun";
            }

            listCol.replaceChildren();
            if (!this.accounts.length) {
                listCol.append(this.el("p", "muted", "Belum ada akun muse.ai."));
                detailCol.replaceChildren(
                    this.el("h3", "sub-heading", "Mulai Hubungkan Agen"),
                    this.el("p", "muted", "Klik + Tambah Agen di atas untuk menempel cookie muse.ai atau login Email/OTP."),
                );
                return;
            }

            if (!this.selectedAgentId || !this.accounts.some((a) => a.id === this.selectedAgentId)) {
                this.selectedAgentId = this.accounts[0].id;
            }

            this.accounts.forEach((a, idx) => {
                const active = a.id === this.selectedAgentId;
                const card = this.el("button", `agent-list-item${active ? " active" : ""}`);
                card.type = "button";
                card.append(this.avatarNode(a, idx, 38));
                const meta = this.el("div", "agent-list-meta");
                meta.append(this.el("strong", "", a.name));
                const roleLine = a.desk_role || "Agen Muse";
                meta.append(this.el("small", "muted", a.referral_code ? `${roleLine} · Ref ${a.referral_code}` : roleLine));
                const u = this.usageById?.[a.id];
                if (u) meta.append(this.buildMiniQuotaEl(u));
                const dot = this.el("span", `status-dot${a.status === "online" ? " online" : ""}`);
                dot.title = a.status === "online" ? "VM online" : (a.last_error || "siap");
                card.append(meta, dot);
                card.addEventListener("click", () => {
                    this.selectedAgentId = a.id;
                    this.renderAgentsView();
                });
                listCol.append(card);
            });

            const selectedIdx = this.accounts.findIndex((a) => a.id === this.selectedAgentId);
            const selected = this.accounts[selectedIdx];
            if (selected) this.renderAgentDetail(detailCol, selected, selectedIdx);
        },

        renderAgentDetail(box, a, idx) {
            box.replaceChildren();
            const head = this.el("div", "detail-head");
            const idWrap = this.el("div", "agent-card-left");
            idWrap.append(this.avatarNode(a, idx, 46));
            const meta = this.el("div");
            meta.append(this.el("h3", "", a.name));
            const vmTag = a.vm_id ? `VM ${a.vm_id.slice(0, 8)}` : "VM siap";
            const statusText = a.status === "online"
                ? `${a.desk_role || "Agen"} · ${vmTag} · online`
                : (a.last_error ? `Kendala: ${a.last_error.slice(0, 68)}` : `${a.desk_role || "Agen"} · ${a.hint || "siap"}`);
            meta.append(this.el("small", "muted", statusText));
            idWrap.append(meta);

            const headActs = this.el("div", "agent-card-acts");
            const editBtn = this.el("button", "btn soft sm", "Edit");
            editBtn.type = "button";
            editBtn.addEventListener("click", () => this.startEditAccount(a));
            const testBtn = this.el("button", "btn primary sm", "Uji VM");
            testBtn.type = "button";
            testBtn.addEventListener("click", async () => {
                testBtn.textContent = "…";
                try {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" });
                    this.toast(`${a.name}: ${r.detail}`, !r.ok);
                    testBtn.textContent = r.ok ? "OK" : "Gagal";
                    await this.loadAccounts();
                } catch (e) {
                    this.toast(e.message, true);
                    testBtn.textContent = "Uji VM";
                }
            });
            headActs.append(editBtn, testBtn, this.buildAgentMoreMenu(a));
            head.append(idWrap, headActs);

            const activeTab = this.agentDetailTab || "profile";
            const tabs = this.el("div", "detail-tabs");
            tabs.setAttribute("role", "tablist");
            for (const [id, label] of [
                ["profile", "Profil"],
                ["quota", "Kuota & Referral"],
                ["network", "Jaringan"],
                ["perms", "Izin & Alat"],
            ]) {
                const t = this.el("button", `tab-pill${activeTab === id ? " active" : ""}`, label);
                t.type = "button";
                t.setAttribute("role", "tab");
                t.setAttribute("aria-selected", String(activeTab === id));
                t.addEventListener("click", () => {
                    this.agentDetailTab = id;
                    this.renderAgentDetail(box, a, idx);
                });
                tabs.append(t);
            }

            const body = this.el("div", "detail-body");
            const featOut = this.el("div", "agent-feature-out");
            featOut.hidden = true;

            if (activeTab === "profile") this.fillDetailProfile(body, a, featOut);
            else if (activeTab === "quota") this.fillDetailQuotaReferral(body, a, featOut);
            else if (activeTab === "network") this.fillDetailNetwork(body, a);
            else this.fillDetailPerms(body, a, featOut);

            body.append(featOut);
            box.append(head, tabs, body);
        },

        fillDetailProfile(body, a, featOut) {
            const info = this.el("div", "detail-kv");
            info.append(
                this.el("small", "muted", `Peran organisasi: ${a.org_role === "mandor" ? "Mandor" : "Karyawan"}`),
                this.el("small", "muted", `Maskot cadangan: ${a.avatar_style || "cat"}`),
            );
            if (a.role_prompt) info.append(this.el("p", "muted", `Instruksi: ${a.role_prompt}`));
            body.append(info);

            const acts = this.el("div", "row-gap");
            const upBtn = this.el("button", "btn soft sm", "Unggah Foto Avatar");
            upBtn.type = "button";
            upBtn.addEventListener("click", () => this.pickAvatarFile(a));
            const aiAvBtn = this.el("button", "btn soft sm", "Minta Agent Pilih Avatar");
            aiAvBtn.type = "button";
            aiAvBtn.addEventListener("click", () => this.runFeature(a, "avatar", featOut));
            const wakeBtn = this.el("button", "btn soft sm", "Bangunkan VM");
            wakeBtn.type = "button";
            wakeBtn.addEventListener("click", async () => {
                const r = await this.api(`/api/accounts/${encodeURIComponent(a.id)}/wake`, { method: "POST" });
                this.toast(`${a.name}: ${r.detail || "Wake dikirim"}`, !r.ok);
            });
            acts.append(upBtn, aiAvBtn, wakeBtn);
            body.append(acts);
        },

        fillDetailQuotaReferral(body, a, featOut) {
            const u = this.usageById?.[a.id];
            const qBox = this.el("div", "detail-section");
            qBox.append(this.el("h4", "section-mini", "Kuota & Pemakaian Token"));
            if (u) {
                qBox.append(this.buildUsageCard(u, true));
            } else {
                qBox.append(this.el("p", "muted", "Belum ada data token lokal. Buka halaman Kuota untuk sync."));
            }
            const qActs = this.el("div", "row-gap");
            const askBtn = this.el("button", "btn primary sm", "Cek Kuota via Agent");
            askBtn.type = "button";
            askBtn.addEventListener("click", () => this.askAgentForQuota(a));
            const syncBtn = this.el("button", "btn soft sm", "Coba Sync Langsung");
            syncBtn.type = "button";
            syncBtn.addEventListener("click", () => this.runFeature(a, "quota", featOut));
            qActs.append(askBtn, syncBtn);
            qBox.append(qActs);
            body.append(qBox);

            body.append(this.buildReferralCard(a, { compact: false }));
        },

        fillDetailNetwork(body, a) {
            const sec = this.el("div", "detail-section");
            sec.append(this.el("h4", "section-mini", "Koneksi & Proxy Akun"));
            const proxyLine = a.proxy_url ? a.proxy_url : "Langsung (tanpa proxy khusus)";
            const ipLine = a.last_exit_ip
                ? `Exit IP terakhir: ${a.last_exit_ip}${a.last_exit_country ? " (" + a.last_exit_country + ")" : ""}`
                : "Exit IP belum diuji";
            sec.append(
                this.el("div", "detail-kv-line mono", proxyLine),
                this.el("small", "muted", ipLine),
            );
            const acts = this.el("div", "row-gap");
            const testBtn = this.el("button", "btn primary sm", a.proxy_url ? "Tes Rute Proxy" : "Atur Proxy…");
            testBtn.type = "button";
            testBtn.addEventListener("click", () => this.runAgentProxyTest(a));
            const poolBtn = this.el("button", "btn soft sm", "Buka Pool Proxy & VPN");
            poolBtn.type = "button";
            poolBtn.addEventListener("click", () => this.switchView("network"));
            acts.append(testBtn, poolBtn);
            sec.append(acts);
            body.append(sec);
        },

        fillDetailPerms(body, a, featOut) {
            const sec = this.el("div", "detail-section");
            sec.append(this.el("h4", "section-mini", "Izin & Alat Langsung (0 Token)"));
            const aaRow = this.el("div", "row-gap");
            const aaBtn = this.el("button", `btn sm ${a.auto_allow ? "primary" : "soft"}`, a.auto_allow ? "Auto-Approve: ON" : "Auto-Approve: OFF");
            aaBtn.type = "button";
            aaBtn.addEventListener("click", async () => {
                try {
                    await this.api(`/api/accounts/${encodeURIComponent(a.id)}/auto-allow`, {
                        method: "POST", body: JSON.stringify({ on: !a.auto_allow }),
                    });
                    await this.loadAccounts();
                    this.toast(`Auto-Approve ${a.name}: ${!a.auto_allow ? "aktif" : "mati"}.`);
                } catch (e) { this.toast(e.message, true); }
            });
            const credBtn = this.el("button", "btn soft sm", "Kotak Kredensial");
            credBtn.type = "button";
            credBtn.addEventListener("click", () => this.openCredentialBoxForm(a, featOut));
            aaRow.append(aaBtn, credBtn);
            sec.append(aaRow);

            const directRow = this.el("div", "row-gap");
            for (const [action, label] of [["status", "Status"], ["goals", "Goal"], ["schedules", "Jadwal"], ["health", "Kesehatan VM"]]) {
                const b = this.el("button", "btn soft sm", label);
                b.type = "button";
                b.addEventListener("click", () => this.runFeature(a, action, featOut));
                directRow.append(b);
            }
            sec.append(directRow);
            body.append(sec);
        },

        buildReferralCard(account) {
            const card = this.el("div", "detail-section referral-card");
            const head = this.el("div", "row-between");
            head.append(this.el("h4", "section-mini", `Kode Referral — ${account.name}`));
            const codeVal = account.referral_code || "";
            if (codeVal) {
                const copyBtn = this.el("button", "btn soft sm", "Salin");
                copyBtn.type = "button";
                copyBtn.addEventListener("click", async () => {
                    await navigator.clipboard.writeText(codeVal).catch(() => {});
                    copyBtn.textContent = "Tersalin ✓";
                    setTimeout(() => { copyBtn.textContent = "Salin"; }, 1800);
                });
                head.append(copyBtn);
            }
            card.append(head);

            const display = this.el("div", "referral-code mono", codeVal || "Belum tersimpan");
            card.append(display);
            const metaParts = [];
            if (account.referral_uses_left !== null && account.referral_uses_left !== undefined) {
                metaParts.push(`${account.referral_uses_left} sisa pakai`);
            }
            if (account.referral_reward) metaParts.push(account.referral_reward);
            if (account.referral_updated_at) metaParts.push(`diperbarui ${account.referral_updated_at.slice(0, 10)}`);
            if (metaParts.length) card.append(this.el("small", "muted", metaParts.join(" · ")));

            card.append(this.el("small", "muted", "Aturan Muse: klaim kode invite di Settings → General dalam 48 jam setelah akun dibuat (bonus ~1B token)."));

            const probeOut = this.el("div", "probe-out");
            probeOut.hidden = true;

            const acts = this.el("div", "row-gap");
            const fetchBtn = this.el("button", "btn soft sm", "Cek Otomatis");
            fetchBtn.type = "button";
            fetchBtn.addEventListener("click", async () => {
                fetchBtn.textContent = "Mengecek…";
                try {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/referral`, { method: "POST" });
                    const ref = r.referral || {};
                    this.toast(`${account.name}: kode ${ref.code} (${ref.source || "ok"}).`);
                    await this.loadAccounts();
                    this.renderReferralOverview();
                } catch (e) {
                    this.toast(e.message, true);
                } finally {
                    fetchBtn.textContent = "Cek Otomatis";
                }
            });
            const agentBtn = this.el("button", "btn primary sm", "Cek via Agent");
            agentBtn.type = "button";
            agentBtn.addEventListener("click", async () => {
                try {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
                        method: "POST", body: JSON.stringify({ action: "referral" }),
                    });
                    this.toast(`Permintaan kode referral dikirim ke ${account.name}.`);
                    this.switchView("chat");
                    await this.loadRooms();
                    await this.selectRoom(r.room_id);
                } catch (e) { this.toast(e.message, true); }
            });
            const probeBtn = this.el("button", "btn soft sm", "Probe Endpoint");
            probeBtn.type = "button";
            probeBtn.addEventListener("click", async () => {
                probeOut.hidden = false;
                probeOut.replaceChildren(this.el("small", "muted", "Memeriksa status HTTP kandidat endpoint muse.ai…"));
                try {
                    const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/referral/probe`);
                    probeOut.replaceChildren(buildProbeTable(this, r));
                } catch (e) {
                    probeOut.replaceChildren(this.el("small", "error-line", e.message));
                }
            });
            acts.append(fetchBtn, agentBtn, probeBtn);
            card.append(acts);

            const form = this.el("div", "cred-inline-form");
            const codeIn = document.createElement("input");
            codeIn.type = "text";
            codeIn.maxLength = 32;
            codeIn.placeholder = "Tempel kode referral manual…";
            codeIn.value = codeVal;
            const saveBtn = this.el("button", "btn soft sm", "Simpan Manual");
            saveBtn.type = "button";
            saveBtn.addEventListener("click", async () => {
                try {
                    await this.api(`/api/accounts/${encodeURIComponent(account.id)}/referral`, {
                        method: "PUT",
                        body: JSON.stringify({ code: codeIn.value.trim(), uses_left: account.referral_uses_left, reward: account.referral_reward || "" }),
                    });
                    this.toast(codeIn.value.trim() ? `Kode referral ${account.name} tersimpan.` : `Kode referral ${account.name} dihapus.`);
                    await this.loadAccounts();
                    this.renderReferralOverview();
                } catch (e) { this.toast(e.message, true); }
            });
            form.append(codeIn, saveBtn);
            card.append(form, probeOut);
            return card;
        },

        renderReferralOverview() {
            const box = document.getElementById("referralOverview");
            const sum = document.getElementById("quotaSummaryStrip");
            if (sum) {
                sum.replaceChildren();
                const online = this.accounts.filter((a) => a.status === "online").length;
                const savedRefs = this.accounts.filter((a) => a.referral_code).length;
                const todayTok = Object.values(this.usageById || {}).reduce((acc, u) => acc + (u.today?.est_tokens || 0), 0);
                for (const [label, val] of [
                    ["Akun Terhubung", String(this.accounts.length)],
                    ["VM Online", String(online)],
                    ["Referral Tersimpan", `${savedRefs}/${this.accounts.length}`],
                    ["Token Hari Ini", `≈${this.fmtTokens(todayTok)}`],
                ]) {
                    const chip = this.el("div", "kpi-chip");
                    chip.append(this.el("small", "muted", label), this.el("strong", "mono", val));
                    sum.append(chip);
                }
            }
            if (!box) return;
            box.replaceChildren();
            if (!this.accounts.length) {
                box.append(this.el("p", "muted", "Belum ada akun muse.ai."));
                return;
            }
            for (const a of this.accounts) {
                box.append(this.buildReferralCard(a));
            }
        },
    });
}
