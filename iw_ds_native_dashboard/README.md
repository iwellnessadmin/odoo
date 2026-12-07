# Native Direct Sales Spreadsheet adapter

This addon is a parallel prototype, not a replacement dashboard installation.

It depends on `iw_ds_dashboard` and exposes read-only approved summaries to native Spreadsheet lists. The existing attribution service remains authoritative; private figures use the actual authenticated viewer and current company.

No company-specific report configuration, sample targets, financial transactions, or spreadsheet snapshots are installed by this addon. Configure a separate native spreadsheet only after baseline and access verification. Keep the original dashboard available until native-engine and role tests pass.

For Odoo.sh deployments that must retain Staging data, verify the branch is set to **Update current build** before pushing. **Rebuild recreates Staging and must not be used as an in-place update retry.** Backup restoration starts from the backup's code revision; verify the running source again before installing an addon.
