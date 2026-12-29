/*
 * Applyr Autofill: pure matching logic (no DOM, no chrome.* APIs).
 * Loaded as a classic script in pages and the service worker (defines
 * self.ApplyrMatch) and required by the node tests (module.exports).
 */
(function (root) {
  "use strict";

  // Questions we never fill or remember, whatever the user types.
  const SENSITIVE = /pass ?word|passcode|\bssn\b|social security|aadhaa?r|\bpan\b( card| number)?|passport|credit card|debit card|card number|\bcvv\b|\bcvc\b|\bbank\b|account number|routing|\biban\b|\bifsc\b|\botp\b|one.time|verification code|captcha|security (question|answer)/;

  // Labels about someone other than the candidate.
  const OTHER_PERSON = /referr|reference|referee|emergency|manager'?s|supervisor|recruiter|spouse|parent|guardian|father|mother|hiring/;

  // Profile keys, checked in order; the first rule that matches wins.
  // `not` vetoes a rule for labels that look alike but ask something else.
  const RULES = [
    { key: "resume", re: /resume|\bcv\b|curriculum/, not: /cover/ },
    { key: "email", re: /e-?mail/, not: /confirm|alternate|secondary/ },
    { key: "first_name", re: /first name|given name|forename|\bfname\b|first_name|firstname/ },
    { key: "last_name", re: /last name|surname|family name|\blname\b|last_name|lastname/ },
    { key: "full_name", re: /^(your )?(full |legal |candidate )?name$|full name|legal name|candidate name/, not: /company|school|university|college|employer|preferred|nick/ },
    { key: "phone", re: /phone|mobile|telephone|contact number|cell/, not: /country code|extension|type/ },
    { key: "linkedin", re: /linked ?in/ },
    { key: "github", re: /git ?hub/ },
    { key: "portfolio", re: /portfolio|personal (web)?site|website|blog|other (url|link|website)/, not: /linked ?in|git ?hub|company/ },
    { key: "pincode", re: /zip|postal|post code|postcode|pin ?code/ },
    { key: "city", re: /^city$|current city|city of residence|^location$|current location|where are you (based|located)|your location/, not: /preferred|willing|relocat|desired|office/ },
    { key: "current_company", re: /current (company|employer|organi[sz]ation)|present employer|most recent (company|employer)/ },
    { key: "current_title", re: /current (job )?(title|role|position|designation)|most recent (title|role)/ },
    { key: "school", re: /school|university|college|institution/, not: /high school/ },
    { key: "degree", re: /^degree$|highest (degree|qualification)|degree name|qualification/ },
    { key: "discipline", re: /discipline|field of study|major|specialization|branch/ },
    { key: "graduation_year", re: /graduation (year|date)|year of (graduation|passing)|passing year|graduat(ed|ing) in/ },
  ];

  // HTML autocomplete tokens are the most reliable signal when a site sets them.
  const AUTOCOMPLETE = {
    "given-name": "first_name",
    "family-name": "last_name",
    name: "full_name",
    email: "email",
    tel: "phone",
    "tel-national": "phone",
    "postal-code": "pincode",
    "address-level2": "city",
    organization: "current_company",
    "organization-title": "current_title",
  };

  const STOP = new Set(["a", "an", "the", "of", "to", "in", "for", "your", "you", "do", "are", "is", "and", "or", "please", "what", "with", "on", "this", "we", "our", "if", "any", "have"]);

  function normalize(text) {
    return String(text || "")
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .toLowerCase()
      .replace(/[_\-]+/g, " ")
      .replace(/\(required\)|\brequired\b|\(optional\)|\boptional\b/g, " ")
      .replace(/[^a-z0-9' ]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function isSensitive(text) {
    return SENSITIVE.test(normalize(text));
  }

  /*
   * desc: { label, name, id, placeholder, autocomplete, kind }
   * kind is one of text, email, tel, url, textarea, select, radio, checkbox, file, combobox.
   * Returns a profile key or null.
   */
  function classify(desc) {
    const kind = desc.kind || "text";
    const label = normalize(desc.label);
    const attrs = normalize([desc.name, desc.id, desc.placeholder].filter(Boolean).join(" "));
    const all = (label + " " + attrs).trim();
    if (isSensitive(all)) return null;
    if (all && OTHER_PERSON.test(label || attrs)) return null;

    const ac = String(desc.autocomplete || "").toLowerCase().split(/\s+/).pop();
    if (ac && AUTOCOMPLETE[ac] && kind !== "file" && kind !== "select" && kind !== "radio") return AUTOCOMPLETE[ac];
    if (!all) return null;

    const fieldKind = kind === "email" || kind === "tel" || kind === "url" || kind === "file" ? kind : "text";
    if (kind === "select" || kind === "radio" || kind === "checkbox" || kind === "combobox" || kind === "textarea") return null;

    // Label first; fall back to name/id/placeholder only when there is no label.
    for (const text of label ? [label, attrs] : [attrs]) {
      if (!text) continue;
      for (const rule of RULES) {
        // File inputs only take the resume; every other rule is for typed fields.
        if ((rule.key === "resume") !== (fieldKind === "file")) continue;
        if (rule.re.test(text) && !(rule.not && rule.not.test(text))) return rule.key;
      }
    }
    return null;
  }

  function isCurrent(endDate) {
    if (endDate === null || endDate === undefined) return true;
    return /present|current|now|till date|ongoing/i.test(String(endDate)) || String(endDate).trim() === "";
  }

  function yearOf(value) {
    const m = String(value || "").match(/(19|20)\d{2}/g);
    return m ? m[m.length - 1] : "";
  }

  /*
   * Builds the values to fill from Applyr's own API replies:
   *   profile  = GET /api/profile  -> .profile   (may be null)
   *   parsed   = GET /api/resume/parsed -> .parsed_json (may be null)
   */
  function buildFillValues(profile, parsed) {
    const p = (profile && profile.personal) || {};
    const r = parsed || {};
    const contact = r.contact || r.personal || {};
    const v = {};
    const set = (k, val) => {
      const s = val === undefined || val === null ? "" : String(val).trim();
      if (s) v[k] = s;
    };

    set("full_name", p.name || r.name || contact.name);
    if (v.full_name) {
      const parts = v.full_name.split(/\s+/);
      set("first_name", parts[0]);
      set("last_name", parts.length > 1 ? parts.slice(1).join(" ") : "");
    }
    set("email", p.email || r.email || contact.email);
    set("phone", p.phone || r.phone || contact.phone);
    set("linkedin", p.linkedin || r.linkedin || contact.linkedin);
    set("github", p.github || r.github || contact.github);
    set("portfolio", p.portfolio || p.website || r.portfolio || contact.portfolio);
    set("city", p.city || p.location || contact.location);
    set("pincode", p.pincode || p.zip);

    const exp = Array.isArray(r.experience) ? r.experience : [];
    const current = exp.find((e) => e && isCurrent(e.end_date));
    if (current) {
      set("current_company", current.company);
      set("current_title", current.title);
    }

    const edu = (Array.isArray(r.education) ? r.education : []).filter(Boolean);
    if (edu.length) {
      // A degree still in progress (no end year) is the latest one.
      const rank = (e) => (e.end_year === null || e.end_year === undefined || e.end_year === "" ? 9999 : Number(yearOf(e.end_year)) || 0);
      const latest = edu.slice().sort((a, b) => rank(b) - rank(a))[0];
      set("school", latest.institution);
      set("degree", latest.degree);
      set("discipline", latest.field);
      set("graduation_year", yearOf(latest.end_year));
    }
    return v;
  }

  function tokens(text) {
    return normalize(text).split(" ").filter((w) => w && !STOP.has(w));
  }

  function similarity(a, b) {
    const A = new Set(tokens(a));
    const B = new Set(tokens(b));
    if (!A.size || !B.size) return 0;
    let inter = 0;
    for (const w of A) if (B.has(w)) inter++;
    return inter / (A.size + B.size - inter);
  }

  function questionKey(label) {
    return normalize(label);
  }

  /*
   * answers: { [questionKey]: { question, value, kind, updatedAt } }
   * Exact question first; otherwise the closest one at or above 0.8 word
   * overlap with the same kind of field. Long free-text answers are reused
   * only on an exact question match.
   */
  function findLearned(answers, label, kind) {
    if (!answers || !label) return null;
    const key = questionKey(label);
    if (!key || isSensitive(key)) return null;
    if (answers[key] && sameKind(answers[key].kind, kind)) return answers[key];
    let best = null;
    let bestScore = 0;
    for (const k of Object.keys(answers)) {
      const a = answers[k];
      if (!a || !sameKind(a.kind, kind) || isLong(a)) continue;
      const s = similarity(key, k);
      if (s > bestScore) {
        best = a;
        bestScore = s;
      }
    }
    return bestScore >= 0.8 ? best : null;
  }

  function sameKind(a, b) {
    const group = (k) => (k === "select" || k === "radio" || k === "combobox" ? "choice" : k === "textarea" ? "textarea" : "text");
    return group(a) === group(b);
  }

  function isLong(answer) {
    return String((answer && answer.value) || "").length > 300;
  }

  /*
   * options: array of option texts (as the page shows them).
   * Returns the index of the option that best matches `wanted`, or -1.
   */
  function pickOption(options, wanted) {
    const w = normalize(wanted);
    if (!w) return -1;
    const norm = options.map(normalize);
    let i = norm.indexOf(w);
    if (i >= 0) return i;
    const yes = /^(yes|y|true)$/.test(w);
    const no = /^(no|n|false)$/.test(w);
    if (yes || no) {
      i = norm.findIndex((o) => (yes ? /^yes\b/ : /^no\b/).test(o));
      if (i >= 0) return i;
    }
    i = norm.findIndex((o) => o && (o.startsWith(w) || w.startsWith(o)) && Math.min(o.length, w.length) >= 3);
    if (i >= 0) return i;
    i = norm.findIndex((o) => o && o.length >= 4 && (o.includes(w) || w.includes(o)));
    return i;
  }

  function isPlaceholderOption(text, value) {
    const t = normalize(text);
    return (value === "" || value === undefined || value === null) && (!t || /^(select|choose|please select|pick|none selected|\-+)/.test(t));
  }

  const api = { normalize, isSensitive, classify, buildFillValues, findLearned, pickOption, isPlaceholderOption, questionKey, similarity, isLong };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.ApplyrMatch = api;
})(typeof self !== "undefined" ? self : globalThis);
