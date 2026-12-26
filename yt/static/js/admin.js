/**
 * YT Studio — Admin panel logic.
 *
 * Tabs: Overview · Connected (shared YouTube account) · API (Rust gateway keys)
 *       Custom (site identity, banners, defaults, maintenance) · Queue
 *       Library (Ghana Music cache) · Logs · Security
 *
 * Login/logout, YouTube cookie flow, API key CRUD, settings form, queue
 * monitor, cache jobs, log viewers and admin password management all live here.
 */
(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const body = document.body;
    const AUTHED = body.dataset.authed === "1";
    const LOCKED = body.dataset.locked === "1";
    const ADMIN_TABS = ["overview", "connected", "api", "custom", "queue", "library", "logs", "security"];
    let _currentTab = null;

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

    function fmtRelative(iso) {
        if (!iso) return "";
        const d = new Date(iso);
        if (isNaN(d.getTime())) return String(iso);
        const secs = Math.round((Date.now() - d.getTime()) / 1000);
        if (secs < 45) return "just now";
        if (secs < 3600) return Math.max(1, Math.round(secs / 60)) + "m ago";
        if (secs < 86400) return Math.round(secs / 3600) + "h ago";
        if (secs < 86400 * 30) return Math.round(secs / 86400) + "d ago";
        return fmtWhen(iso);
    }

    function fmtDuration(secs) {
        secs = Math.max(0, Number(secs) || 0);
        const d = Math.floor(secs / 86400);
        const h = Math.floor((secs % 86400) / 3600);
        const m = Math.floor((secs % 3600) / 60);
        const s = Math.floor(secs % 60);
        if (d > 0) return d + "d " + h + "h";
        if (h > 0) return h + "h " + m + "m";
        if (m > 0) return m + "m " + s + "s";
        return s + "s";
    }

    function fmtBytes(n) {
        if (n == null || isNaN(n)) return "—";
        n = Number(n);
        if (n < 1024) return n + " B";
        const units = ["KB", "MB", "GB", "TB"];
        let i = -1;
        do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
        return n.toFixed(n >= 100 ? 0 : 1) + " " + units[i];
    }

    function fmtNum(n) {
        const v = Number(n);
        if (isNaN(v)) return "—";
        try { return v.toLocaleString(); } catch (e) { return String(v); }
    }

    function shortClient(client) {
        const s = String(client || "");
        if (!s) return "—";
        if (s.startsWith("api:")) return s.slice(0, 14);
        return s.slice(0, 10) + "…";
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

    async function copyText(text, label) {
        const value = String(text == null ? "" : text);
        if (!value) { showToast("Nothing to copy.", "info"); return false; }
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(value);
            } else {
                const ta = document.createElement("textarea");
                ta.value = value;
                ta.setAttribute("readonly", "");
                ta.style.position = "fixed";
                ta.style.opacity = "0";
                document.body.appendChild(ta);
                ta.select();
                document.execCommand("copy");
                ta.remove();
            }
            showToast((label || "Copied") + " to clipboard.", "success");
            return true;
        } catch (e) {
            showToast("Could not copy — select and copy manually.", "error");
            return false;
        }
    }

    // ─── Modals (self-contained) ──────────────────────────────────────────
    function confirmDialog(message, okLabel, danger) {
        return new Promise((resolve) => {
            const wrap = document.createElement("div");
            wrap.className = "modal-backdrop";
            const okClass = danger === false ? "btn-primary" : "btn-danger";
            wrap.innerHTML =
                '<div class="modal" role="dialog" aria-modal="true">' +
                '<div class="modal-message">' + escapeHtml(message) + "</div>" +
                '<div class="modal-actions">' +
                '<button class="btn btn-sm btn-secondary" type="button" data-modal="cancel">Cancel</button>' +
                '<button class="btn btn-sm ' + okClass + '" type="button" data-modal="ok">' + escapeHtml(okLabel || "Confirm") + "</button>" +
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

    /**
     * Generic form modal. `fields`: [{name, label, type, value, min, max, step, placeholder, hint}]
     * Resolves to an object of values, or null when cancelled.
     */
    function formDialog(opts) {
        return new Promise((resolve) => {
            const fields = opts.fields || [];
            const wrap = document.createElement("div");
            wrap.className = "modal-backdrop";
            wrap.innerHTML =
                '<div class="modal admin-modal" role="dialog" aria-modal="true" aria-label="' + escapeHtml(opts.title || "Dialog") + '">' +
                (opts.title ? '<h3 class="admin-modal-title">' + escapeHtml(opts.title) + "</h3>" : "") +
                (opts.message ? '<div class="modal-message">' + escapeHtml(opts.message) + "</div>" : "") +
                '<form class="admin-modal-form" autocomplete="off">' +
                fields.map((f, i) =>
                    '<div class="input-group">' +
                    '<label for="mf-' + i + '">' + escapeHtml(f.label || f.name) + "</label>" +
                    '<input class="input-field" id="mf-' + i + '" name="' + escapeHtml(f.name) + '" type="' + escapeHtml(f.type || "text") + '"' +
                    (f.value != null ? ' value="' + escapeHtml(f.value) + '"' : "") +
                    (f.min != null ? ' min="' + escapeHtml(f.min) + '"' : "") +
                    (f.max != null ? ' max="' + escapeHtml(f.max) + '"' : "") +
                    (f.step != null ? ' step="' + escapeHtml(f.step) + '"' : "") +
                    (f.placeholder ? ' placeholder="' + escapeHtml(f.placeholder) + '"' : "") +
                    (f.required === false ? "" : " required") + ">" +
                    (f.hint ? '<div class="admin-field-hint">' + escapeHtml(f.hint) + "</div>" : "") +
                    "</div>").join("") +
                (opts.error ? '<div class="admin-modal-error" role="alert">' + escapeHtml(opts.error) + "</div>" : "") +
                '<div class="modal-actions">' +
                '<button class="btn btn-sm btn-secondary" type="button" data-modal="cancel">Cancel</button>' +
                '<button class="btn btn-sm ' + (opts.danger ? "btn-danger" : "btn-primary") + '" type="submit">' + escapeHtml(opts.okLabel || "Save") + "</button>" +
                "</div></form>";
            const form = wrap.querySelector("form");
            const close = (val) => { wrap.remove(); document.removeEventListener("keydown", onKey); resolve(val); };
            const onKey = (e) => { if (e.key === "Escape") close(null); };
            wrap.addEventListener("click", (e) => {
                if (e.target === wrap) close(null);
                if (e.target.closest('[data-modal="cancel"]')) close(null);
            });
            form.addEventListener("submit", (e) => {
                e.preventDefault();
                const out = {};
                fields.forEach((f, i) => {
                    const input = form.querySelector("#mf-" + i);
                    let v = input ? input.value.trim() : "";
                    if (f.type === "number" && v !== "") v = Number(v);
                    out[f.name] = v;
                });
                close(out);
            });
            document.addEventListener("keydown", onKey);
            ($("modal-root") || document.body).appendChild(wrap);
            const first = form.querySelector("input");
            if (first) first.focus();
        });
    }

    function passwordDialog(opts) {
        return formDialog({
            title: opts.title,
            message: opts.message,
            fields: [{ name: "password", label: "Current admin password", type: "password", placeholder: "••••••••••••" }],
            okLabel: opts.okLabel || "Confirm",
            danger: opts.danger === true,
        }).then((vals) => (vals && vals.password) || null);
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

    async function doLogout() {
        try { await api("/api/admin/logout", { method: "POST", body: "{}" }); } catch (e) {}
        location.href = "/admin";
    }

    function wireLogout() {
        const btn = $("admin-logout-btn");
        if (btn) btn.addEventListener("click", async () => {
            btn.disabled = true;
            await doLogout();
        });
        const secLogout = $("sec-logout-btn");
        if (secLogout) secLogout.addEventListener("click", () => doLogout());
    }

    // ─── Tabs ─────────────────────────────────────────────────────────────
    const LOADERS = {};

    function activateTab(name, skipHash) {
        if (ADMIN_TABS.indexOf(name) === -1) name = "overview";
        _currentTab = name;
        document.querySelectorAll(".admin-tab").forEach((t) => {
            const on = t.dataset.atab === name;
            t.classList.toggle("active", on);
            t.setAttribute("aria-selected", on ? "true" : "false");
            t.tabIndex = on ? 0 : -1;
        });
        document.querySelectorAll(".admin-tabpanel").forEach((p) => {
            p.hidden = p.dataset.atab !== name;
        });
        if (!skipHash) {
            try { history.replaceState(null, "", "#" + name); } catch (e) {}
        }
        const loader = LOADERS[name];
        if (loader) {
            try { loader(); } catch (e) { showToast("Could not load this section.", "error"); }
        }
    }

    function initTabs() {
        const nav = $("admin-tabs");
        if (!nav) return;
        const tabs = Array.from(nav.querySelectorAll(".admin-tab"));
        nav.addEventListener("click", (e) => {
            const btn = e.target.closest(".admin-tab");
            if (btn) activateTab(btn.dataset.atab);
        });
        nav.addEventListener("keydown", (e) => {
            if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
            const idx = tabs.findIndex((t) => t.dataset.atab === _currentTab);
            if (idx === -1) return;
            const next = tabs[(idx + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
            next.focus();
            activateTab(next.dataset.atab);
        });
        document.querySelectorAll("[data-goto]").forEach((btn) => {
            btn.addEventListener("click", () => {
                activateTab(btn.dataset.goto);
                window.scrollTo({ top: 0, behavior: "smooth" });
            });
        });
        let wanted = "";
        try { wanted = (location.hash || "").replace("#", ""); } catch (e) {}
        activateTab(ADMIN_TABS.indexOf(wanted) !== -1 ? wanted : "overview", true);
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  OVERVIEW
    // ═══════════════════════════════════════════════════════════════════════
    function kvRow(label, valueHtml, dot) {
        return '<li class="admin-kv-row-item"><span class="admin-kv-label">' + escapeHtml(label) + "</span>" +
            '<span class="admin-kv-value">' + (dot ? '<span class="admin-dot ' + dot + '" aria-hidden="true"></span>' : "") + valueHtml + "</span></li>";
    }

    function renderActivity(el, entries, emptyText) {
        if (!el) return;
        const list = entries || [];
        if (!list.length) {
            el.innerHTML = '<div class="admin-empty">' + escapeHtml(emptyText || "No activity yet.") + "</div>";
            return;
        }
        el.innerHTML = "<ul>" + list.map((e) =>
            '<li><span class="admin-activity-kind">' + escapeHtml(e.kind || "event") + "</span>" +
            '<span class="admin-activity-msg">' + escapeHtml(e.message || "") + "</span>" +
            '<time title="' + escapeHtml(e.at || "") + '">' + escapeHtml(fmtRelative(e.at)) + "</time></li>"
        ).join("") + "</ul>";
    }

    async function loadOverview() {
        let d;
        try { d = await api("/api/admin/overview"); }
        catch (err) { showToast(err.message || "Could not load overview.", "error"); return; }

        // Stat cards
        const yt = d.youtube || {};
        const ytEl = $("ov-stat-yt");
        if (ytEl) {
            ytEl.textContent = yt.connected ? "Connected" : "Not connected";
            ytEl.className = "admin-stat-value " + (yt.connected ? "ok" : "warn");
            $("ov-stat-yt-sub").textContent = yt.connected
                ? (yt.signed_in ? (yt.account_label || "Alt account") + (yt.last_verified_ok ? " · verified" : "") : "Cookies saved — no sign-in cookies")
                : "Using anonymous requests";
        }
        const q = d.queue || {};
        $("ov-stat-queue").textContent = fmtNum(q.active || 0) + " / " + fmtNum(q.max || 0);
        $("ov-stat-queue-sub").textContent = Object.keys(q.counts || {}).filter((k) => (q.counts[k] || 0) > 0)
            .map((k) => k + " " + q.counts[k]).join(" · ") || "Queue is empty";

        const c = d.cache || {};
        $("ov-stat-songs").textContent = fmtNum(c.songs || 0);
        $("ov-stat-songs-sub").textContent = (c.last_updated ? "Updated " + fmtRelative(c.last_updated) : "Not scraped yet") + " · " + (c.backend || "sqlite");

        const apiInfo = d.api || {};
        const keys = apiInfo.keys || {};
        $("ov-stat-api").textContent = fmtNum(keys.requests_today || 0);
        $("ov-stat-api-sub").textContent = fmtNum(keys.requests_total || 0) + " total · " + (keys.active_keys || 0) + " active key" + ((keys.active_keys || 0) === 1 ? "" : "s");

        $("ov-stat-uptime").textContent = fmtDuration(d.uptime_seconds);
        $("ov-stat-uptime-sub").textContent = "Version " + (d.version || "—");

        const sys = d.system || {};
        $("ov-stat-disk").textContent = fmtBytes(sys.disk_free_bytes);
        $("ov-stat-disk-sub").textContent = "Free on the download volume";

        // System status list
        const list = $("ov-system");
        if (list) {
            const svc = apiInfo.service || {};
            const sec = d.security || {};
            const site = d.site || {};
            list.innerHTML = [
                kvRow("Public API gateway", svc.ok ? "Online · " + escapeHtml(svc.detail || "ytvid-api") : "Offline · " + escapeHtml(svc.detail || "not reachable"), svc.ok ? "ok" : "fail"),
                kvRow("API keys", (keys.active_keys || 0) + " active · " + (keys.revoked_keys || 0) + " revoked", (keys.active_keys || 0) > 0 ? "ok" : ""),
                kvRow("Internal API token", apiInfo.internal_token_configured ? "Configured" : "Not set", apiInfo.internal_token_configured ? "ok" : "warn"),
                kvRow("YouTube cookie jar", sys.ytdlp_cookiefile ? "Saved on disk" : "Not present", sys.ytdlp_cookiefile ? "ok" : ""),
                kvRow("Maintenance mode", site.maintenance_enabled ? "On — downloads paused" : "Off", site.maintenance_enabled ? "warn" : "ok"),
                kvRow("Announcement banner", site.announcement_enabled ? "Shown on homepage" : "Hidden", ""),
                kvRow("Proxy routes", String(sys.proxy_routes || 0) + " configured", ""),
                kvRow("Background jobs", sys.background_jobs ? "Running" : "Disabled", sys.background_jobs ? "ok" : "warn"),
                kvRow("Admin password source", sec.source === "panel" ? "Saved from panel" : sec.source === "env" ? "Server environment" : "Not configured", sec.source === "none" ? "fail" : "ok"),
                kvRow("Platform", escapeHtml(sys.platform || "—") + " · Python " + escapeHtml(sys.python || "—"), ""),
            ].join("");
        }
        renderActivity($("ov-activity"), d.activity, "No admin activity recorded yet.");
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  CONNECTED — shared YouTube account (unchanged flow)
    // ═══════════════════════════════════════════════════════════════════════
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

    function wireYouTube() {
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
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  API — Rust gateway keys
    // ═══════════════════════════════════════════════════════════════════════
    let _apiData = null;

    function renderApiService(svc) {
        const pill = $("api-service-pill");
        const text = $("api-service-pill-text");
        const note = $("api-service-note");
        if (!pill || !text) return;
        svc = svc || {};
        pill.classList.remove("online", "offline", "warn");
        if (svc.ok && svc.configured === false) {
            pill.classList.add("warn");
            text.textContent = "Rust gateway — token missing";
            if (note) {
                note.hidden = false;
                note.className = "admin-note warn";
                note.textContent = "The Rust gateway is running but API_INTERNAL_TOKEN is not configured on one side. Set the same API_INTERNAL_TOKEN in the supervisor configs for ytvid and ytvid-api, then restart both.";
            }
        } else if (svc.ok) {
            pill.classList.add("online");
            text.textContent = "Rust gateway online";
            if (note) { note.hidden = true; note.textContent = ""; }
        } else {
            pill.classList.add("offline");
            text.textContent = "Rust gateway offline";
            if (note) {
                note.hidden = false;
                note.className = "admin-note danger";
                note.textContent = "Public API calls to /api/v1 will return 503 until the ytvid-api service is running (" + (svc.detail || "not reachable") + "). On the server: supervisorctl start ytvid-api";
            }
        }
    }

    function keyLimitsText(k) {
        return "<strong>" + fmtNum(k.rate_limit_per_min) + "</strong> /min · <strong>" + fmtNum(k.rate_limit_per_day) +
            "</strong> /day · <strong>" + fmtNum(k.max_urls) + "</strong> URLs/request";
    }

    function renderApiKeys(d) {
        _apiData = d;
        const stats = d.stats || {};
        $("api-requests-today").textContent = fmtNum(stats.requests_today || 0);
        $("api-requests-total").textContent = fmtNum(stats.requests_total || 0);
        renderApiService(d.service);

        const wrap = $("api-keys-list");
        if (!wrap) return;
        const keys = d.keys || [];
        if (!keys.length) {
            wrap.innerHTML = '<div class="admin-empty">No API keys yet. Create one above to let an external app send requests through <code>/api/v1</code>.</div>';
            return;
        }
        wrap.innerHTML =
            '<table class="admin-table">' +
            "<thead><tr><th>Key</th><th>Limits</th><th>Usage</th><th>Status</th><th class=\"ta-right\">Actions</th></tr></thead><tbody>" +
            keys.map((k) => {
                const u = k.usage || {};
                const active = !!k.active;
                return "<tr>" +
                    '<td data-label="Key"><div class="admin-key-name">' + escapeHtml(k.name || "(unnamed)") + "</div>" +
                    '<code class="admin-key-prefix">' + escapeHtml(k.prefix || "") + "…</code>" +
                    '<div class="admin-cell-sub">Created ' + escapeHtml(fmtWhen(k.created_at)) + "</div></td>" +
                    '<td data-label="Limits">' + keyLimitsText(k) + "</td>" +
                    '<td data-label="Usage">' + fmtNum(u.today || 0) + " today · " + fmtNum(u.total || 0) + " total" +
                    '<div class="admin-cell-sub">' + (u.last_used_at ? "Last used " + escapeHtml(fmtWhen(u.last_used_at)) : "Never used") + "</div></td>" +
                    '<td data-label="Status"><span class="admin-status-badge ' + (active ? "ok" : "off") + '">' + (active ? "Active" : "Revoked") + "</span>" +
                    (k.revoked_at ? '<div class="admin-cell-sub">' + escapeHtml(fmtWhen(k.revoked_at)) + "</div>" : "") + "</td>" +
                    '<td data-label="Actions" class="ta-right"><div class="admin-row-actions">' +
                    '<button class="btn btn-sm btn-secondary" type="button" data-key-action="edit" data-key-id="' + escapeHtml(k.id) + '">Edit</button>' +
                    (active ? '<button class="btn btn-sm btn-secondary" type="button" data-key-action="revoke" data-key-id="' + escapeHtml(k.id) + '">Revoke</button>' : "") +
                    '<button class="btn btn-sm btn-danger" type="button" data-key-action="delete" data-key-id="' + escapeHtml(k.id) + '">Delete</button>' +
                    "</div></td></tr>";
            }).join("") +
            "</tbody></table>";
    }

    async function loadApiKeys() {
        try { renderApiKeys(await api("/api/admin/api-keys")); }
        catch (err) { showToast(err.message || "Could not load API keys.", "error"); }
    }

    function showNewKey(rawKey, meta) {
        const card = $("api-new-key-card");
        if (!card) return;
        card.hidden = false;
        $("api-new-key-value").textContent = rawKey;
        const base = location.origin + "/api/v1";
        $("api-new-key-example").textContent =
            "curl -s " + base + "/me \\\n  -H \"Authorization: Bearer " + rawKey + "\"";
        card.dataset.rawKey = rawKey;
        try { sessionStorage.setItem("yt_admin_last_key", rawKey); } catch (e) {}
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    function wireApi() {
        const form = $("api-key-form");
        if (form) {
            form.addEventListener("submit", async (e) => {
                e.preventDefault();
                const name = ($("api-key-name").value || "").trim();
                if (!name) { showToast("Give the key a name.", "error"); $("api-key-name").focus(); return; }
                const btn = $("api-key-create-btn");
                btn.disabled = true;
                const old = btn.textContent;
                btn.textContent = "Creating…";
                try {
                    const d = await api("/api/admin/api-keys", {
                        method: "POST",
                        body: JSON.stringify({
                            name: name,
                            rate_limit_per_min: Number($("api-key-per-min").value),
                            rate_limit_per_day: Number($("api-key-per-day").value),
                            max_urls: Number($("api-key-max-urls").value),
                        })
                    });
                    renderApiKeys(d);
                    if (d.key) showNewKey(d.key, d.meta);
                    form.reset();
                    showToast("API key created — copy it now, it won't be shown again.", "success");
                } catch (err) {
                    showToast(err.message || "Could not create the key.", "error");
                } finally {
                    btn.disabled = false;
                    btn.textContent = old;
                }
            });
        }

        const newKeyCopy = $("api-new-key-copy");
        if (newKeyCopy) newKeyCopy.addEventListener("click", () => {
            const card = $("api-new-key-card");
            copyText(card ? card.dataset.rawKey : "", "API key");
        });

        const refreshBtn = $("api-refresh-btn");
        if (refreshBtn) refreshBtn.addEventListener("click", loadApiKeys);

        const copyExampleBtn = $("api-copy-example-btn");
        if (copyExampleBtn) copyExampleBtn.addEventListener("click", () => {
            copyText(($("api-example-code") || {}).textContent || "", "Examples");
        });

        const list = $("api-keys-list");
        if (list) list.addEventListener("click", async (e) => {
            const btn = e.target.closest("[data-key-action]");
            if (!btn) return;
            const id = btn.dataset.keyId;
            const action = btn.dataset.keyAction;
            const key = ((_apiData && _apiData.keys) || []).find((k) => k.id === id);
            if (!key) return;

            if (action === "edit") {
                const vals = await formDialog({
                    title: "Edit limits — " + (key.name || key.prefix),
                    message: "Changes apply immediately in the Rust gateway.",
                    fields: [
                        { name: "rate_limit_per_min", label: "Requests per minute (1–600)", type: "number", value: key.rate_limit_per_min, min: 1, max: 600 },
                        { name: "rate_limit_per_day", label: "Requests per day (1–100000)", type: "number", value: key.rate_limit_per_day, min: 1, max: 100000 },
                        { name: "max_urls", label: "Max URLs per request (1–25)", type: "number", value: key.max_urls, min: 1, max: 25 },
                    ],
                    okLabel: "Save limits",
                });
                if (!vals) return;
                try {
                    const data = await api("/api/admin/api-keys/" + encodeURIComponent(id), {
                        method: "PATCH", body: JSON.stringify(vals)
                    });
                    renderApiKeys(data);
                    showToast("Limits updated for " + (key.name || key.prefix) + ".", "success");
                } catch (err) { showToast(err.message || "Could not update the key.", "error"); }
                return;
            }

            if (action === "revoke") {
                const ok = await confirmDialog(
                    "Revoke \"" + (key.name || key.prefix) + "\"? Requests using this key will start failing immediately. The record stays for audit until you delete it.",
                    "Revoke key"
                );
                if (!ok) return;
                try {
                    const data = await api("/api/admin/api-keys/" + encodeURIComponent(id) + "/revoke", { method: "POST", body: "{}" });
                    renderApiKeys(data);
                    showToast("API key revoked.", "success");
                } catch (err) { showToast(err.message || "Could not revoke the key.", "error"); }
                return;
            }

            if (action === "delete") {
                const ok = await confirmDialog(
                    "Delete the API key record \"" + (key.name || key.prefix) + "\" and its usage counters? This cannot be undone.",
                    "Delete permanently"
                );
                if (!ok) return;
                try {
                    const data = await api("/api/admin/api-keys/" + encodeURIComponent(id), { method: "DELETE" });
                    renderApiKeys(data);
                    showToast("API key deleted.", "success");
                } catch (err) { showToast(err.message || "Could not delete the key.", "error"); }
            }
        });

        // Restore the raw key banner across soft reloads in this tab only.
        try {
            const raw = sessionStorage.getItem("yt_admin_last_key");
            if (raw) {
                const card = $("api-new-key-card");
                if (card) {
                    card.hidden = false;
                    card.dataset.rawKey = raw;
                    $("api-new-key-value").textContent = raw;
                    $("api-new-key-example").textContent =
                        "curl -s " + location.origin + "/api/v1/me \\\n  -H \"Authorization: Bearer " + raw + "\"";
                }
            }
        } catch (e) {}
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  CUSTOM — persistent site settings
    // ═══════════════════════════════════════════════════════════════════════
    let _settings = null;

    function fillCustomForm(settings, defaults) {
        _settings = settings || {};
        document.querySelectorAll("#custom-form [data-setting]").forEach((el) => {
            const key = el.dataset.setting;
            const val = _settings[key];
            if (el.type === "checkbox") el.checked = !!val;
            else el.value = val == null ? "" : String(val);
        });
        const meta = $("cs-updated");
        if (meta) {
            meta.textContent = _settings.updated_at
                ? "Last saved " + fmtWhen(_settings.updated_at) + " · changes apply immediately."
                : "Using built-in defaults · changes apply immediately after saving.";
        }
        if (defaults && defaults.default_quality) {
            const q = $("cs-default-quality");
            if (q) q.dataset.default = defaults.default_quality;
        }
    }

    async function loadSettings() {
        try {
            const d = await api("/api/admin/settings");
            fillCustomForm(d.settings, d.defaults);
        } catch (err) { showToast(err.message || "Could not load settings.", "error"); }
    }

    function wireCustom() {
        const form = $("custom-form");
        if (!form) return;
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const patch = {};
            form.querySelectorAll("[data-setting]").forEach((el) => {
                const key = el.dataset.setting;
                if (el.type === "checkbox") patch[key] = !!el.checked;
                else patch[key] = el.value;
            });
            const btn = $("cs-save-btn");
            btn.disabled = true;
            const old = btn.textContent;
            btn.textContent = "Saving…";
            try {
                const d = await api("/api/admin/settings", { method: "PUT", body: JSON.stringify({ settings: patch }) });
                fillCustomForm(d.settings);
                showToast("Saved — the site is updated.", "success");
            } catch (err) {
                showToast(err.message || "Could not save settings.", "error");
            } finally {
                btn.disabled = false;
                btn.textContent = old;
            }
        });
        const resetBtn = $("cs-reset-btn");
        if (resetBtn) resetBtn.addEventListener("click", async () => {
            const ok = await confirmDialog("Restore every customization field (name, tagline, banners, availability note, defaults, maintenance) to the built-in values?", "Reset to defaults");
            if (!ok) return;
            try {
                const d = await api("/api/admin/settings/reset", { method: "POST", body: "{}" });
                fillCustomForm(d.settings);
                showToast("Site customization restored to defaults.", "success");
            } catch (err) { showToast(err.message || "Could not reset settings.", "error"); }
        });
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  QUEUE
    // ═══════════════════════════════════════════════════════════════════════
    const ACTIVE_STATUSES = ["queued", "downloading", "converting", "paused"];
    let _queueTimer = null;

    function queueChip(label, value, cls) {
        return '<span class="admin-chip ' + (cls || "") + '"><span>' + escapeHtml(label) + "</span><strong>" + escapeHtml(String(value)) + "</strong></span>";
    }

    function renderQueue(d) {
        const s = d.summary || {};
        const counts = s.counts || {};
        const sum = $("queue-summary");
        if (sum) {
            sum.innerHTML = [
                queueChip("Active", fmtNum(s.active || 0) + " / " + fmtNum(s.max || 0), (s.active || 0) > 0 ? "ok" : ""),
                queueChip("Max concurrent", fmtNum(s.max_concurrent || 0)),
                queueChip("Downloading", fmtNum(counts.downloading || 0)),
                queueChip("Queued", fmtNum(counts.queued || 0)),
                queueChip("Converting", fmtNum(counts.converting || 0)),
                queueChip("Done", fmtNum(counts.done || 0)),
                queueChip("Errors", fmtNum(counts.error || 0), (counts.error || 0) > 0 ? "fail" : ""),
                queueChip("Tracked total", fmtNum(s.total_tracked || 0)),
                queueChip("Per-visitor limits", (d.max_active_per_user || "—") + " active · " + (d.downloads_per_hour || "—") + "/h"),
            ].join("");
        }
        const wrap = $("queue-table");
        if (!wrap) return;
        const tasks = d.tasks || [];
        if (!tasks.length) {
            wrap.innerHTML = '<div class="admin-empty">The queue is empty. Downloads started by visitors and API clients will appear here.</div>';
            return;
        }
        wrap.innerHTML =
            '<table class="admin-table admin-table-queue">' +
            "<thead><tr><th>Task</th><th>Type</th><th>Status</th><th>Progress</th><th>Client</th><th>Created</th><th class=\"ta-right\">Actions</th></tr></thead><tbody>" +
            tasks.map((t) => {
                const st = t.status || "unknown";
                const isActive = ACTIVE_STATUSES.indexOf(st) !== -1;
                const name = t.title || t.url || t.id;
                const sub = [];
                if (t.artist) sub.push(t.artist);
                if (t.playlist_title) sub.push("playlist " + (t.track_index || "?") + "/" + (t.track_total || "?") + " · " + t.playlist_title);
                if (t.error_message) sub.push(t.error_message);
                if (t.filename) sub.push(t.filename);
                const typeLabel = (t.dl_type === "video" ? "🎥 " : "🎵 ") + escapeHtml(String(t.quality || "")) + (t.dl_type === "video" ? "" : " kbps");
                const pct = Math.max(0, Math.min(100, Number(t.progress) || 0));
                return "<tr>" +
                    '<td data-label="Task"><div class="admin-key-name">' + escapeHtml(String(name).slice(0, 90)) + "</div>" +
                    '<div class="admin-cell-sub">' + escapeHtml(t.id || "") + (sub.length ? " · " + escapeHtml(sub.join(" · ").slice(0, 140)) : "") + "</div></td>" +
                    '<td data-label="Type">' + typeLabel + '<div class="admin-cell-sub">' + escapeHtml(t.source || "youtube") + "</div></td>" +
                    '<td data-label="Status"><span class="admin-status-badge st-' + escapeHtml(st) + '">' + escapeHtml(st) + "</span></td>" +
                    '<td data-label="Progress"><div class="admin-progress"><span style="width:' + pct + '%"></span></div><span class="admin-cell-sub">' + fmtNum(t.progress || 0) + "%" + (t.speed ? " · " + escapeHtml(t.speed) : "") + (t.eta ? " · ETA " + escapeHtml(t.eta) : "") + "</span></td>" +
                    '<td data-label="Client"><code class="admin-key-prefix" title="' + escapeHtml(t.client_id || "") + '">' + escapeHtml(shortClient(t.client_id)) + "</code></td>" +
                    '<td data-label="Created"><span title="' + escapeHtml(t.created_at || "") + '">' + escapeHtml(fmtRelative(t.created_at)) + "</span></td>" +
                    '<td data-label="Actions" class="ta-right"><div class="admin-row-actions">' +
                    (isActive
                        ? '<button class="btn btn-sm btn-danger" type="button" data-queue-action="cancel" data-task-id="' + escapeHtml(t.id) + '">Cancel</button>'
                        : '<button class="btn btn-sm btn-secondary" type="button" data-queue-action="remove" data-task-id="' + escapeHtml(t.id) + '">Remove</button>') +
                    "</div></td></tr>";
            }).join("") +
            "</tbody></table>";
    }

    async function loadQueue() {
        try { renderQueue(await api("/api/admin/queue")); }
        catch (err) { showToast(err.message || "Could not load the queue.", "error"); }
    }

    function wireQueue() {
        const refreshBtn = $("queue-refresh-btn");
        if (refreshBtn) refreshBtn.addEventListener("click", loadQueue);

        const clearBtn = $("queue-clear-btn");
        if (clearBtn) clearBtn.addEventListener("click", async () => {
            const ok = await confirmDialog("Remove every finished task that no longer has a file on disk from the queue list? Active downloads are left alone.", "Clear finished");
            if (!ok) return;
            try {
                const d = await api("/api/admin/queue/clear-finished", { method: "POST", body: "{}" });
                showToast("Cleared " + (d.removed || 0) + " finished task" + ((d.removed || 0) === 1 ? "" : "s") + ".", "success");
                loadQueue();
            } catch (err) { showToast(err.message || "Could not clear finished tasks.", "error"); }
        });

        const wrap = $("queue-table");
        if (wrap) wrap.addEventListener("click", async (e) => {
            const btn = e.target.closest("[data-queue-action]");
            if (!btn) return;
            const id = btn.dataset.taskId;
            const action = btn.dataset.queueAction;
            if (action === "cancel") {
                const ok = await confirmDialog("Cancel task " + id + "? The visitor's download stops and partial files are removed.", "Cancel task");
                if (!ok) return;
            }
            btn.disabled = true;
            try {
                await api("/api/admin/queue/" + encodeURIComponent(id) + "/" + action, { method: "POST", body: "{}" });
                showToast(action === "cancel" ? "Task " + id + " cancelled." : "Task " + id + " removed.", "success");
            } catch (err) { showToast(err.message || "Queue action failed.", "error"); }
            loadQueue();
        });

        // While the Queue tab is open, refresh every 5s.
        _queueTimer = setInterval(() => {
            if (document.hidden || _currentTab !== "queue") return;
            loadQueue();
        }, 5000);
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  LIBRARY — Ghana Music cache
    // ═══════════════════════════════════════════════════════════════════════
    let _libPollTimer = null;
    const LIB_JOB_LABELS = { refresh: "Refresh listings", mp3: "Fill MP3 links", deep: "Deep cache" };

    function renderLibrary(d) {
        const c = d.cache || {};
        const stats = $("lib-stats");
        if (stats) {
            stats.innerHTML = [
                '<div class="admin-mini-kv"><span>Total songs</span><strong>' + fmtNum(d.total_songs || c.songs || 0) + "</strong></div>",
                '<div class="admin-mini-kv"><span>Cached rows</span><strong>' + fmtNum(c.songs || 0) + "</strong></div>",
                '<div class="admin-mini-kv"><span>Deepest page</span><strong>' + fmtNum(c.max_page || 0) + "</strong></div>",
                '<div class="admin-mini-kv"><span>Archive pages</span><strong>' + fmtNum(d.total_pages || c.pages || 0) + "</strong></div>",
                '<div class="admin-mini-kv"><span>Storage</span><strong>' + escapeHtml(String(c.backend || "sqlite")) + (c.db_bytes != null ? " · " + fmtBytes(c.db_bytes) : "") + "</strong></div>",
                '<div class="admin-mini-kv"><span>Last updated</span><strong title="' + escapeHtml(c.last_updated || "") + '">' + (c.last_updated ? escapeHtml(fmtRelative(c.last_updated)) : "Never") + "</strong></div>",
            ].join("");
        }
        const jobs = d.jobs || {};
        const box = $("lib-jobs");
        if (box) {
            const kinds = Object.keys(jobs);
            if (!kinds.length) {
                box.innerHTML = '<div class="admin-empty">No jobs have run since the last restart.</div>';
            } else {
                box.innerHTML = kinds.map((kind) => {
                    const j = jobs[kind] || {};
                    const state = j.running ? "running" : j.ok === false ? "fail" : "ok";
                    const badge = j.running
                        ? '<span class="admin-status-badge st-downloading"><span class="spinner spinner-xs"></span>running</span>'
                        : j.ok === false
                            ? '<span class="admin-status-badge st-error">failed</span>'
                            : '<span class="admin-status-badge st-done">finished</span>';
                    return '<div class="admin-job-item">' +
                        '<div class="admin-job-item-head"><strong>' + escapeHtml(LIB_JOB_LABELS[kind] || kind) + "</strong>" + badge + "</div>" +
                        '<div class="admin-job-item-msg">' + escapeHtml(j.message || "") + "</div>" +
                        '<div class="admin-cell-sub">Started ' + escapeHtml(fmtWhen(j.started_at)) +
                        (j.finished_at ? " · finished " + escapeHtml(fmtWhen(j.finished_at)) : "") + "</div></div>";
                }).join("");
            }
        }
        // Disable the MP3 button while the source archive is throttling us.
        document.querySelectorAll('[data-lib-job="mp3"]').forEach((btn) => {
            const running = jobs.mp3 && jobs.mp3.running;
            btn.disabled = !!running || !!d.mp3_blocked;
            btn.title = d.mp3_blocked ? "MP3 filler is blocked by the source archive right now." : "";
        });
        document.querySelectorAll('[data-lib-job="refresh"]').forEach((btn) => {
            btn.disabled = !!(jobs.refresh && jobs.refresh.running);
        });
        document.querySelectorAll('[data-lib-job="deep"]').forEach((btn) => {
            btn.disabled = !!(jobs.deep && jobs.deep.running);
        });
        const anyRunning = Object.keys(jobs).some((k) => jobs[k] && jobs[k].running);
        if (anyRunning && !_libPollTimer) {
            _libPollTimer = setInterval(() => {
                if (document.hidden || _currentTab !== "library") return;
                loadLibrary(true);
            }, 2500);
        } else if (!anyRunning && _libPollTimer) {
            clearInterval(_libPollTimer);
            _libPollTimer = null;
        }
    }

    async function loadLibrary(silent) {
        try {
            const d = await api("/api/admin/cache");
            renderLibrary(d);
        } catch (err) {
            if (!silent) showToast(err.message || "Could not load library status.", "error");
        }
    }

    function wireLibrary() {
        const refreshBtn = $("lib-refresh-btn");
        if (refreshBtn) refreshBtn.addEventListener("click", () => loadLibrary());

        document.querySelectorAll("[data-lib-job]").forEach((btn) => {
            btn.addEventListener("click", async () => {
                const job = btn.dataset.libJob;
                let payload = {};
                if (job === "refresh") payload = { pages: Number($("lib-refresh-pages").value) };
                else if (job === "mp3") payload = { limit: Number($("lib-mp3-limit").value) };
                else if (job === "deep") payload = { pages: Number($("lib-deep-pages").value) };
                btn.disabled = true;
                try {
                    const d = await api("/api/admin/cache/" + job + "/start", { method: "POST", body: JSON.stringify(payload) });
                    showToast((LIB_JOB_LABELS[job] || job) + " started in the background.", "success");
                    loadLibrary(true);
                } catch (err) {
                    showToast(err.message || "Could not start the job.", "error");
                    loadLibrary(true);
                }
            });
        });
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  LOGS
    // ═══════════════════════════════════════════════════════════════════════
    let _logData = null;

    function renderLogs(d) {
        _logData = d;
        const view = $("log-view");
        const activity = $("activity-view");
        const meta = $("log-meta");
        const clearBtn = $("log-clear-activity-btn");
        const src = d.source || "app";
        const info = (d.sources || []).find((s) => s.id === src);
        if (meta) {
            const parts = [(info && info.label) || src];
            if (info && info.size != null) parts.push(fmtBytes(info.size));
            parts.push(fmtWhen(new Date().toISOString()));
            meta.textContent = parts.join(" · ");
        }
        if (src === "activity") {
            if (view) { view.hidden = true; view.textContent = ""; }
            if (activity) { activity.hidden = false; renderActivity(activity, d.entries, "No admin activity recorded yet."); }
            if (clearBtn) clearBtn.hidden = false;
        } else {
            if (activity) { activity.hidden = true; activity.innerHTML = ""; }
            if (view) {
                view.hidden = false;
                const lines = d.lines || [];
                view.textContent = lines.length ? lines.join("\n") : "No log lines yet.";
                view.scrollTop = view.scrollHeight;
            }
            if (clearBtn) clearBtn.hidden = true;
        }
    }

    async function loadLogs() {
        const src = ($("log-source") || {}).value || "app";
        const lines = ($("log-lines") || {}).value || "120";
        const view = $("log-view");
        if (view && src !== "activity") view.textContent = "Loading…";
        try {
            const d = await api("/api/admin/logs?source=" + encodeURIComponent(src) + "&lines=" + encodeURIComponent(lines));
            renderLogs(d);
        } catch (err) { showToast(err.message || "Could not load logs.", "error"); }
    }

    function wireLogs() {
        const src = $("log-source");
        const lineSel = $("log-lines");
        if (src) src.addEventListener("change", () => {
            if (lineSel) lineSel.disabled = src.value === "activity";
            loadLogs();
        });
        if (lineSel) lineSel.addEventListener("change", loadLogs);
        const refreshBtn = $("log-refresh-btn");
        if (refreshBtn) refreshBtn.addEventListener("click", loadLogs);
        const copyBtn = $("log-copy-btn");
        if (copyBtn) copyBtn.addEventListener("click", () => {
            if (!_logData) return;
            let text = "";
            if (_logData.source === "activity") {
                text = (_logData.entries || []).map((e) => "[" + (e.at || "") + "] " + (e.kind || "event") + ": " + (e.message || "")).join("\n");
            } else {
                text = (_logData.lines || []).join("\n");
            }
            copyText(text, "Log");
        });
        const clearBtn = $("log-clear-activity-btn");
        if (clearBtn) clearBtn.addEventListener("click", async () => {
            const ok = await confirmDialog("Clear the admin activity log? This removes the audit trail of admin panel actions (the app/service logs are not touched).", "Clear activity");
            if (!ok) return;
            try {
                await api("/api/admin/logs/activity/clear", { method: "POST", body: "{}" });
                showToast("Admin activity log cleared.", "success");
                loadLogs();
            } catch (err) { showToast(err.message || "Could not clear activity.", "error"); }
        });
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  SECURITY
    // ═══════════════════════════════════════════════════════════════════════
    function renderSecurity(sec) {
        sec = sec || {};
        const summary = $("sec-pw-summary");
        if (summary) {
            if (sec.source === "panel") {
                summary.innerHTML = "A custom password is saved from this panel as a PBKDF2-SHA256 hash" +
                    (sec.updated_at ? " (last changed " + escapeHtml(fmtWhen(sec.updated_at)) + ")" : "") + ". " +
                    (sec.env_password_available
                        ? "The server's <code>ADMIN_PASSWORD</code> is still stored in the environment and can be restored below."
                        : "No <code>ADMIN_PASSWORD</code> is set in the server environment, so resetting to the env password is unavailable.");
            } else if (sec.source === "env") {
                summary.innerHTML = "Currently using the <code>ADMIN_PASSWORD</code> environment variable from the server configuration. Save a password below to stop depending on the env value (it stays as a fallback for resets).";
            } else {
                summary.innerHTML = "No admin password is configured on the server.";
            }
        }
        const diag = $("sec-diag");
        if (diag) {
            diag.innerHTML = [
                kvRow("Password source", sec.source === "panel" ? "Saved from panel" : sec.source === "env" ? "Server environment" : "Not configured", sec.source === "none" ? "fail" : "ok"),
                kvRow("Password last changed", sec.updated_at ? escapeHtml(fmtWhen(sec.updated_at)) : "—", ""),
                kvRow("Session cookie Secure flag", sec.session_cookie_secure ? "On (HTTPS only)" : "Off (enable SESSION_COOKIE_SECURE=1 behind HTTPS)", sec.session_cookie_secure ? "ok" : "warn"),
                kvRow("Site password (SITE_PASSWORD)", sec.site_password_enabled ? "Enabled" : "Disabled", ""),
                kvRow("Public API internal token", sec.internal_token_configured ? "Configured" : "Not set", sec.internal_token_configured ? "ok" : "warn"),
                kvRow("YouTube account", sec.youtube_connected ? "Connected" : "Not connected", sec.youtube_connected ? "ok" : ""),
                kvRow("Proxy routes", String(sec.proxy_routes || 0) + " configured", ""),
                kvRow("Download folder", "<code>" + escapeHtml(sec.download_dir || "") + "</code>", ""),
                kvRow("Runtime", "Python " + escapeHtml(sec.python || "—"), ""),
            ].join("");
        }
        const resetBtn = $("sec-reset-env-btn");
        if (resetBtn) resetBtn.hidden = !(sec.source === "panel" && sec.env_password_available);
    }

    async function loadSecurity() {
        try {
            const d = await api("/api/admin/security");
            renderSecurity(d.security);
        } catch (err) { showToast(err.message || "Could not load security status.", "error"); }
    }

    function wireSecurity() {
        const form = $("sec-password-form");
        if (form) form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const cur = $("sec-current-password").value || "";
            const next = $("sec-new-password").value || "";
            const confirm = $("sec-confirm-password").value || "";
            if (!cur) { showToast("Enter your current password.", "error"); $("sec-current-password").focus(); return; }
            if (next.length < 10) { showToast("New password must be at least 10 characters.", "error"); $("sec-new-password").focus(); return; }
            if (next !== confirm) { showToast("The new passwords do not match.", "error"); $("sec-confirm-password").focus(); return; }
            const btn = $("sec-password-btn");
            btn.disabled = true;
            const old = btn.textContent;
            btn.textContent = "Updating…";
            try {
                const d = await api("/api/admin/password", {
                    method: "POST",
                    body: JSON.stringify({ current_password: cur, new_password: next })
                });
                form.reset();
                renderSecurity(d.security);
                showToast("Admin password updated. Other sessions were signed out.", "success");
            } catch (err) {
                showToast(err.message || "Could not update the password.", "error");
            } finally {
                btn.disabled = false;
                btn.textContent = old;
            }
        });

        const revokeBtn = $("sec-revoke-btn");
        if (revokeBtn) revokeBtn.addEventListener("click", async () => {
            const pw = await passwordDialog({
                title: "Sign out other sessions",
                message: "Every other browser logged into this Admin panel will be signed out. This browser stays logged in. Confirm with your current admin password.",
                okLabel: "Sign out others",
            });
            if (!pw) return;
            try {
                const d = await api("/api/admin/sessions/revoke", { method: "POST", body: JSON.stringify({ password: pw }) });
                renderSecurity(d.security);
                showToast("All other admin sessions were signed out.", "success");
            } catch (err) { showToast(err.message || "Could not revoke sessions.", "error"); }
        });

        const resetBtn = $("sec-reset-env-btn");
        if (resetBtn) resetBtn.addEventListener("click", async () => {
            const pw = await passwordDialog({
                title: "Reset password to server ADMIN_PASSWORD",
                message: "The password saved from this panel will be removed and the server's ADMIN_PASSWORD environment variable becomes the active admin password again. Every other admin session is signed out.",
                okLabel: "Reset to env password",
                danger: true,
            });
            if (!pw) return;
            try {
                const d = await api("/api/admin/password/reset-env", { method: "POST", body: JSON.stringify({ current_password: pw }) });
                renderSecurity(d.security);
                showToast("Admin password reset to the server ADMIN_PASSWORD.", "success");
            } catch (err) { showToast(err.message || "Could not reset the password.", "error"); }
        });
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  Boot
    // ═══════════════════════════════════════════════════════════════════════
    function initApiBase() {
        const base = location.origin + "/api/v1";
        document.querySelectorAll(".js-api-base").forEach((el) => { el.textContent = base; });
        const ex = $("api-example-code");
        if (ex) ex.textContent = ex.textContent.replace(/https:\/\/ytb\.runhost\.bond/g, location.origin);
    }

    function wirePanel() {
        if (!AUTHED || LOCKED) return;

        initApiBase();

        LOADERS.overview = loadOverview;
        LOADERS.connected = loadStatus;
        LOADERS.api = loadApiKeys;
        LOADERS.custom = loadSettings;
        LOADERS.queue = loadQueue;
        LOADERS.library = loadLibrary;
        LOADERS.logs = loadLogs;
        LOADERS.security = loadSecurity;

        wireYouTube();
        wireApi();
        wireCustom();
        wireQueue();
        wireLibrary();
        wireLogs();
        wireSecurity();

        const ovRefresh = $("ov-refresh-btn");
        if (ovRefresh) ovRefresh.addEventListener("click", loadOverview);

        initTabs();

        // Keep the overview fresh when returning to the tab.
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden && _currentTab === "overview") loadOverview();
        });
    }

    // ─── Motion preference ────────────────────────────────────────────────
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        document.documentElement.classList.add("reduced-motion");
    }

    wireLogin();
    wireLogout();
    wirePanel();
})();
