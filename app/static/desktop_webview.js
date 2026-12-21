// Electron Desktop Hybrid 1-on-1 Webview Controller (v9.9.0)
// Keeps persistent <webview src="https://muse.ai" partition="persist:muse-<id>"> instances
// so switching between 1-on-1 accounts is instant (0ms) with isolated cookies & proxies.
// Strictly safe DOM construction (zero inner HTML).

const PREF_KEY = "majelis.nativeMode";

function isDesktopMode() {
    return Boolean(window.majelisDesktop && window.majelisDesktop.isDesktop);
}

function getNativePref() {
    const raw = localStorage.getItem(PREF_KEY);
    return raw === null ? true : raw === "1";
}

function setNativeStatus(text, isError = false) {
    const el = document.getElementById("nativeMuseStatus");
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("is-error", Boolean(isError));
}

function setToggleLabel(btn, nativeOn) {
    if (!btn) return;
    btn.textContent = nativeOn ? "Mode Majelis" : "Native muse.ai (0ms)";
    btn.setAttribute("aria-pressed", String(nativeOn));
}

function ensureWebviewContainer(app, accountId, url, partition) {
    app._nativeWebviews = app._nativeWebviews || new Map();
    const host = document.getElementById("nativeMuseHost");
    if (!host) return null;
    let wv = app._nativeWebviews.get(accountId);
    if (wv && wv.isConnected) return wv;
    wv = document.createElement("webview");
    wv.className = "native-muse-webview";
    wv.setAttribute("partition", partition);
    wv.setAttribute("src", url || "https://muse.ai/");
    wv.setAttribute("allowpopups", "");
    wv.addEventListener("did-start-loading", () => setNativeStatus("Memuat muse.ai langsung…"));
    wv.addEventListener("did-finish-load", () => {
        const label = app._nativeProxyLabels?.[accountId] || "Langsung";
        setNativeStatus(`Live muse.ai · Proxy: ${label}`);
    });
    wv.addEventListener("did-fail-load", (e) => {
        if (e.errorCode && e.errorCode !== -3) {
            setNativeStatus(`Gagal memuat muse.ai (${e.errorDescription || e.errorCode})`, true);
        }
    });
    host.append(wv);
    app._nativeWebviews.set(accountId, wv);
    return wv;
}

function showOnlyAccountWebview(app, accountId) {
    if (!app._nativeWebviews) return;
    for (const [id, wv] of app._nativeWebviews.entries()) {
        wv.hidden = id !== accountId;
    }
}

async function activateAccountWebview(app, acct, forceReload = false) {
    app._nativeProxyLabels = app._nativeProxyLabels || {};
    app._activeNativeAccountId = acct.id;
    setNativeStatus(forceReload ? "Menyinkron cookie & proxy…" : "Menyiapkan sesi terisolasi…");
    try {
        const fn = forceReload ? window.majelisDesktop.reloadPartition : window.majelisDesktop.preparePartition;
        const info = await fn(acct.id);
        if (!info || !info.ok) throw new Error(info?.error || "Gagal menyiapkan partition.");
        app._nativeProxyLabels[acct.id] = info.proxy_label || (info.proxy_active ? "Proxy" : "Langsung");
        const wv = ensureWebviewContainer(app, acct.id, info.url, info.partition);
        showOnlyAccountWebview(app, acct.id);
        if (wv && forceReload) wv.reload();
        else if (info.cached) setNativeStatus(`Live muse.ai · Proxy: ${app._nativeProxyLabels[acct.id]}`);
    } catch (e) {
        setNativeStatus(`Gagal: ${e.message}`, true);
    }
}

function bindNativeToolbar(app) {
    if (app._nativeBound) return;
    app._nativeBound = true;
    document.getElementById("nativeModeToggleBtn")?.addEventListener("click", async () => {
        if (!isDesktopMode()) {
            try {
                await app.api("/api/desktop/launch", { method: "POST" });
                app.toast?.("Membuka Majelis Muse Desktop (1-on-1 live muse.ai 0ms)…");
            } catch (e) {
                app.toast?.(`Gagal membuka Mode Desktop: ${e.message}`, true);
            }
            return;
        }
        const next = !getNativePref();
        localStorage.setItem(PREF_KEY, next ? "1" : "0");
        app.syncNativeMusePane?.(app.currentRoom?.());
    });
    document.getElementById("nativeReloadBtn")?.addEventListener("click", () => {
        const wv = app._nativeWebviews?.get(app._activeNativeAccountId);
        if (wv) wv.reload();
    });
    document.getElementById("nativeSyncBtn")?.addEventListener("click", () => {
        const room = app.currentRoom?.();
        const acct = room?.members?.[0];
        if (acct && isDesktopMode()) activateAccountWebview(app, acct, true);
    });
    document.getElementById("nativeBackToMajelisBtn")?.addEventListener("click", () => {
        localStorage.setItem(PREF_KEY, "0");
        app.syncNativeMusePane?.(app.currentRoom?.());
    });
}

function _syncToggleButton(toggleBtn, isDirect, useNative) {
    if (!toggleBtn) return;
    toggleBtn.hidden = !isDirect;
    if (isDesktopMode()) {
        setToggleLabel(toggleBtn, useNative);
        return;
    }
    if (isDirect) {
        toggleBtn.textContent = "Buka Mode Desktop (0ms)";
        toggleBtn.title = "Buka jendela Desktop Electron dengan live muse.ai tertanam 0ms";
        toggleBtn.setAttribute("aria-pressed", "false");
    }
}

const desktopWebviewMethods = {
    syncNativeMusePane(room) {
        bindNativeToolbar(this);
        const toggleBtn = document.getElementById("nativeModeToggleBtn");
        const pane = document.getElementById("nativeMusePane");
        const collab = document.querySelector(".collab-col");
        const side = document.getElementById("sessionSidebar");
        if (!pane || !collab) return;

        const isDirect = Boolean(room && room.kind === "direct" && room.members?.length);
        const useNative = isDesktopMode() && isDirect && getNativePref();
        _syncToggleButton(toggleBtn, isDirect, useNative);

        pane.hidden = !useNative;
        collab.hidden = useNative;
        if (useNative && side) side.hidden = true;
        else if (isDirect && side) this.syncDirectSessionsVisibility?.(room);

        if (useNative) activateAccountWebview(this, room.members[0], false);
    },
};

export function attachDesktopWebview(AppClass) {
    Object.assign(AppClass.prototype, desktopWebviewMethods);
}
