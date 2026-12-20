// Talk to Muse — Live voice conversation using Muse's native /api/voice/* gateway (TTS + voice picker)
// paired with browser Web Speech API mic input & hands-free loop mode. Strictly safe DOM nodes only.

import { setBtnIconLabel } from "/static/icons.js";

const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition || null;

function setTalkState(app, state, statusText) {
    app._talkState = state;
    const orb = document.getElementById("talkOrbWrap");
    if (orb) orb.dataset.state = state;
    const label = document.getElementById("talkStatusText");
    if (label && statusText !== undefined) label.textContent = statusText;
    const micBtn = document.getElementById("talkMicBtn");
    if (micBtn) {
        const active = state === "listening";
        micBtn.classList.toggle("active", active);
        micBtn.setAttribute("aria-pressed", String(active));
        setBtnIconLabel(micBtn, active ? "square" : "mic", active ? "Hentikan Mic" : "Mulai Bicara", 15);
    }
}

function getTalkAccount(app) {
    const id = app._talkAccountId;
    return (app.accounts || []).find((a) => a.id === id) || (app.accounts || [])[0] || null;
}

function populateTalkAgents(app, chosenId) {
    const sel = document.getElementById("talkAgentSelect");
    if (!sel) return;
    sel.replaceChildren();
    for (const a of app.accounts || []) {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.textContent = `${a.name} (${a.desk_role || "Agen Muse"})`;
        opt.selected = a.id === chosenId;
        sel.append(opt);
    }
    const idx = Math.max(0, (app.accounts || []).findIndex((a) => a.id === chosenId));
    const acct = getTalkAccount(app);
    const av = document.getElementById("talkAvatarHolder");
    if (av && acct) av.replaceChildren(app.avatarNode(acct, idx, 74, { state: "call_idle", animated: true }));
}

async function loadTalkVoices(app, accountId) {
    const sel = document.getElementById("talkVoiceSelect");
    const badge = document.getElementById("talkVoiceBadge");
    if (!sel) return;
    sel.replaceChildren();
    const loading = document.createElement("option");
    loading.value = "";
    loading.textContent = "Memuat suara Muse…";
    sel.append(loading);
    try {
        const data = await app.api(`/api/accounts/${encodeURIComponent(accountId)}/voice`);
        const active = data.active || {};
        const voices = Array.isArray(data.voices) ? data.voices : [];
        sel.replaceChildren();
        const activeOpt = document.createElement("option");
        activeOpt.value = active.voice_id || "";
        activeOpt.textContent = `Aktif: ${active.voice_name || "Default Muse"}`;
        activeOpt.selected = true;
        sel.append(activeOpt);
        for (const v of voices) {
            if (!v || !v.id || v.id === active.voice_id) continue;
            const opt = document.createElement("option");
            opt.value = v.id;
            opt.textContent = `${v.name || v.id}${v.tone ? " · " + v.tone : ""}`;
            opt.dataset.voiceName = v.name || "";
            sel.append(opt);
        }
        if (badge) badge.textContent = active.voice_name || "Muse Voice";
    } catch {
        sel.replaceChildren();
        const fallback = document.createElement("option");
        fallback.value = "";
        fallback.textContent = "Suara bawaan browser (fallback)";
        sel.append(fallback);
        if (badge) badge.textContent = "Browser TTS";
    }
}

function stopTalkAudio(app) {
    if (app._talkAudio) {
        try { app._talkAudio.pause(); } catch {}
        app._talkAudio = null;
    }
    if (app._talkAudioUrl) {
        try { URL.revokeObjectURL(app._talkAudioUrl); } catch {}
        app._talkAudioUrl = null;
    }
    if ("speechSynthesis" in window) {
        try { window.speechSynthesis.cancel(); } catch {}
    }
}

function stopTalkMic(app) {
    if (app._talkRec) {
        try { app._talkRec.onend = null; app._talkRec.stop(); } catch {}
        app._talkRec = null;
    }
}

function speakBrowserFallback(text, lang, onDone) {
    if (!("speechSynthesis" in window)) {
        if (onDone) onDone();
        return;
    }
    const utt = new SpeechSynthesisUtterance(text.slice(0, 600));
    utt.lang = lang || "id-ID";
    utt.onend = () => { if (onDone) onDone(); };
    utt.onerror = () => { if (onDone) onDone(); };
    window.speechSynthesis.speak(utt);
}

