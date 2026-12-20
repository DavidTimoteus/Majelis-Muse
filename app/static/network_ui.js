// Proxy Pool, Leak Test, Xray Import & WireGuard/sing-box UI (extracted from app.js, v9.3.0)
// Safe DOM construction only.

const networkMethods = {
    buildProxyCard(p) {
        const row = this.el("div", "agent-card");
        const owner = this.accounts.find((a) => a.id === p.assigned_account_id);
        const health = [];
        if (p.last_status === "ok") health.push(`TLS OK · ${p.last_latency_ms}ms`);
        else if (p.last_status === "error") health.push("TLS Gagal");
        if (p.last_ip) health.push(`${p.last_ip}${p.last_country ? ` (${p.last_country})` : ""}`);
        row.append(this.el("strong", "", `${p.label} · ${p.region}`));
        row.append(this.el("small", "muted",
            (owner ? `Dipakai ${owner.name}` : "Bebas") + (health.length ? ` · ${health.join(" · ")}` : "")));
        const acts = this.el("div", "row-gap");
        const testBtn = this.el("button", "btn soft sm", "Tes IP");
        testBtn.type = "button";
        testBtn.addEventListener("click", () => this.testPoolProxy(p));
        const sel = document.createElement("select");
        for (const a of this.accounts) {
            const opt = document.createElement("option");
            opt.value = a.id; opt.textContent = a.name; sel.append(opt);
        }
        const assign = this.el("button", "btn soft sm", "Pasang ke Akun");
        assign.type = "button";
        assign.addEventListener("click", async () => {
            await this.api(`/api/accounts/${encodeURIComponent(sel.value)}/assign-proxy`,
                { method: "POST", body: JSON.stringify({ proxy_id: p.id }) });
            this.setDrawerStatus(`Proxy ${p.label} dipasang & tunnel akun di-reset.`);
            await Promise.all([this.loadAccounts(), this.loadProxies()]);
        });
        const del = this.el("button", "btn danger sm", "Hapus");
        del.type = "button";
        del.addEventListener("click", async () => {
            await this.api(`/api/proxies/${encodeURIComponent(p.id)}`, { method: "DELETE" });
            await this.loadProxies();
        });
        acts.append(testBtn, sel, assign, del);
        row.append(acts);
        return row;
    },

    async checkAllProxies() {
        this.setDrawerStatus("Menguji TLS ketat ke https://muse.ai untuk semua proxy…");
        try {
            const r = await this.api("/api/proxies/check-all", { method: "POST" });
            this.setDrawerStatus(`Uji TLS selesai: ${r.ok_count}/${r.checked} lolos muse.ai (${r.failed_count} rusak).`, r.failed_count > 0);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Uji TLS massal gagal: ${err.message}`, true);
        }
    },

    _renderLeakResult(box, r) {
        if (!box) return;
        const cls = r.ok ? "ok" : (r.leaking ? "danger" : "warn");
        box.className = `leak-result ${cls}`;
        const details = `Direct: ${r.direct_ip || "?"} (${r.direct_country || "?"}) · Proxy: ${r.proxy_ip || "—"} (${r.proxy_country || "?"}) · ${r.dns_mode} · ${r.latency_ms}ms`;
        box.replaceChildren(
            this.el("strong", "", r.verdict || (r.ok ? "AMAN" : "Periksa koneksi")),
            this.el("small", "mono muted", details),
        );
    },

    async runLeakTest() {
        const box = document.getElementById("leakTestResult");
        const proxyUrl = (document.getElementById("proxyUrl")?.value || "").trim();
        const acctId = !proxyUrl ? (this.accounts.find((a) => a.proxy_url)?.id || "") : "";
        if (box) {
            box.hidden = false;
            box.className = "leak-result";
            box.textContent = "Membandingkan IP asli perangkat vs Exit IP proxy & TLS muse.ai…";
        }
        try {
            const r = await this.api("/api/network/leak-test", {
                method: "POST",
                body: JSON.stringify({ account_id: acctId, proxy_url: proxyUrl }),
            });
            this._renderLeakResult(box, r);
        } catch (err) {
            if (box) { box.className = "leak-result danger"; box.textContent = `Leak test gagal: ${err.message}`; }
        }
    },

    async importXrayUri() {
        const label = (document.getElementById("xrayLabel")?.value || "").trim();
        const region = document.getElementById("xrayRegion")?.value || "SG";
        const uri = (document.getElementById("xrayUri")?.value || "").trim();
        if (!uri) { this.setDrawerStatus("Tempel link vless:// atau vmess:// terlebih dahulu.", true); return; }
        try {
            const r = await this.api("/api/network/xray-import", {
                method: "POST",
                body: JSON.stringify({ label, region, uri }),
            });
            document.getElementById("xrayLabel").value = "";
            document.getElementById("xrayUri").value = "";
            this.setDrawerStatus(r.bridge?.detail || `Link ${r.kind.toUpperCase()} siap di ${r.socks_url}`, !r.bridge?.ok);
            await Promise.all([this.loadProxies(), this.loadWireGuard()]);
        } catch (err) {
            this.setDrawerStatus(`Gagal impor link: ${err.message}`, true);
        }
    },

    async pruneDeadProxies() {
        this.setDrawerStatus("Membuang proxy yang gagal TLS muse.ai…");
        try {
            const r = await this.api("/api/proxies/prune-dead", { method: "POST", body: JSON.stringify({ check_first: false }) });
            const extra = r.skipped_assigned?.length ? ` (${r.skipped_assigned.length} masih dipakai akun — dilewati)` : "";
            this.setDrawerStatus(`Dihapus: ${r.removed} proxy rusak · Tersisa: ${r.kept} proxy sehat${extra}.`);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Gagal membuang proxy rusak: ${err.message}`, true);
        }
    },

    async testPoolProxy(p) {
        this.setDrawerStatus(`Mengecek Exit IP ${p.label}…`);
        try {
            const r = await this.api(`/api/proxies/${encodeURIComponent(p.id)}/test`, { method: "POST" });
            const advice = r.region_advice ? ` · ⚠ ${r.region_advice}` : "";
            const txt = r.ok
                ? `${p.label}: IP ${r.exit_ip} (${r.country || "?"}) · ${r.latency_ms}ms · ${r.dns_mode}${advice}`
                : `${p.label} gagal: ${r.error || "tidak terjangkau"}`;
            this.setDrawerStatus(txt, !r.ok || r.is_datacenter || !r.rollout_supported);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Tes ${p.label} gagal: ${err.message}`, true);
        }
    },

    buildWgCard(t) {
        const card = this.el("div", "agent-card");
        card.append(this.el("strong", "", `${t.label} · ${t.region} · 127.0.0.1:${t.local_port}`));
        card.append(this.el("small", "muted", `Endpoint: ${t.endpoint} → otomatis masuk Pool Proxy (socks5h)`));
        const del = this.el("button", "btn danger sm", "Hapus Tunnel");
        del.type = "button";
        del.addEventListener("click", async () => {
            await this.api(`/api/wireguard/${encodeURIComponent(t.id)}`, { method: "DELETE" });
            await Promise.all([this.loadWireGuard(), this.loadProxies()]);
        });
        card.append(del);
        return card;
    },

    async loadWireGuard() {
        const box = document.getElementById("wgPanel");
        const statusEl = document.getElementById("wgStatusLine");
        const installBtn = document.getElementById("installSingBoxBtn");
        if (!box || !statusEl) return;
        const data = await this.api("/api/wireguard").catch(() => ({ tunnels: [], bridge: {} }));
        const b = data.bridge || {};
        if (installBtn) installBtn.hidden = Boolean(b.binary_found);
        statusEl.textContent = b.running
            ? `sing-box AKTIF (PID ${b.pid}) · ${b.tunnel_count} tunnel fail-closed`
            : (b.binary_found
                ? `sing-box siap (${b.binary_path}) · belum ada tunnel aktif`
                : "Binary sing-box belum terpasang — klik Pasang sing-box Otomatis.");
        box.replaceChildren();
        for (const t of data.tunnels || []) box.append(this.buildWgCard(t));
    },

    async installSingBox() {
        const btn = document.getElementById("installSingBoxBtn");
        if (btn) { btn.disabled = true; btn.textContent = "Memasang sing-box…"; }
        try {
            const r = await this.api("/api/wireguard/install-engine", { method: "POST" });
            this.toast?.(r.detail || (r.ok ? "sing-box terpasang & SHA-256 terverifikasi." : "Gagal memasang sing-box."), !r.ok);
            await this.loadWireGuard();
        } catch (err) {
            this.toast?.(`Gagal memasang sing-box: ${err.message}`, true);
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = "Pasang sing-box Otomatis"; }
        }
    },

    async importWireGuard() {
        const label = (document.getElementById("wgLabel")?.value || "").trim();
        const region = document.getElementById("wgRegion")?.value || "US";
        const conf = (document.getElementById("wgConf")?.value || "").trim();
        if (!label || !conf) { this.setDrawerStatus("Isi label dan tempel konfigurasi .conf WireGuard dulu.", true); return; }
        try {
            const r = await this.api("/api/wireguard/import", {
                method: "POST",
                body: JSON.stringify({ label, region, conf }),
            });
            document.getElementById("wgLabel").value = "";
            document.getElementById("wgConf").value = "";
            this.setDrawerStatus(r.bridge?.detail || `Tunnel ${label} aktif di ${r.socks_url}`, !r.bridge?.ok);
            await Promise.all([this.loadWireGuard(), this.loadProxies()]);
        } catch (err) {
            this.setDrawerStatus(`Impor WireGuard gagal: ${err.message}`, true);
        }
    },

    async reloadWireGuard() {
        try {
            const r = await this.api("/api/wireguard/reload", { method: "POST" });
            this.setDrawerStatus(r.detail || "Bridge WireGuard dimuat ulang.", !r.ok);
            await this.loadWireGuard();
        } catch (err) {
            this.setDrawerStatus(`Reload sing-box gagal: ${err.message}`, true);
        }
    },

    async loadProxies() {
        const box = document.getElementById("proxyPanel");
        if (!box) return;
        const data = await this.api("/api/proxies").catch(() => ({ proxies: [], collisions: {} }));
        box.replaceChildren();
        if (data.collisions?.has_collision) {
            const warnCard = this.el("div", "agent-card");
            const pairs = Object.entries(data.collisions.shared || {})
                .map(([ip, who]) => `${ip} (${who.join(", ")})`)
                .join(" · ");
            warnCard.append(this.el("strong", "", `⚠ Tabrakan Exit IP terdeteksi (batas aman ≤${data.collisions.cap} akun/IP)`));
            warnCard.append(this.el("small", "error-line", pairs));
            box.append(warnCard);
        }
        if (!data.proxies.length) {
            box.append(this.el("p", "muted", "Pool kosong. Tambahkan proxy pertama di atas."));
            return;
        }
        for (const p of data.proxies) box.append(this.buildProxyCard(p));
    },

    async addProxy() {
        const label = document.getElementById("proxyLabel").value.trim();
        const url = document.getElementById("proxyUrl").value.trim();
        const region = document.getElementById("proxyRegion")?.value || "US";
        if (!label || !url) { this.setDrawerStatus("Isi label dan alamat proxy dulu.", true); return; }
        try {
            await this.api("/api/proxies", { method: "POST",
                body: JSON.stringify({ label, url, region }) });
            document.getElementById("proxyLabel").value = "";
            document.getElementById("proxyUrl").value = "";
            this.setDrawerStatus(`Proxy ${label} (${region}) tersimpan terenkripsi.`);
            await this.loadProxies();
        } catch (err) {
            this.setDrawerStatus(`Gagal menambah proxy: ${err.message}`, true);
        }
    },
};

export function attachNetworkUI(AppClass) {
    Object.assign(AppClass.prototype, networkMethods);
}
