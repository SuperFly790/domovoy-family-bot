# Windows — preview 0.2.0

Do **not** install this build on a working bot or an existing family database.
The upstream source tree is an anonymized archive-derived preview, not an accepted Windows release.

The updater's SSH deploy-key requirement has been removed; it uses the public HTTPS repository.
Scheduled Domovoy.AutoUpdate is disabled by default. Enable it only after independent E2E
acceptance and a signed/approved publication process.

The command-line installer from the private release is **not a supported installation path**
for this public preview. Windows installer acceptance, dependency installation, Telegram
communication and database rollback tests must pass first.
