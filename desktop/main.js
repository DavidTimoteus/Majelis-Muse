"use strict";

const { app, BrowserWindow, ipcMain, session, shell } = require("electron");
const { execFile, spawn } = require("child_process");
const http = require("http");
const path = require("path");

const REPO_ROOT = path.resolve(__dirname, "..");
const STUDIO_URL = "http://127.0.0.1:8765";
const PYTHON_BIN = process.env.MAJELIS_PYTHON || (process.platform === "win32" ? "py" : "python3");

let mainWindow = null;
let serverProc = null;
const proxyAuthByPartition = new Map();
const preparedPartitions = new Set();
const cookieWatchersBound = new Set();
const headerHooksBound = new Set();
const cookieSyncTimers = new Map();
const partitionMeta = new Map();

function safePartitionName(accountId) {
    const clean = String(accountId || "").replace(/[^a-zA-Z0-9_-]/g, "_").slice(0, 64);
    return `persist:muse-${clean || "default"}`;
}

function checkHealth() {
    return new Promise((resolve) => {
        const req = http.get(`${STUDIO_URL}/health`, { timeout: 1500 }, (res) => {
            res.resume();
            resolve(res.statusCode === 200);
        });
        req.on("error", () => resolve(false));
        req.on("timeout", () => { req.destroy(); resolve(false); });
    });
}

async function ensureBackendRunning() {
    if (await checkHealth()) return;
    serverProc = spawn(
        PYTHON_BIN,
        ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765"],
        { cwd: REPO_ROOT, windowsHide: true, stdio: "ignore" },
    );
    for (let i = 0; i < 40; i += 1) {
        if (await checkHealth()) return;
        await new Promise((r) => setTimeout(r, 300));
    }
}

function runDesktopBridge(accountId) {
    return new Promise((resolve, reject) => {
        execFile(
            PYTHON_BIN,
            ["-m", "app.desktop_bridge", String(accountId)],
            { cwd: REPO_ROOT, windowsHide: true, maxBuffer: 4 * 1024 * 1024 },
            (err, stdout, stderr) => {
                if (err && !stdout) {
                    reject(new Error((stderr || err.message || "desktop_bridge error").trim()));
                    return;
                }
                try {
                    const data = JSON.parse(String(stdout || "{}"));
                    if (!data.ok) {
                        reject(new Error(data.error || "Gagal membaca sesi akun."));
                        return;
                    }
                    resolve(data);
                } catch (parseErr) {
                    reject(parseErr);
                }
            },
        );
    });
}

function runCookieImport(accountId, cookies) {
    return new Promise((resolve) => {
        const proc = spawn(
            PYTHON_BIN,
            ["-m", "app.desktop_bridge", "--sync-cookies", String(accountId)],
            { cwd: REPO_ROOT, windowsHide: true },
        );
        let out = "";
        proc.stdout.on("data", (chunk) => { out += String(chunk); });
        proc.on("error", () => resolve({ ok: false, changed: false }));
        proc.on("close", () => {
            try {
                resolve(JSON.parse(out || '{"ok":false,"changed":false}'));
            } catch (_) {
                resolve({ ok: false, changed: false });
            }
        });
        proc.stdin.write(JSON.stringify(cookies || []));
        proc.stdin.end();
    });
}

function notifyBackendCookieSynced(accountId) {
    const body = JSON.stringify({ account_id: String(accountId) });
    const req = http.request(
        `${STUDIO_URL}/api/desktop/cookie-synced`,
        {
            method: "POST",
            headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
            timeout: 2000,
        },
        (res) => { res.resume(); },
    );
    req.on("error", () => {});
    req.on("timeout", () => req.destroy());
    req.write(body);
    req.end();
}

const SSO_DOMAIN_SUFFIXES = ["muse.ai", "meta.com", "facebook.com", "instagram.com"];

function isAllowedSsoDomain(domain) {
    const d = String(domain || "").trim().toLowerCase().replace(/^\.+/, "");
    if (!d) return false;
    return SSO_DOMAIN_SUFFIXES.some((s) => d === s || d.endsWith(`.${s}`));
}

async function collectPartitionSsoCookies(ses) {
    const all = await ses.cookies.get({});
    return (all || []).filter((c) => c && isAllowedSsoDomain(c.domain) && c.value && c.value.toLowerCase() !== "deleted");
}

