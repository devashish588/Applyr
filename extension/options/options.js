"use strict";

const $ = (id) => document.getElementById(id);
const DEFAULT_BACKEND = "http://localhost:5000";

function status(text, cls) {
  $("backendStatus").textContent = text;
  $("backendStatus").className = "small " + (cls || "");
}

function originPattern(url) {
  const u = new URL(url);
  return u.protocol + "//" + u.hostname + "/*";
}

chrome.storage.sync.get({ backendUrl: DEFAULT_BACKEND }, ({ backendUrl }) => {
  $("backend").value = backendUrl;
});

$("save").addEventListener("click", async () => {
  let url = $("backend").value.trim().replace(/\/+$/, "") || DEFAULT_BACKEND;
  try {
    const u = new URL(url);
    if (!/^https?:$/.test(u.protocol)) throw new Error();
  } catch (e) {
    status("That isn't a web address.", "error");
    return;
  }
  // localhost is granted at install; any other backend needs the user's OK.
  const host = new URL(url).hostname;
  if (host !== "localhost" && host !== "127.0.0.1") {
    const granted = await chrome.permissions.request({ origins: [originPattern(url)] });
    if (!granted) {
      status("Chrome didn't allow access to " + host + ", so the extension can't read your profile there.", "error");
      return;
    }
  }
  await chrome.storage.sync.set({ backendUrl: url });
  await chrome.runtime.sendMessage({ type: "clearCache" });
  status("Testing…");
  chrome.runtime.sendMessage({ type: "status", refresh: true }, (s) => {
    if (s && s.ok) {
      status("Connected. " + (s.name ? "Profile: " + s.name + ". " : "Your profile is empty. ") + (s.resume ? "Resume: " + s.resume + "." : "No resume uploaded."), "ok");
    } else {
      status((s && s.error) || "Couldn't connect.", "error");
    }
  });
});

function renderAnswers(answers) {
  const keys = Object.keys(answers).sort((a, b) => String(answers[b].updatedAt).localeCompare(String(answers[a].updatedAt)));
  const tbody = document.querySelector("#answers tbody");
  tbody.textContent = "";
  keys.forEach((k) => {
    const a = answers[k];
    const tr = document.createElement("tr");
    const cells = [a.question, a.value, a.host || ""];
    cells.forEach((text, i) => {
      const td = document.createElement("td");
      td.textContent = text;
      if (i === 1) td.className = "value";
      tr.appendChild(td);
    });
    const td = document.createElement("td");
    const btn = document.createElement("button");
    btn.textContent = "Delete";
    btn.addEventListener("click", () => {
      chrome.storage.local.get({ answers: {} }, ({ answers: cur }) => {
        delete cur[k];
        chrome.storage.local.set({ answers: cur }, () => renderAnswers(cur));
      });
    });
    td.appendChild(btn);
    tr.appendChild(td);
    tbody.appendChild(tr);
  });
  $("answers").hidden = keys.length === 0;
  $("clearAll").hidden = keys.length === 0;
  $("empty").hidden = keys.length > 0;
}

chrome.storage.local.get({ answers: {} }, ({ answers }) => renderAnswers(answers));

$("clearAll").addEventListener("click", () => {
  if (!confirm("Delete all saved answers? This can't be undone.")) return;
  chrome.storage.local.set({ answers: {} }, () => renderAnswers({}));
});
