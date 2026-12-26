//! ytvid-api — public API gateway for YT Studio (Rust).
//!
//! Sits on loopback behind the Flask app (which proxies `/api/v1/*` here).
//! It is the only component that authenticates public API keys:
//!   * reads `api_keys.json` (SHA-256 hashes only, written by the Admin panel),
//!   * enforces per-key per-minute / per-day limits and `max_urls`,
//!   * counts usage into `api_usage.json` (shown in Admin → API),
//!   * forwards allowed operations to Flask's loopback-only
//!     `/api/_internal/v1/*` endpoints with the shared `X-Internal-Token`.
//!
//! Environment:
//!   API_BIND            listen address (default 127.0.0.1:8090)
//!   YT_DATA_DIR         directory holding api_keys.json / api_usage.json
//!   FLASK_UPSTREAM      Flask base URL (default http://127.0.0.1:5000)
//!   API_INTERNAL_TOKEN  shared secret with Flask (must match; empty = disabled)
//!   PUBLIC_API_URL      public base URL used in /v1/me (optional)

use std::collections::{HashMap, VecDeque};
use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant, SystemTime};

use axum::body::{Body, Bytes};
use axum::extract::{Path, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::Response;
use axum::routing::{get, post};
use axum::Router;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const SERVICE: &str = "ytvid-api";
const VERSION: &str = env!("CARGO_PKG_VERSION");
const DEFAULT_PER_MIN: u64 = 30;
const DEFAULT_PER_DAY: u64 = 500;
const DEFAULT_MAX_URLS: u64 = 5;
const MAX_TOTAL_URLS: u64 = 25;

#[derive(Clone)]
struct Cfg {
    bind: String,
    keys_file: PathBuf,
    usage_file: PathBuf,
    flask_upstream: String,
    internal_token: String,
    public_url: String,
}

impl Cfg {
    fn from_env() -> Self {
        let data_dir = std::env::var("YT_DATA_DIR").unwrap_or_else(|_| "data".to_string());
        let data_dir = PathBuf::from(data_dir);
        Cfg {
            bind: std::env::var("API_BIND").unwrap_or_else(|_| "127.0.0.1:8090".to_string()),
            keys_file: std::env::var("API_KEYS_FILE")
                .map(PathBuf::from)
                .unwrap_or_else(|_| data_dir.join("api_keys.json")),
            usage_file: std::env::var("API_USAGE_FILE")
                .map(PathBuf::from)
                .unwrap_or_else(|_| data_dir.join("api_usage.json")),
            flask_upstream: std::env::var("FLASK_UPSTREAM")
                .unwrap_or_else(|_| "http://127.0.0.1:5000".to_string())
                .trim_end_matches('/')
                .to_string(),
            internal_token: std::env::var("API_INTERNAL_TOKEN").unwrap_or_default(),
            public_url: std::env::var("PUBLIC_API_URL")
                .unwrap_or_else(|_| "https://ytb.runhost.bond".to_string())
                .trim_end_matches('/')
                .to_string(),
        }
    }
}

#[derive(Clone, Debug)]
struct KeyRec {
    id: String,
    name: String,
    prefix: String,
    hash: String,
    per_min: u64,
    per_day: u64,
    max_urls: u64,
}

#[derive(Default)]
struct KeyCache {
    mtime: Option<SystemTime>,
    keys: Vec<KeyRec>,
}

#[derive(Clone, Serialize, Deserialize, Default)]
struct UsageEntry {
    #[serde(default)]
    day_epoch: i64,
    #[serde(default)]
    day_count: u64,
    #[serde(default)]
    total: u64,
    #[serde(default)]
    last_used_at: i64,
}

struct RateInfo {
    limit_min: u64,
    remaining_min: u64,
    limit_day: u64,
    remaining_day: u64,
    reset_day: i64,
}

struct AppState {
    cfg: Cfg,
    client: reqwest::Client,
    keys: RwLock<KeyCache>,
    usage: Mutex<HashMap<String, UsageEntry>>,
    minute_hits: Mutex<HashMap<String, VecDeque<Instant>>>,
}

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn today_epoch() -> i64 {
    unix_now() / 86_400
}

fn ct_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn sha256_hex(input: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(input);
    hex::encode(hasher.finalize())
}

// ─── Storage ────────────────────────────────────────────────────────────────
impl AppState {
    fn new(cfg: Cfg) -> Arc<Self> {
        let usage = load_usage(&cfg.usage_file);
        let state = Arc::new(AppState {
            cfg,
            client: reqwest::Client::builder()
                .timeout(Duration::from_secs(45))
                .build()
                .unwrap_or_else(|_| reqwest::Client::new()),
            keys: RwLock::new(KeyCache::default()),
            usage: Mutex::new(usage),
            minute_hits: Mutex::new(HashMap::new()),
        });
        state.reload_keys_if_needed(true);
        state
    }

    fn reload_keys_if_needed(&self, force: bool) -> Vec<KeyRec> {
        let mtime = fs::metadata(&self.cfg.keys_file)
            .and_then(|m| m.modified())
            .ok();
        {
            let cache = self.keys.read().unwrap_or_else(|e| e.into_inner());
            if !force && cache.mtime == mtime {
                return cache.keys.clone();
            }
        }
        let keys = parse_keys_file(&self.cfg.keys_file);
        let mut cache = self.keys.write().unwrap_or_else(|e| e.into_inner());
        cache.mtime = mtime;
        cache.keys = keys.clone();
        keys
    }

    fn find_key(&self, raw: &str) -> Option<KeyRec> {
        if raw.trim().is_empty() {
            return None;
        }
        let digest = sha256_hex(raw.trim().as_bytes());
        let keys = self.reload_keys_if_needed(false);
        let mut found: Option<KeyRec> = None;
        for rec in keys.iter() {
            // Check every active key (no early exit) so timing doesn't leak.
            if ct_eq(rec.hash.as_bytes(), digest.as_bytes()) && found.is_none() {
                found = Some(rec.clone());
            }
        }
        found
    }

    fn persist_usage(&self, usage: &HashMap<String, UsageEntry>) {
        if let Err(e) = write_usage(&self.cfg.usage_file, usage) {
            eprintln!("[{SERVICE}] could not persist usage: {e}");
        }
    }
}

fn parse_keys_file(path: &PathBuf) -> Vec<KeyRec> {
    let raw = match fs::read_to_string(path) {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    let data: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("[{SERVICE}] api_keys.json is not valid JSON: {e}");
            return Vec::new();
        }
    };
    let mut out = Vec::new();
    if let Some(arr) = data.get("keys").and_then(|k| k.as_array()) {
        for k in arr {
            let id = k.get("id").and_then(|v| v.as_str()).unwrap_or("");
            let hash = k.get("hash").and_then(|v| v.as_str()).unwrap_or("");
            if id.is_empty() || hash.is_empty() {
                continue;
            }
            let revoked = k
                .get("revoked_at")
                .map(|v| !v.is_null() && v.as_str().map(|s| !s.is_empty()).unwrap_or(true))
                .unwrap_or(false);
            if revoked {
                continue;
            }
            let num = |name: &str, default: u64| -> u64 {
                k.get(name).and_then(|v| v.as_u64()).unwrap_or(default).max(1)
            };
            out.push(KeyRec {
                id: id.to_string(),
                name: k.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                prefix: k.get("prefix").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                hash: hash.to_ascii_lowercase(),
                per_min: num("rate_limit_per_min", DEFAULT_PER_MIN),
                per_day: num("rate_limit_per_day", DEFAULT_PER_DAY),
                max_urls: num("max_urls", DEFAULT_MAX_URLS).min(MAX_TOTAL_URLS),
            });
        }
    }
    out
}

