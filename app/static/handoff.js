// Best-Quota Cross-Account Handoff & Resilience Controls (v8.8)
// Strictly safe DOM construction (zero dynamic HTML string assignment).

const BREAKER_LABELS = {
    closed: "Normal",
    open: "Cooldown",
    half_open: "Siap Uji Ulang",
};

function formatBreakerMeta(b) {
    if (!b) return "Status circuit normal.";
    if (b.state === "open") {
        const mins = Math.max(1, Math.ceil((b.remaining_seconds || 0) / 60));
        return `Jalur ditahan (${b.last_domain || "error"}) · coba lagi ~${mins} mnt`;
    }
    if (b.state === "half_open") {
        return `Masa cooldown selesai (${b.last_domain || "error"}) · siap 1× uji ulang`;
    }
    if (b.fail_streak > 0) {
        return `${b.fail_streak}× kendala sementara (belum cooldown)`;
    }
    return "Tidak ada gangguan berulang.";
}

function renderCandidateList(app, box, candidates, selectedRef) {
    box.replaceChildren();
    if (!candidates.length) {
        box.append(app.el("p", "muted", "Belum ada akun muse.ai lain yang bisa menerima handoff."));
        return;
    }
    for (const c of candidates) {
        const item = app.el("button", `handoff-item${c.id === selectedRef.id ? " active" : ""}${c.eligible ? "" : " is-dim"}`);
        item.type = "button";
        item.disabled = !c.eligible;
        const head = app.el("div", "row-between");
        const title = app.el("strong", "", c.name);
        const badge = app.el("span", `org-pill mono ${c.eligible ? "ok" : "danger"}`, c.eligible ? `Skor ${Math.round(c.score)}` : "Cooldown");
        head.append(title, badge);
        const sub = app.el("div", "handoff-tags");
        for (const tag of c.reason_tags || []) sub.append(app.el("span", "handoff-tag mono", tag));
        item.append(head, app.el("small", "muted", c.desk_role || "Agen Muse"), sub);
        item.addEventListener("click", () => {
            selectedRef.id = c.id;
            box.querySelectorAll(".handoff-item").forEach((n) => n.classList.remove("active"));
            item.classList.add("active");
        });
        box.append(item);
    }
}

