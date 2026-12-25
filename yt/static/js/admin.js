/**
 * YT Studio — Admin panel logic.
 * Unlock with the admin password, connect one shared YouTube (alt) account
 * by saving exported cookies, verify the connection and disconnect it.
 */
(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const body = document.body;
    const AUTHED = body.dataset.authed === "1";
    const LOCKED = body.dataset.locked === "1";

    // ─── Helpers ──────────────────────────────────────────────────────────
    function escapeHtml(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#039;");
    }

    function fmtWhen(iso) {
        if (!iso) return "";
        const d = new Date(iso);
        if (isNaN(d.getTime())) return String(iso);
        try {
            return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(d);
        } catch (e) { return d.toLocaleString(); }
    }

    let _toastSeq = 0;
    function showToast(message, type) {
        type = type === "success" || type === "error" ? type : "info";
        const box = $("toast-container");
        if (!box) return;
        const id = "toast-" + (++_toastSeq);
        while (box.children.length >= 3) box.firstElementChild.remove();
        const el = document.createElement("div");
        el.className = "toast toast-" + type;
        el.id = id;
        el.setAttribute("role", type === "error" ? "alert" : "status");
        el.innerHTML =
            '<span class="toast-icon" aria-hidden="true">' +
            (type === "success" ? "✅" : type === "error" ? "❌" : "ℹ️") + "</span>" +
            '<span class="toast-message">' + escapeHtml(message) + "</span>" +
            '<button class="toast-close" type="button" aria-label="Dismiss">✕</button>';
        el.querySelector(".toast-close").addEventListener("click", () => dismissToast(id));
        box.appendChild(el);
    }

    function dismissToast(id) {
        const el = $(id);
        if (!el) return;
        el.style.animation = "toastOut 0.3s var(--ease-out) forwards";
        setTimeout(() => el.remove(), 300);
    }

    async function api(path, options) {
        const res = await fetch(path, Object.assign({
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", "Accept": "application/json" }
        }, options || {}));
        let data = null;
        try { data = await res.json(); } catch (e) { data = null; }
        if (res.status === 401 && path !== "/api/admin/login") {
            showToast("Session expired. Reload to log in again.", "error");
            setTimeout(() => location.reload(), 900);
        }
        if (!res.ok) {
            const err = new Error((data && data.error) || ("Request failed (" + res.status + ")"));
            err.status = res.status;
            err.data = data;
            throw err;
        }
        return data || {};
    }

    // ─── Simple confirm modal (self-contained) ────────────────────────────
    function confirmDialog(message, okLabel) {
        return new Promise((resolve) => {
            const wrap = document.createElement("div");
            wrap.className = "modal-backdrop";
            wrap.innerHTML =
                '<div class="modal" role="dialog" aria-modal="true">' +
                '<div class="modal-message">' + escapeHtml(message) + "</div>" +
                '<div class="modal-actions">' +
                '<button class="btn btn-sm btn-secondary" type="button" data-modal="cancel">Cancel</button>' +
                '<button class="btn btn-sm btn-danger" type="button" data-modal="ok">' + escapeHtml(okLabel || "Confirm") + "</button>" +
                "</div></div>";
            const close = (val) => { wrap.remove(); document.removeEventListener("keydown", onKey); resolve(val); };
            const onKey = (e) => { if (e.key === "Escape") close(false); };
            wrap.addEventListener("click", (e) => {
                if (e.target === wrap) return close(false);
                const b = e.target.closest("[data-modal]");
                if (b) close(b.dataset.modal === "ok");
            });
            document.addEventListener("keydown", onKey);
            ($("modal-root") || document.body).appendChild(wrap);
            const okBtn = wrap.querySelector('[data-modal="ok"]');
            if (okBtn) okBtn.focus();
        });
    }

    // ─── Login / logout ───────────────────────────────────────────────────
    function wireLogin() {
        const form = $("admin-login-form");
        if (!form) return;
        const input = $("admin-password");
        const btn = $("admin-login-btn");
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const password = (input.value || "").trim();
            if (!password) { showToast("Enter the admin password.", "error"); input.focus(); return; }
            btn.disabled = true;
            const old = btn.textContent;
            btn.textContent = "Unlocking…";
            try {
                await api("/api/admin/login", { method: "POST", body: JSON.stringify({ password }) });
                showToast("Unlocked.", "success");
                setTimeout(() => location.reload(), 250);
            } catch (err) {
                showToast(err.message || "Login failed.", "error");
                input.select();
                btn.disabled = false;
                btn.textContent = old;
            }
        });
    }

    function wireLogout() {
        const btn = $("admin-logout-btn");
        if (!btn) return;
        btn.addEventListener("click", async () => {
            btn.disabled = true;
            try { await api("/api/admin/logout", { method: "POST", body: "{}" }); } catch (e) {}
            location.reload();
        });
    }

    // ─── Status rendering (authed panel only) ─────────────────────────────
    let _status = null;

    function renderStatus(st) {
        _status = st || {};
        const row = $("yt-status-row");
        const title = $("yt-status-title");
        const sub = $("yt-status-sub");
        const verifyBtn = $("yt-verify-btn");
        const disconnectBtn = $("yt-disconnect-btn");
        const verifyBox = $("yt-verify-box");
        const eventsBox = $("yt-events");
        if (!row || !title || !sub) return;

        row.classList.remove("online", "warn", "offline");
        const ev = st.events || [];
        const ver = st.last_verification || null;

        if (!st.connected) {
            row.classList.add("offline");
            title.textContent = "No YouTube account connected";
            sub.textContent = "Downloads use anonymous requests — YouTube may show the bot check. Paste cookies below to connect.";
            if (verifyBtn) verifyBtn.disabled = true;
            if (disconnectBtn) disconnectBtn.disabled = true;
        } else if (st.cookies_expired || !st.signed_in_cookies) {
            row.classList.add("warn");
            if (st.cookies_expired) {
                title.textContent = "Connected cookies have expired";
                sub.textContent = "Sign in to youtube.com with the alt account again and export fresh cookies.";
            } else {
                title.textContent = "Cookies saved, but no YouTube sign-in cookies found";
                sub.textContent = "These look like anonymous cookies. Sign in to youtube.com with the alt account and export again.";
            }
            if (verifyBtn) verifyBtn.disabled = false;
            if (disconnectBtn) disconnectBtn.disabled = false;
        } else if (ver && !ver.ok) {
            row.classList.add("offline");
            title.textContent = "Connected — YouTube rejected the request";
            sub.textContent = (st.cookie_count || 0) + " cookies stored" +
                (st.expires_at ? " · sign-in cookies expire " + fmtWhen(st.expires_at) : "") +
                " · export fresh cookies if this keeps happening.";
            if (verifyBtn) verifyBtn.disabled = false;
            if (disconnectBtn) disconnectBtn.disabled = false;
        } else {
            row.classList.add("online");
            title.textContent = "Connected" + (st.account_label ? " — " + st.account_label : "") +
                (ver && ver.ok ? " · verified" : "");
            const parts = [(st.cookie_count || 0) + " cookies stored"];
            if (st.expires_at) parts.push("sign-in cookies expire " + fmtWhen(st.expires_at));
            if (st.updated_at) parts.push("saved " + fmtWhen(st.updated_at));
            sub.textContent = parts.join(" · ");
            if (verifyBtn) verifyBtn.disabled = false;
            if (disconnectBtn) disconnectBtn.disabled = false;
        }

        if (verifyBox) {
            if (ver && ver.message) {
                verifyBox.hidden = false;
                verifyBox.className = "yt-verify-box " + (ver.ok ? "ok" : "fail");
                verifyBox.innerHTML =
                    '<span class="verify-icon" aria-hidden="true">' + (ver.ok ? "✓" : "✕") + "</span>" +
                    '<div class="verify-body">' +
                    '<div class="verify-title">' + (ver.ok ? "YouTube accepted the connection" : "Verification failed") + "</div>" +
                    '<div class="verify-msg">' + escapeHtml(ver.message) + "</div>" +
                    (st.last_verified_at ? '<div class="verify-time">Checked ' + escapeHtml(fmtWhen(st.last_verified_at)) + "</div>" : "") +
                    "</div>";
            } else if (verifyBox.classList.contains("busy")) {
                // keep in-progress message
            } else {
                verifyBox.hidden = true;
                verifyBox.innerHTML = "";
            }
        }

        if (eventsBox) {
            if (ev.length) {
                eventsBox.hidden = false;
                eventsBox.innerHTML = '<div class="yt-events-title">Recent activity</div><ul>' +
                    ev.slice().reverse().map((e) => {
                        const cls = e.ok === true ? "ev-ok" : e.ok === false ? "ev-fail" : "";
                        return '<li class="' + cls + '"><time>' + escapeHtml(fmtWhen(e.at)) + "</time>" +
                            '<span class="event-msg">' + escapeHtml(e.message || "") + "</span></li>";
                    }).join("") + "</ul>";
            } else {
                eventsBox.hidden = true;
                eventsBox.innerHTML = "";
            }
        }
    }

    async function loadStatus() {
        try {
            const st = await api("/api/admin/youtube");
            renderStatus(st);
        } catch (err) {
            showToast(err.message || "Could not load status.", "error");
        }
    }

    function setVerifyBusy(busy, msg) {
        const box = $("yt-verify-box");
        const btn = $("yt-verify-btn");
        if (btn) {
            btn.disabled = busy || !(_status && _status.connected);
            btn.textContent = busy ? "Verifying…" : "✓ Verify connection";
        }
        if (!box) return;
        if (busy) {
            box.hidden = false;
            box.className = "yt-verify-box busy";
            box.innerHTML =
                '<span class="verify-icon" aria-hidden="true"><span class="spinner"></span></span>' +
                '<div class="verify-body"><div class="verify-title">Checking with YouTube…</div>' +
                '<div class="verify-msg">' + escapeHtml(msg || "Making a real request with the stored cookies.") + "</div></div>";
        }
    }

    async function runVerify(auto) {
        setVerifyBusy(true, auto ? "Cookies saved — checking whether YouTube accepts them." : "Making a real request with the stored cookies.");
        try {
            const res = await api("/api/admin/youtube/verify", { method: "POST", body: "{}" });
            await loadStatus();
            showToast(res.message || (res.ok ? "Verified." : "Verification failed."), res.ok ? "success" : "error");
        } catch (err) {
            await loadStatus();
            showToast(err.message || "Verification failed.", "error");
        } finally {
            const btn = $("yt-verify-btn");
            if (btn) btn.textContent = "✓ Verify connection";
        }
    }

    function wirePanel() {
        if (!AUTHED || LOCKED) return;

        const verifyBtn = $("yt-verify-btn");
        if (verifyBtn) verifyBtn.addEventListener("click", () => runVerify(false));

        const disconnectBtn = $("yt-disconnect-btn");
        if (disconnectBtn) {
            disconnectBtn.addEventListener("click", async () => {
                if (!_status || !_status.connected) return;
                const ok = await confirmDialog(
                    "Disconnect the shared YouTube account? The stored cookie file will be deleted and every download will fall back to anonymous requests.",
                    "Disconnect"
                );
                if (!ok) return;
                disconnectBtn.disabled = true;
                try {
                    const st = await api("/api/admin/youtube/disconnect", { method: "POST", body: "{}" });
                    renderStatus(st);
                    showToast("YouTube account disconnected. Cookies deleted.", "success");
                } catch (err) {
                    showToast(err.message || "Could not disconnect.", "error");
                    disconnectBtn.disabled = false;
                }
            });
        }

        const input = $("yt-cookie-input");
        const fileInput = $("yt-cookie-file");
        const dropzone = $("yt-dropzone");
        const labelInput = $("yt-cookie-label");
        const clearBtn = $("yt-clear-btn");
        const form = $("yt-cookie-form");
        const saveBtn = $("yt-save-btn");

        if (clearBtn && input) {
            clearBtn.addEventListener("click", () => {
                input.value = "";
                if (fileInput) fileInput.value = "";
                input.focus();
            });
        }

        function fillFromFile(file) {
            if (!file) return;
            if (file.size > 512 * 1024) {
                showToast("That file is over 512 KB. Export only youtube.com cookies.", "error");
                return;
            }
            const reader = new FileReader();
            reader.onload = () => {
                if (input) {
                    input.value = String(reader.result || "");
                    input.dispatchEvent(new Event("input"));
                }
                if (labelInput && !labelInput.value.trim()) {
                    const base = (file.name || "").replace(/\.[^.]+$/, "").replace(/[-_]+/g, " ").trim();
                    if (base && base.toLowerCase() !== "cookies") labelInput.value = base.slice(0, 60);
                }
                showToast("Loaded " + (file.name || "cookies") + " — review it, then save & connect.", "info");
            };
            reader.onerror = () => showToast("Could not read that file.", "error");
            reader.readAsText(file);
        }

        if (fileInput) {
            fileInput.addEventListener("change", () => fillFromFile(fileInput.files && fileInput.files[0]));
        }
        if (dropzone) {
            ["dragenter", "dragover"].forEach((ev) =>
                dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.add("dragging"); }));
            ["dragleave", "drop"].forEach((ev) =>
                dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.remove("dragging"); }));
            dropzone.addEventListener("drop", (e) => {
                const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
                if (f) fillFromFile(f);
            });
        }
        if (input) {
            input.addEventListener("keydown", (e) => {
                if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                    e.preventDefault();
                    if (form) form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit", { cancelable: true }));
                }
            });
        }

        if (form) {
            form.addEventListener("submit", async (e) => {
                e.preventDefault();
                const raw = (input && input.value || "").trim();
                if (!raw) {
                    showToast("Paste exported cookies or choose a cookies.txt / JSON file first.", "error");
                    if (input) input.focus();
                    return;
                }
                const label = (labelInput && labelInput.value || "").trim().slice(0, 60);
                saveBtn.disabled = true;
                const old = saveBtn.textContent;
                saveBtn.textContent = "Saving…";
                try {
                    const st = await api("/api/admin/youtube/cookies", {
                        method: "POST",
                        body: JSON.stringify({ cookies: raw, label: label })
                    });
                    if (input) input.value = "";
                    if (fileInput) fileInput.value = "";
                    renderStatus(st);
                    showToast("Cookies saved (" + (st.cookie_count || 0) + "). Verifying with YouTube…", "success");
                    await runVerify(true);
                } catch (err) {
                    showToast(err.message || "Could not save cookies.", "error");
                } finally {
                    saveBtn.disabled = false;
                    saveBtn.textContent = old;
                }
            });
        }

        loadStatus();
        // Refresh the status card every 60s (e.g. if verification runs elsewhere).
        setInterval(() => { if (!document.hidden) loadStatus(); }, 60000);
    }

    // ─── Motion preference ────────────────────────────────────────────────
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        document.documentElement.classList.add("reduced-motion");
    }

    wireLogin();
    wireLogout();
    wirePanel();
})();