fn load_usage(path: &PathBuf) -> HashMap<String, UsageEntry> {
    let mut out = HashMap::new();
    let raw = match fs::read_to_string(path) {
        Ok(s) => s,
        Err(_) => return out,
    };
    let data: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(_) => return out,
    };
    if let Some(map) = data.get("keys").and_then(|k| k.as_object()) {
        for (id, entry) in map {
            if let Ok(parsed) = serde_json::from_value::<UsageEntry>(entry.clone()) {
                out.insert(id.clone(), parsed);
            }
        }
    }
    out
}

fn write_usage(path: &PathBuf, usage: &HashMap<String, UsageEntry>) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)?;
        }
    }
    let body = serde_json::to_string_pretty(&json!({ "keys": usage }))
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e))?;
    let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
    fs::write(&tmp, body)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, path)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
    }
    Ok(())
}

// ─── Responses ──────────────────────────────────────────────────────────────
fn json_resp(status: StatusCode, value: &Value) -> Response {
    let body = serde_json::to_vec(value).unwrap_or_else(|_| b"{}".to_vec());
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, "application/json; charset=utf-8")
        .header(header::CACHE_CONTROL, "no-store")
        .body(Body::from(body))
        .unwrap_or_else(|_| Response::new(Body::empty()))
}

fn err_resp(status: StatusCode, message: &str) -> Response {
    json_resp(status, &json!({ "error": message }))
}

