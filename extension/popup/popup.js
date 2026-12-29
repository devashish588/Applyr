"use strict";

const $ = (id) => document.getElementById(id);

function show(id, on) {
  $(id).hidden = !on;
}

function plural(n, word) {
  return n + " " + word + (n === 1 ? "" : "s");
}

chrome.runtime.sendMessage({ type: "status" }, (s) => {
  if (!s) return;
  if (s.ok) {
    const who = s.name ? "Profile: " + s.name : s.hasProfile ? "Profile loaded" : "Connected, but your Applyr profile is empty";
    $("status").textContent = who + (s.resume ? " · resume: " + s.resume : " · no resume uploaded");
  } else {
    $("status").textContent = s.error + " Saved answers still work.";
  }
});

$("options").addEventListener("click", (e) => {
  e.preventDefault();
  chrome.runtime.openOptionsPage();
});

$("fill").addEventListener("click", () => {
  $("fill").disabled = true;
  $("fill").textContent = "Filling…";
  show("error", false);
  chrome.runtime.sendMessage({ type: "fill" }, (r) => {
    $("fill").disabled = false;
    $("fill").textContent = "Fill again";
    if (!r || !r.ok) {
      $("error").textContent = (r && r.error) || "Something went wrong.";
      show("error", true);
      return;
    }
    const s = r.summary;
    const parts = [];
    parts.push(s.filled.length ? "Filled " + plural(s.filled.length, "field") + "." : "Nothing new to fill.");
    if (s.resumeAttached) parts.push("Resume attached.");
    else if (s.hadResume) parts.push("No resume upload box found (or it is a custom widget).");
    if (!s.fields) parts.push("No form fields found on this page.");
    $("summary").textContent = parts.join(" ");
    const list = $("needsList");
    list.textContent = "";
    [...new Set(s.needsYou)].slice(0, 12).forEach((q) => {
      const li = document.createElement("li");
      li.textContent = q.length > 90 ? q.slice(0, 87) + "…" : q;
      list.appendChild(li);
    });
    show("needs", s.needsYou.length > 0);
    show("result", true);
    if (r.warning) {
      $("error").textContent = r.warning;
      show("error", true);
    }
  });
});
