# THREAT_MODEL.md

| Threat | Mitigation | Verified by |
|---|---|---|
| Cross-tenant data access | org_id scoping on all queries; 404 on foreign IDs | `test_cross_tenant_isolation` |
| Unauthorized import/adjustment/approval | Role checks + maker–checker (backend) | `test_maker_checker_import_and_adjustment`, read-only 403 test |
| Self-approval privilege abuse | Separation-of-duties policy check (author≠approver) | same tests |
| Malicious spreadsheet (formulas, macros, zip bombs, huge sheets) | Content sniffing, entry/size guards, formula rejection, limits | `test_xlsx_import_and_formula_rejection`, `test_zip_bomb_and_bad_files_rejected` |
| Path traversal via filename/archive entries | Sanitized server-side names; `..` entry rejection | importer guards + tests |
| Duplicate upload / double commit | SHA-256 + UNIQUE(org,checksum); status-guarded commit | CSV test (409), finalize duplicate test |
| CSV/formula injection on export | Prefix escaping of `= + - @` cells | `test_export_formula_injection_escaped` |
| Audit tampering/deletion | Per-org SHA-256 hash chain + `GET /api/v1/audit/verify` | `test_audit_chain_and_tamper_detection` (mutated row ⇒ verification fails) |
| Ambiguous matches silently confirmed | Engine ambiguity phases + tests | `test_ambiguous_candidates_not_confirmed` |
| Currency mixing / silent rounding | Currency-keyed matching; scale validation rejects unrepresentable amounts | financial + matching tests |
| Credential theft | Hashed passwords/API keys; expiring HMAC tokens; secrets via env | code review + auth tests |
| SQL injection / CSRF (API) | ORM parameterization; bearer-token API (no cookie auth) ⇒ CSRF surface minimal; CORS allowlist | code review; keep CORS_ORIGINS tight in prod |
| Resource exhaustion | File/row/column/cell caps; bounded candidate/group search with truncation flag | importer limits; engine caps; perf probe |
| SSRF | No remote-fetch import feature exists ⇒ surface absent | design |

Out of scope for this build: live bank/provider connectors (require genuine credentials/docs) and legally-immutable audit anchoring (documented limitation; append-only anchor log implemented). **SSO is implemented** (OIDC authorization-code flow with RS256/JWKS verification, `SSO_*` env; verified end-to-end against a local signing IdP in tests — registering a real tenant remains an operator step, see `REMAINING_RISKS.md`). Cookie sessions are HttpOnly + CSRF double-submit; DB-backed login throttling is in place (supersedes the older bearer-only note above).
