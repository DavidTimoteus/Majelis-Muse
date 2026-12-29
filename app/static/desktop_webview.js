// Electron Desktop Hybrid 1-on-1 Webview Controller (v10.0.0)
// Persistent <webview src="https://muse.ai" partition="persist:muse-<id>"> instances
// with Split-Deck (1/2/3 panes), per-partition proxy/locale, and 2-way cookie sync.
// Strictly safe DOM construction (zero unsafe markup strings).

const PREF_KEY = "majelis.nativeMode";
const SPLIT_KEY = "majelis.splitCount";

function isDesktopMode() {
    return Boolean(window.majelisDesktop && window.majelisDesktop.isDesktop);
}

function getNativePref() {
    const raw = localStorage.getItem(PREF_KEY);
    return raw === null ? true : raw === "1";
}

function getSplitCount() {
    const n = Number(localStorage.getItem(SPLIT_KEY) || 1);
    return n === 2 || n === 3 ? n : 1;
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

function formatMetaStatus(meta) {
    const reg = meta.region ? ` · ${meta.region}` : "";
    return `Live muse.ai · Proxy: ${meta.proxyLabel || "Langsung"}${reg}`;
}

function syncSplitButtons(count) {
    for (const btn of document.querySelectorAll(".split-btn")) {
        btn.classList.toggle("active", Number(btn.dataset.split) === count);
    }
    const host = document.getElementById("nativeMuseHost");
    if (host) host.className = `native-muse-host split-${count}`;
}

function getOrCreateWebview(app, accountId, url, partition) {
    app._nativeWebviews = app._nativeWebviews || new Map();
    const existing = app._nativeWebviews.get(accountId);
    if (existing) return existing;
    const wv = document.createElement("webview");
    wv.className = "native-muse-webview";
    wv.setAttribute("partition", partition);
    wv.setAttribute("src", url || "https://muse.ai/");
    wv.setAttribute("allowpopups", "");
    wv.addEventListener("did-start-loading", () => setNativeStatus("Memuat muse.ai langsung…"));
    wv.addEventListener("did-finish-load", () => {
        setNativeStatus(formatMetaStatus(app._nativeMeta?.[accountId] || {}));
    });
    wv.addEventListener("did-fail-load", (e) => {
        if (e.errorCode && e.errorCode !== -3) {
            setNativeStatus(`Gagal memuat muse.ai (${e.errorDescription || e.errorCode})`, true);
        }
    });
    app._nativeWebviews.set(accountId, wv);
    return wv;
}

function buildSlotHeader(app, acct, slotIdx, slotIds, refreshFn) {
    const head = document.createElement("div");
    head.className = "native-slot-head";
    const select = document.createElement("select");
    select.className = "native-slot-select";
    select.setAttribute("aria-label", `Pilih akun panel ${slotIdx + 1}`);
    for (const a of (app.accounts || [])) {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.textContent = a.name;
        opt.selected = a.id === acct.id;
        select.append(opt);
    }
    select.addEventListener("change", () => {
        slotIds[slotIdx] = select.value;
        refreshFn();
    });
    const meta = app._nativeMeta?.[acct.id] || {};
    const badge = document.createElement("span");
    badge.className = "native-slot-badge mono";
    badge.textContent = `${meta.proxyLabel || "Langsung"}${meta.region ? ` · ${meta.region}` : ""}`;
    const rld = document.createElement("button");
    rld.type = "button";
    rld.className = "icon-btn sm";
    rld.textContent = "↻";
    rld.title = "Muat ulang panel ini";
    rld.addEventListener("click", () => app._nativeWebviews?.get(acct.id)?.reload());
    head.append(select, badge, rld);
    return head;
}

function resolveSlotAccountIds(app, primaryId, count) {
    const allIds = (app.accounts || []).map((a) => a.id);
    const chosen = Array.isArray(app._nativeSlotIds) ? app._nativeSlotIds.slice() : [];
    chosen[0] = primaryId;
    for (let i = 1; i < count; i += 1) {
        if (!chosen[i] || !allIds.includes(chosen[i])) {
            chosen[i] = allIds.find((id) => !chosen.slice(0, i).includes(id)) || primaryId;
        }
    }
    app._nativeSlotIds = chosen.slice(0, count);
    return app._nativeSlotIds;
}

async function prepareAndGetWebview(app, acct, forceReload) {
    app._nativeMeta = app._nativeMeta || {};
    const fn = forceReload ? window.majelisDesktop.reloadPartition : window.majelisDesktop.preparePartition;
    const info = await fn(acct.id);
    if (!info?.ok) throw new Error(info?.error || "Gagal menyiapkan partition.");
    app._nativeMeta[acct.id] = {
        proxyLabel: info.proxy_label || (info.proxy_active ? "Proxy" : "Langsung"),
        region: info.region || "",
    };
    const wv = getOrCreateWebview(app, acct.id, info.url, info.partition);
    if (forceReload) wv.reload();
    return { wv, info };
}

async function mountDeckSlot(app, host, acct, idx, count, slotIds, primaryAcct, forceReload) {
    const { wv, info } = await prepareAndGetWebview(app, acct, forceReload);
    wv.hidden = false;
    const slot = document.createElement("div");
    slot.className = "native-slot";
    if (count > 1) {
        slot.append(buildSlotHeader(app, acct, idx, slotIds, () => renderNativeDeck(app, primaryAcct, false)));
    }
    slot.append(wv);
    host.append(slot);
    if (idx === 0 && info.cached) {
        setNativeStatus(formatMetaStatus(app._nativeMeta[acct.id]));
    }
}

async function renderNativeDeck(app, primaryAcct, forceReload = false) {
    const host = document.getElementById("nativeMuseHost");
    if (!host || !primaryAcct) return;
    const count = getSplitCount();
    syncSplitButtons(count);
    app._activeNativeAccountId = primaryAcct.id;
    const slotIds = resolveSlotAccountIds(app, primaryAcct.id, count);
    setNativeStatus(forceReload ? "Menyinkron cookie 2 arah & proxy…" : "Menyiapkan sesi terisolasi…");

    const parking = Array.from(app._nativeWebviews?.values() || []);
    host.replaceChildren();
    const seen = new Set();
    for (let i = 0; i < slotIds.length; i += 1) {
        const acct = (app.accounts || []).find((a) => a.id === slotIds[i]) || primaryAcct;
        if (count > 1 && seen.has(acct.id)) continue;
        seen.add(acct.id);
        try {
            await mountDeckSlot(app, host, acct, i, count, slotIds, primaryAcct, forceReload);
        } catch (e) {
            setNativeStatus(`Gagal (${acct.name}): ${e.message}`, true);
        }
    }
    for (const wv of parking) {
        if (!wv.isConnected) wv.hidden = true;
    }
}

async function syncTwoWayCookies(app) {
    const acct = app.currentRoom?.()?.members?.[0];
    if (!acct || !isDesktopMode()) return;
    try {
        await window.majelisDesktop.syncPartitionCookies?.(acct.id);
        await renderNativeDeck(app, acct, true);
        app.toast?.("Cookie 2 arah & proxy tersinkron.");
    } catch (e) {
        setNativeStatus(`Gagal sync: ${e.message}`, true);
    }
}

async function handleModeToggleClick(app) {
    if (!isDesktopMode()) {
        try {
            await app.api("/api/desktop/launch", { method: "POST" });
            app.toast?.("Membuka Majelis Muse Desktop (1-on-1 live muse.ai 0ms)…");
        } catch (e) {
            app.toast?.(`Gagal membuka Mode Desktop: ${e.message}`, true);
        }
        return;
    }
    localStorage.setItem(PREF_KEY, getNativePref() ? "0" : "1");
    app.syncNativeMusePane?.(app.currentRoom?.());
}

function handleSplitButtonClick(app, splitVal) {
    localStorage.setItem(SPLIT_KEY, String(splitVal || 1));
    const acct = app.currentRoom?.()?.members?.[0];
    if (acct && isDesktopMode()) renderNativeDeck(app, acct, false);
}

function bindNativeToolbar(app) {
    if (app._nativeBound) return;
    app._nativeBound = true;
    document.getElementById("nativeModeToggleBtn")?.addEventListener("click", () => handleModeToggleClick(app));
    document.querySelectorAll(".split-btn").forEach((btn) => {
        btn.addEventListener("click", () => handleSplitButtonClick(app, btn.dataset.split));
    });
    document.getElementById("nativeReloadBtn")?.addEventListener("click", () => {
        app._nativeWebviews?.get(app._activeNativeAccountId)?.reload();
    });
    document.getElementById("nativeSyncBtn")?.addEventListener("click", () => syncTwoWayCookies(app));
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

        const isDirect = Boolean(room && room.kind === "direct" && room.members?.length && (room.members[0]?.kind || "muse") === "muse");
        const useNative = isDesktopMode() && isDirect && getNativePref();
        _syncToggleButton(toggleBtn, isDirect, useNative);

        pane.hidden = !useNative;
        collab.hidden = useNative;
        if (useNative && side) side.hidden = true;
        else if (isDirect && side) this.syncDirectSessionsVisibility?.(room);

        if (useNative) renderNativeDeck(this, room.members[0], false);
    },
};

export function attachDesktopWebview(AppClass) {
    Object.assign(AppClass.prototype, desktopWebviewMethods);
}
