/*
 * Applyr Autofill: content script, injected on demand into the tab (and its
 * frames) when the user asks to fill. It fills what it knows, attaches the
 * resume, outlines what it touched, and remembers new answers the user types.
 * It never submits a form or clicks any button.
 */
(function () {
  "use strict";
  if (window.__applyrAutofill) return;

  const M = self.ApplyrMatch;
  const COLORS = { profile: "#16a34a", learned: "#2563eb", check: "#d97706", needs: "#dc2626" };
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "reset", "image", "password", "search", "range", "color"]);
  const watched = new WeakSet();
  const profileFilled = new WeakSet();

  // ── Reading the page ─────────────────────────────────────────────────────

  function textOf(node) {
    if (!node) return "";
    const clone = node.cloneNode(true);
    clone.querySelectorAll("input, select, textarea, option, script, style, button").forEach((n) => n.remove());
    return (clone.textContent || "").replace(/\s+/g, " ").trim();
  }

  function byIds(ids) {
    return String(ids || "")
      .split(/\s+/)
      .map((id) => id && document.getElementById(id))
      .filter(Boolean)
      .map(textOf)
      .join(" ")
      .trim();
  }

  // Text just before the field: ATS pages often put the question in a sibling
  // div rather than a <label>.
  function nearbyText(el) {
    let node = el;
    for (let depth = 0; depth < 4 && node && node !== document.body; depth++) {
      let sib = node.previousElementSibling;
      for (let hops = 0; sib && hops < 3; hops++, sib = sib.previousElementSibling) {
        if (sib.matches("input, select, textarea")) break;
        const t = textOf(sib);
        if (t && t.length <= 250) return t;
      }
      node = node.parentElement;
    }
    return "";
  }

  function labelFor(el) {
    const parts = [];
    if (el.labels && el.labels.length) parts.push(Array.from(el.labels).map(textOf).join(" "));
    if (!parts.join("").trim()) parts.push(byIds(el.getAttribute("aria-labelledby")));
    if (!parts.join("").trim()) parts.push(el.getAttribute("aria-label") || "");
    if (!parts.join("").trim()) parts.push(nearbyText(el));
    return parts.join(" ").replace(/\s+/g, " ").trim();
  }

  function groupLabel(radio) {
    const fs = radio.closest("fieldset");
    if (fs) {
      const legend = fs.querySelector("legend");
      if (legend && textOf(legend)) return textOf(legend);
    }
    const group = radio.closest('[role="radiogroup"], [role="group"]');
    if (group) {
      const t = byIds(group.getAttribute("aria-labelledby")) || group.getAttribute("aria-label");
      if (t) return t.trim();
    }
    // Walk up until the container holds the whole group, then read the text before it.
    let node = radio.parentElement;
    const name = radio.name;
    for (let depth = 0; depth < 5 && node && node !== document.body; depth++) {
      const all = name ? node.querySelectorAll('input[type="radio"][name="' + CSS.escape(name) + '"]') : [radio];
      const sameCount = name ? document.querySelectorAll('input[type="radio"][name="' + CSS.escape(name) + '"]').length : 1;
      if (all.length >= sameCount) {
        const t = nearbyText(node);
        if (t) return t;
      }
      node = node.parentElement;
    }
    return "";
  }

  function visible(el) {
    if (el.type === "file") return true; // styled uploaders hide the real input
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
  }

  function kindOf(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === "select") return "select";
    if (tag === "textarea") return "textarea";
    const type = (el.getAttribute("type") || "text").toLowerCase();
    if (el.getAttribute("role") === "combobox" || el.getAttribute("aria-autocomplete") === "list") return "combobox";
    if (["email", "tel", "url", "file", "radio", "checkbox"].includes(type)) return type;
    return "text";
  }

  function collect() {
    const fields = [];
    const radioGroups = new Map();
    document.querySelectorAll("input, select, textarea").forEach((el) => {
      const type = (el.getAttribute("type") || "").toLowerCase();
      if (SKIP_TYPES.has(type) || el.disabled || el.readOnly || !visible(el)) return;
      const kind = kindOf(el);
      if (kind === "radio") {
        const key = el.name || el.id;
        if (!radioGroups.has(key)) {
          const g = { kind: "radio", radios: [], el, label: groupLabel(el), required: false };
          radioGroups.set(key, g);
          fields.push(g);
        }
        const g = radioGroups.get(key);
        g.radios.push(el);
        g.required = g.required || el.required || el.getAttribute("aria-required") === "true";
        return;
      }
      fields.push({
        kind,
        el,
        label: labelFor(el),
        name: el.name || "",
        id: el.id || "",
        placeholder: el.getAttribute("placeholder") || "",
        autocomplete: el.getAttribute("autocomplete") || "",
        required: el.required || el.getAttribute("aria-required") === "true",
      });
    });
    return fields;
  }

  function radioOptionText(radio) {
    return labelFor(radio) || radio.value || "";
  }

  function isEmpty(f) {
    if (f.kind === "radio") return !f.radios.some((r) => r.checked);
    if (f.kind === "checkbox") return !f.el.checked;
    if (f.kind === "file") return !(f.el.files && f.el.files.length);
    if (f.kind === "select") {
      const opt = f.el.options[f.el.selectedIndex];
      return !opt || M.isPlaceholderOption(opt.text, opt.value);
    }
    return !String(f.el.value || "").trim();
  }

  function currentValue(f) {
    if (f.kind === "radio") {
      const r = f.radios.find((x) => x.checked);
      return r ? radioOptionText(r) : "";
    }
    if (f.kind === "select") {
      const opt = f.el.options[f.el.selectedIndex];
      return opt && !M.isPlaceholderOption(opt.text, opt.value) ? opt.text.trim() : "";
    }
    if (f.kind === "checkbox") return f.el.checked ? "yes" : "";
    return String(f.el.value || "").trim();
  }

  // ── Writing to the page ──────────────────────────────────────────────────

  // Frameworks such as React track the value themselves; going through the
  // native setter and firing the events lets them see the change.
  function setNativeValue(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function setValue(f, value) {
    if (f.kind === "select") {
      const opts = Array.from(f.el.options);
      const i = M.pickOption(opts.map((o) => o.text), value);
      if (i < 0 || M.isPlaceholderOption(opts[i].text, opts[i].value)) return false;
      setNativeValue(f.el, opts[i].value);
      return true;
    }
    if (f.kind === "radio") {
      const i = M.pickOption(f.radios.map(radioOptionText), value);
      if (i < 0) return false;
      const r = f.radios[i];
      if (!r.checked) r.click(); // a real click keeps framework state in sync
      return r.checked;
    }
    if (f.kind === "text" || f.kind === "email" || f.kind === "tel" || f.kind === "url" || f.kind === "textarea") {
      const max = Number(f.el.getAttribute("maxlength"));
      setNativeValue(f.el, max > 0 ? String(value).slice(0, max) : String(value));
      return true;
    }
    return false;
  }

  function attachFile(f, resume) {
    try {
      const bytes = Uint8Array.from(atob(resume.base64), (c) => c.charCodeAt(0));
      const file = new File([bytes], resume.filename || "resume.pdf", { type: resume.mime || "application/pdf" });
      const accept = (f.el.getAttribute("accept") || "").toLowerCase();
      const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
      if (accept && !accept.split(",").some((a) => a.trim() === ext || a.trim() === file.type || a.trim() === "*/*" || (a.trim().endsWith("/*") && file.type.startsWith(a.trim().slice(0, -1))))) {
        return false;
      }
      const dt = new DataTransfer();
      dt.items.add(file);
      f.el.files = dt.files;
      f.el.dispatchEvent(new Event("input", { bubbles: true }));
      f.el.dispatchEvent(new Event("change", { bubbles: true }));
      return f.el.files.length > 0;
    } catch (e) {
      return false;
    }
  }

  function outline(f, color, title) {
    const targets = f.kind === "radio" ? f.radios : [f.el];
    targets.forEach((el) => {
      if (!el.dataset.applyrOutline) el.dataset.applyrOutline = el.style.outline || "none";
      el.style.outline = "2px solid " + color;
      el.style.outlineOffset = "1px";
      if (title) el.title = title;
      el.addEventListener("focus", () => clearOutline(el), { once: true });
    });
  }

  function clearOutline(el) {
    if (el.dataset.applyrOutline !== undefined) {
      el.style.outline = el.dataset.applyrOutline === "none" ? "" : el.dataset.applyrOutline;
      delete el.dataset.applyrOutline;
    }
  }

  // ── Remembering answers ──────────────────────────────────────────────────

  function watch(f) {
    const el = f.kind === "radio" ? f.radios[0] : f.el;
    if (watched.has(el)) return;
    watched.add(el);
    const save = () => remember(f);
    (f.kind === "radio" ? f.radios : [f.el]).forEach((x) => {
      x.addEventListener("change", save);
      if (f.kind !== "radio" && f.kind !== "select") x.addEventListener("blur", save);
    });
  }

  function remember(f) {
    if (f.kind === "file" || f.kind === "checkbox" || f.kind === "combobox") return;
    if (profileFilled.has(f.kind === "radio" ? f.radios[0] : f.el)) return; // the profile owns these
    const question = (f.label || "").trim();
    const value = currentValue(f);
    if (!question || !value || question.length > 300 || M.isSensitive(question)) return;
    if (M.classify(f)) return; // a profile field: the Applyr profile is the source of truth
    const key = M.questionKey(question);
    if (!key) return;
    chrome.storage.local.get({ answers: {} }, (store) => {
      const answers = store.answers || {};
      answers[key] = { question, value, kind: f.kind, host: location.hostname, updatedAt: new Date().toISOString() };
      chrome.storage.local.set({ answers });
    });
  }

  function loadAnswers() {
    return new Promise((resolve) => {
      try {
        chrome.storage.local.get({ answers: {} }, (store) => resolve((store && store.answers) || {}));
      } catch (e) {
        resolve({});
      }
    });
  }

  // ── Filling ──────────────────────────────────────────────────────────────

  async function fill(data) {
    const values = (data && data.values) || {};
    const resume = data && data.resume;
    const answers = await loadAnswers();
    const result = { host: location.hostname, filled: [], needsYou: [], resumeAttached: false, fields: 0 };
    const fields = collect();
    result.fields = fields.length;

    for (const f of fields) {
      watch(f);
      const label = f.label || f.placeholder || f.name || "(unlabelled field)";
      if (!isEmpty(f)) continue; // never overwrite what is already there

      const key = M.classify(f);
      if (key === "resume") {
        if (resume && attachFile(f, resume)) {
          result.resumeAttached = true;
          result.filled.push({ label, source: "resume" });
          outline(f, COLORS.profile, "Applyr attached your resume");
        }
        continue;
      }
      if (key && values[key]) {
        if (setValue(f, values[key])) {
          profileFilled.add(f.el);
          result.filled.push({ label, source: "profile" });
          outline(f, COLORS.profile, "Filled by Applyr from your profile");
          continue;
        }
      }
      if (!key && f.kind !== "file" && f.kind !== "checkbox" && f.kind !== "combobox") {
        const learned = M.findLearned(answers, f.label, f.kind);
        if (learned && setValue(f, learned.value)) {
          const long = M.isLong(learned);
          result.filled.push({ label, source: long ? "check" : "learned" });
          outline(f, long ? COLORS.check : COLORS.learned, long ? "Reused a long answer: check it fits this job and company" : "Filled by Applyr from an answer you gave before");
          continue;
        }
      }
      if (f.required) {
        result.needsYou.push(label);
        outline(f, COLORS.needs, "Required: Applyr has no answer for this yet");
      }
    }
    return result;
  }

  window.__applyrAutofill = { fill };
})();
