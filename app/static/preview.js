// Unified Safe-DOM File Preview Modal (.md, text/code, video, audio, pdf) & Attachment Classifier
// Strictly createElement / textContent / renderMarkdownDOM (no HTML string injection).

import { renderMarkdownDOM } from "/static/markdown.js";
import { createIcon } from "/static/icons.js";

const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"]);
const VIDEO_EXTS = new Set([".mp4", ".webm", ".mov", ".m4v", ".ogv"]);
const AUDIO_EXTS = new Set([".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"]);
const TEXT_EXTS = new Set([".txt", ".csv", ".json", ".log", ".yaml", ".yml", ".xml", ".py", ".js", ".css", ".sql", ".ini", ".toml"]);

const CHOICE_CUE_RE = /\b(pilih|choose|select|pick|opsi|option|mana yang|yang paling|suka|favorit|favorite|which|varian|versi|alternatif|konsep|concept|style|ketuk|prefer|bandingkan|compare)\b/i;

function fileExt(name) {
    const clean = String(name || "").split("?")[0];
    const dot = clean.lastIndexOf(".");
    return dot >= 0 ? clean.slice(dot).toLowerCase() : "";
}

export function classifyAttachment(att) {
    const mime = String(att?.mime_type || "").split(";")[0].trim().toLowerCase();
    const ext = fileExt(att?.filename || att?.url || "");
    if (ext === ".md" || mime === "text/markdown") return "markdown";
    if (mime.startsWith("image/") || IMAGE_EXTS.has(ext)) return "image";
    if (mime.startsWith("video/") || VIDEO_EXTS.has(ext)) return "video";
    if (mime.startsWith("audio/") || AUDIO_EXTS.has(ext)) return "audio";
    if (ext === ".pdf" || mime === "application/pdf") return "pdf";
    if (TEXT_EXTS.has(ext) || mime.startsWith("text/") || mime === "application/json") return "text";
    return "file";
}

export function isSelectableGallery(imgs, msg) {
    if (imgs.length >= 2) return true;
    if (!msg || msg.sender_kind === "user") return false;
    return CHOICE_CUE_RE.test(String(msg.content || ""));
}

