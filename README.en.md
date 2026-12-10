# DIRSCHL Backup

A native Mac app for website backups, file transfers and guided WordPress migrations. Developed by Johann Dirschl and published by DIRSCHL.com GmbH.

[Product website](https://www.dirschl.com/app/dirschl-backup/) · [Mac downloads](https://github.com/Dirschl/dirschl-backup/releases) · [German documentation](README.md)

DIRSCHL Backup maintains incremental backup snapshots for multiple websites, including files and MySQL or MariaDB exports. The two-pane file manager supports HTTPS Stream, SSH with rsync, SFTP and explicit or implicit FTPS, as well as WebDAV and S3 storage access. You can compare and transfer selected files, open supported snapshots locally, or restore a WordPress site to a new domain over HTTPS.

The app checks WordPress core files against official checksums. Install ClamAV separately to scan backups locally. The official Mac download supports signed updates from the app menu.

Requires Apple Silicon and macOS 14 or later. Extract the ZIP and drag DIRSCHL Backup into Applications. For build instructions and third-party components, see the [German documentation](README.md).

The source code of DIRSCHL Backup is licensed under [GPLv3](LICENSE).