async function syncCookiesFromPartition(accountId) {
    const partition = safePartitionName(accountId);
    const ses = session.fromPartition(partition);
    const cookies = await collectPartitionSsoCookies(ses);
    if (!cookies.length) return { ok: true, changed: false, cookie_count: 0 };
    const result = await runCookieImport(accountId, cookies);
    if (result && result.changed) notifyBackendCookieSynced(accountId);
    return result || { ok: false, changed: false };
}

function bindPartitionLocaleHeader(ses, partition, acceptLanguage) {
    if (!acceptLanguage || headerHooksBound.has(partition)) return;
    headerHooksBound.add(partition);
    ses.webRequest.onBeforeSendHeaders({ urls: ["https://*.muse.ai/*"] }, (details, callback) => {
        details.requestHeaders["Accept-Language"] = acceptLanguage;
        callback({ requestHeaders: details.requestHeaders });
    });
}

function bindCookieAutoSync(ses, partition, accountId) {
    if (cookieWatchersBound.has(partition)) return;
    cookieWatchersBound.add(partition);
    ses.cookies.on("changed", (_ev, cookie, _cause, removed) => {
        if (!cookie || !isAllowedSsoDomain(cookie.domain)) return;
        const prev = cookieSyncTimers.get(partition);
        if (prev) clearTimeout(prev);
        const fastLogin = cookie.name === "hatch_sess" && !removed && cookie.value && cookie.value.toLowerCase() !== "deleted";
        const delayMs = fastLogin ? 400 : 3000;
        const timer = setTimeout(() => {
            cookieSyncTimers.delete(partition);
            syncCookiesFromPartition(accountId).catch(() => {});
        }, delayMs);
        cookieSyncTimers.set(partition, timer);
    });
}

function _buildPartitionReply(partition, url, cached) {
    const auth = proxyAuthByPartition.get(partition) || {};
    const meta = partitionMeta.get(partition) || {};
    return {
        ok: true,
        partition,
        url: url || "https://muse.ai/",
        proxy_active: Boolean(auth.hasProxy),
        proxy_label: auth.masked || "Langsung",
        cookie_count: auth.cookieCount || 0,
        region: meta.region || "",
        timezone: meta.timezone || "",
        accept_language: meta.accept_language || "",
        cached,
    };
}

async function applyPartitionProxy(ses, partition, px, cookieCount) {
    const hasProxy = Boolean(px && px.has_proxy && px.proxy_rules);
    if (hasProxy) {
        await ses.setProxy({ proxyRules: px.proxy_rules, proxyBypassRules: "<-loopback>" });
        proxyAuthByPartition.set(partition, {
            hasProxy: true,
            username: px.username || "",
            password: px.password || "",
            masked: px.masked || px.proxy_rules,
            cookieCount,
        });
        return;
    }
    await ses.setProxy({ mode: "direct" });
    proxyAuthByPartition.set(partition, {
        hasProxy: false,
        username: "",
        password: "",
        masked: "Langsung",
        cookieCount,
    });
}

async function seedPartitionCookies(ses, cookies, existing = null) {
    const present = new Set(
        (existing || []).map((c) => `${c.name}|${String(c.domain || "").toLowerCase().replace(/^\.+/, "")}`),
    );
    for (const c of (cookies || [])) {
        const dom = String(c.domain || new URL(c.url).hostname || "muse.ai").toLowerCase().replace(/^\.+/, "");
        if (present.has(`${c.name}|${dom}`)) continue;
        try {
            await ses.cookies.set(c);
        } catch (_) {
            // Skip malformed cookie names rejected by Chromium
        }
    }
}

async function applyAccountPartition(accountId, forceReload = false) {
    const partition = safePartitionName(accountId);
    if (!forceReload && preparedPartitions.has(partition)) {
        return _buildPartitionReply(partition, "https://muse.ai/", true);
    }
    const payload = await runDesktopBridge(accountId);
    const ses = session.fromPartition(partition);
    const cookies = payload.cookies || [];
    await applyPartitionProxy(ses, partition, payload.proxy, cookies.length);
    partitionMeta.set(partition, {
        region: payload.region || "",
        timezone: payload.timezone || "",
        accept_language: payload.accept_language || "",
        linked_email: payload.linked_email || "",
    });
    const existing = forceReload ? [] : await collectPartitionSsoCookies(ses);
    const hasFreshMuse = existing.some((c) => c.name === "hatch_sess" && String(c.domain || "").includes("muse.ai"));
    if (hasFreshMuse) {
        await runCookieImport(accountId, existing).catch(() => {});
    }
    await seedPartitionCookies(ses, cookies, hasFreshMuse ? existing : []);
    bindPartitionLocaleHeader(ses, partition, payload.accept_language || "");
    bindCookieAutoSync(ses, partition, accountId);
    preparedPartitions.add(partition);
    return _buildPartitionReply(partition, payload.url, false);
}

