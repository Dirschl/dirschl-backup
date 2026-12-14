# DIRSCHL Backup release notes

## 1.0.3

- Pair your Mac with the WordPress Connector to back up the database over HTTPS even when Wordfence blocks WordPress Application Passwords. Application Passwords remain available as a per-profile option.
- WordPress Connector 0.1.9 adds localized pairing instructions and status messages. Re-entering an already paired public key confirms the existing pairing.
- Scheduled backups can run concurrently for different profiles with separate backup archives. Overdue profiles and the relevant backup buttons are highlighted.
- **Back Up All** starts profiles whose credentials are available and groups profiles waiting for Keychain access under **Authorize Credentials**. Official builds use the Developer ID Keychain namespace to preserve access across updates.
- The connection check reports the WordPress database result separately when the direct HTTPS file connection fails.

## 1.0.2

- ClamAV reports link directly to files that could not be fully scanned. Exclude individual files or the full list from future backups, or stop flagging those scan gaps. Malware findings still appear.
- Upload missing WordPress core files in one action using verified originals from the matching WordPress release. Existing server files with different content are preserved.
- Ignore selected missing WordPress core files or apply the exception to the full list. Review or undo saved exceptions in the profile’s Security tab.

## 1.0.1

- The Mac pane opens the startup disk on first use and shows its volume name. The folder button also offers shortcuts to the startup disk and the home folder.
- Find **Check for Updates** in the application menu. By default, the app checks on launch and daily while it is open. It offers available updates and waits for active jobs in the app before restarting to install.

## 1.0.0

**A full-featured native Mac FTP client with incremental website backups.** Browse remote storage, move files between servers, edit remote files, and restore individual items or entire sites from the same app.

[Download the Mac app](https://github.com/Dirschl/dirschl-backup/releases/download/v1.0.0/DIRSCHL-Backup.zip) · [Download the WordPress Connector](https://github.com/Dirschl/dirschl-backup/releases/download/v1.0.0/dirschl-backup-connector.zip) · [Source code](https://github.com/Dirschl/dirschl-backup/tree/v1.0.0) · [GNU GPLv3 license](https://github.com/Dirschl/dirschl-backup/blob/v1.0.0/LICENSE)

The notarized Mac app is free and open source. It requires Apple Silicon and macOS 14 or later. Unzip the download and drag DIRSCHL Backup into Applications.

### HTTPS Stream and transfer speed

HTTPS Stream uses an authenticated PHP endpoint to send batches of files in a compressed stream over HTTPS. Batching saves round trips on sites with thousands of small files. A compatible PHP host can run the endpoint without SSH, and incremental backups can reuse unchanged files from an earlier snapshot.

In a cold, files-only WordPress backup on ALL-INKL, **HTTPS Stream took 57 seconds for 8,254 files (215 MB)**. SSH with rsync took 2 min 45 sec and SFTP took 4 min 23 sec. That is **2.9× as fast as rsync and 4.6× as fast as SFTP** in this test. The app builds were 0.1.74 and 0.1.76. Each protocol had one timed run, including listing, transfer, and writing the encrypted archive. Actual times depend on the host, network, and file mix. [Benchmark and methodology](https://www.dirschl.com/app/dirschl-backup/#db-messung)

### File transfers and backups

- **Two-pane file browser.** Connect with SFTP, FTPS, SSH with rsync, or HTTPS Stream. Browse and transfer files through WebDAV and S3. Switch between saved profiles and their configured protocols from the app.
- **Everyday file operations.** Queue uploads, move files between server profiles, preview local and remote files, and open remote files for editing and saving back to the server. Use favorites as shortcuts and drop targets. On supported connections, restore deleted remote items from the server trash.
- **Backup and comparison.** Back up files, a MySQL or MariaDB database, or both. Run backups on demand or on a schedule across multiple profiles. Browse snapshots alongside the live server and follow matching folders in sync to see what changed.
- **Local previews and migration.** Open supported backups as working copies in a local browser. Restore files and databases to another server, with URL rewriting for supported single-site WordPress moves.
- **Profiles, keys and workspace.** Manage grouped connections, encrypted notes and keys. Import or export profiles, credentials and keys, and save or transfer the workspace. Choose system, light or dark appearance. The interface and built-in help support English, German, Spanish, French, Japanese, Simplified Chinese, Hindi, Korean and Arabic.

### When to use the WordPress Connector

Install the optional **DIRSCHL Backup Connector** plugin for WordPress database exports over HTTPS, including on hosts without SSH. It uses a dedicated WordPress user and an Application Password. Use SSH for MySQL or MariaDB exports when shell access is available. The file-streaming endpoint is configured separately under the profile’s **HTTPS Stream** connection.

The plugin requires WordPress 6.4 and PHP 8.0 or later. In WordPress, go to **Plugins → Add New → Upload Plugin**, select the [Connector ZIP](https://github.com/Dirschl/dirschl-backup/releases/download/v1.0.0/dirschl-backup-connector.zip), and activate it.

### Security and integrity

- Store connection credentials in the macOS Keychain and optionally encrypt backup archives. Verify stored snapshots before restoring from them.
- Compare backed-up WordPress core files with official checksums to find changed, missing, or unexpected core files. A difference calls for review. It can also come from intentional changes.
- Scan local backups with a separately installed ClamAV and save selected findings in local quarantine for review.
- Receive signed app updates through Sparkle. [Release checksums](https://github.com/Dirschl/dirschl-backup/releases/download/v1.0.0/SHA256SUMS)
