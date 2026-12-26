/**
 * YT-MP3 Downloader — Frontend Application Logic
 * Handles UI interactions, API calls, and real-time download status polling.
 */

// ─── Ghana Artists List ──────────────────────────────────────────────────
const GHANA_ARTISTS = [
    "Black Sherif", "KiDi", "Kuami Eugene", "Stonebwoy", "Sarkodie",
    "King Promise", "Shatta Wale", "Gyakie", "Kelvyn Boy", "Lasmid",
    "Kwesi Arthur", "Darkovibes", "Medikal", "Fameye", "Mr Drew",
    "Bosom P-Yung", "Yaw Tog", "Jay Bahd", "O'Kenneth", "Kwaku DMC",
    "City Boy", "Skyface SDW", "Beeztrap KOTM", "Camidoh", "Amerado",
    "Kofi Kinaata", "Wendy Shay", "Eno Barony", "Efya", "Sefa",
    "Adina", "MzVee", "Diana Hamilton", "Celestine Donkor", "Piesie Esther",
    "Joey B", "Okese1", "Tulenkey", "Quamina MP", "Deon Boakye",
    "Okyeame Kwame", "Bisa Kdei", "Kwabena Kwabena", "Nacee", "Samini",
    "Edem", "Worlasi", "M.anifest", "Mugeez", "R2Bees",
    "Pappy Kojo", "Dead Peepol", "Rich Kent", "Malcolm Nuna", "Reggie",
    "Rigiid", "Oseikrom Sikanii", "Kojo Blak", "Juls", "Smallgod",
    "Teephlow", "Yaw Berk", "Kweku Flick", "Lil Win", "Brella",
    "Cina Soul", "Abiana", "Kweku Darlington", "B4Bonah", "AratheJay",
    "Minz", "Killbeatz", "Guilty Beatz", "MOG Music", "Empress Gifty",
    "Joe Mettle", "Ohemaa Mercy", "Nathaniel Bassey", "Kofi Nti", "Akwaboah",
    "Ko-Jo Cue", "Lyrical Joe", "Kwame Yogot", "Ypee", "Lil Melody",
    "Freda Rhymz", "Strongman", "A.I (Akan)", "Tic Tac", "Lord Kenya",
    "Shaker", "Flowking Stone", "Bra Eddie", "King Paluta", "Joeboy",
    "DarkoVibes", "Efia Odo", "Nana Ama McBrown", "Kofi Kinata", "Kwame Yogot"
];

// ─── Trending Artists (pinned at top of grid) ────────────────────────────
const TRENDING_ARTISTS = [
    "Black Sherif", "Sarkodie", "Stonebwoy", "KiDi", "King Promise",
    "Shatta Wale", "Kuami Eugene", "Gyakie", "Medikal", "Kelvyn Boy"
];

// ─── State ───────────────────────────────────────────────────────────────
let pollingInterval = null;
let currentTab = 'download';
let activeArtist = null;
let downloadedIds = new Set();       // video IDs already in history
let downloadedUrls = new Set();      // video URLs already in history
let artistDownloadCounts = {};       // artist name -> count from history
let _searchAbortCtrl  = null;        // AbortController for doSearch
let _albumsAbortCtrl  = null;        // AbortController for fetchArtistAlbums
let _searchAllResults = [];          // full fetched result set (pre filter/sort/paging)
let _searchArtistLabel = null;       // artist badge shown above results
let _searchPageSize   = 12;          // results revealed per "Load more"
let _searchRendered   = 0;           // how many visible results are currently shown
let _searchTasks      = new Map();   // video id -> { task_id, timer, status, progress, filename, error_message }

// ─── DOM Ready ───────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
    initTabs();
    initDownloadForm();
    refreshConnectionStatus();
    setInterval(refreshConnectionStatus, 30000);
    initSearchForm();
    initArtistBrowser();
    initHistoryControls();
    initGhanaControls();
    loadHistoryIds();   // pre-load so badges are ready
    startPolling();
    // Restore the active tab from the URL hash (refresh keeps your place)
    try {
        const wanted = (location.hash || '').replace('#', '');
        if (wanted && document.querySelector(`.nav-tab[data-tab="${wanted}"]`)) switchTab(wanted);
    } catch (_) {}
    // PWA: register service worker for an installable, offline-capable shell
    if ('serviceWorker' in navigator) {
        navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
});


// ─── Tab Navigation ──────────────────────────────────────────────────────
function initTabs() {
    document.querySelectorAll('.nav-tab').forEach(tab => {
        tab.addEventListener('click', () => {
            const target = tab.dataset.tab;
            switchTab(target);
        });
    });
}

function switchTab(tabName) {
    currentTab = tabName;

    document.querySelectorAll('.nav-tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.nav-tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === tabName)));
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));

    document.querySelector(`.nav-tab[data-tab="${tabName}"]`)?.classList.add('active');
    document.getElementById(`panel-${tabName}`)?.classList.add('active');

    try { history.replaceState(null, '', '#' + tabName); } catch (_) {}
    if (tabName === 'history') loadHistory();
    if (tabName === 'search') loadHistoryIds(); // refresh badges
    if (tabName === 'ghana-music' && !_ghanaEverLoaded) loadGhanaMusic();
}

// ─── History IDs (for Already-Downloaded badges) ──────────────────────────
async function loadHistoryIds() {
    try {
        const res = await fetch('/api/history-ids');
        const data = await res.json();
        downloadedIds = new Set(data.ids || []);
        downloadedUrls = new Set(data.urls || []);

        // Count per artist from full history for pill badges
        const hRes = await fetch('/api/history');
        const hData = await hRes.json();
        artistDownloadCounts = {};
        for (const item of (hData.history || [])) {
            const title = (item.title || '').toLowerCase();
            for (const artist of GHANA_ARTISTS) {
                if (title.includes(artist.toLowerCase())) {
                    artistDownloadCounts[artist] = (artistDownloadCounts[artist] || 0) + 1;
                }
            }
        }
        // Refresh pill badges if grid already rendered
        refreshArtistBadges();
    } catch { /* silently ignore */ }
}

function refreshArtistBadges() {
    document.querySelectorAll('.artist-pill').forEach(pill => {
        const name = pill.dataset.artist;
        const count = artistDownloadCounts[name] || 0;
        const badgeEl = pill.querySelector('.dl-count');
        if (count > 0) {
            if (badgeEl) {
                badgeEl.textContent = count;
            } else {
                pill.insertAdjacentHTML('beforeend',
                    `<span class="dl-count">${count}</span>`);
            }
        } else if (badgeEl) {
            badgeEl.remove();
        }
    });
}

// ─── Download Form ───────────────────────────────────────────────────────
function initDownloadForm() {
    const form = document.getElementById('download-form');
    const input = document.getElementById('url-input');
    input.addEventListener('input', updateLinkCount);
    document.getElementById('paste-link-btn').addEventListener('click', async () => {
        try {
            const text = await navigator.clipboard.readText();
            input.value = input.value.trim() ? `${input.value.trim()}\n${text.trim()}` : text.trim();
            updateLinkCount();
            input.focus();
        } catch {
            showToast('Clipboard access is unavailable. Paste with Ctrl+V or Cmd+V instead.', 'info');
            input.focus();
        }
    });
    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        await submitDownload();
    });
    // Apply the admin-configured default format (audio vs video) on load.
    const dlTypeEl = document.getElementById('dl-type');
    if (dlTypeEl && dlTypeEl.value === 'video' && typeof handleTypeChange === 'function') {
        handleTypeChange();
    }
}

function updateLinkCount() {
    const links = document.getElementById('url-input').value.split(/[\n,]+/).filter(s => s.trim());
    document.getElementById('link-count').textContent = `${links.length} ${links.length === 1 ? 'link' : 'links'}`;
}

async function refreshConnectionStatus() {
    const badge = document.getElementById('connection-status');
    try {
        const res = await fetch('/api/settings', { cache: 'no-store' });
        if (!res.ok) throw new Error('Unavailable');
        const data = await res.json().catch(() => ({}));
        const site = data.site || {};
        if (site.maintenance_enabled) {
            badge.className = 'connection-pill';
            badge.lastChild.textContent = ' Maintenance';
        } else {
            badge.className = 'connection-pill online';
            badge.lastChild.textContent = ' Server online';
        }
    } catch {
        badge.className = 'connection-pill offline';
        badge.lastChild.textContent = ' Server offline';
    }
}

async function submitDownload() {
    const urlsRaw = document.getElementById('url-input').value.trim();
    const qualityEl = document.getElementById('quality') || document.getElementById('quality-select');
    const quality = qualityEl ? qualityEl.value : '192';
    const trimStart = document.getElementById('trim-start').value.trim();
    const trimEnd = document.getElementById('trim-end').value.trim();
    const dlTypeEl = document.getElementById('dl-type');
    const dl_type = dlTypeEl ? dlTypeEl.value : 'audio';

    if (!urlsRaw) {
        showToast('Please enter at least one URL', 'error');
        return;
    }

    // Split by newlines or commas
    const urls = urlsRaw.split(/[\n,]+/).map(u => u.trim()).filter(Boolean);
    if (urls.some(link => {
        try {
            const url = new URL(link);
            return !['youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'].includes(url.hostname.toLowerCase())
                || !['http:', 'https:'].includes(url.protocol);
        } catch { return true; }
    })) {
        showToast('Enter valid YouTube video or playlist links, one per line.', 'error');
        return;
    }

    // If more than 5 URLs or looks like a playlist, show a quick confirmation if video
    if (dl_type === 'video' && urls.length > 5) {
        if (!confirm(`You are about to queue ${urls.length} video downloads. This may use a lot of disk space. Continue?`)) return;
    }

    const submitBtn = document.getElementById('submit-btn');
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<span class="spinner"></span> Starting...';

    try {
        const res = await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                urls,
                quality,
                trim_start: trimStart || null,
                trim_end: trimEnd || null,
                dl_type
            })
        });

        const data = await res.json();
        if (data.error) {
            showToast(data.error, 'error');
        } else {
            const count = data.tasks?.length || 0;
            showToast(`${count} download${count !== 1 ? 's' : ''} started!`, 'success');
            document.getElementById('url-input').value = '';
            updateLinkCount();
            updateQueue(data.tasks);
        }
    } catch (err) {
        showToast('Network error — is the server running?', 'error');
    } finally {
        submitBtn.disabled = false;
        submitBtn.innerHTML = dl_type === 'video' ? '⬇️ Download MP4' : '⬇️ Download MP3';
    }
}