async function fetchAndPlayMuseVoice(app, accountId, text, { onDone = null, btn = null } = {}) {
    stopTalkAudio(app);
    const lang = document.getElementById("talkLangSelect")?.value || "id-ID";
    const voiceId = document.getElementById("talkVoiceSelect")?.value || "";
    if (btn) { btn.dataset.playing = "0"; setBtnIconLabel(btn, "volume", "", 13); }
    try {
        const res = await fetch(`/api/accounts/${encodeURIComponent(accountId)}/voice/speak`, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text, voice_id: voiceId }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        app._talkAudioUrl = url;
        const audio = new Audio(url);
        app._talkAudio = audio;
        if (btn) { btn.dataset.playing = "1"; setBtnIconLabel(btn, "square", "Stop", 12); }
        audio.onended = () => {
            stopTalkAudio(app);
            if (btn) { btn.dataset.playing = "0"; setBtnIconLabel(btn, "volume", "", 13); }
            if (onDone) onDone();
        };
        audio.onerror = () => {
            stopTalkAudio(app);
            if (btn) { btn.dataset.playing = "0"; setBtnIconLabel(btn, "volume", "", 13); }
            speakBrowserFallback(text, lang, onDone);
        };
        await audio.play();
    } catch {
        if (btn) { btn.dataset.playing = "0"; setBtnIconLabel(btn, "volume", "", 13); }
        speakBrowserFallback(text, lang, onDone);
    }
}

async function waitForDirectReply(app, roomId, afterId, timeoutMs = 95000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline && app._talkOpen) {
        await new Promise((r) => setTimeout(r, 1400));
        try {
            const data = await app.api(`/api/rooms/${encodeURIComponent(roomId)}/messages?limit=15`);
            const msgs = data.messages || [];
            const reply = msgs.find((m) => m.id > afterId && m.sender_kind === "muse" && (m.status === "done" || m.status === "error"));
            if (reply) return reply;
        } catch {
            // Transient poll failure; retry until deadline.
        }
    }
    return null;
}

function setTalkTranscript(userText, agentText) {
    const u = document.getElementById("talkUserLine");
    const a = document.getElementById("talkAgentLine");
    if (u && userText !== null) u.textContent = userText ? `Kamu: ${userText}` : "";
    if (a && agentText !== null) a.textContent = agentText || "";
}

function bindTalkEvents(app) {
    if (app._talkBound) return;
    app._talkBound = true;
    document.getElementById("talkCloseBtn")?.addEventListener("click", () => app.closeTalkModal());
    document.getElementById("talkMicBtn")?.addEventListener("click", () => app.toggleTalkListen());
    document.getElementById("talkStopAudioBtn")?.addEventListener("click", () => {
        stopTalkAudio(app);
        setTalkState(app, "idle", "Suara dihentikan. Tekan mic untuk bicara lagi.");
    });
    document.getElementById("talkAgentSelect")?.addEventListener("change", (e) => {
        app._talkAccountId = e.target.value;
        populateTalkAgents(app, app._talkAccountId);
        if (app._talkAccountId) loadTalkVoices(app, app._talkAccountId);
    });
    document.getElementById("talkVoiceSelect")?.addEventListener("change", async (e) => {
        const acct = getTalkAccount(app);
        const vid = e.target.value;
        if (!acct || !vid) return;
        const opt = e.target.selectedOptions?.[0];
        const vname = opt?.dataset?.voiceName || "";
        try {
            await app.api(`/api/accounts/${encodeURIComponent(acct.id)}/voice`, {
                method: "POST", body: JSON.stringify({ voice_id: vid, voice_name: vname }),
            });
            const badge = document.getElementById("talkVoiceBadge");
            if (badge) badge.textContent = vname || "Tersimpan";
            if (typeof app.toast === "function") app.toast(`Suara ${acct.name} diganti ke ${vname || vid}.`);
        } catch (err) {
            if (typeof app.toast === "function") app.toast(err.message, true);
        }
    });
    document.getElementById("talkTestVoiceBtn")?.addEventListener("click", async () => {
        const acct = getTalkAccount(app);
        if (!acct) return;
        setTalkState(app, "speaking", `Memutar contoh suara ${acct.name}…`);
        await fetchAndPlayMuseVoice(app, acct.id, `Halo Boss, ini suara ${acct.name}. Ada yang bisa aku bantu?`, {
            onDone: () => setTalkState(app, "idle", "Siap mengobrol. Tekan mic untuk bicara."),
        });
    });
    document.getElementById("talkTextSendBtn")?.addEventListener("click", () => {
        const inp = document.getElementById("talkTextInput");
        const val = (inp?.value || "").trim();
        if (!val) return;
        inp.value = "";
        app.sendTalkTurn(val);
    });
    document.getElementById("talkTextInput")?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            document.getElementById("talkTextSendBtn")?.click();
        }
    });
    document.getElementById("talkModal")?.addEventListener("click", (e) => {
        if (e.target.id === "talkModal") app.closeTalkModal();
    });
}

