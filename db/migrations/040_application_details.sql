-- 040: what a person wants to keep with an application. Additive.
ALTER TABLE applications ADD COLUMN IF NOT EXISTS notes TEXT;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS deadline DATE;   -- apply by, or answer by
ALTER TABLE applications ADD COLUMN IF NOT EXISTS pay TEXT;        -- as they'd write it: "6 LPA", "15k a month"

-- Found contacts are deleted after a while. An email someone sent should still say who it went to.
ALTER TABLE outreach ADD COLUMN IF NOT EXISTS job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL;
ALTER TABLE outreach ADD COLUMN IF NOT EXISTS contact_name TEXT;
ALTER TABLE outreach ADD COLUMN IF NOT EXISTS company TEXT;
UPDATE outreach o SET job_id = COALESCE(o.job_id, c.job_id), contact_name = COALESCE(o.contact_name, c.name), company = COALESCE(o.company, s.company)
FROM contacts c LEFT JOIN contact_searches s ON s.id = c.search_id
WHERE c.id = o.contact_id AND o.contact_name IS NULL;