// ─── Download Queue Rendering ────────────────────────────────────────────
function updateQueue(tasks) {
    const container = document.getElementById('download-queue');
    document.getElementById('queue-count').textContent = tasks?.length || 0;

    if (!tasks || tasks.length === 0) {
        if (!container.querySelector('.queue-empty')) {
            container.innerHTML = `
                <div class="queue-empty">
                    <div class="empty-icon" aria-hidden="true">↓</div>
                    <p><strong>Your queue is clear</strong><br>Paste a link above to start a download.</p>
                </div>`;
        }
        return;
    }

    // Separate playlist tasks from solo tasks
    const groups = {};   // playlist_id -> { title, track_total, tasks[] }
    const solos  = [];   // tasks with no playlist_id

    for (const task of tasks) {
        if (task.playlist_id) {
            if (!groups[task.playlist_id]) {
                groups[task.playlist_id] = {
                    id: task.playlist_id,
                    title: task.playlist_title || 'Playlist',
                    total: task.track_total || '?',
                    tasks: []
                };
            }
            groups[task.playlist_id].tasks.push(task);
        } else {
            solos.push(task);
        }
    }

    // Remove empty state if present
    const emptyState = container.querySelector('.queue-empty');
    if (emptyState) emptyState.remove();

    // 1. Update Solo Tasks
    solos.forEach(task => {
        let el = document.getElementById(`task-${task.id}`);
        if (!el) {
            // Insert at the beginning or before first playlist
            const firstPlaylist = container.querySelector('.playlist-group');
            const newHtml = renderDownloadItem(task);
            if (firstPlaylist) {
                firstPlaylist.insertAdjacentHTML('beforebegin', newHtml);
            } else {
                container.insertAdjacentHTML('beforeend', newHtml);
            }
        } else {
            updateTaskInPlace(el, task);
        }
    });

    // 2. Update Playlists
    Object.entries(groups).forEach(([pid, group]) => {
        // ... (existing logic remains, just update group header ZIP button)
        let groupEl = document.getElementById(`pl-${pid}`);
        const doneCount = group.tasks.filter(t => t.status === 'done').length;
        const allDone = doneCount === group.tasks.length && group.tasks.length > 0;

        if (!groupEl) {
            const groupHtml = `
            <div class="playlist-group" id="pl-${pid}">
                <div class="playlist-header">
                    <span class="playlist-icon">📂</span>
                    <div class="playlist-meta">
                        <div class="playlist-name">${escapeHtml(group.title)}</div>
                        <div class="playlist-stats" id="pl-stats-${pid}">
                            ${doneCount}/${group.tasks.length} done
                        </div>
                    </div>
                    <div class="playlist-actions" id="pl-actions-${pid}">
                        ${allDone ? `<a href="/api/download-playlist/${pid}" class="btn btn-sm btn-success">📦 Download ZIP</a>` : ''}
                        <button class="btn btn-sm btn-secondary" onclick="togglePlaylistGroup('pl-${pid}')" id="pl-toggle-${pid}">
                            ▾ Collapse
                        </button>
                    </div>
                </div>
                <div class="playlist-tracks" id="pl-tracks-${pid}">
                    ${group.tasks.map(t => renderDownloadItem(t)).join('')}
                </div>
            </div>`;
            container.insertAdjacentHTML('beforeend', groupHtml);
        } else {
            const statsEl = document.getElementById(`pl-stats-${pid}`);
            const actionsEl = document.getElementById(`pl-actions-${pid}`);
            if (statsEl) statsEl.innerHTML = `${doneCount}/${group.tasks.length} done`;
            
            if (allDone && actionsEl && !actionsEl.querySelector('.btn-success')) {
                actionsEl.insertAdjacentHTML('afterbegin', `<a href="/api/download-playlist/${pid}" class="btn btn-sm btn-success">📦 Download ZIP</a>`);
            } else if (!allDone && actionsEl) {
                actionsEl.querySelector('.btn-success')?.remove();
            }

            const tracksContainer = document.getElementById(`pl-tracks-${pid}`);
            group.tasks.forEach(task => {
                let el = document.getElementById(`task-${task.id}`);
                if (!el) {
                    tracksContainer.insertAdjacentHTML('beforeend', renderDownloadItem(task));
                } else {
                    updateTaskInPlace(el, task);
                }
            });
        }
    });

    // 3. Update Global Queue Actions
    const totalDone = tasks.filter(t => t.status === 'done').length;
    const actionsContainer = document.getElementById('queue-actions');
    if (totalDone > 1) {
        if (!actionsContainer.querySelector('.btn-success')) {
            actionsContainer.innerHTML = `<a href="/api/download-all" class="btn btn-sm btn-success">📦 Download All ZIP</a>`;
        }
    } else {
        actionsContainer.innerHTML = '';
    }

    // 4. Remove stale tasks
    // ...
    const currentTaskIds = new Set(tasks.map(t => `task-${t.id}`));
    container.querySelectorAll('.download-item').forEach(el => {
        if (!currentTaskIds.has(el.id)) {
            // Don't remove if it's currently being removed animation
            if (!el.classList.contains('removing')) {
                el.remove();
            }
        }
    });

    // Remove empty playlist groups
    const currentPlaylistIds = new Set(Object.keys(groups).map(pid => `pl-${pid}`));
    container.querySelectorAll('.playlist-group').forEach(el => {
        if (!currentPlaylistIds.has(el.id)) el.remove();
    });
}

