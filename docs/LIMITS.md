# Known limits

joblive is deliberately small and deterministic. These are the things it does
**not** do, so nothing is a surprise in production.

## Seeing the page

- **No JavaScript rendering.** A page whose content is injected client-side is
  `unknown` with reason `javascript_required` or `near_empty_body`. Those links
  are unchecked, not closed.
- **Aggregators often return `unknown`.** Search pages, login walls and
  CAPTCHAs cannot be read by a plain HTTP fetch. The service never bypasses a
  challenge or a login: a `robots.txt` disallow is `robots_disallowed`, a 401/403
  is `unknown`, and a 5xx is `unknown`.
- **Point-in-time.** A verdict is true at `checked_at` only. Cache with that
  stamp and re-check before showing a link; a closed job can be reposted and a
  live job can close a minute later.
- **English phrases only.** Closed-text patterns are fixed English strings such
  as "position has been filled" and "this job has expired". A non-English
  closed notice is not detected; JSON-LD and ATS statuses still work.
- **No ATS guessing.** A board and id are parsed only from an exact known URL.
  A domain that hosts a job board is not treated as an ATS; its page is fetched
  like any other URL.
- Only the four documented ATS API hosts are contacted for ATS URLs: the exact
  shapes are `boards.greenhouse.io/<board>/jobs/<id>`,
  `job-boards.greenhouse.io/<board>/jobs/<id>`,
  `jobs.lever.co/<board>/<id>[/apply]`,
  `jobs.eu.lever.co/<board>/<id>[/apply]` and
  `jobs.ashbyhq.com/<board>/<id>[/application]`. No guess is made from a domain
  alone. No other external service, LLM, embeddings or generation path exists.

## Text handling

- Page text is untrusted data. The service has no LLM and does not interpret it
  as instructions; it is scanned only for fixed patterns. Returned strings are
  untrusted data for the caller, who must not treat them as instructions.
- `matched_phrase` is only a verbatim match of one of the six fixed closed
  phrases (max 200 chars), never a title or a summary. Hidden elements and
  scripts are excluded; ATS results carry reason codes only.
- There is no semantic matching. "The role was filled" is not one of the fixed
  closed phrases and will not be treated as closed proof.

## Verdict rules

- `likely_live` requires HTTP 200, no closed phrase, at least three distinct
  job signals and at least one specific role signal (`job description`,
  `responsibilities`, `qualifications` or `requirements`). Generic words such as
  `apply`, `remote`, `hiring`, `jobs` and `careers` do not count as specific.
  A soft-404 notice ("job not found ... browse other jobs ... apply") is
  `closed` via the fixed closed phrase; a careers/search index is `unknown`.
- A date-only JSON-LD `validThrough` (for example `2027-01-01`) is treated as
  the **end of that UTC day** (23:59:59Z), not midnight; a full timestamp is used
  as written. A job can therefore stay `live` for hours after the employer's
  local day has ended. The re-check hint for such a result is still capped at
  24 hours.
- `redirected_generic` has one exact rule: after a redirect, take every
  non-generic path segment of the original URL (the job id or slug). If none of
  those segments appears in the final path, and the final path or query contains
  `search`, `jobs`, `careers`, `opportunities`, `openings` or `all-jobs`, the
  result is `redirected_generic`. A trailing slash, a language prefix, a
  tracking parameter, or a move to another host that keeps the id/slug is not
  flagged.

## Fetching and safety

- Fetching is SSRF-safe by policy: private, loopback, link-local and other
  non-global addresses are blocked after DNS resolution and after every
  redirect, including IPv6 and IPv4-mapped IPv6. At most three redirects are
  followed, each revalidated.
- Timeout is 10 seconds per fetch and the response body is capped at 1 MB. A
  larger or timed-out response is `unknown`, never a guess. On top of that,
  `max_seconds` (REST and MCP; default 20, maximum 60) is a wall-clock budget for
  the whole batch: every URL not checked by the deadline is returned as
  `unknown` with reason `time_budget_exceeded`, never silently dropped.
- Three fetches run concurrently with at least one second between requests to
  the same domain. The User-Agent identifies the service. No cookies,
  credentials, secrets or ambient proxies are used.
- `robots.txt` is cached per domain for one hour. A disallowed path is never
  fetched. If `robots.txt` is unreachable or malformed, the service fails open
  (the conventional behaviour) and documents that choice here.
- Rate limits are in-memory and per process: they damp abuse, not a security or
  billing boundary. `TRUST_PROXY=1` trusts the first `X-Forwarded-For` value;
  set it only behind a proxy that overwrites that header.

## Data handling

- `data/` is gitignored. The audit script opens only `data/elip_links.txt` and
  writes `data/report.md` and `data/labels.csv`; no other data file is read.
- No job URL, page text or report is cached to disk by the service. Results are
  held in the response only, so callers own any caching and must keep
  `checked_at` with it.
- The optional bearer key is server-side only. Health and discovery are open.

## Not built on purpose

- No browser, no screenshot, no interaction with forms, no login, no proxy
  rotation and no CAPTCHA solving.
- No database, queue, webhook, multi-tenant storage or distributed rate limiter.
- No LLM, provider key or provider endpoint anywhere in the repository.
