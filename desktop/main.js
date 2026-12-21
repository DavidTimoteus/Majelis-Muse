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

async function applyAccountPartition(accountId, forceReload = false) {
    const partition = safePartitionName(accountId);
    if (!forceReload && preparedPartitions.has(partition)) {
        const auth = proxyAuthByPartition.get(partition);
        return {
            ok: true,
            partition,
            url: "https://muse.ai/",
            proxy_active: Boolean(auth && auth.hasProxy),
            proxy_label: auth ? auth.masked : "Langsung",
            cookie_count: auth ? auth.cookieCount : 0,
            cached: true,
        };
    }
    const payload = await runDesktopBridge(accountId);
    const ses = session.fromPartition(partition);
    const px = payload.proxy || {};
    if (px.has_proxy && px.proxy_rules) {
        await ses.setProxy({ proxyRules: px.proxy_rules, proxyBypassRules: "<-loopback>" });
        proxyAuthByPartition.set(partition, {
            hasProxy: true,
            username: px.username || "",
            password: px.password || "",
            masked: px.masked || px.proxy_rules,
            cookieCount: (payload.cookies || []).length,
        });
    } else {
        await ses.setProxy({ mode: "direct" });
        proxyAuthByPartition.set(partition, {
            hasProxy: false,
            username: "",
            password: "",
            masked: "Langsung",
            cookieCount: (payload.cookies || []).length,
        });
    }
    for (const c of (payload.cookies || [])) {
        try {
            await ses.cookies.set(c);
        } catch (_) {
            // Skip malformed cookie names rejected by Chromium
        }
    }
    preparedPartitions.add(partition);
    return {
        ok: true,
        partition,
        url: payload.url || "https://muse.ai/",
        proxy_active: Boolean(px.has_proxy),
        proxy_label: px.has_proxy ? (px.masked || px.proxy_rules) : "Langsung",
        cookie_count: (payload.cookies || []).length,
        cached: false,
    };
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