function updateTaskInPlace(el, task) {
    // Update status badge
    const badge = el.querySelector('.status-badge');
    if (badge) {
        const statusLabel = {
            queued: '⏳ Queued',
            downloading: '⬇️ Downloading',
            converting: '🔄 Converting',
            done: '✅ Done',
            error: '❌ Error',
            paused: '⏸️ Paused',
        }[task.status] || task.status;
        
        if (badge.textContent !== statusLabel) {
            badge.textContent = statusLabel;
            badge.className = `status-badge status-${task.status}`;
        }
    }

    // Update progress bar
    const bar = el.querySelector('.progress-bar-fill');
    if (bar) {
        bar.style.width = `${task.progress}%`;
        if (task.status === 'done') bar.parentElement.style.display = 'none';
    } else if (task.status === 'downloading' || task.status === 'converting') {
        // If it was added later
        const infoEl = el.querySelector('.download-info');
        if (infoEl && !infoEl.querySelector('.progress-bar-container')) {
             infoEl.insertAdjacentHTML('beforeend', `
                <div class="progress-bar-container">
                    <div class="progress-bar-fill" style="width: ${task.progress}%"></div>
                </div>`);
        }
    }

    // Update meta info (speed, eta)
    const metaEl = el.querySelector('.download-meta');
    if (metaEl) {
        // We just refresh this to keep it simple, it's small
        const speedHtml = task.speed ? `<span>🚀 ${task.speed}</span>` : '';
        const etaHtml = task.eta ? `<span>⏱️ ETA ${task.eta}</span>` : '';
        const durHtml = task.duration ? `<span>🕐 ${task.duration}</span>` : '';
        
        let typeHtml = '';
        if (task.dl_type === 'video') {
            typeHtml = `<span>🎥 Video</span>`;
        } else {
            typeHtml = `<span>🎚️ ${task.quality || '192'}kbps</span>`;
        }
        
        // Only update if changed to avoid too many DOM ops
        const currentMeta = metaEl.innerHTML;
        const newMeta = `<span class="status-badge status-${task.status}">${badge ? badge.textContent : ''}</span>${durHtml}${speedHtml}${etaHtml}${typeHtml}`;
        if (currentMeta.replace(/\s/g, '') !== newMeta.replace(/\s/g, '')) {
            metaEl.innerHTML = newMeta;
        }
    }

    // Update actions (the most complex part to diff, so we check status)
    const actionsEl = el.querySelector('.download-actions');
    const currentStatus = el.dataset.status;
    if (currentStatus !== task.status || (task.status === 'done' && !actionsEl.querySelector('.btn-success'))) {
        el.dataset.status = task.status;
        
        let actionsHtml = '';
        const saveLabel = task.dl_type === 'video' ? '💾 Save MP4' : '💾 Save MP3';

        if (task.status === 'downloading') {
            actionsHtml = `
                <button class="btn btn-sm btn-secondary btn-icon" onclick="pauseDownload('${task.id}')" title="Pause">⏸️</button>
                <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
        } else if (task.status === 'paused') {
            actionsHtml = `
                <button class="btn btn-sm btn-success btn-icon" onclick="resumeDownload('${task.id}')" title="Resume">▶️</button>
                <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
        } else if (task.status === 'done') {
            actionsHtml = `
                ${task.has_file ? `<a href="/api/download-file/${task.id}" class="btn btn-sm btn-success" download="${escapeHtml(task.filename)}">${saveLabel}</a>` : ''}
                <button class="btn btn-sm btn-secondary btn-icon" onclick="removeDownload('${task.id}')" title="Remove">🗑️</button>`;
        } else if (task.status === 'error') {
            actionsHtml = `
                <button class="btn btn-sm btn-secondary btn-icon" onclick="retryDownload('${task.id}')" title="Retry">↻</button>
                <button class="btn btn-sm btn-secondary btn-icon" onclick="removeDownload('${task.id}')" title="Remove">🗑️</button>`;
        } else if (task.status === 'queued') {
            actionsHtml = `
                <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
        }
        actionsEl.innerHTML = actionsHtml;
    }


    // Update filename display if done (+ inline audio preview for audio tasks)
    if (task.status === 'done' && task.filename) {
        const fileDisplay = el.querySelector('.file-display');
        if (!fileDisplay) {
            el.querySelector('.download-info').insertAdjacentHTML('beforeend', `<div class="file-display" style="font-size:0.78rem;color:var(--success);margin-top:0.3rem">📁 ${escapeHtml(task.filename)}</div>`);
        }
        if (task.has_file && task.dl_type !== 'video' && !el.querySelector('.queue-preview')) {
            el.querySelector('.download-info').insertAdjacentHTML('beforeend',
                `<audio class="queue-preview" controls preload="none" src="/api/stream/${task.id}"></audio>`);
        }
    }
}

function renderDownloadItem(task) {
    const statusClass = `status-${task.status}`;
    const statusLabel = {
        queued: '⏳ Queued',
        downloading: '⬇️ Downloading',
        converting: '🔄 Converting',
        done: '✅ Done',
        error: '❌ Error',
        paused: '⏸️ Paused',
    }[task.status] || task.status;

    const thumbHtml = task.thumbnail
        ? `<img src="${task.thumbnail}" alt="" loading="lazy">`
        : `<span style="display:flex;align-items:center;justify-content:center;width:100%;height:100%;font-size:1.5rem;">🎵</span>`;

    // Track index badge for playlist items
    const trackBadge = task.track_index
        ? `<span class="track-badge">${task.track_index}/${task.track_total}</span>`
        : '';

    const errorHtml = task.error_message
        ? `<div style="color:var(--danger);font-size:0.78rem;margin-top:0.3rem">${escapeHtml(task.error_message)}</div>`
        : '';

    const saveLabel = task.dl_type === 'video' ? '💾 Save MP4' : '💾 Save MP3';

    // Action buttons based on state
    let actionsHtml = '';
    if (task.status === 'downloading') {
        actionsHtml = `
            <button class="btn btn-sm btn-secondary btn-icon" onclick="pauseDownload('${task.id}')" title="Pause">⏸️</button>
            <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
    } else if (task.status === 'paused') {
        actionsHtml = `
            <button class="btn btn-sm btn-success btn-icon" onclick="resumeDownload('${task.id}')" title="Resume">▶️</button>
            <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
    } else if (task.status === 'done') {
        actionsHtml = `
            ${task.has_file ? `<a href="/api/download-file/${task.id}" class="btn btn-sm btn-success" download="${escapeHtml(task.filename)}">${saveLabel}</a>` : ''}
            <button class="btn btn-sm btn-secondary btn-icon" onclick="removeDownload('${task.id}')" title="Remove">🗑️</button>`;
    } else if (task.status === 'error') {
        actionsHtml = `
            <button class="btn btn-sm btn-secondary btn-icon" onclick="retryDownload('${task.id}')" title="Retry">↻</button>
            <button class="btn btn-sm btn-secondary btn-icon" onclick="removeDownload('${task.id}')" title="Remove">🗑️</button>`;
    } else if (task.status === 'queued') {
        actionsHtml = `
            <button class="btn btn-sm btn-danger btn-icon" onclick="cancelDownload('${task.id}')" title="Cancel">✖️</button>`;
    }

    let typeHtml = '';
    if (task.dl_type === 'video') {
        typeHtml = `<span>🎥 Video (${task.quality || 'best'})</span>`;
    } else {
        typeHtml = `<span>🎚️ ${task.quality || '192'}kbps</span>`;
    }

    return `
        <div class="download-item" id="task-${task.id}" data-status="${task.status}">
            <div class="download-thumb">${thumbHtml}</div>
            <div class="download-info">
                <div class="download-title">${trackBadge}${escapeHtml(task.title || task.url)}</div>
                <div class="download-meta">
                    <span class="status-badge ${statusClass}">${statusLabel}</span>
                    ${task.duration ? `<span>🕐 ${task.duration}</span>` : ''}
                    ${task.speed ? `<span>🚀 ${task.speed}</span>` : ''}
                    ${task.eta ? `<span>⏱️ ETA ${task.eta}</span>` : ''}
                    ${typeHtml}
                </div>
                ${(task.status === 'downloading' || task.status === 'converting') ? `
                <div class="progress-bar-container">
                    <div class="progress-bar-fill" style="width: ${task.progress}%"></div>
                </div>` : ''}
                ${errorHtml}
                ${task.status === 'done' && task.filename ? `<div class="file-display" style="font-size:0.78rem;color:var(--success);margin-top:0.3rem">📁 ${escapeHtml(task.filename)}</div>` : ''}
                ${task.status === 'done' && task.has_file && task.dl_type !== 'video' ? `<audio class="queue-preview" controls preload="none" src="/api/stream/${task.id}"></audio>` : ''}
            </div>
            <div class="download-actions">${actionsHtml}</div>
        </div>`;
}

const AUDIO_OPTIONS = `
    <option value="128">128 kbps — Compact</option>
    <option value="192" selected>192 kbps — Balanced</option>
    <option value="320">320 kbps — High Quality</option>
`;

const VIDEO_OPTIONS = `
    <option value="best" selected>Best Quality</option>
    <option value="1080p">1080p Full HD</option>
    <option value="720p">720p HD</option>
    <option value="480p">480p SD</option>
`;

function handleTypeChange() {
    const type = document.getElementById('dl-type').value;
    const qualitySelect = document.getElementById('quality') || document.getElementById('quality-select');
    const qualityLabel = document.getElementById('quality-label');
    const submitBtn = document.getElementById('submit-btn');
    
    if (type === 'video') {
        if (qualityLabel) qualityLabel.textContent = 'Video Quality';
        if (qualitySelect) qualitySelect.innerHTML = VIDEO_OPTIONS;
        if (submitBtn) submitBtn.innerHTML = '⬇️ Download MP4';
    } else {
        if (qualityLabel) qualityLabel.textContent = 'Audio Quality';
        if (qualitySelect) qualitySelect.innerHTML = AUDIO_OPTIONS;
        if (submitBtn) submitBtn.innerHTML = '⬇️ Download MP3';
    }
}

// ─── Download Actions ────────────────────────────────────────────────────
async function pauseDownload(id) {
    await fetch(`/api/pause/${id}`, { method: 'POST' });
}

async function resumeDownload(id) {
    await fetch(`/api/resume/${id}`, { method: 'POST' });
}

async function cancelDownload(id) {
    await fetch(`/api/cancel/${id}`, { method: 'POST' });
}

async function removeDownload(id) {
    await fetch(`/api/remove/${id}`, { method: 'POST' });
    pollStatus(); // Refresh immediately
}

async function retryDownload(id) {
    try {
        const res = await fetch(`/api/task/${id}/retry`, { method: 'POST' });
        const data = await res.json();
        if (data.error) { showToast(data.error, 'error'); return; }
        showToast('↻ Retrying download…', 'info');
        pollStatus();
    } catch {
        showToast('Network error — is the server running?', 'error');
    }
}

// ─── Polling (adaptive: fast while active, slow when idle, paused when hidden) ─
let pollingTimer = null;
let _pollFails = 0;
let _taskPrevStatus = new Map();

function startPolling() {
    clearTimeout(pollingTimer);
    pollStatus();
}

async function pollStatus() {
    let activeCount = 0;
    try {
        const res = await fetch('/api/status');
        if (!res.ok) throw new Error('status');
        const data = await res.json();
        const tasks = data.tasks || [];
        handleTaskTransitions(tasks);
        activeCount = tasks.filter(t => ['queued', 'downloading', 'converting', 'paused'].includes(t.status)).length;
        updateQueue(tasks);
        _pollFails = 0;
    } catch {
        _pollFails += 1;
    } finally {
        clearTimeout(pollingTimer);
        const delay = activeCount > 0 ? 1500 : 8000;
        pollingTimer = setTimeout(() => {
            if (document.hidden) { pollingTimer = setTimeout(pollStatus, 4000); return; }
            pollStatus();
        }, delay);
        document.title = activeCount > 0
            ? `(${activeCount}) YT Studio — Your media workspace`
            : 'YT Studio — Your media workspace';
    }
}

document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pollStatus();
});

function handleTaskTransitions(tasks) {
    const seen = new Set();
    for (const task of tasks) {
        seen.add(task.id);
        const prev = _taskPrevStatus.get(task.id);
        if (prev && prev !== task.status) {
            if (task.status === 'done') {
                showToast(`✅ Download ready: ${task.title || 'audio'}`, 'success');
                notifyUser('Download ready', task.title || 'Your download is ready to save.');
            } else if (task.status === 'error' && task.error_message && !/cancel/i.test(task.error_message)) {
                showToast(`❌ ${task.title || 'Download'} failed: ${task.error_message}`, 'error');
            }
        }
        _taskPrevStatus.set(task.id, task.status);
    }
    for (const id of [..._taskPrevStatus.keys()]) {
        if (!seen.has(id)) _taskPrevStatus.delete(id);
    }
}

function notifyUser(title, body) {
    try {
        if ('Notification' in window && Notification.permission === 'granted') {
            new Notification(title, { body, icon: '/static/icon.svg' });
        }
    } catch (_) { /* ignore */ }
}

// ─── YouTube Search ──────────────────────────────────────────────────────
function initSearchForm() {
    const input = document.getElementById('search-input');
    const btn   = document.getElementById('search-btn');

    btn.addEventListener('click', () => doSearch());

    // Enter key fires immediately; typing does NOT auto-search YouTube
    // (every search runs yt-dlp server-side, so auto-search was slow).
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); doSearch(); }
        if (e.key === 'Escape') { input.value = ''; }
    });
}


// ─── Ghana Artist Browser ────────────────────────────────────────────────
function initArtistBrowser() {
    const grid = document.getElementById('artist-grid');
    const filterInput = document.getElementById('artist-filter');
    if (!grid) return;

    // Case-insensitive de-dupe ("Darkovibes"/"DarkoVibes", "Kwame Yogot" x2 …)
    const unique = [...new Map(GHANA_ARTISTS.map(n => [n.toLowerCase(), n])).values()];

    // Trending strip — NO string literals in onclick, uses data-artist attribute
    const trendingHtml = `
        <div class="trending-row" id="trending-row">
            <span class="trending-label">🔥 Trending</span>
            ${TRENDING_ARTISTS.map(name => `
                <button class="artist-pill trending-pill"
                        data-artist="${escapeAttr(name)}"
                        onclick="searchArtist(this.dataset.artist, this)">
                    <span>${escapeHtml(name)}</span>
                </button>`).join('')}
        </div>
        <div class="artist-divider">🎵 All Artists</div>`;

    // Full list — safe onclick via data attribute
    const allHtml = unique.map((name, i) => `
        <button class="artist-pill"
                data-artist="${escapeAttr(name)}"
                id="pill-${i}"
                onclick="searchArtist(this.dataset.artist, this)"
                title="Search latest songs by ${escapeAttr(name)}">
            <span class="artist-num">${i + 1}</span>
            <span>${escapeHtml(name)}</span>
        </button>`).join('');

    grid.innerHTML = trendingHtml + allHtml;

    // Filter: hide trending row while typing
    filterInput.addEventListener('input', () => {
        const q = filterInput.value.toLowerCase().trim();
        const trendRow = document.getElementById('trending-row');
        if (trendRow) trendRow.style.display = q ? 'none' : '';
        grid.querySelectorAll('.artist-divider').forEach(d => d.style.display = q ? 'none' : '');
        grid.querySelectorAll('.artist-pill:not(.trending-pill)').forEach(pill => {
            pill.classList.toggle('hidden', q.length > 0 && !pill.dataset.artist.toLowerCase().includes(q));
        });
    });

    refreshArtistBadges();
}


function searchArtist(name, pillEl) {
    try {
        // Highlight active pill
        document.querySelectorAll('.artist-pill').forEach(p => p.classList.remove('active'));
        if (pillEl) pillEl.classList.add('active');
        activeArtist = name;

        const year = new Date().getFullYear();
        const latestOnly = document.getElementById('latest-toggle')?.checked;
        const query = latestOnly ? `${name} ${year} latest song` : `${name} songs`;

        const searchInput = document.getElementById('search-input');
        if (searchInput) searchInput.value = query;

        if (currentTab !== 'search') switchTab('search');

        // Show album card loading state — null-guard every element individually
        const albumsCard     = document.getElementById('albums-card');
        const albumsGrid     = document.getElementById('albums-grid');
        const albumsArtist   = document.getElementById('albums-artist-name');
        const albumsStatus   = document.getElementById('albums-status');

        if (albumsCard)   albumsCard.style.display = '';
        if (albumsGrid)   albumsGrid.innerHTML = '<div style="text-align:center;padding:1.5rem;color:var(--text-muted)"><span class="spinner"></span> Loading albums...</div>';
        if (albumsArtist) albumsArtist.textContent = `· ${name}`;
        if (albumsStatus) albumsStatus.textContent = '';

        // Fire songs search + album fetch in parallel
        Promise.all([
            doSearch(query, name),
            fetchArtistAlbums(name)
        ]);

    } catch (err) {
        console.error('[searchArtist] error:', err);
        showToast('Could not start search — see console for details.', 'error');
    }
}

async function fetchArtistAlbums(artist) {
    const albumsCard = document.getElementById('albums-card');
    const albumsGrid = document.getElementById('albums-grid');
    const albumsStatus = document.getElementById('albums-status');

    // Cancel any previous album fetch — the latest artist click wins
    if (_albumsAbortCtrl) _albumsAbortCtrl.abort();
    _albumsAbortCtrl = new AbortController();
    const { signal } = _albumsAbortCtrl;

    try {
        const res = await fetch('/api/artist-albums', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ artist }),
            signal
        });
        if (signal.aborted) return;

        const data = await res.json();
        const albums = data.albums || [];

        if (albums.length === 0) {
            if (albumsCard) albumsCard.style.display = 'none';
            return;
        }

        if (albumsStatus) albumsStatus.textContent = `${albums.length} found`;
        renderAlbums(albums);
    } catch (err) {
        if (err.name === 'AbortError') return;  // user switched artist — discard
        if (albumsCard) albumsCard.style.display = 'none';
    }
}

function renderAlbums(albums) {
    const grid = document.getElementById('albums-grid');
    if (!grid) return;

    grid.innerHTML = albums.map(a => {
        const trackInfo = a.track_count ? `${a.track_count} tracks` : (a.duration || '');
        return `
        <div class="album-card">
            <div class="album-thumb">
                <img src="${escapeAttr(a.thumbnail)}" alt="" loading="lazy" onerror="this.style.display='none'">
                <div class="album-type-badge">💿 Album</div>
            </div>
            <div class="album-info">
                <div class="album-title" title="${escapeAttr(a.title)}">${escapeHtml(a.title)}</div>
                <div class="album-meta">${escapeHtml(a.channel)}${trackInfo ? ' · ' + escapeHtml(trackInfo) : ''}</div>
                <div class="album-actions">
                    <a class="btn btn-sm btn-secondary" href="${escapeAttr(a.url)}" target="_blank" rel="noopener noreferrer">
                        👁️ View
                    </a>
                    <button class="btn btn-sm btn-primary"
                            onclick="downloadAlbum('${jsStr(a.url)}', this)">
                        ⬇️ Download All
                    </button>
                </div>
            </div>
        </div>`;
    }).join('');
}


async function downloadAlbum(url, btnEl) {
    if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ Queuing...'; }

    try {
        const res = await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ urls: [url], quality: '320', dl_type: 'audio' })
        });
        const data = await res.json();
        if (data.error) {
            showToast(data.error, 'error');
            if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download All'; }
        } else {
            const count = (data.tasks || []).length;
            showToast(`✅ Queued ${count} track${count !== 1 ? 's' : ''} at 320kbps!`, 'success');
            if (btnEl) { btnEl.textContent = `✅ Queued ${count}`; }
            // Switch to download tab so user can watch progress
            setTimeout(() => switchTab('download'), 1500);
        }
    } catch {
        showToast('Network error — is the server running?', 'error');
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download All'; }
    }
}



async function doSearch(queryOverride, artistLabel) {
    const rawQuery = queryOverride || document.getElementById('search-input')?.value.trim();
    if (!rawQuery) return;

    // Cancel any previous in-flight search — clicking a new artist always wins
    if (_searchAbortCtrl) _searchAbortCtrl.abort();
    _searchAbortCtrl = new AbortController();
    const { signal } = _searchAbortCtrl;

    const btn = document.getElementById('search-btn');
    const container = document.getElementById('search-results');
    if (!btn || !container) return;

    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span>';
    container.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--text-muted)"><span class="spinner"></span> Searching YouTube...</div>';

    try {
        const res = await fetch('/api/search', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query: rawQuery }),
            signal
        });
        if (signal.aborted) return;

        const data = await res.json();
        if (data.error) {
            container.innerHTML = `<div style="text-align:center;padding:2rem;color:var(--danger)">${data.error}</div>`;
        } else {
            _searchAllResults = data.results || [];
            _searchArtistLabel = artistLabel || null;
            _searchRendered = _searchPageSize;
            renderSearchResults();
        }
    } catch (err) {
        if (err.name === 'AbortError') return;  // user switched artist — silently discard
        container.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--danger)">Search failed — check your connection.</div>';
    } finally {
        if (!signal.aborted) {
            btn.disabled = false;
            btn.innerHTML = '🔍 Search';
        }
    }
}

function renderSearchResults() {
    const container = document.getElementById('search-results');
    if (!container) return;
    const toolbar = document.getElementById('search-toolbar');
    const loadMoreBtn = document.getElementById('search-load-more');

    const filtered = applySearchFilters(_searchAllResults);

    if (filtered.length === 0) {
        container.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--text-muted)">No results found.</div>';
        if (toolbar) toolbar.style.display = 'none';
        if (loadMoreBtn) loadMoreBtn.style.display = 'none';
        return;
    }
    if (toolbar) toolbar.style.display = 'flex';

    const countEl = document.getElementById('search-count');
    if (countEl) countEl.textContent = `${_searchRendered} of ${filtered.length} results`;

    const heading = _searchArtistLabel
        ? `<div class="artist-results-heading">
               🎵 Latest songs &nbsp;·&nbsp;
               <span class="artist-badge">${escapeHtml(_searchArtistLabel)}</span>
               <span style="margin-left:auto;font-size:0.76rem;color:var(--text-muted)">${filtered.length} results</span>
           </div>`
        : '';

    const visible = filtered.slice(0, _searchRendered);

    container.innerHTML = heading + visible.map(r => {
        const viewsStr = r.views ? formatNumber(r.views) + ' views' : '';
        // Extract video ID from URL for history check
        const vidId = (r.url.match(/[?&]v=([^&]+)/) || [])[1] || r.id || '';
        const taskKey = vidId || r.url;
        const alreadyDl = downloadedIds.has(vidId) || downloadedUrls.has(r.url);
        const dlBadge = alreadyDl
            ? `<span class="already-dl-badge">✅ Already Downloaded</span>`
            : '';
        const dlActive = _searchTasks.has(taskKey);
        return `
        <div class="search-result-card">
            <div class="search-thumb">
                ${r.thumbnail ? `<img src="${escapeAttr(r.thumbnail)}" alt="" loading="lazy">` : ''}
                <div class="search-duration">${escapeHtml(r.duration || '')}</div>
                ${alreadyDl ? '<div class="already-dl-overlay">✅</div>' : ''}
            </div>
            <div class="search-info">
                <div class="title">${escapeHtml(r.title)}</div>
                <div class="channel">${escapeHtml(r.channel)}${viewsStr ? ' · ' + viewsStr : ''}</div>
                ${dlBadge}
                <div class="dl-row">
                    <select class="fmt-select" id="fmt-${escapeAttr(taskKey)}">
                        <option value="audio">🎵 MP3 320kbps</option>
                        <option value="video">🎥 MP4 HD</option>
                    </select>
                    <button class="btn btn-primary btn-sm" style="flex:1"
                            data-key="${escapeAttr(taskKey)}"
                            data-dl-type="audio"
                            ${dlActive ? 'disabled' : ''}
                            onclick="downloadFromSearch('${jsStr(r.url)}', '${jsStr(taskKey)}', this)"
                    >⬇️ Download</button>
                </div>
                <div class="search-progress-wrap"></div>
            </div>
        </div>`;
    }).join('');

    if (loadMoreBtn) loadMoreBtn.style.display = filtered.length > _searchRendered ? '' : 'none';

    // Restore in-flight/downloaded progress UIs after a re-render
    _searchTasks.forEach((_, key) => renderSearchProgress(key));
}

function reRenderSearch() {
    _searchRendered = _searchPageSize;
    renderSearchResults();
}

function loadMoreSearch() {
    _searchRendered += _searchPageSize;
    renderSearchResults();
}

function applySearchFilters(list) {
    let out = list.slice();
    const songsOnly = document.getElementById('search-songs-only')?.checked;
    if (songsOnly) {
        out = out.filter(r => {
            const secs = parseSearchDuration(r.duration);
            return secs > 0 && secs <= 900; // songs = short videos (≤ 15 min)
        });
    }
    const sort = document.getElementById('search-sort')?.value || 'relevance';
    if (sort === 'views') {
        out.sort((a, b) => (b.views || 0) - (a.views || 0));
    }
    return out;
}

function parseSearchDuration(dur) {
    // "4:32" or "1:02:03" or "" → seconds
    if (!dur) return 0;
    const parts = String(dur).split(':').map(Number);
    if (parts.some(isNaN)) return 0;
    let secs = 0;
    for (const p of parts) secs = secs * 60 + p;
    return secs;
}

// ─── Per-result inline download progress (stays on the Search page) ─────────
function startSearchTask(key, taskId, dlType) {
    if (!key || !taskId) return;
    const existing = _searchTasks.get(key);
    if (existing && existing.timer) clearTimeout(existing.timer);
    _searchTasks.set(key, {
        task_id: taskId, timer: null, status: 'queued',
        progress: 0, filename: '', error_message: '', dl_type: dlType || 'audio'
    });
    document.querySelectorAll('.search-result-card button[data-key]').forEach(b => {
        if (b.dataset.key === key) b.disabled = true;
    });
    renderSearchProgress(key);
    pollSearchTask(key);
}

async function pollSearchTask(key) {
    const state = _searchTasks.get(key);
    if (!state || !state.task_id) return;
    try {
        const res = await fetch(`/api/task/${state.task_id}`);
        if (!res.ok) { endSearchTask(key, 'error'); return; }
        const task = await res.json();
        state.status = task.status || 'downloading';
        state.progress = typeof task.progress === 'number' ? task.progress : 0;
        state.filename = task.filename || '';
        state.error_message = task.error_message || '';
        renderSearchProgress(key);
        if (task.status === 'done' || task.status === 'error') {
            endSearchTask(key, task.status);
        } else {
            state.timer = setTimeout(() => pollSearchTask(key), 1200);
        }
    } catch {
        // transient network hiccup — keep polling
        state.timer = setTimeout(() => pollSearchTask(key), 2500);
    }
}

function endSearchTask(key, status) {
    const state = _searchTasks.get(key);
    if (!state) return;
    if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    state.status = status;
    renderSearchProgress(key);
    document.querySelectorAll('.search-result-card button[data-key]').forEach(b => {
        if (b.dataset.key === key) b.disabled = false;
    });
}

function renderSearchProgress(key) {
    const state = _searchTasks.get(key);
    document.querySelectorAll('.search-result-card').forEach(card => {
        const btn = card.querySelector('.dl-row button[data-key]');
        if (!btn || btn.dataset.key !== key) return;
        const wrap = card.querySelector('.search-progress-wrap');
        if (!wrap) return;

        if (state && state.status === 'done') {
            const mime = state.dl_type === 'video' ? 'MP4' : 'MP3';
            wrap.innerHTML = `<a class="btn btn-sm btn-success ghana-save-btn"
                href="/api/download-file/${state.task_id}"
                download="${state.filename ? escapeHtml(state.filename) : ''}">⬇️ Save ${mime}</a>`;
            return;
        }
        if (!state || state.status === 'error') {
            wrap.innerHTML = state && state.status === 'error'
                ? `<div class="ghana-progress-error">⚠️ ${escapeHtml(state.error_message || 'Download failed')}</div>`
                : '';
            return;
        }

        const pct = Math.min(100, Math.max(0, Math.round(state.progress)));
        const label = state.status === 'converting'
            ? 'Converting…'
            : state.status === 'queued' ? 'Queued…' : 'Downloading…';
        wrap.innerHTML = `
            <div class="ghana-progress">
                <div class="ghana-progress-bar"><div class="ghana-progress-fill" style="width:${pct}%"></div></div>
                <div class="ghana-progress-label">${label} ${pct}%</div>
            </div>`;
    });
}

async function downloadFromSearch(url, taskKey, btnEl) {
    if (!taskKey) {
        const m = url.match(/[?&]v=([^&]+)/);
        taskKey = (m && m[1]) || url;
    }
    // Determine format from the select in this card
    const sel = document.getElementById(`fmt-${taskKey}`);
    const dlType = sel ? sel.value : 'audio';
    const quality = dlType === 'video' ? 'best' : '320'; // always highest
    if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ Queuing...'; }

    try {
        const res = await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ urls: [url], quality, dl_type: dlType })
        });
        const data = await res.json();
        if (data.error) {
            showToast(data.error, 'error');
            if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download'; }
        } else {
            const label = dlType === 'video' ? 'MP4' : 'MP3 (320kbps)';
            showToast(`⬇️ Queued ${label} download!`, 'success');
            const taskId = (data.tasks && data.tasks[0] && data.tasks[0].id) || null;
            if (taskId) {
                startSearchTask(taskKey, taskId, dlType);
            } else if (btnEl) {
                btnEl.disabled = false; btnEl.textContent = '⬇️ Download';
            }
            // Refresh history IDs so badge appears
            loadHistoryIds();
        }
    } catch {
        showToast('Network error — is the server running?', 'error');
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download'; }
    }
}


// ─── Playlist Group Toggle ───────────────────────────────────────────────
function togglePlaylistGroup(groupId) {
    const group = document.getElementById(groupId);
    if (!group) return;
    const tracks = group.querySelector('.playlist-tracks');
    const toggleBtn = document.getElementById(`pl-toggle-${groupId.replace('pl-', '')}`);
    if (!tracks) return;

    const isCollapsed = tracks.style.display === 'none';
    tracks.style.display = isCollapsed ? '' : 'none';
    if (toggleBtn) toggleBtn.textContent = isCollapsed ? '▾ Collapse' : '▸ Expand';
}

// ─── History ─────────────────────────────────────────────────────────────
let _historyItems = [];
let _historyQuery = "";
let _historySearchTimer = null;

function initHistoryControls() {
    const search = document.getElementById('history-search');
    if (search) {
        search.addEventListener('input', () => {
            clearTimeout(_historySearchTimer);
            _historySearchTimer = setTimeout(() => {
                _historyQuery = search.value.trim();
                loadHistory();
            }, 300);
        });
    }
    const clearBtn = document.getElementById('history-clear-btn');
    if (clearBtn) clearBtn.addEventListener('click', clearHistory);
    const list = document.getElementById('history-list');
    if (list) {
        list.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-history-action]');
            if (!btn) return;
            const id = btn.dataset.id;
            if (btn.dataset.historyAction === 'redownload') redownloadHistory(id, btn);
            else if (btn.dataset.historyAction === 'delete') deleteHistoryItem(id);
        });
    }
}

async function loadHistory() {
    const container = document.getElementById('history-list');
    container.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--text-muted)"><span class="spinner"></span> Loading...</div>';

    try {
        const qs = _historyQuery ? `?q=${encodeURIComponent(_historyQuery)}` : '';
        const res = await fetch('/api/history' + qs);
        const data = await res.json();
        _historyItems = data.history || [];
        const countEl = document.getElementById('history-count');
        if (countEl) countEl.textContent = _historyItems.length ? `(${_historyItems.length})` : '';
        renderHistory(_historyItems);
    } catch {
        container.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--danger)">Failed to load history.</div>';
    }
}

function historyTypeLabel(item) {
    const isVid = item.dl_type === 'video' || ['1080p', '720p', '480p', 'best'].includes(String(item.quality));
    if (isVid) return `MP4 ${item.quality || ''}`.trim();
    if (item.source === 'halmblog') return 'MP3 · original quality';
    return /^\d+$/.test(String(item.quality)) ? `MP3 · ${item.quality} kbps` : 'MP3';
}

function renderHistory(items) {
    const container = document.getElementById('history-list');

    if (items.length === 0) {
        container.innerHTML = `<div style="text-align:center;padding:2rem;color:var(--text-muted)">${_historyQuery ? 'No history entries match your search.' : 'No downloads yet.'}</div>`;
        return;
    }

    container.innerHTML = items.map(item => {
        const thumb = item.thumbnail
            ? `<img src="${escapeAttr(item.thumbnail)}" alt="" loading="lazy" onerror="this.style.display='none'">`
            : (item.dl_type === 'video' ? '🎥' : '🎵');
        return `
        <div class="history-item">
            <div class="history-thumb">${thumb}</div>
            <div class="history-info">
                <div class="title">${escapeHtml(item.title || 'Untitled')}</div>
                <div class="meta">${escapeHtml(item.artist || 'Unknown')} · ${escapeHtml(historyTypeLabel(item))} · ${escapeHtml(formatDate(item.downloaded_at))}</div>
            </div>
            <div class="history-row-actions">
                <button class="btn btn-sm btn-secondary" data-history-action="redownload" data-id="${escapeAttr(item.id || '')}">🔄 Re-download</button>
                <button class="btn btn-sm btn-secondary btn-icon" data-history-action="delete" data-id="${escapeAttr(item.id || '')}" title="Delete entry" aria-label="Delete entry">🗑️</button>
            </div>
        </div>`;
    }).join('');
}

async function redownloadHistory(id, btnEl) {
    const item = _historyItems.find(i => String(i.id) === String(id));
    if (!item || !item.url) return;
    if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ Queuing...'; }
    try {
        let res;
        const src = item.source || ((item.url || '').includes('halmblog.com') ? 'halmblog' : 'youtube');
        if (src === 'halmblog') {
            res = await fetch('/api/ghana-music/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    mp3_url: item.url, fallback_url: item.mp3_url_fallback || '',
                    title: item.title || '', artist: item.artist || '', thumbnail: item.thumbnail || ''
                })
            });
        } else {
            const dlType = item.dl_type === 'video' ? 'video' : 'audio';
            res = await fetch('/api/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ urls: [item.url], quality: dlType === 'video' ? 'best' : '320', dl_type: dlType })
            });
        }
        const data = await res.json();
        if (data.error) showToast(data.error, 'error');
        else showToast('⬇️ Re-download queued — check the Downloader tab.', 'success');
    } catch {
        showToast('Network error — is the server running?', 'error');
    } finally {
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = '🔄 Re-download'; }
    }
}

async function deleteHistoryItem(id) {
    if (!id) return;
    try {
        const res = await fetch('/api/history/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id })
        });
        if (!res.ok) { showToast('Could not delete that entry.', 'error'); return; }
        showToast('History entry deleted', 'info');
        loadHistory();
        loadHistoryIds();
    } catch {
        showToast('Network error — is the server running?', 'error');
    }
}

function uiConfirm(message, confirmLabel = 'Confirm') {
    return new Promise((resolve) => {
        const root = document.getElementById('modal-root') || document.body;
        const wrap = document.createElement('div');
        wrap.className = 'modal-backdrop';
        wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true">
            <div class="modal-message">${escapeHtml(message)}</div>
            <div class="modal-actions">
                <button class="btn btn-sm btn-secondary" data-modal="cancel">Cancel</button>
                <button class="btn btn-sm btn-danger" data-modal="ok">${escapeHtml(confirmLabel)}</button>
            </div></div>`;
        const close = (val) => { wrap.remove(); resolve(val); };
        wrap.addEventListener('click', (e) => {
            if (e.target === wrap) return close(false);
            const b = e.target.closest('[data-modal]');
            if (!b) return;
            close(b.dataset.modal === 'ok');
        });
        root.appendChild(wrap);
        wrap.querySelector('[data-modal="cancel"]')?.focus();
    });
}