fn with_rate_headers(mut resp: Response, info: &RateInfo) -> Response {
    let h = resp.headers_mut();
    if let Ok(v) = header::HeaderValue::from_str(&info.limit_min.to_string()) {
        h.insert("X-RateLimit-Limit-Minute", v);
    }
    if let Ok(v) = header::HeaderValue::from_str(&info.remaining_min.to_string()) {
        h.insert("X-RateLimit-Remaining-Minute", v);
    }
    if let Ok(v) = header::HeaderValue::from_str(&info.limit_day.to_string()) {
        h.insert("X-RateLimit-Limit-Day", v);
    }
    if let Ok(v) = header::HeaderValue::from_str(&info.remaining_day.to_string()) {
        h.insert("X-RateLimit-Remaining-Day", v);
    }
    resp
}

// ─── Auth + rate limiting ───────────────────────────────────────────────────
struct Authed {
    key: KeyRec,
    rate: RateInfo,
}

fn extract_raw_key(headers: &HeaderMap) -> Option<String> {
    if let Some(auth) = headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()) {
        let trimmed = auth.trim();
        if trimmed.len() > 7 && trimmed[..7].eq_ignore_ascii_case("bearer ") {
            let token = trimmed[7..].trim();
            if !token.is_empty() {
                return Some(token.to_string());
            }
        }
    }
    if let Some(key) = headers.get("x-api-key").and_then(|v| v.to_str().ok()) {
        let key = key.trim();
        if !key.is_empty() {
            return Some(key.to_string());
        }
    }
    None
}

