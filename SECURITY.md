# Security and privacy — Domovoy 0.1.0 preview

Never commit credentials (`.env`, API keys, Telegram token), SQLite, attachments, home logs,
backups, SSH identities or Git history from the private source repository.

Report security problems privately to the repository owner; do not put live tokens in issues.
If credentials have been exposed, revoke and rotate them before any further publication.

Access control is based on explicitly allowlisted Telegram IDs. A real deployment must verify
Windows NTFS ACLs, restart/recovery behavior and group-chat restrictions.

Cloud AI must be explicitly enabled with CLOUD_AI_CONSENT=true. The current message, persons
from the family calendar, attachments or requested documents can be sent to the selected provider.
Historic chat messages are excluded by default (AI_SEND_RECENT_HISTORY=false).
When enabled, a maximum of 6 recent messages from the last 30 minutes may be included.

Do not enable automatic updates or run an installer against live data until Windows E2E passes.