async function clearHistory() {
    if (!(await uiConfirm('Clear all download history? This only removes your history list.', 'Clear history'))) return;
    await fetch('/api/history/clear', { method: 'POST' });
    loadHistory();
    showToast('History cleared', 'info');
}

// ─── Toast Notifications ─────────────────────────────────────────────────
let _toastSeq = 0;
function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    const id = 'toast-' + (++_toastSeq);
    const iconMap = { success: '✅', error: '❌', info: 'ℹ️' };

    while (container.children.length >= 3) container.firstElementChild.remove();

    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    el.id = id;
    el.innerHTML = `
        <span class="toast-icon">${iconMap[type] || 'ℹ️'}</span>
        <span class="toast-message">${escapeHtml(message)}</span>
        <button class="toast-close" onclick="dismissToast('${id}')" aria-label="Dismiss">✕</button>`;

    container.appendChild(el);

    let timer = setTimeout(() => dismissToast(id), 4500);
    el.addEventListener('mouseenter', () => clearTimeout(timer));
    el.addEventListener('mouseleave', () => { timer = setTimeout(() => dismissToast(id), 2500); });
}

function dismissToast(id) {
    const el = document.getElementById(id);
    if (el) {
        el.style.animation = 'toastOut 0.3s var(--ease-out) forwards';
        setTimeout(() => el.remove(), 300);
    }
}