fn authenticate(state: &AppState, headers: &HeaderMap) -> Result<Authed, Response> {
    let raw = match extract_raw_key(headers) {
        Some(k) => k,
        None => {
            return Err(json_resp(
                StatusCode::UNAUTHORIZED,
                &json!({
                    "error": "API key required. Send it as 'Authorization: Bearer yts_live_…' or 'X-API-Key: yts_live_…'.",
                    "code": "missing_api_key"
                }),
            ))
        }
    };
    let key = match state.find_key(&raw) {
        Some(k) => k,
        None => {
            return Err(json_resp(
                StatusCode::UNAUTHORIZED,
                &json!({ "error": "Invalid or revoked API key.", "code": "invalid_api_key" }),
            ))
        }
    };

    let now = Instant::now();
    let window = Duration::from_secs(60);
    let mut minute_hits = state.minute_hits.lock().unwrap_or_else(|e| e.into_inner());
    let hits = minute_hits.entry(key.id.clone()).or_default();
    while let Some(front) = hits.front() {
        if now.duration_since(*front) >= window {
            hits.pop_front();
        } else {
            break;
        }
    }
    let per_min = key.per_min;
    if hits.len() as u64 >= per_min {
        let retry_after = hits
            .front()
            .map(|t| window.saturating_sub(now.duration_since(*t)).as_secs().max(1))
            .unwrap_or(1);
        drop(minute_hits);
        let mut resp = json_resp(
            StatusCode::TOO_MANY_REQUESTS,
            &json!({
                "error": format!("Rate limit reached: {per_min} requests per minute for this key."),
                "code": "rate_limit_minute"
            }),
        );
        if let Ok(v) = header::HeaderValue::from_str(&(retry_after + 1).to_string()) {
            resp.headers_mut().insert(header::RETRY_AFTER, v);
        }
        return Err(resp);
    }

    let today = today_epoch();
    let mut usage = state.usage.lock().unwrap_or_else(|e| e.into_inner());
    let entry = usage.entry(key.id.clone()).or_default();
    if entry.day_epoch != today {
        entry.day_epoch = today;
        entry.day_count = 0;
    }
    let per_day = key.per_day;
    if entry.day_count >= per_day {
        let remaining_min = per_min.saturating_sub(hits.len() as u64);
        let limit_min = per_min;
        let limit_day = per_day;
        let day_count = entry.day_count;
        drop(usage);
        drop(minute_hits);
        let mut resp = json_resp(
            StatusCode::TOO_MANY_REQUESTS,
            &json!({
                "error": format!("Daily limit reached: {limit_day} requests per day for this key. Resets at 00:00 UTC."),
                "code": "rate_limit_day"
            }),
        );
        if let Ok(v) = header::HeaderValue::from_str(&((today + 1) * 86_400 - unix_now()).max(1).to_string()) {
            resp.headers_mut().insert(header::RETRY_AFTER, v);
        }
        let info = RateInfo {
            limit_min,
            remaining_min,
            limit_day,
            remaining_day: limit_day.saturating_sub(day_count),
            reset_day: (today + 1) * 86_400,
        };
        return Err(with_rate_headers(resp, &info));
    }

    // Record the request.
    hits.push_back(now);
    let remaining_min = per_min.saturating_sub(hits.len() as u64);
    let day_count = entry.day_count + 1;
    entry.day_count = day_count;
    entry.total = entry.total.saturating_add(1);
    entry.last_used_at = unix_now();
    let remaining_day = per_day.saturating_sub(entry.day_count);
    state.persist_usage(&usage);
    drop(usage);
    drop(minute_hits);

    Ok(Authed {
        key,
        rate: RateInfo {
            limit_min: per_min,
            remaining_min,
            limit_day: per_day,
            remaining_day,
            reset_day: (today + 1) * 86_400,
        },
    })
}

fn rate_resp(auth: &Authed, resp: Response) -> Response {
    with_rate_headers(resp, &auth.rate)
}

// ─── Forwarding to Flask's loopback internal API ────────────────────────────
async fn forward(
    state: &AppState,
    key_id: &str,
    method: reqwest::Method,
    path: &str,
    body: Option<&Value>,
) -> Result<(StatusCode, Value), String> {
    if state.cfg.internal_token.is_empty() {
        return Err("Public API is not configured on the server.".to_string());
    }
    let url = format!("{}/api/_internal/v1/{}", state.cfg.flask_upstream, path);
    let mut req = state
        .client
        .request(method, &url)
        .header("X-Internal-Token", &state.cfg.internal_token)
        .header("X-Api-Key-Id", key_id)
        .header(header::ACCEPT, "application/json");
    if let Some(b) = body {
        req = req.json(b);
    }
    let resp = match req.send().await {
        Ok(r) => r,
        Err(e) => {
            eprintln!("[{SERVICE}] upstream error for {path}: {e}");
            return Err("Backend is unavailable. Try again shortly.".to_string());
        }
    };
    let status = resp.status();
    let text = resp.text().await.unwrap_or_default();
    let value: Value = serde_json::from_str(&text).unwrap_or_else(|_| {
        json!({ "error": if text.is_empty() { format!("Backend returned HTTP {}", status.as_u16()) } else { text.chars().take(200).collect() } })
    });
    Ok((status, value))
}