export function formatFileSize(bytes) {
    const n = Number(bytes || 0);
    if (!n || n <= 0) return "";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function downloadHref(url) {
    if (!url) return "#";
    return `${url}${url.includes("?") ? "&" : "?"}download=1`;
}

function fileBadgeLabel(kind, filename) {
    const map = { markdown: "MD", text: "TXT", pdf: "PDF", video: "VID", audio: "AUD", image: "IMG" };
    if (map[kind]) return map[kind];
    const ext = fileExt(filename).replace(".", "").toUpperCase();
    return ext ? ext.slice(0, 4) : "FILE";
}

function buildTextContentNode(text, isMd, rawMode) {
    if (isMd && !rawMode) {
        const doc = document.createElement("div");
        doc.className = "fp-md";
        doc.append(renderMarkdownDOM(text));
        return doc;
    }
    const pre = document.createElement("pre");
    pre.className = "fp-pre mono";
    pre.textContent = text;
    return pre;
}

export function attachFilePreview(Cls) {
    const proto = Cls.prototype;

    proto._ensurePreviewModalBound = function () {
        const modal = document.getElementById("filePreviewModal");
        if (!modal || this._fpBound) return;
        this._fpBound = true;
        document.getElementById("fpCloseBtn")?.addEventListener("click", () => this.closeFilePreview());
        document.getElementById("fpToggleBtn")?.addEventListener("click", () => {
            if (!this._fpState || this._fpState.kind !== "markdown") return;
            this._fpState.rawMode = !this._fpState.rawMode;
            this._renderFpTextBody();
        });
        document.getElementById("fpCopyBtn")?.addEventListener("click", async () => {
            const btn = document.getElementById("fpCopyBtn");
            const txt = this._fpState?.content || "";
            if (!txt || !btn) return;
            try {
                await navigator.clipboard.writeText(txt);
                btn.textContent = "Tersalin";
                setTimeout(() => { btn.textContent = "Salin"; }, 1400);
            } catch {}
        });
        modal.addEventListener("click", (e) => { if (e.target === modal) this.closeFilePreview(); });
        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && modal.classList.contains("open")) this.closeFilePreview();
        });
    };

    proto._renderFpTextBody = function () {
        const stage = document.getElementById("fpStage");
        const toggle = document.getElementById("fpToggleBtn");
        const st = this._fpState;
        if (!stage || !st) return;
        stage.replaceChildren();
        if (st.truncated) {
            const note = this.el("p", "fp-trunc-note", "File besar (> 512 KB) — menampilkan 512 KB pertama. Klik Unduh untuk file lengkap.");
            stage.append(note);
        }
        stage.append(buildTextContentNode(st.content, st.kind === "markdown", Boolean(st.rawMode)));
        if (toggle) {
            toggle.hidden = st.kind !== "markdown";
            toggle.textContent = st.rawMode ? "Render" : "Sumber";
        }
    };

    proto._setFpHeader = function (att, kind) {
        const title = document.getElementById("fpTitle");
        const meta = document.getElementById("fpMeta");
        const dl = document.getElementById("fpDownloadLink");
        const copyBtn = document.getElementById("fpCopyBtn");
        const toggle = document.getElementById("fpToggleBtn");
        if (title) title.textContent = att.filename || "Pratinjau File";
        const sizeStr = formatFileSize(att.size_bytes);
        if (meta) meta.textContent = [fileBadgeLabel(kind, att.filename), sizeStr].filter(Boolean).join(" · ");
        if (dl) {
            dl.href = downloadHref(att.url);
            dl.download = att.filename || "file";
        }
        if (copyBtn) copyBtn.hidden = !(kind === "markdown" || kind === "text");
        if (toggle) toggle.hidden = kind !== "markdown";
    };

    proto._renderFpVideo = function (stage, att) {
        const wrap = this.el("div", "fp-media-wrap");
        const vid = document.createElement("video");
        vid.src = att.url;
        vid.controls = true;
        vid.playsInline = true;
        vid.preload = "metadata";
        vid.className = "fp-video";
        const errEl = this.el("p", "muted fp-err", "Video gagal diputar di browser ini (codec mungkin tidak didukung). Silakan klik Unduh.");
        errEl.hidden = true;
        vid.addEventListener("error", () => { errEl.hidden = false; });
        wrap.append(vid, errEl);
        stage.replaceChildren(wrap);
    };

    proto._renderFpAudio = function (stage, att) {
        const wrap = this.el("div", "fp-media-wrap");
        const aud = document.createElement("audio");
        aud.src = att.url;
        aud.controls = true;
        aud.preload = "metadata";
        aud.className = "fp-audio";
        wrap.append(aud);
        stage.replaceChildren(wrap);
    };

    proto._renderFpPdf = function (stage, att) {
        const frame = document.createElement("iframe");
        frame.src = att.url;
        frame.title = att.filename || "Pratinjau PDF";
        frame.setAttribute("sandbox", "");
        frame.className = "fp-pdf";
        stage.replaceChildren(frame);
    };

    proto._loadFpText = async function (stage, att, kind) {
        stage.replaceChildren(this.el("p", "muted fp-loading", "Memuat isi file…"));
        try {
            let content = "";
            let truncated = false;
            if (att.source === "vm" || !att.id || String(att.id).startsWith("vm-")) {
                const resp = await fetch(att.url);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const full = await resp.text();
                truncated = full.length > 512 * 1024;
                content = full.slice(0, 512 * 1024);
            } else {
                const res = await this.api(`/api/media/${encodeURIComponent(att.id)}/preview`);
                content = res.content || "";
                truncated = Boolean(res.truncated);
            }
            this._fpState = { kind, content, truncated, rawMode: false };
            this._renderFpTextBody();
        } catch (e) {
            stage.replaceChildren(this.el("p", "error-line fp-err", `Gagal memuat pratinjau: ${e.message}`));
        }
    };

    proto.openFilePreview = async function (att, msg = null, imgItems = null, imgIdx = 0) {
        if (!att) return;
        const kind = classifyAttachment(att);
        if (kind === "image") {
            const list = imgItems?.length ? imgItems : [att];
            this.openImageLightbox(list, imgIdx, msg, Boolean(msg && msg.sender_kind !== "user"));
            return;
        }
        const modal = document.getElementById("filePreviewModal");
        const stage = document.getElementById("fpStage");
        if (!modal || !stage) return;
        this._ensurePreviewModalBound();
        this._fpState = { kind, content: "", truncated: false, rawMode: false };
        this._setFpHeader(att, kind);
        modal.classList.add("open");
        if (kind === "video") this._renderFpVideo(stage, att);
        else if (kind === "audio") this._renderFpAudio(stage, att);
        else if (kind === "pdf") this._renderFpPdf(stage, att);
        else if (kind === "markdown" || kind === "text") await this._loadFpText(stage, att, kind);
        else stage.replaceChildren(this.el("p", "muted fp-loading", "Format ini belum mendukung pratinjau langsung. Klik Unduh di kanan atas."));
    };

    proto.closeFilePreview = function () {
        const modal = document.getElementById("filePreviewModal");
        const stage = document.getElementById("fpStage");
        if (stage) {
            stage.querySelectorAll("video, audio").forEach((m) => { try { m.pause(); } catch {} });
            stage.replaceChildren();
        }
        this._fpState = null;
        if (modal) modal.classList.remove("open");
    };

    proto.buildVideoTile = function (att) {
        const wrap = this.el("div", "msg-video-wrap");
        const vid = document.createElement("video");
        vid.src = att.url;
        vid.controls = true;
        vid.playsInline = true;
        vid.preload = "metadata";
        vid.className = "msg-video";
        const err = this.el("small", "muted msg-video-err", "Video gagal dimuat — klik Perbesar atau Unduh.");
        err.hidden = true;
        vid.addEventListener("error", () => { err.hidden = false; });
        const bar = this.el("div", "msg-video-bar");
        const label = this.el("span", "muted mono msg-video-name", [att.filename || "video", formatFileSize(att.size_bytes)].filter(Boolean).join(" · "));
        const expandBtn = this.el("button", "msg-act-btn");
        expandBtn.type = "button";
        expandBtn.title = "Buka pratinjau video penuh";
        expandBtn.append(createIcon("maximize", 12), document.createTextNode(" Pratinjau"));
        expandBtn.addEventListener("click", () => {
            try { vid.pause(); } catch {}
            this.openFilePreview(att);
        });
        bar.append(label, expandBtn);
        wrap.append(vid, err, bar);
        return wrap;
    };

    proto.buildFileCard = function (att, msg = null) {
        const kind = classifyAttachment(att);
        const card = this.el("div", "msg-file-card");
        const badge = this.el("span", `msg-file-badge is-${kind} mono`, fileBadgeLabel(kind, att.filename));
        const meta = this.el("div", "msg-file-meta");
        meta.append(this.el("strong", "msg-file-name", att.filename || "file"));
        const sz = formatFileSize(att.size_bytes);
        if (sz) meta.append(this.el("small", "muted mono", sz));
        const acts = this.el("div", "row-gap");
        const prevBtn = this.el("button", "btn soft sm", "Pratinjau");
        prevBtn.type = "button";
        prevBtn.addEventListener("click", () => this.openFilePreview(att, msg));
        const dl = this.el("a", "msg-act-btn", "Unduh");
        dl.href = downloadHref(att.url);
        dl.download = att.filename || "file";
        acts.append(prevBtn, dl);
        card.append(badge, meta, acts);
        return card;
    };
}
