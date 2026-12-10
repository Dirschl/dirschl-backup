# Versionshinweise zu DIRSCHL Backup

## 1.0.0

Erste öffentliche Version der nativen Mac-App für Website-Sicherungen und Dateitransfers.

- Sichert Dateien und MySQL- oder MariaDB-Exporte mehrerer Websites in inkrementellen Sicherungsständen. Sicherungen können verschlüsselt, geplant und geprüft werden.
- Verbindet den Dateimanager über HTTPS Stream, SFTP, SSH mit rsync und FTPS. Unterstützt WebDAV und S3 für Dateizugriff auf Speicheranbieter.
- Vergleicht gesicherte WordPress-Kerndateien mit offiziellen Prüfsummen und kann Sicherungen über eine lokal installierte ClamAV-Version prüfen.
- Öffnet unterstützte Sicherungsstände als lokale Arbeitskopie. Der geführte Server-Umzug stellt Dateien und Datenbank wieder her und passt bei WordPress die Adressen an die Zieldomain an.
- Die offizielle Mac-Version nutzt Sparkle für signierte Updates. Die Oberfläche unterstützt neun Sprachen.

Voraussetzung ist ein Mac mit Apple Silicon und macOS 14 oder neuer.