fn parse_json_body(bytes: &Bytes) -> Result<Value, Response> {
    if bytes.is_empty() {
        return Ok(json!({}));
    }
    match serde_json::from_slice::<Value>(bytes) {
        Ok(v) if v.is_object() => Ok(v),
        Ok(_) => Err(err_resp(StatusCode::BAD_REQUEST, "Request body must be a JSON object.")),
        Err(_) => Err(err_resp(StatusCode::BAD_REQUEST, "Request body must be valid JSON.")),
    }
}

fn map_forward_error(msg: String) -> (StatusCode, Value) {
    if msg.contains("not configured") {
        (StatusCode::SERVICE_UNAVAILABLE, json!({ "error": msg }))
    } else {
        (StatusCode::BAD_GATEWAY, json!({ "error": msg }))
    }
}

// ─── Handlers ───────────────────────────────────────────────────────────────
async fn health(State(state): State<Arc<AppState>>) -> Response {
    let keys = state.reload_keys_if_needed(false);
    json_resp(
        StatusCode::OK,
        &json!({
            "service": SERVICE,
            "status": "ok",
            "version": VERSION,
            "configured": !state.cfg.internal_token.is_empty(),
            "active_keys": keys.len()
        }),
    )
}

async fn v1_me(State(state): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    let (day_count, total, last_used_at) = {
        let usage = state.usage.lock().unwrap_or_else(|e| e.into_inner());
        let today = today_epoch();
        match usage.get(&auth.key.id) {
            Some(e) => {
                let today_count = if e.day_epoch == today { e.day_count } else { 0 };
                (
                    today_count,
                    e.total,
                    if e.last_used_at > 0 {
                        Some(e.last_used_at)
                    } else {
                        None
                    },
                )
            }
            None => (0, 0, None),
        }
    };
    let resp = json_resp(
        StatusCode::OK,
        &json!({
            "service": SERVICE,
            "version": VERSION,
            "key": {
                "id": auth.key.id,
                "name": auth.key.name,
                "prefix": auth.key.prefix
            },
            "limits": {
                "rate_limit_per_min": auth.key.per_min,
                "rate_limit_per_day": auth.key.per_day,
                "max_urls": auth.key.max_urls
            },
            "usage": {
                "today": day_count,
                "total": total,
                "last_used_at": last_used_at
            },
            "rate": {
                "remaining_minute": auth.rate.remaining_min,
                "remaining_day": auth.rate.remaining_day,
                "day_resets_at": auth.rate.reset_day
            },
            "base_url": format!("{}/api/v1", state.cfg.public_url),
            "endpoints": ["GET /v1/me", "GET /v1/stats", "POST /v1/download", "GET /v1/tasks/{id}", "POST /v1/search", "POST /v1/info"]
        }),
    );
    rate_resp(&auth, resp)
}

async fn v1_stats(State(state): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    match forward(&state, &auth.key.id, reqwest::Method::GET, "stats", None).await {
        Ok((status, value)) => rate_resp(
            &auth,
            json_resp(StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::OK), &value),
        ),
        Err(msg) => {
            let (status, value) = map_forward_error(msg);
            rate_resp(&auth, json_resp(status, &value))
        }
    }
}

async fn v1_task(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Path(task_id): Path<String>,
) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    let clean: String = task_id
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .take(40)
        .collect();
    if clean.is_empty() {
        return rate_resp(&auth, err_resp(StatusCode::BAD_REQUEST, "Invalid task id."));
    }
    let path = format!("tasks/{clean}");
    match forward(&state, &auth.key.id, reqwest::Method::GET, &path, None).await {
        Ok((status, value)) => rate_resp(
            &auth,
            json_resp(StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::OK), &value),
        ),
        Err(msg) => {
            let (status, value) = map_forward_error(msg);
            rate_resp(&auth, json_resp(status, &value))
        }
    }
}

