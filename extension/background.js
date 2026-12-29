/*
 * Applyr Autofill: service worker. Fetches your profile and resume from the
 * Applyr backend, injects the fill script into the active tab, and reports
 * what was filled. Triggered by the popup button or the Alt+Shift+F shortcut.
 */
importScripts("lib/match.js");

const DEFAULT_BACKEND = "http://localhost:5000";
const MAX_RESUME_BYTES = 10 * 1024 * 1024;
let cache = null; // { backend, at, data }

async function getBackend() {
  const { backendUrl } = await chrome.storage.sync.get({ backendUrl: DEFAULT_BACKEND });
  return String(backendUrl || DEFAULT_BACKEND).replace(/\/+$/, "");
}

class BackendError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

async function getJson(backend, path) {
  let resp;
  try {
    resp = await fetch(backend + path, { credentials: "include", headers: { Accept: "application/json" } });
  } catch (e) {
    throw new BackendError("unreachable", "Can't reach Applyr at " + backend + ". Start the backend, or change its address in the extension's options.");
  }
  if (resp.status === 401) throw new BackendError("signed_out", "Sign in to Applyr in this browser first, then try again.");
  if (resp.status === 404) return null;
  if (!resp.ok) return null;
  try {
    return await resp.json();
  } catch (e) {
    return null;
  }
}

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

async function getResumeFile(backend, resumeMeta) {
  if (!resumeMeta || !resumeMeta.id) return null;
  try {
    const resp = await fetch(backend + "/api/resume/file/" + encodeURIComponent(resumeMeta.id), { credentials: "include" });
    if (!resp.ok) return null;
    const buf = await resp.arrayBuffer();
    if (!buf.byteLength || buf.byteLength > MAX_RESUME_BYTES) return null;
    const filename = resumeMeta.filename || "resume.pdf";
    const mime = resp.headers.get("Content-Type") || (filename.toLowerCase().endsWith(".docx") ? "application/vnd.openxmlformats-officedocument.wordprocessingml.document" : "application/pdf");
    return { filename, mime: mime.split(";")[0], base64: toBase64(buf) };
  } catch (e) {
    return null;
  }
}

async function loadFillData(force) {
  const backend = await getBackend();
  if (!force && cache && cache.backend === backend && Date.now() - cache.at < 5 * 60 * 1000) return cache.data;
  const [profileResp, parsedResp, resumeResp] = await Promise.all([
    getJson(backend, "/api/profile"),
    getJson(backend, "/api/resume/parsed"),
    getJson(backend, "/api/resume"),
  ]);
  const profile = profileResp && profileResp.profile;
  const parsed = parsedResp && parsedResp.parse_status === "success" ? parsedResp.parsed_json : null;
  const values = self.ApplyrMatch.buildFillValues(profile, parsed);
  const resume = await getResumeFile(backend, resumeResp && resumeResp.resume);
  const data = { values, resume, backend };
  cache = { backend, at: Date.now(), data };
  return data;
}

async function inject(tabId, options) {
  try {
    return await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, ...options });
  } catch (e) {
    // A frame we may not touch can fail the whole call; fall back to the page itself.
    return await chrome.scripting.executeScript({ target: { tabId }, ...options });
  }
}

async function fillTab(tab) {
  if (!tab || !tab.id || !/^https?:/.test(tab.url || "")) {
    return { ok: false, error: "Open a job application page first." };
  }
  let data;
  let warning = null;
  try {
    data = await loadFillData(false);
  } catch (e) {
    if (!(e instanceof BackendError)) throw e;
    // Without the backend we can still reuse answers saved in the extension.
    data = { values: {}, resume: null };
    warning = e.message;
  }
  try {
    await inject(tab.id, { files: ["lib/match.js", "content/autofill.js"] });
    const results = await inject(tab.id, {
      func: (d) => (window.__applyrAutofill ? window.__applyrAutofill.fill(d) : null),
      args: [data],
    });
    const summary = { filled: [], needsYou: [], resumeAttached: false, fields: 0, frames: 0 };
    for (const r of results || []) {
      const v = r && r.result;
      if (!v) continue;
      summary.frames++;
      summary.fields += v.fields;
      summary.filled.push(...v.filled);
      summary.needsYou.push(...v.needsYou);
      summary.resumeAttached = summary.resumeAttached || v.resumeAttached;
    }
    summary.hadResume = !!data.resume;
    summary.hadProfile = Object.keys(data.values || {}).length > 0;
    await setBadge(tab.id, summary.filled.length);
    return { ok: true, summary, warning };
  } catch (e) {
    return { ok: false, error: "This page can't be filled: " + (e && e.message ? e.message : e) };
  }
}

async function setBadge(tabId, count) {
  try {
    await chrome.action.setBadgeBackgroundColor({ tabId, color: "#16a34a" });
    await chrome.action.setBadgeText({ tabId, text: count ? String(count) : "" });
  } catch (e) {
    /* badge is cosmetic */
  }
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (msg.type === "fill") {
    activeTab().then(fillTab).then(sendResponse, (e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "status") {
    getBackend()
      .then(async (backend) => {
        try {
          const data = await loadFillData(!!msg.refresh);
          sendResponse({ ok: true, backend, hasProfile: Object.keys(data.values).length > 0, name: data.values.full_name || null, resume: data.resume ? data.resume.filename : null });
        } catch (e) {
          sendResponse({ ok: false, backend, error: e.message || String(e) });
        }
      });
    return true;
  }
  if (msg.type === "clearCache") {
    cache = null;
    sendResponse({ ok: true });
    return false;
  }
  return false;
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command === "fill-form") await fillTab(await activeTab());
});
