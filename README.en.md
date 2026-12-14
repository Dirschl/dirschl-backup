# DIRSCHL Backup

A native Mac app for website backups, file transfers and guided WordPress migrations. Developed by Johann Dirschl and published by DIRSCHL.com GmbH.

[Product website](https://www.dirschl.com/app/dirschl-backup/) · [Mac downloads](https://github.com/Dirschl/dirschl-backup/releases) · [German documentation](README.md)

DIRSCHL Backup maintains incremental backup snapshots for multiple websites, including files and MySQL or MariaDB exports. The two-pane file manager supports HTTPS Stream, SSH with rsync, SFTP and explicit or implicit FTPS, as well as WebDAV and S3 storage access. You can compare and transfer selected files, open supported snapshots locally, or restore a WordPress site to a new domain over HTTPS.

The app checks WordPress core files against official checksums. Install ClamAV separately to scan backups locally. The official Mac download supports signed updates from the app menu.

## Back up WordPress over HTTPS

1. Install and activate the [DIRSCHL Backup Connector](https://github.com/Dirschl/dirschl-backup/releases/latest/download/dirschl-backup-connector.zip) in WordPress. Create a dedicated WordPress user with the **DIRSCHL Backup** role.
2. In your Mac profile, open **Database → WordPress over HTTPS** and enter the final HTTPS website address. Under **Authentication**, choose **Connector key** or **Application Password**.
3. If Wordfence blocks Application Passwords, keep that setting enabled and choose **Copy public key** in the Mac app. In WordPress, go to **Settings → DIRSCHL Backup**, select the backup account, paste the public key and choose **Pair Mac**. You can revoke each Mac there later. The private key is stored on the Mac and is omitted from credential exports.
4. If you choose **Application Password**, create one for the backup account in WordPress, then enter the username and password in the app.
5. Choose **Check Connection** and read the results for files and the database. HTTPS Stream is configured separately under file access. SSH is optional for both HTTPS connections.

Pairing requires a single-site WordPress installation, Connector 0.1.9 and PHP with OpenSSL. The public-key field is for adding devices. Existing devices appear under **Paired Macs**.

Requires Apple Silicon and macOS 14 or later. Extract the ZIP and drag DIRSCHL Backup into Applications. For build instructions and third-party components, see the [German documentation](README.md).

The source code of DIRSCHL Backup is licensed under [GPLv3](LICENSE).