async fn v1_search(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    let body = match parse_json_body(&body) {
        Ok(v) => v,
        Err(r) => return rate_resp(&auth, r),
    };
    let query = body.get("query").and_then(|v| v.as_str()).unwrap_or("").trim();
    if query.is_empty() {
        return rate_resp(&auth, err_resp(StatusCode::BAD_REQUEST, "query is required."));
    }
    let max_results = body
        .get("max_results")
        .and_then(|v| v.as_u64())
        .unwrap_or(10)
        .clamp(1, 20);
    let payload = json!({ "query": query.chars().take(160).collect::<String>(), "max_results": max_results });
    match forward(&state, &auth.key.id, reqwest::Method::POST, "search", Some(&payload)).await {
        Ok((status, value)) => rate_resp(
            &auth,
            json_resp(StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::OK), &value),
        ),
        Err(msg) => {
            let (status, value) = map_forward_error(msg);
            rate_resp(&auth, json_resp(status, &value))
        }
    }
}

async fn v1_info(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    let body = match parse_json_body(&body) {
        Ok(v) => v,
        Err(r) => return rate_resp(&auth, r),
    };
    let url = body.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
    if url.is_empty() {
        return rate_resp(&auth, err_resp(StatusCode::BAD_REQUEST, "url is required."));
    }
    let payload = json!({ "url": url.chars().take(2048).collect::<String>() });
    match forward(&state, &auth.key.id, reqwest::Method::POST, "info", Some(&payload)).await {
        Ok((status, value)) => rate_resp(
            &auth,
            json_resp(StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::OK), &value),
        ),
        Err(msg) => {
            let (status, value) = map_forward_error(msg);
            rate_resp(&auth, json_resp(status, &value))
        }
    }
}

