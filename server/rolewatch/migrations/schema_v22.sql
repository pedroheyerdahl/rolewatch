-- Board URLs can exceed the size limit of a B-tree index entry.
CREATE INDEX jobs_url ON jobs USING hash (url) WHERE duplicate_of IS NULL;
CREATE INDEX discovery_leads_url ON discovery_leads (url);
