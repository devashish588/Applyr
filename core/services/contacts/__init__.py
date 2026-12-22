"""Contact finder: one likely hiring contact per job, a checked work email,
and a draft the user sends from their own Gmail.

No paid lookup service. Like Skrapp, Snov, Experte or Clearout, it:
  1. reads the job and the company's own public pages for named people
     and published addresses (job_reader, people);
  2. learns the company's address format from addresses it publishes
     (patterns);
  3. asks the company's mail server whether a mailbox exists, without
     sending anything, and spots domains that accept every address
     (mail_check).

An address is only shown with an honest status: Published, Verified,
Unconfirmed (with a warning) or Invalid (never drafted to). See the PRD
"Applyr contact finder PRD" for the rules this follows.
"""