// ─── Ghana Music (Halmblog.com) ──────────────────────────────────────────
let _ghanaSongs = [];
let _ghanaSelected = new Set();
let _ghanaLoading = false;
let _ghanaLimit = 20;              // items per page (user-adjustable)
let currentGhanaPage = 1;
let totalGhanaPages = 1;
let _totalGhanaSongs = 0;
let _ghanaSearchQuery = "";
let _ghanaSearchTotal = 0;
let _ghanaRefreshTimer = null;    // auto-refresh timer when on Ghana Music tab
let _lastGhanaSongCount = 0;       // detect new additions
let _lastGhanaTopUrl = "";         // compare first song to detect new posts
let _ghanaTasks = new Map();       // page_url -> { task_id, timer, status, progress, filename, error_message }
let _ghanaEverLoaded = false;      // keep page/search state across tab switches
let _ghanaFilter = "";             // live client-side filter
let _ghanaSort = "latest";         // latest | title | artist
let _ghanaVisibleSongs = [];       // currently rendered (filtered/sorted) songs

// ─── Ghana client-side filter / sort / preview controls ─────────────────
function initGhanaControls() {
    const filterInput = document.getElementById('ghana-live-filter');
    if (filterInput) {
        filterInput.addEventListener('input', () => {
            _ghanaFilter = filterInput.value;
            renderGhanaMusic(_ghanaSongs);
        });
    }
    const sortSelect = document.getElementById('ghana-sort');
    if (sortSelect) {
        sortSelect.addEventListener('change', () => {
            _ghanaSort = sortSelect.value;
            renderGhanaMusic(_ghanaSongs);
        });
    }
    // Audio preview (single shared <audio> element, no extra network calls)
    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-preview-url]');
        if (!btn) return;
        const audio = document.getElementById('preview-audio');
        if (!audio) return;
        const url = btn.dataset.previewUrl;
        if (!url) return;
        if (!audio.paused && audio.dataset.currentUrl === url) {
            audio.pause();
            return;
        }
        document.querySelectorAll('[data-preview-url].playing').forEach(b => {
            b.classList.remove('playing');
            b.textContent = '▶';
        });
        audio.dataset.currentUrl = url;
        audio.src = url;
        audio.play().catch(() => showToast('Preview is not available for this song.', 'info'));
        btn.classList.add('playing');
        btn.textContent = '⏸';
        audio.onended = () => {
            btn.classList.remove('playing');
            btn.textContent = '▶';
            audio.dataset.currentUrl = '';
        };
    });
}