async fn v1_download(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let auth = match authenticate(&state, &headers) {
        Ok(a) => a,
        Err(r) => return r,
    };
    let body = match parse_json_body(&body) {
        Ok(v) => v,
        Err(r) => return rate_resp(&auth, r),
    };

    // Accept either `url` (string) or `urls` (array of strings).
    let mut urls: Vec<String> = Vec::new();
    if let Some(u) = body.get("url").and_then(|v| v.as_str()) {
        let u = u.trim();
        if !u.is_empty() {
            urls.push(u.to_string());
        }
    }
    if let Some(arr) = body.get("urls").and_then(|v| v.as_array()) {
        for item in arr {
            if let Some(u) = item.as_str() {
                let u = u.trim();
                if !u.is_empty() && !urls.iter().any(|x| x == u) {
                    urls.push(u.to_string());
                }
            }
        }
    }
    if urls.is_empty() {
        return rate_resp(
            &auth,
            err_resp(
                StatusCode::BAD_REQUEST,
                "Provide 'url' (a YouTube link) or 'urls' (a list of YouTube links).",
            ),
        );
    }
    let max_urls = auth.key.max_urls.min(MAX_TOTAL_URLS) as usize;
    if urls.len() > max_urls {
        return rate_resp(
            &auth,
            err_resp(
                StatusCode::BAD_REQUEST,
                &format!(
                    "Too many URLs: this key allows at most {max_urls} per request (got {}).",
                    urls.len()
                ),
            ),
        );
    }

    // Build the option payload once (internal API validates every field).
    let mut opts = serde_json::Map::new();
    let fmt = body
        .get("format")
        .or_else(|| body.get("dl_type"))
        .and_then(|v| v.as_str())
        .unwrap_or("audio")
        .to_lowercase();
    if fmt != "audio" && fmt != "video" {
        return rate_resp(&auth, err_resp(StatusCode::BAD_REQUEST, "format must be 'audio' or 'video'."));
    }
    opts.insert("format".into(), json!(fmt));
    if let Some(q) = body.get("quality") {
        if let Some(s) = q.as_str() {
            opts.insert("quality".into(), json!(s));
        } else if let Some(n) = q.as_u64() {
            opts.insert("quality".into(), json!(n.to_string()));
        }
    }
    for field in ["trim_start", "trim_end"] {
        if let Some(v) = body.get(field) {
            if let Some(s) = v.as_str() {
                if !s.trim().is_empty() {
                    opts.insert(field.into(), json!(s.trim()));
                }
            }
        }
    }

    // Single URL: pass the backend response straight through.
    if urls.len() == 1 {
        let mut payload = opts.clone();
        payload.insert("url".into(), json!(urls[0]));
        match forward(
            &state,
            &auth.key.id,
            reqwest::Method::POST,
            "download",
            Some(&Value::Object(payload)),
        )
        .await
        {
            Ok((status, value)) => rate_resp(
                &auth,
                json_resp(StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::OK), &value),
            ),
            Err(msg) => {
                let (status, value) = map_forward_error(msg);
                rate_resp(&auth, json_resp(status, &value))
            }
        }
    } else {
        let mut tasks: Vec<Value> = Vec::new();
        let mut task_ids: Vec<String> = Vec::new();
        let mut errors: Vec<Value> = Vec::new();
        for url in urls.iter() {
            let mut payload = opts.clone();
            payload.insert("url".into(), json!(url));
            match forward(
                &state,
                &auth.key.id,
                reqwest::Method::POST,
                "download",
                Some(&Value::Object(payload)),
            )
            .await
            {
                Ok((status, value)) if status.is_success() => {
                    if let Some(arr) = value.get("tasks").and_then(|v| v.as_array()) {
                        tasks.extend(arr.iter().cloned());
                    }
                    if let Some(arr) = value.get("task_ids").and_then(|v| v.as_array()) {
                        for id in arr {
                            if let Some(s) = id.as_str() {
                                task_ids.push(s.to_string());
                            }
                        }
                    }
                }
                Ok((_, value)) => {
                    let msg = value
                        .get("error")
                        .and_then(|v| v.as_str())
                        .unwrap_or("Could not start the download.")
                        .to_string();
                    errors.push(json!({ "url": url, "error": msg }));
                }
                Err(msg) => {
                    errors.push(json!({ "url": url, "error": msg }));
                }
            }
        }
        let success = !tasks.is_empty();
        let status = if success {
            StatusCode::OK
        } else {
            StatusCode::BAD_GATEWAY
        };
        let mut out = json!({
            "success": success,
            "task_id": task_ids.first(),
            "task_ids": task_ids,
            "tasks": tasks,
            "errors": errors
        });
        if !success {
            let first = errors
                .first()
                .and_then(|e| e.get("error"))
                .and_then(|v| v.as_str())
                .unwrap_or("Could not start any download.");
            out["error"] = json!(first);
        }
        rate_resp(&auth, json_resp(status, &out))
    }
}

async fn fallback() -> Response {
    json_resp(
        StatusCode::NOT_FOUND,
        &json!({
            "error": "Unknown API endpoint. See Admin → API for the endpoint list.",
            "code": "not_found"
        }),
    )
}

#[tokio::main]
async fn main() {
    let cfg = Cfg::from_env();
    let bind = cfg.bind.clone();
    let state = AppState::new(cfg);

    let app = Router::new()
        .route("/health", get(health))
        .route("/v1/me", get(v1_me))
        .route("/v1/stats", get(v1_stats))
        .route("/v1/download", post(v1_download))
        .route("/v1/tasks/{id}", get(v1_task))
        .route("/v1/search", post(v1_search))
        .route("/v1/info", post(v1_info))
        .fallback(fallback)
        .with_state(state.clone());

    let listener = match tokio::net::TcpListener::bind(&bind).await {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[{SERVICE}] failed to bind {bind}: {e}");
            std::process::exit(1);
        }
    };
    println!(
        "[{SERVICE}] v{VERSION} listening on http://{bind} (upstream {}, token {})",
        state.cfg.flask_upstream,
        if state.cfg.internal_token.is_empty() { "MISSING" } else { "configured" }
    );

    let shutdown = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    if let Err(e) = axum::serve(listener, app).with_graceful_shutdown(shutdown).await {
        eprintln!("[{SERVICE}] server error: {e}");
        std::process::exit(1);
    }
}
