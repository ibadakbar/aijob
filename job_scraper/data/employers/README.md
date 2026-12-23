# Employer registry (vendored)

Employer registry by the career-ops contributors, CC BY 4.0,
https://github.com/career-ops-hq/career-ops (full licence text in `LICENSE`).

**Changes made here:** only the ten ATS this repo has adapters for are kept
(greenhouse, ashby, lever, workable, smartrecruiters, personio, recruitee,
teamtailor, pinpoint, homerun). Greenhouse `eu` boards are read through the
main boards-api host; Lever `eu` boards are written `eu:<site>` and read
through api.eu.lever.co. Each row is cut down to two fields:

- `t`: the token the adapter expects (the board id, or the full host for
  Personio and Teamtailor)
- `c`: the employer name

The registry contains no job postings. `job_scraper/engine/registry.py` reads
postings live from each employer's own board, a slice per cycle.

To refresh: `python tools/vendor_employer_registry.py --clone` (or
`--from <career-ops checkout>`; add `--dry-run` to see the counts first).
