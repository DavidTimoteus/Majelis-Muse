// Usage/quota panel + direct feature actions (split from app.js, v6).
// Methods run with the MuseStudioApp instance as `this`.

export function attachUsage(AppClass) {
    Object.assign(AppClass.prototype, {
    fmtTokens(n) {
        if (n >= 1e6) return `${(n / 1e6).toFixed(2)} jt`;
        if (n >= 1e3) return `${(n / 1e3).toFixed(1)} rb`;
        return String(n);
    },

    async loadUsage() {
        const box = document.getElementById("usagePanel");
        if (!box) return;
        const data = await this.api("/api/usage/sync", { method: "POST" }).catch(() => this.api("/api/usage"));
        box.replaceChildren();
        if (!data.accounts.length) { box.append(this.el("p", "muted", "Belum ada akun.")); return; }
        for (const a of data.accounts) {
            const card = this.el("div", "agent-card");
            const info = this.el("div");
            info.append(this.el("strong", "", a.name));
            info.append(this.el("small", "",
                `Hari ini ≈${this.fmtTokens(a.today.est_tokens)} · 7 hari ≈${this.fmtTokens(a.week.est_tokens)} · ` +
                `30 hari ≈${this.fmtTokens(a.month.est_tokens)} · Total ≈${this.fmtTokens(a.total.est_tokens)} token ` +
                `(${a.total.replies} balasan)`));
            if (a.daily_14d.length) {
                const max = Math.max(...a.daily_14d.map((d) => d.est_tokens), 1);
                const bars = this.el("div", "row-gap");
                for (const d of a.daily_14d) {
                    const bar = this.el("span", "usage-bar");
                    bar.style.height = `${4 + Math.round(28 * d.est_tokens / max)}px`;
                    bar.title = `${d.date}: ≈${this.fmtTokens(d.est_tokens)}`;
                    bars.append(bar);
                }
                info.append(bars);
            }
            if (a.quota && (a.quota.plan || a.quota.weekly_used_pct !== null)) {
                const q = a.quota;
                const bar = (pct) => {
                    const track = this.el("div", "quota-track");
                    const fill = this.el("div", "quota-fill");
                    fill.style.width = `${pct ?? 0}%`;
                    track.append(fill);
                    return track;
                };
                if (q.plan || q.weekly_used_pct !== null) {
                    info.append(this.el("small", "", `${q.plan || "Plan"} · ${q.weekly_used_pct ?? "-"}% used` +
                        (q.weekly_reset ? ` · Weekly limit resets on ${q.weekly_reset}` : "")));
                    info.append(bar(q.weekly_used_pct));
                }
                if (q.additional_used_pct !== null || q.additional_left) {
                    info.append(this.el("small", "", `Additional tokens · ${q.additional_used_pct ?? "-"}% used` +
                        (q.additional_left ? ` (${q.additional_left} tokens left)` : "") +
                        (q.additional_expiry ? ` · ${q.additional_expiry}` : "")));
                    info.append(bar(q.additional_used_pct));
                }
                info.append(this.el("small", "muted", `Snapshot resmi ${a.quota_snapshot.created_at.slice(0, 16).replace("T", " ")}`));
            } else if (a.quota_snapshot) {
                info.append(this.el("small", "", `Kuota resmi (${a.quota_snapshot.created_at.slice(0, 16).replace("T", " ")}): ${a.quota_snapshot.report.slice(0, 220)}`));
            }
            card.append(info);
            box.append(card);
        }
    },

    async runFeature(account, action) {
        if (action !== "quota") {
            const box = document.getElementById("usagePanel");
            box.replaceChildren(this.el("p", "muted", "Membaca langsung dari Muse..."));
            try {
                const r = await this.api(
                    `/api/accounts/${encodeURIComponent(account.id)}/direct/${action}`,
                    { method: "POST" });
                const card = this.el("div", "usage-card");
                card.append(this.el("strong", "", `${account.name} — ${action} (langsung, tanpa token)`));
                for (const line of r.lines || []) card.append(this.el("div", "usage-line", line));
                for (const [m, e] of Object.entries(r.errors || {})) {
                    card.append(this.el("small", "muted", `${m}: ${e}`));
                }
                box.replaceChildren(card);
            } catch (err) {
                box.replaceChildren(this.el("p", "muted", `Gagal langsung: ${err.message}`));
            }
            return;
        }
        const box = document.getElementById("usagePanel");
        box.replaceChildren(this.el("p", "muted", "Sinkron kuota langsung dari muse.ai (tanpa pesan ke agent)..."));
        try {
            await this.api(`/api/accounts/${encodeURIComponent(account.id)}/quota-sync`,
                           { method: "POST" });
            await this.loadUsage();
        } catch (err) {
            const card = this.el("div", "usage-card");
            card.append(this.el("strong", "", `${account.name} — kuota langsung belum terbaca`));
            card.append(this.el("p", "muted",
                "Endpoint kuota muse.ai belum menjawab untuk akun ini. " +
                "Tidak ada pesan yang dikirim ke agent dan tidak ada token terpakai."));
            const btn = this.el("button", "btn btn-ghost", "Minta agent laporkan (pakai token)");
            btn.addEventListener("click", async () => {
                const r = await this.api(`/api/accounts/${encodeURIComponent(account.id)}/feature`, {
                    method: "POST", body: JSON.stringify({ action: "quota" }),
                });
                this.closeDrawer();
                await this.loadRooms();
                await this.selectRoom(r.room_id);
            });
            card.append(btn);
            box.replaceChildren(card);
        }
    }
    });
}