export function attachVoice(AppClass) {
    Object.assign(AppClass.prototype, {
        openTalkModal(account = null) {
            bindTalkEvents(this);
            if (!this.accounts?.length) {
                if (typeof this.toast === "function") this.toast("Hubungkan akun muse.ai terlebih dahulu.", true);
                return;
            }
            const room = this.rooms?.find((r) => r.id === this.currentRoomId);
            const fallbackId = room?.members?.[0]?.id || this.accounts[0].id;
            this._talkAccountId = account?.id || this._talkAccountId || fallbackId;
            this._talkOpen = true;
            populateTalkAgents(this, this._talkAccountId);
            setTalkTranscript("", "Tekan Mulai Bicara atau ketik pesan di bawah untuk mendengar suara asli Muse.");
            const noMicNote = SpeechRec ? "" : " (Browser ini tidak mendukung mic Web Speech; gunakan kolom ketik.)";
            setTalkState(this, "idle", `Siap berbicara dengan ${getTalkAccount(this)?.name || "Muse"}.${noMicNote}`);
            document.getElementById("talkModal")?.classList.add("open");
            loadTalkVoices(this, this._talkAccountId);
        },

        closeTalkModal() {
            this._talkOpen = false;
            stopTalkMic(this);
            stopTalkAudio(this);
            setTalkState(this, "idle", "");
            document.getElementById("talkModal")?.classList.remove("open");
        },

        toggleTalkListen() {
            if (this._talkState === "listening") {
                stopTalkMic(this);
                setTalkState(this, "idle", "Mic dihentikan.");
                return;
            }
            if (!SpeechRec) {
                setTalkState(this, "idle", "Browser tidak mendukung Web Speech mic. Gunakan kolom ketik di bawah.");
                return;
            }
            stopTalkAudio(this);
            const rec = new SpeechRec();
            rec.lang = document.getElementById("talkLangSelect")?.value || "id-ID";
            rec.interimResults = true;
            rec.continuous = false;
            let finalText = "";
            this._talkRec = rec;
            setTalkState(this, "listening", "Mendengarkan… silakan bicara.");
            rec.onresult = (ev) => {
                let interim = "";
                for (let i = ev.resultIndex; i < ev.results.length; i++) {
                    const txt = ev.results[i][0]?.transcript || "";
                    if (ev.results[i].isFinal) finalText += txt;
                    else interim += txt;
                }
                setTalkTranscript((finalText + interim).trim(), null);
            };
            rec.onerror = (ev) => {
                stopTalkMic(this);
                setTalkState(this, "idle", `Mic terkendala: ${ev.error || "tidak diizinkan"}.`);
            };
            rec.onend = () => {
                this._talkRec = null;
                const clean = finalText.trim();
                if (clean && this._talkOpen) this.sendTalkTurn(clean);
                else if (this._talkOpen && this._talkState === "listening") {
                    setTalkState(this, "idle", "Tidak ada suara terdeteksi. Coba lagi.");
                }
            };
            try { rec.start(); } catch (err) {
                setTalkState(this, "idle", `Gagal membuka mic: ${err.message}`);
            }
        },

        async sendTalkTurn(text) {
            const acct = getTalkAccount(this);
            if (!acct) return;
            stopTalkMic(this);
            stopTalkAudio(this);
            setTalkTranscript(text, "Menghubungi VM Muse…");
            setTalkState(this, "thinking", `${acct.name} sedang berpikir…`);
            try {
                const dm = await this.api("/api/rooms", {
                    method: "POST",
                    body: JSON.stringify({ name: acct.name, kind: "direct", member_ids: [acct.id], auto_mode: "none" }),
                });
                const roomId = dm.room?.id || dm.room_id;
                const prev = await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages?limit=5`);
                const afterId = Math.max(0, ...(prev.messages || []).map((m) => m.id || 0));
                await this.api(`/api/rooms/${encodeURIComponent(roomId)}/messages`, {
                    method: "POST", body: JSON.stringify({ text, attachments: [] }),
                });
                const reply = await waitForDirectReply(this, roomId, afterId);
                if (!this._talkOpen) return;
                if (!reply) {
                    setTalkState(this, "idle", "Waktu tunggu balasan habis.");
                    return;
                }
                setTalkTranscript(text, reply.content || "(Balasan kosong)");
                setTalkState(this, "speaking", `${acct.name} sedang berbicara…`);
                const autoLoop = Boolean(document.getElementById("talkLoopToggle")?.checked);
                await fetchAndPlayMuseVoice(this, acct.id, reply.content || "", {
                    onDone: () => {
                        if (!this._talkOpen) return;
                        if (autoLoop && SpeechRec) this.toggleTalkListen();
                        else setTalkState(this, "idle", "Selesai. Tekan mic untuk melanjutkan.");
                    },
                });
            } catch (e) {
                setTalkTranscript(text, `Gagal: ${e.message}`);
                setTalkState(this, "idle", "Terjadi kendala saat mengirim pesan suara.");
            }
        },

        async playMuseVoice(accountId, text, btn = null) {
            if (btn && btn.dataset.playing === "1") {
                stopTalkAudio(this);
                btn.dataset.playing = "0";
                setBtnIconLabel(btn, "volume", "", 13);
                return;
            }
            await fetchAndPlayMuseVoice(this, accountId, text, { btn });
        },
    });
}