// ─── Auto-refresh Ghana Music every 30s when on the tab ─────────────────
function startGhanaAutoRefresh() {
    stopGhanaAutoRefresh();
    // Only refresh in browse mode (no search query) on page 1
    if (_ghanaSearchQuery || currentGhanaPage !== 1) return;
    _ghanaRefreshTimer = setInterval(async () => {
        try {
            const res = await fetch('/api/ghana-music?page=1&limit='+_ghanaLimit+'');
            const data = await res.json();
            const songs = data.songs || [];
            if (songs.length > 0) {
                const topUrl = songs[0].page_url;
                // If the first song changed, something new was posted!
                if (topUrl !== _lastGhanaTopUrl && _lastGhanaTopUrl !== "") {
                    // Flash the status line
                    const statusEl = document.getElementById('ghana-cache-status');
                    if (statusEl) {
                        statusEl.innerHTML = `<span style="color:var(--success)">🔥 New song detected! Refreshing...</span>`;
                    }
                    // Re-render
                    _ghanaSongs = songs;
                    renderGhanaMusic(songs, true); // true = show "NEW!" flash
                }
                _lastGhanaTopUrl = topUrl;
            }
        } catch { /* ignore polling errors */ }
    }, 30000); // every 30 seconds
}
function stopGhanaAutoRefresh() {
    if (_ghanaRefreshTimer) { clearInterval(_ghanaRefreshTimer); _ghanaRefreshTimer = null; }
}

// Restart auto-refresh on tab switch
const _origSwitchTab = switchTab;
switchTab = function(tabName) {
    _origSwitchTab(tabName);
    if (tabName === 'ghana-music') {
        startGhanaAutoRefresh();
    } else {
        stopGhanaAutoRefresh();
    }
};

async function loadGhanaMusic() {
    _ghanaSearchQuery = "";
    _ghanaSelected.clear();
    updateGhanaSelectCount();
    document.getElementById('ghana-search-input').value = '';
    await loadGhanaMusicPage(1);
}

async function refreshGhanaMusic() {
    const btn = document.getElementById('ghana-refresh-btn');
    btn.disabled = true;
    try {
        const res = await fetch('/api/ghana-music?page=1&limit=20&force=true');
        if (!res.ok) throw new Error('Refresh failed');
        showToast('Checking the source for new songs in the background.', 'info');
        await loadGhanaMusic();
        setTimeout(() => {
            if (currentTab === 'ghana-music' && !_ghanaSearchQuery && currentGhanaPage === 1) {
                loadGhanaMusicPage(1);
            }
        }, 8000);
    } catch {
        showToast('Could not check for new songs. Try again later.', 'error');
    } finally {
        btn.disabled = false;
    }
}

