# Employer registry (vendored)

Employer registry by the career-ops contributors, CC BY 4.0,
https://github.com/career-ops-hq/career-ops (full licence text in `LICENSE`).

**Changes made here:** only the eight ATS this repo has adapters for are kept
(greenhouse, ashby, lever, workable, smartrecruiters, personio, recruitee,
teamtailor). Greenhouse and Lever boards in the `eu` region are left out
because the adapters read the US API host. Each row is cut down to two fields:

- `t`: the token the adapter expects (the board id, or the full host for
  Personio and Teamtailor)
- `c`: the employer name

The registry contains no job postings. `job_scraper/engine/registry.py` reads
postings live from each employer's own board, a slice per cycle.

To refresh, re-run the vendoring script against a newer career-ops checkout.
