# Changelog

## 0.2.1 — public candidate (2026-12-28)

- Decouple polling startup and automatic calendar digest from optional AI availability; user-initiated AI remains available.
- Fix midnight reminder windows, chronological future activity selection, and archived-person filters.
- Advance past terminally exhausted change deliveries while retaining fresh/stale retry rules.
- Extend API credential redaction; no database or access-policy changes.
- Experimental status and disabled automatic updates remain unchanged.

## 0.2.0 — public candidate (2026-12-24)

- Recurring schedule viewer with person/scope filters, parity, validity, pagination and a link to the existing dated editor.
- Read-only viewing, private-chat authorization, and regression tests; public security defaults preserved.
- No database schema migration, automatic update remains disabled.

## 0.1.0 — public candidate (2026-11-05)

- Fresh public semantic version. Internal version and repository history remain private.
- Removed private updater SSH/deploy-key bootstrap; public upstream HTTPS only.
- Enabled database-bound proposal cancellation authorization.
- Restricted Docling subprocess environment and diagnostic errors.
- Made shared family permissions and cloud chat history opt-in by default.
- Disabled scheduled auto-update by default.
- Regenerated release manifest and removed personal historic release notes.

Status: **experimental / unaudited for production**.