const handoffMethods = {
    async openHandoffModal() {
        const room = this.currentRoom?.();
        if (!room || room.kind !== "direct" || !room.members?.length) {
            this.toast("Handoff 1-klik tersedia pada ruang chat 1-on-1.", true);
            return;
        }
        const sourceId = room.members[0].id;
        const err = document.getElementById("hoErr");
        const list = document.getElementById("hoCandidates");
        const sumIn = document.getElementById("hoSummary");
        const instIn = document.getElementById("hoInstruction");
        const submitBtn = document.getElementById("hoSubmitBtn");
        if (err) err.textContent = "";
        if (instIn) instIn.value = "";
        if (sumIn) sumIn.value = "";
        if (list) list.replaceChildren(this.el("small", "muted", "Menghitung kuota & kesehatan akun lain…"));
        this._handoffTargetRef = { id: "" };
        this.openModal("handoffModal");

        try {
            const url = `/api/accounts/${encodeURIComponent(sourceId)}/handoff-candidates?room_id=${encodeURIComponent(room.id)}`;
            const r = await this.api(url);
            const candidates = r.candidates || [];
            const firstOk = candidates.find((c) => c.eligible);
            this._handoffTargetRef.id = firstOk ? firstOk.id : "";
            if (list) renderCandidateList(this, list, candidates, this._handoffTargetRef);
            if (sumIn) sumIn.value = r.summary_preview || "";
            if (submitBtn) submitBtn.disabled = !firstOk;
        } catch (e) {
            if (err) err.textContent = e.message;
            if (submitBtn) submitBtn.disabled = true;
        }
    },

    async submitHandoff() {
        const room = this.currentRoom?.();
        const err = document.getElementById("hoErr");
        const targetId = this._handoffTargetRef?.id || "";
        const submitBtn = document.getElementById("hoSubmitBtn");
        if (!room || !targetId) {
            if (err) err.textContent = "Pilih akun tujuan yang aktif terlebih dahulu.";
            return;
        }
        if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Memindahkan…"; }
        try {
            const res = await this.api(`/api/rooms/${encodeURIComponent(room.id)}/handoff`, {
                method: "POST",
                body: JSON.stringify({
                    target_account_id: targetId,
                    summary_override: document.getElementById("hoSummary")?.value.trim() || "",
                    instruction: document.getElementById("hoInstruction")?.value.trim() || "",
                    send_now: true,
                }),
            });
            this.closeModal("handoffModal");
            this.toast(`Konteks dipindahkan ke ${res.target_name}.`);
            await this.loadRooms();
            await this.selectRoom(res.target_room_id);
        } catch (e) {
            if (err) err.textContent = e.message;
        } finally {
            if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Pindah & Lanjut"; }
        }
    },

    buildResilienceBox(account) {
        const box = this.el("div", "detail-section resilience-box");
        const head = this.el("div", "row-between");
        const badge = this.el("span", "cb-pill mono", "Memuat…");
        head.append(this.el("h4", "section-mini", "Circuit Breaker & Auto-Failover"), badge);
        const meta = this.el("small", "muted", "Memeriksa status ketahanan akun & pool proxy…");
        const acts = this.el("div", "row-gap");

        const foBtn = this.el("button", "btn soft sm", "Auto-Failover Proxy");
        foBtn.type = "button";
        foBtn.addEventListener("click", async () => {
            foBtn.disabled = true;
            foBtn.textContent = "Mencari proxy…";
            try {
                const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/proxy/auto-failover`, { method: "POST" });
                this.toast(r.ok ? `Proxy diganti ke ${r.new_proxy_label} (${r.region}, skor ${r.score}).` : r.detail, !r.ok);
                if (r.ok) await this.loadAccounts();
            } catch (e) { this.toast(e.message, true); } finally {
                foBtn.disabled = false;
                foBtn.textContent = "Auto-Failover Proxy";
            }
        });

        const resetBtn = this.el("button", "btn soft sm", "Reset Cooldown");
        resetBtn.type = "button";
        resetBtn.addEventListener("click", async () => {
            resetBtn.disabled = true;
            try {
                await this.api("/api/resilience/breakers/reset", {
                    method: "POST",
                    body: JSON.stringify({ scope: "account", target_id: account.id }),
                });
                this.toast(`Cooldown ${account.name} direset.`);
                badge.textContent = "Normal";
                badge.className = "cb-pill mono ok";
                meta.textContent = "Tidak ada gangguan berulang.";
            } catch (e) { this.toast(e.message, true); } finally { resetBtn.disabled = false; }
        });

        acts.append(foBtn, resetBtn);
        box.append(head, meta, acts);

        this.api("/api/resilience/status").then((st) => {
            const b = (st.account_breakers || []).find((x) => x.target_id === account.id);
            const state = b?.state || "closed";
            badge.textContent = BREAKER_LABELS[state] || state;
            badge.className = `cb-pill mono ${state === "closed" ? "ok" : (state === "open" ? "danger" : "warn")}`;
            const warm = ` · Tunnel aktif: ${st.warm_tunnels ?? 0}/${st.max_open_tunnels ?? 10}`;
            const standby = st.standby_proxy ? ` · Standby: ${st.standby_proxy.label} (${st.standby_proxy.region})` : "";
            meta.textContent = formatBreakerMeta(b) + warm + standby;
        }).catch(() => {
            badge.textContent = "—";
            meta.textContent = "Gagal membaca status circuit breaker.";
        });
        return box;
    },
};

export function attachHandoff(AppClass) {
    Object.assign(AppClass.prototype, handoffMethods);
}
