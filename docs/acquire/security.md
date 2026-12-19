# Security

## Secrets

* Credentials load only through `CredentialLoader` (environment
  backed; `mapping` injection exists for tests only).
* Var-name validation rejects anything not `[A-Za-z0-9_]` — path
  traversal style names raise `RequestValidationError`.
* Keyed providers declare `auth_env_var` (e.g. `COINGECKO_API_KEY`,
  `SEC_EDGAR_USER_AGENT`); without it they are **not configured** and
  not selectable. Reporting states plainly: *live operation requires
  user credentials*.
* `redact_headers` masks `authorization, x-api-key, cookie,
  x-cg-demo-api-key, …` before anything reaches logs/events.
* `assert_no_secrets_in_text` blocks persisting free text that
  contains a registered secret (`SECRET_LEAK_BLOCKED`).
* URL redaction (`_redact_url`) masks **all** query values — tokens
  hide in any parameter.
* No secrets appear in code, Git files, or event payloads
  (test-enforced: snapshots contain no `Bearer`/`api_key` material).

## SSRF & URL policy (`validate_url`)

Applied by `SafeHttpClient` before every request **and** on every
redirect hop:

* scheme allow-list (https by default; http only when explicitly
  allowed — `file:` etc. always rejected);
* no credentials embedded in URLs;
* hostname not loopback/private/link-local (127.0.0.1, 10/8,
  192.168/16, 169.254/16…); DNS resolution double-checks that the
  name does not resolve to a blocked address (unless
  `allow_private`, tests only);
* optional **host pinning** (`host_suffix`) per provider —
  `.sec.gov`, `.ecb.europa.eu`, `.worldbank.org`, `.coingecko.com`,
  `.frankfurter.dev` — a compromised redirect cannot leave the
  provider's domain;
* redirect count capped (`max_redirects=3`) → `UnsafeURLError`;
* response size capped (`max_bytes`, default 5 MB) — enforced by the
  client regardless of transport (`ResponseTooLargeError`);
* timeouts on every call.

## Untrusted provider content

Provider payloads, feeds and headlines are **data, never
instructions**:

* parsed with stdlib `json`/`ElementTree` (no `eval`, no shell);
* headlines/excerpts length-capped; HTML stripped to text;
* news URLs must be http(s) or the record fails normalization;
* stored payloads never execute; classification is keyword-based
  (no model calls — acquisition does not depend on AI);
* economic-calendar and filings fields pass the same validation —
  malformed shapes produce typed `ProviderProtocolError`s, not
  crashes.

## No scraping / no access bypass

Connectors use only documented public endpoints or officially
distributed feeds. `REJECTED_PROVIDERS` documents every evaluated
source that failed the terms/access bar (Stooq: personal-use ToS +
scripted access refused; Yahoo: no official API; FRED/Alpha Vantage/
Twelve Data/NewsAPI: key registration not taken on).