function createWindow() {
    mainWindow = new BrowserWindow({
        width: 1480,
        height: 940,
        minWidth: 980,
        minHeight: 640,
        title: "Majelis Muse Studio",
        backgroundColor: "#141416",
        webPreferences: {
            preload: path.join(__dirname, "preload.js"),
            contextIsolation: true,
            nodeIntegration: false,
            webviewTag: true,
        },
    });
    mainWindow.setMenuBarVisibility(false);
    mainWindow.loadURL(`${STUDIO_URL}/`);

    mainWindow.webContents.on("will-attach-webview", (_event, webPreferences, params) => {
        delete webPreferences.preload;
        webPreferences.nodeIntegration = false;
        webPreferences.contextIsolation = true;
        if (params.src && !/^https:\/\/([a-z0-9-]+\.)?muse\.ai\b/i.test(params.src)) {
            params.src = "https://muse.ai/";
        }
    });

    mainWindow.webContents.setWindowOpenHandler(({ url }) => {
        if (/^https?:/i.test(url)) shell.openExternal(url);
        return { action: "deny" };
    });
}

function lookupMetaForSession(ses) {
    for (const [partition, meta] of partitionMeta.entries()) {
        if (meta && session.fromPartition(partition) === ses) {
            return meta;
        }
    }
    return {};
}

function injectEmailAutofill(contents) {
    const email = String(lookupMetaForSession(contents.session).linked_email || "").trim();
    if (!email) return;
    const url = String(contents.getURL() || "");
    if (!/^https:\/\/(auth\.)?muse\.ai\b/i.test(url)) return;
    const encoded = JSON.stringify(email);
    const script = `(function(){var v=${encoded};var tries=0;function f(){tries++;var els=document.querySelectorAll('input[type="email"],input[autocomplete*="username" i],input[placeholder*="email" i]');for(var i=0;i<els.length;i++){var e=els[i];if(e.value)continue;var s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value');if(s&&s.set)s.set.call(e,v);else e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));}if(tries<12)setTimeout(f,350);}f();})();`;
    contents.executeJavaScript(script).catch(() => {});
}

function applyWebviewTimezone(contents) {
    if (!contents || contents.getType() !== "webview") return;
    const apply = () => {
        const tz = lookupMetaForSession(contents.session).timezone || "";
        if (!tz) return;
        try {
            if (!contents.debugger.isAttached()) contents.debugger.attach("1.3");
            contents.debugger.sendCommand("Emulation.setTimezoneOverride", { timezoneId: tz }).catch(() => {});
        } catch (_) {
            // Debugger already attached or unavailable in this Electron build
        }
    };
    contents.once("did-start-loading", apply);
    contents.on("did-navigate", apply);
    contents.on("did-finish-load", () => injectEmailAutofill(contents));
}

app.on("web-contents-created", (_event, contents) => {
    applyWebviewTimezone(contents);
});

app.on("login", (event, webContents, _details, authInfo, callback) => {
    if (!authInfo.isProxy) return;
    const ses = webContents.session;
    for (const [partition, info] of proxyAuthByPartition.entries()) {
        if (session.fromPartition(partition) === ses && info.username) {
            event.preventDefault();
            callback(info.username, info.password);
            return;
        }
    }
});

ipcMain.handle("majelis:prepare-account-partition", async (_event, accountId) => {
    return applyAccountPartition(accountId, false);
});

ipcMain.handle("majelis:reload-partition", async (_event, accountId) => {
    return applyAccountPartition(accountId, true);
});

ipcMain.handle("majelis:sync-partition-cookies", async (_event, accountId) => {
    return syncCookiesFromPartition(accountId);
});

app.whenReady().then(async () => {
    await ensureBackendRunning();
    createWindow();
    app.on("activate", () => {
        if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
});

app.on("before-quit", () => {
    if (serverProc && !serverProc.killed) {
        try { serverProc.kill(); } catch (_) {}
        serverProc = null;
    }
});

app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
});
