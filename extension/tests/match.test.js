// Run with: node --test extension/tests/
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const M = require("../lib/match.js");

const c = (label, extra = {}) => M.classify({ label, kind: "text", ...extra });

test("classifies common profile questions", () => {
  assert.equal(c("First Name *"), "first_name");
  assert.equal(c("Last name"), "last_name");
  assert.equal(c("Full name"), "full_name");
  assert.equal(c("Name"), "full_name");
  assert.equal(c("Email", { kind: "email" }), "email");
  assert.equal(c("Phone number"), "phone");
  assert.equal(c("Mobile", { kind: "tel" }), "phone");
  assert.equal(c("LinkedIn Profile"), "linkedin");
  assert.equal(c("GitHub URL", { kind: "url" }), "github");
  assert.equal(c("Website"), "portfolio");
  assert.equal(c("Portfolio link"), "portfolio");
  assert.equal(c("Current location"), "city");
  assert.equal(c("ZIP / Postal code"), "pincode");
  assert.equal(c("Current company"), "current_company");
  assert.equal(c("School"), "school");
  assert.equal(c("Graduation year"), "graduation_year");
});

test("falls back to name, id and placeholder when there is no label", () => {
  assert.equal(c("", { name: "first_name" }), "first_name");
  assert.equal(c("", { id: "lastName" }), "last_name");
  assert.equal(c("", { placeholder: "you@example.com", name: "email" }), "email");
});

test("autocomplete tokens win", () => {
  assert.equal(c("Something odd", { autocomplete: "given-name" }), "first_name");
  assert.equal(c("", { autocomplete: "section-x tel" }), "phone");
});

test("does not mistake look-alike questions", () => {
  assert.equal(c("Company name"), null);
  assert.equal(c("Referrer name"), null);
  assert.equal(c("Emergency contact phone"), null);
  assert.equal(c("Reference email"), null);
  assert.equal(c("Preferred location"), null);
  assert.equal(c("Confirm email"), null);
  assert.equal(c("Preferred name"), null);
  assert.equal(c("Hiring manager name"), null);
  assert.equal(c("Why do you want to work here?"), null);
});

test("never classifies sensitive fields", () => {
  assert.equal(c("Password"), null);
  assert.equal(c("Aadhaar number"), null);
  assert.equal(c("PAN number"), null);
  assert.equal(c("Bank account number"), null);
  assert.equal(M.isSensitive("Enter the OTP sent to your phone"), true);
  assert.equal(M.isSensitive("Years of experience"), false);
});

test("file inputs only take the resume, never a cover letter", () => {
  assert.equal(c("Resume/CV", { kind: "file" }), "resume");
  assert.equal(c("Upload your CV", { kind: "file" }), "resume");
  assert.equal(c("Cover letter", { kind: "file" }), null);
  assert.equal(c("Resume", { kind: "text" }), null);
});

test("choice fields and textareas are left to saved answers", () => {
  assert.equal(c("Email", { kind: "select" }), null);
  assert.equal(c("Phone", { kind: "textarea" }), null);
});

test("buildFillValues prefers the profile and splits the name", () => {
  const v = M.buildFillValues(
    { personal: { name: "Asha Kumari Rao", email: "asha@example.com", phone: "+91 90000 00000", linkedin: "https://linkedin.com/in/asha", city: "Pune", pincode: "411001" } },
    {
      name: "Wrong Name",
      experience: [
        { company: "Acme", title: "Intern", end_date: "2025" },
        { company: "Globex", title: "ML Engineer", end_date: "Present" },
      ],
      education: [
        { institution: "Old School", degree: "HSC", end_year: "2020" },
        { institution: "IIT Example", degree: "B.Tech", field: "Computer Science", end_year: "2026" },
      ],
    },
  );
  assert.equal(v.full_name, "Asha Kumari Rao");
  assert.equal(v.first_name, "Asha");
  assert.equal(v.last_name, "Kumari Rao");
  assert.equal(v.email, "asha@example.com");
  assert.equal(v.city, "Pune");
  assert.equal(v.current_company, "Globex");
  assert.equal(v.current_title, "ML Engineer");
  assert.equal(v.school, "IIT Example");
  assert.equal(v.degree, "B.Tech");
  assert.equal(v.discipline, "Computer Science");
  assert.equal(v.graduation_year, "2026");
});

test("a degree in progress counts as the latest", () => {
  const v = M.buildFillValues(null, {
    education: [
      { institution: "Junior College", degree: "HSC", end_year: "2022" },
      { institution: "State University", degree: "B.E.", field: "IT", end_year: null },
    ],
  });
  assert.equal(v.school, "State University");
  assert.equal(v.graduation_year, undefined);
});

test("buildFillValues leaves out what it does not know", () => {
  const v = M.buildFillValues(null, { experience: [{ company: "Acme", title: "Intern", end_date: "May 2025" }] });
  assert.deepEqual(v, {});
});

test("findLearned matches the same question, then close wording", () => {
  const answers = {
    [M.questionKey("Are you legally authorized to work in India?")]: { question: "Are you legally authorized to work in India?", value: "Yes", kind: "radio" },
    [M.questionKey("Notice period (in days)")]: { question: "Notice period (in days)", value: "0", kind: "text" },
    [M.questionKey("Why us?")]: { question: "Why us?", value: "x".repeat(400), kind: "textarea" },
  };
  assert.equal(M.findLearned(answers, "Are you legally authorized to work in India? *", "select").value, "Yes");
  assert.equal(M.findLearned(answers, "Notice period in days", "text").value, "0");
  assert.equal(M.findLearned(answers, "Notice period (in days)", "radio"), null, "a text answer does not fill a choice");
  assert.equal(M.findLearned(answers, "What is your expected salary?", "text"), null);
  assert.equal(M.findLearned(answers, "Why us?", "textarea").value.length, 400, "long answers reuse on exact match");
  assert.equal(M.findLearned(answers, "Why us at all?", "textarea"), null, "but never on close wording");
});

test("pickOption handles exact, yes/no and partial options", () => {
  assert.equal(M.pickOption(["Select...", "Yes", "No"], "yes"), 1);
  assert.equal(M.pickOption(["Yes, I am authorized", "No, I need sponsorship"], "No"), 1);
  assert.equal(M.pickOption(["Bachelor's Degree", "Master's Degree"], "Master's Degree"), 1);
  assert.equal(M.pickOption(["India", "Indonesia"], "India"), 0);
  assert.equal(M.pickOption(["Male", "Female"], "Other"), -1);
});

test("placeholder options are recognised", () => {
  assert.equal(M.isPlaceholderOption("Select...", ""), true);
  assert.equal(M.isPlaceholderOption("-- Choose one --", ""), true);
  assert.equal(M.isPlaceholderOption("Yes", "yes"), false);
});
