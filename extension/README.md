# Applyr Autofill (Chrome extension)

Fills job application forms from your Applyr profile and resume, and remembers
the answers you type so the same question fills itself next time. **It never
submits.** You check the form and click Submit yourself.

## What it fills

| From | Fields |
|---|---|
| Your Applyr profile (`GET /api/profile`) | first, last and full name, email, phone, LinkedIn, GitHub, portfolio or website, city, PIN or ZIP code |
| Your parsed resume (`GET /api/resume/parsed`) | current company and title (only a job with no end date), school, degree, field of study, graduation year |
| Your active resume file (`GET /api/resume/file/<id>`) | the Resume/CV upload box (never the cover-letter box) |
| Answers you gave before (saved in this browser) | any other question: work authorization, sponsorship, notice period, dropdowns, yes/no radios |

It leaves alone:

- fields that already have something in them
- consent checkboxes
- passwords, OTPs, Aadhaar, PAN, passport, and bank or card fields: never filled, never saved
- questions about someone else (referrer, reference, emergency contact)
- essay questions it hasn't seen before

Outlines show what happened: **green** came from your profile, **blue** from a saved answer, **amber** is a reused long answer to check (it might name another company), and **red** is a required question it couldn't answer. When you answer a red one, it's saved for next time. You can see and delete saved answers on the extension's settings page.

## Install (unpacked)

1. Start the Applyr backend (`python ui/app.py`, default http://localhost:5000).
2. Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and pick this `extension/` folder.
3. Open a job application page and click the Applyr icon, then **Fill this page**. The shortcut is **Alt+Shift+F**.

If your backend runs elsewhere (for example a hosted Applyr), set its address on the extension's settings page. Chrome asks you to allow that site, and you must be signed in to Applyr in the same browser.

## Permissions

- `activeTab` and `scripting`: the fill script runs only on the tab you click it on, when you click.
- `storage`: the backend address and your saved answers, kept in this browser only.
- Host access to `localhost` (to reach the backend), plus common applicant-tracking hosts (Greenhouse, Lever, Ashby, Workday, Workable and SmartRecruiters), so forms embedded in an iframe on a company's careers page can be filled too.

## Known limits

- Custom dropdown widgets (type-to-search comboboxes) and multi-step Workday flows are only partly covered: a field it can't set stays red for you to fill.
- Saved answers stay in one browser. They aren't synced to Applyr yet.
- It doesn't write cover letters or essay answers. Use Application Studio for those.

## Tests

```powershell
node --test extension/tests/match.test.js
```

```powershell
python -m pytest extension/tests/test_e2e_extension.py -q
```

The second loads the real extension into Playwright's Chromium against local test forms and a stub backend with fake data. Run `python -m playwright install chromium` first, or set `PLAYWRIGHT_CHROMIUM_PATH` to an installed Chromium.