async function loadGhanaMusicPage(page) {
    if (page < 1) page = 1;
    const grid = document.getElementById('ghana-music-grid');
    if (!grid) return;
    if (_ghanaLoading) return;
    _ghanaLoading = true;
    _ghanaEverLoaded = true;

    if (currentGhanaPage !== page) {
        _ghanaSelected.clear();
        updateGhanaSelectCount();
    }
    currentGhanaPage = page;
    const btn = document.getElementById('ghana-refresh-btn');
    if (btn) btn.disabled = true;

    // Show search loading state when searching
    if (grid && _ghanaSearchQuery && page === 1) {
        grid.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--ghana-green)"><span class="spinner"></span> Searching the Ghana Music archive for "' + escapeHtml(_ghanaSearchQuery) + '"...</div>';
    }
    const prevBtn = document.getElementById('ghana-page-prev');
    const nextBtn = document.getElementById('ghana-page-next');
    if (prevBtn) prevBtn.disabled = true;
    if (nextBtn) nextBtn.disabled = true;

    try {
        if (_ghanaSearchQuery) {
            // ─── Search mode ───
            const res = await fetch(`/api/ghana-music/search?page=${page}&limit=${_ghanaLimit}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ query: _ghanaSearchQuery })
            });
            const data = await res.json();
            if (data.error) {
                grid.innerHTML = `<div style="text-align:center;padding:2rem;color:var(--danger)">${escapeHtml(data.error)}</div>`;
                _ghanaLoading = false;
                if (btn) btn.disabled = false;
                return;
            }
            _ghanaSongs = data.songs || [];
            _ghanaSearchTotal = data.total_results || 0;
            totalGhanaPages = Math.max(1, Math.ceil(_ghanaSearchTotal / _ghanaLimit));
            renderGhanaMusic(_ghanaSongs);
        } else {
            // ─── Browse mode ───
            const res = await fetch(`/api/ghana-music?page=${page}&limit=${_ghanaLimit}`);
            const data = await res.json();
            if (data.error) {
                grid.innerHTML = `<div style="text-align:center;padding:2rem;color:var(--danger)">${escapeHtml(data.error)}</div>`;
                _ghanaLoading = false;
                if (btn) btn.disabled = false;
                return;
            }
            _ghanaSongs = data.songs || [];
            renderGhanaMusic(_ghanaSongs);
            const infoRes = await fetch('/api/ghana-music/info');
            const info = await infoRes.json();
            if (!info.error) {
                _totalGhanaSongs = info.total_songs;
                totalGhanaPages = Math.max(1, Math.ceil(_totalGhanaSongs / _ghanaLimit));
            }
        }
        updateGhanaPagination();
        updateGhanaCacheStatus();
        // Remember the top song for auto-refresh comparison
        if (_ghanaSongs.length > 0 && _lastGhanaTopUrl === "") {
            _lastGhanaTopUrl = _ghanaSongs[0].page_url;
        }
    } catch (e) {
        grid.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--danger)">Failed to load Ghana music. Check your connection.</div>';
    } finally {
        _ghanaLoading = false;
        if (btn) btn.disabled = false;
    }
}

// ─── Items-per-page selector ────────────────────────────────────────────────
function changeGhanaPageSize(val) {
    const n = parseInt(val, 10);
    _ghanaLimit = [5, 20, 50, 100].includes(n) ? n : 20;
    currentGhanaPage = 1;
    loadGhanaMusicPage(1);
}

function updateGhanaPagination() {
    const prevBtn = document.getElementById('ghana-page-prev');
    const nextBtn = document.getElementById('ghana-page-next');
    const info = document.getElementById('ghana-page-info');
    if (info) {
        if (_ghanaSearchQuery) {
            info.textContent = `Search: "${_ghanaSearchQuery}" — Page ${currentGhanaPage} / ${totalGhanaPages}`;
        } else {
            info.textContent = `Page ${currentGhanaPage} / ${totalGhanaPages}`;
        }
    }
    if (prevBtn) { prevBtn.disabled = currentGhanaPage <= 1; }
    if (nextBtn) { nextBtn.disabled = currentGhanaPage >= totalGhanaPages; }
}

function updateGhanaCacheStatus() {
    const el = document.getElementById('ghana-cache-status');
    if (!el) return;
    if (_ghanaSearchQuery) {
            el.innerHTML = `${_ghanaSearchTotal} results for "${escapeHtml(_ghanaSearchQuery)}" in the cached archive`;
        } else {
            el.textContent = `${_totalGhanaSongs} songs cached · refreshed periodically`;
        }
}

async function triggerDeepCache() {
    const btn = document.getElementById('ghana-deep-btn');
    const statusEl = document.getElementById('ghana-cache-status');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Building deep cache...'; }
    showToast('🔄 Deep cache building in background (up to 100 pages)...', 'info');
    let lastCount = _totalGhanaSongs;
    try {
        await fetch('/api/ghana-music/deep-cache', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ max_pages: 100 })
        });
    } catch { /* start is enough */ }

    // Watch the cache grow, then restore the button once it settles.
    let stablePolls = 0;
    const poll = async () => {
        try {
            const res = await fetch('/api/ghana-music/info');
            const info = await res.json();
            if (info && !info.error && info.total_songs !== undefined) {
                const grew = info.total_songs > lastCount;
                if (grew) _totalGhanaSongs = info.total_songs;
                if (statusEl) {
                    if (grew) {
                        statusEl.innerHTML = `⏳ Building deep cache... <b>${info.total_songs}</b> songs so far`;
                    } else if (stablePolls >= 2) {
                        statusEl.innerHTML = `⏳ Building deep cache... <b>${info.total_songs}</b> songs cached`;
                    }
                }
                stablePolls = grew ? 0 : stablePolls + 1;
                lastCount = info.total_songs;
                if (stablePolls >= 3) {   // no growth for ~18s → build finished
                    _totalGhanaSongs = info.total_songs;
                    if (statusEl) updateGhanaCacheStatus();
                    if (btn) { btn.disabled = false; btn.textContent = '➕ Load More Pages (Deep Cache)'; }
                    showToast('✅ Deep cache updated — refreshed your song list!', 'success');
                    loadGhanaMusicPage(1);   // show any newly cached songs
                    return;
                }
            }
        } catch { /* ignore polling errors */ }
        setTimeout(poll, 6000);
    };
    setTimeout(poll, 6000);
}

function renderGhanaMusic(songs) {
    const grid = document.getElementById('ghana-music-grid');
    if (!grid) return;

    // Client-side filter + sort of the loaded page
    let visible = (songs || []).slice();
    const fq = (_ghanaFilter || '').toLowerCase().trim();
    if (fq) {
        visible = visible.filter(s =>
            (s.title || '').toLowerCase().includes(fq) ||
            (s.artist || '').toLowerCase().includes(fq));
    }
    if (_ghanaSort === 'title') {
        visible.sort((a, b) => (a.title || '').localeCompare(b.title || ''));
    } else if (_ghanaSort === 'artist') {
        visible.sort((a, b) => (a.artist || '').localeCompare(b.artist || ''));
    }
    _ghanaVisibleSongs = visible;

    if (visible.length === 0) {
        grid.innerHTML = '<div style="text-align:center;padding:2rem;color:var(--text-muted)">No songs found. Try another artist, title or filter.</div>';
        return;
    }

    grid.innerHTML = visible.map((s, idx) => {
        const hasMp3 = Boolean(s.mp3_url);
        const selected = _ghanaSelected.has(s.page_url);
        const dlActive = _ghanaTasks.has(s.page_url);

        return `
        <div class="ghana-song-card ${selected ? 'selected' : ''}" data-idx="${idx}" data-url="${escapeAttr(s.page_url)}">
            <div class="ghana-top">
                <div class="ghana-thumb">
                    ${s.thumbnail ? `<img src="${escapeAttr(s.thumbnail)}" alt="" loading="lazy" onerror="this.style.display='none'">` : ''}
                </div>
                <div class="ghana-info">
                    <div class="ghana-artist">${s.artist ? escapeHtml(s.artist) : ''}</div>
                    <div class="ghana-title">${highlightGhanaText(s.title, fq)}</div>
                    <div class="ghana-meta">${escapeHtml(s.date)}</div>
                </div>
            </div>
            <div class="ghana-actions">
                <label class="ghana-check">
                    <input type="checkbox" ${selected ? 'checked' : ''}
                           onchange="toggleGhanaSelect('${jsStr(s.page_url)}')">
                    <span>Select</span>
                </label>
                ${hasMp3
                    ? `<button class="btn btn-sm btn-primary" ${dlActive ? 'disabled' : ''} onclick="downloadGhanaSong('${jsStr(s.page_url)}','${jsStr(s.mp3_url)}',
                        '${jsStr(s.title)}',
                        '${jsStr(s.artist || '')}',
                        '${jsStr(s.thumbnail)}',
                        '${jsStr(s.mp3_url_fallback || '')}', this)">⬇️ Download</button>`
                    : `<button class="btn btn-sm btn-primary" ${dlActive ? 'disabled' : ''} onclick="fetchGhanaMp3('${jsStr(s.page_url)}',
                        '${jsStr(s.title)}',
                        '${jsStr(s.artist || '')}',
                        '${jsStr(s.thumbnail)}', this)">
                        🔍 Find MP3
                       </button>`
                }
                ${hasMp3 ? `<button class="btn btn-sm btn-secondary btn-icon" data-preview-url="${escapeAttr(s.mp3_url)}" title="Preview" aria-label="Preview song">▶</button>` : ''}
                <a class="btn btn-sm btn-secondary ghana-source-link" href="${escapeAttr(s.page_url)}" target="_blank" rel="noopener noreferrer" title="Open source page">↗ Source</a>
            </div>
            <div class="ghana-progress-wrap"></div>
        </div>`;
    }).join('');

    // Restore any in-flight/downloaded progress UIs after a re-render
    _ghanaSongs.forEach(s => { if (_ghanaTasks.has(s.page_url)) renderGhanaProgress(s.page_url); });

    updateGhanaSelectCount();
}

function highlightGhanaText(text, query) {
    const safe = escapeHtml(text || '');
    if (!query) return safe;
    try {
        const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        return safe.replace(new RegExp(`(${escaped})`, 'ig'), '<mark class="hl">$1</mark>');
    } catch (_) {
        return safe;
    }
}

// Safely embed a string inside a single-quoted JS string in an inline handler
function jsStr(s) {
    if (s === undefined || s === null) return '';
    return String(s).replace(/\\/g, '\\\\').replace(/'/g, "\\'")
        .replace(/\r/g, '\\r').replace(/\n/g, '\\n')
        .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ─── Per-song inline download progress (stays on the Ghana Music page) ──────
function startGhanaTask(pageUrl, taskId, btnEl) {
    if (!pageUrl || !taskId) return;
    const existing = _ghanaTasks.get(pageUrl);
    if (existing && existing.timer) clearTimeout(existing.timer);
    _ghanaTasks.set(pageUrl, {
        task_id: taskId, timer: null, status: 'queued',
        progress: 0, filename: '', error_message: ''
    });
    if (btnEl) btnEl.disabled = true;
    renderGhanaProgress(pageUrl);
    pollGhanaTask(pageUrl);
}

async function pollGhanaTask(pageUrl) {
    const state = _ghanaTasks.get(pageUrl);
    if (!state || !state.task_id) return;
    try {
        const res = await fetch(`/api/task/${state.task_id}`);
        if (!res.ok) { endGhanaTask(pageUrl, 'error'); return; }
        const task = await res.json();
        state.status = task.status || 'downloading';
        state.progress = typeof task.progress === 'number' ? task.progress : 0;
        state.filename = task.filename || '';
        state.error_message = task.error_message || '';
        renderGhanaProgress(pageUrl);
        if (task.status === 'done' || task.status === 'error') {
            endGhanaTask(pageUrl, task.status);
        } else {
            state.timer = setTimeout(() => pollGhanaTask(pageUrl), 1200);
        }
    } catch {
        // transient network hiccup — keep polling
        state.timer = setTimeout(() => pollGhanaTask(pageUrl), 2500);
    }
}

function endGhanaTask(pageUrl, status) {
    const state = _ghanaTasks.get(pageUrl);
    if (!state) return;
    if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    state.status = status;
    renderGhanaProgress(pageUrl);
    // Re-enable the card's action buttons now that the task is finished
    document.querySelectorAll('.ghana-song-card').forEach(card => {
        if (card.dataset.url !== pageUrl) return;
        card.querySelectorAll('.ghana-actions button').forEach(b => { b.disabled = false; });
    });
}

function renderGhanaProgress(pageUrl) {
    const state = _ghanaTasks.get(pageUrl);
    document.querySelectorAll('.ghana-song-card').forEach(card => {
        if (card.dataset.url !== pageUrl) return;
        const wrap = card.querySelector('.ghana-progress-wrap');
        if (!wrap) return;

        if (state && state.status === 'done') {
            wrap.innerHTML = `<a class="btn btn-sm btn-success ghana-save-btn"
                href="/api/download-file/${state.task_id}"
                download="${state.filename ? escapeHtml(state.filename) : ''}">⬇️ Save MP3</a>`;
            return;
        }
        if (!state || state.status === 'error') {
            wrap.innerHTML = state && state.status === 'error'
                ? `<div class="ghana-progress-error">⚠️ ${escapeHtml(state.error_message || 'Download failed')}</div>`
                : '';
            return;
        }

        const pct = Math.min(100, Math.max(0, Math.round(state.progress)));
        const label = state.status === 'converting'
            ? 'Converting…'
            : state.status === 'queued' ? 'Queued…' : 'Downloading…';
        wrap.innerHTML = `
            <div class="ghana-progress">
                <div class="ghana-progress-bar"><div class="ghana-progress-fill" style="width:${pct}%"></div></div>
                <div class="ghana-progress-label">${label} ${pct}%</div>
            </div>`;
    });
}

function toggleGhanaSelect(pageUrl) {
    if (_ghanaSelected.has(pageUrl)) {
        _ghanaSelected.delete(pageUrl);
    } else {
        _ghanaSelected.add(pageUrl);
    }

    // Update visual state
    document.querySelectorAll('.ghana-song-card').forEach(card => {
        if (card.dataset.url === pageUrl) {
            card.classList.toggle('selected', _ghanaSelected.has(pageUrl));
            const cb = card.querySelector('input[type="checkbox"]');
            if (cb) cb.checked = _ghanaSelected.has(pageUrl);
        }
    });

    updateGhanaSelectCount();
}

function toggleSelectAllGhana(select) {
    if (select) {
        _ghanaSongs.forEach(s => _ghanaSelected.add(s.page_url));
    } else {
        _ghanaSelected.clear();
    }
    renderGhanaMusic(_ghanaSongs);
}

function filterGhanaSongs(query) {
    const q = query.toLowerCase().trim();
    if (!q) {
        renderGhanaMusic(_ghanaSongs);
        return;
    }
    const filtered = _ghanaSongs.filter(s =>
        (s.title || '').toLowerCase().includes(q) ||
        (s.artist || '').toLowerCase().includes(q)
    );
    renderGhanaMusic(filtered);
}

async function doGhanaSearch() {
    const input = document.getElementById('ghana-search-input');
    const btn = document.getElementById('ghana-search-btn');
    const query = input?.value.trim() || '';
    if (!query) {
        loadGhanaMusic();
        return;
    }
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>'; }
    // Wait for any in-flight page load to finish so the new search isn't dropped
    while (_ghanaLoading) {
        await new Promise(resolve => setTimeout(resolve, 150));
    }
    _ghanaSelected.clear();
    updateGhanaSelectCount();
    _ghanaSearchQuery = query;
    currentGhanaPage = 1;
    try {
        await loadGhanaMusicPage(1);
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Search archive'; }
    }
}

function updateGhanaSelectCount() {
    const countEl = document.getElementById('ghana-selected-count');
    const btn = document.getElementById('ghana-download-selected-btn');
    const count = _ghanaSelected.size;
    if (countEl) countEl.textContent = count;
    if (btn) btn.disabled = count === 0;
}

async function downloadGhanaSong(pageUrl, mp3Url, title, artist, thumbnail, fallbackUrl, btnEl) {
    if (!mp3Url) return;
    if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ Queuing...'; }

    try {
        const res = await fetch('/api/ghana-music/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mp3_url: mp3Url, fallback_url: fallbackUrl || '', title, artist, thumbnail, quality: '320', dl_type: 'audio' })
        });
        const data = await res.json();
        if (data.error) {
            showToast(data.error, 'error');
            if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download'; }
        } else {
            showToast('Direct MP3 queued. Use Save MP3 when it finishes.', 'success');
            startGhanaTask(pageUrl, data.task_id, btnEl);
            loadHistoryIds();
        }
    } catch {
        showToast('Network error — is the server running?', 'error');
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = '⬇️ Download'; }
    }
}

async function fetchGhanaMp3(pageUrl, title, artist, thumbnail, btnEl) {
    if (!pageUrl) return;
    if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ Fetching...'; }

    try {
        const res = await fetch('/api/ghana-music/detail', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: pageUrl })
        });
        const data = await res.json();
        if (data.error || data.fetch_error || !data.mp3_url) {
            showToast('No direct MP3 link is available right now. Try the source page.', 'error');
            if (btnEl) { btnEl.disabled = false; btnEl.textContent = '🔍 Find MP3'; }
            return;
        }
        // Update the song in _ghanaSongs so future renders show the Download button
        const song = _ghanaSongs.find(s => s.page_url === pageUrl);
        if (song) {
            song.mp3_url = data.mp3_url;
            song.mp3_url_fallback = data.mp3_url_fallback || song.mp3_url_fallback || '';
        }
        // Re-render with the new MP3
        renderGhanaMusic(_ghanaSongs);
        // Auto-download
        downloadGhanaSong(pageUrl, data.mp3_url, data.title || title, data.artist || artist, data.thumbnail || thumbnail, data.mp3_url_fallback || '', null);
        showToast('MP3 found! Queuing download...', 'success');
    } catch (e) {
        showToast('Failed to fetch MP3 link', 'error');
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = '🔍 Find MP3'; }
    }
}

// ─── Batch MP3 fetcher (for selected songs without MP3s) ────────────────────
async function _batchFetchMp3s(songsToFetch, maxConc = 4) {
    const out = [];
    let i = 0;
    async function worker() {
        while (i < songsToFetch.length) {
            const song = songsToFetch[i++];
            try {
                const res = await fetch('/api/ghana-music/detail', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url: song.page_url })
                });
                const data = await res.json();
                if (data.mp3_url) {
                    song.mp3_url = data.mp3_url;
                    song.mp3_url_fallback = data.mp3_url_fallback || song.mp3_url_fallback || '';
                    song.title = data.title || song.title;
                    song.artist = data.artist || song.artist;
                    song.thumbnail = data.thumbnail || song.thumbnail;
                    out.push(song);
                }
            } catch { /* ignore individual failures */ }
        }
    }
    const workers = Array.from({ length: maxConc }, () => worker());
    await Promise.all(workers);
    return out;
}

async function downloadSelectedGhana() {
    if (_ghanaSelected.size === 0) return;

    const songsWithMp3 = [];
    const songsMissingMp3 = [];
    for (const pageUrl of _ghanaSelected) {
        const song = _ghanaSongs.find(s => s.page_url === pageUrl);
        if (song) {
            if (song.mp3_url) songsWithMp3.push(song);
            else songsMissingMp3.push(song);
        }
    }

    const btn = document.getElementById('ghana-download-selected-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Starting...'; }

    // If some selected songs are missing MP3 links, batch-fetch them first
    if (songsMissingMp3.length > 0) {
        showToast(`Fetching MP3 links for ${songsMissingMp3.length} song${songsMissingMp3.length !== 1 ? 's' : ''}...`, 'info');
        const fetched = await _batchFetchMp3s(songsMissingMp3, 4);
        songsWithMp3.push(...fetched);
        renderGhanaMusic(_ghanaSongs); // update UI with new MP3s
    }

    let okCount = 0;
    for (const song of songsWithMp3) {
        try {
            const res = await fetch('/api/ghana-music/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mp3_url: song.mp3_url, fallback_url: song.mp3_url_fallback || '', title: song.title, artist: song.artist || '', thumbnail: song.thumbnail, quality: '320', dl_type: 'audio' })
            });
            const data = await res.json();
            if (!data.error) {
                okCount++;
                startGhanaTask(song.page_url, data.task_id, null);
            }
        } catch { /* ignore individual failures in batch */ }
    }

    if (okCount === 0) {
        showToast('No direct MP3 links were available for these songs.', 'error');
        if (btn) {
            btn.disabled = _ghanaSelected.size === 0;
            btn.innerHTML = `⬇️ Download Selected (<span id="ghana-selected-count">${_ghanaSelected.size}</span>)`;
        }
        return;
    }

    const skipped = songsMissingMp3.filter(song => !song.mp3_url).length;
    showToast(`Queued ${okCount} direct MP3${okCount === 1 ? '' : 's'}${skipped ? `; ${skipped} unavailable` : ''}.`, 'success');
    _ghanaSelected.clear();
    updateGhanaSelectCount();
    renderGhanaMusic(_ghanaSongs);
    loadHistoryIds();

    if (btn) {
        btn.disabled = _ghanaSelected.size === 0;
        btn.innerHTML = `⬇️ Download Selected (<span id="ghana-selected-count">${_ghanaSelected.size}</span>)`;
    }
}

// ─── Utilities ───────────────────────────────────────────────────────────
function escapeHtml(str) {
    if (str === undefined || str === null) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function formatNumber(n) {
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
    if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K';
    return n.toString();
}

function formatDate(iso) {
    if (!iso) return '';
    try {
        const d = new Date(iso);
        return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
    } catch {
        return iso;
    }
}


// ─── Expired-file check for Save / ZIP links ─────────────────────────────
// Files are deleted from the server after you save them, after a while if
// nobody saves them, and whenever the server restarts. Check first so the
// user gets a clear message instead of a broken download.
document.addEventListener('click', async (event) => {
    const link = event.target.closest('a[href^="/api/download-"]:not([data-checked])');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const href = link.getAttribute('href');
    try {
        const res = await fetch('/api/file-available?link=' + encodeURIComponent(href));
        const data = await res.json();
        if (!data.available) {
            showToast('This file has expired and was deleted from the server. Please download it again.', 'error');
            link.remove();
            return;
        }
    } catch (e) {
        // If the check itself fails, just try the download.
    }
    const a = document.createElement('a');
    a.href = href;
    a.dataset.checked = '1';
    if (link.hasAttribute('download')) a.setAttribute('download', link.getAttribute('download'));
    document.body.appendChild(a);
    a.click();
    a.remove();
});
