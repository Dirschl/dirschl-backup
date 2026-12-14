# DIRSCHL Backup

Native Mac-App für Website-Sicherungen, Dateitransfers und geführte WordPress-Umzüge. Entwickelt von Johann Dirschl und herausgegeben von der DIRSCHL.com GmbH.

[Produktseite](https://www.dirschl.com/app/dirschl-backup/) · [Mac-Download](https://github.com/Dirschl/dirschl-backup/releases) · [English](README.en.md)

DIRSCHL Backup ist kostenlos verfügbar. Der eigene Quellcode steht unter der [GNU GPLv3](LICENSE). Die offizielle Mac-Version benötigt Apple Silicon und macOS 14 oder neuer. Entpacke die ZIP-Datei und ziehe DIRSCHL Backup in den Programme-Ordner. Unter **DIRSCHL Backup → Nach Updates suchen** findest du neue offizielle Versionen. Standardmäßig prüft die App beim Start und danach täglich, solange sie geöffnet ist. Sie bietet signierte Updates zur Installation an und wartet mit dem Neustart, bis laufende Aufträge in der App fertig sind.

Ein Profil verbindet Dateizugang, Datenbankexport, Ausschlüsse und Zeitplan. Jeder erfolgreiche gemeinsame Lauf speichert Dateien und SQL-Export. Pro Profil stehen ein verschlüsseltes Archiv und lesbare Sicherungsordner zur Auswahl.

## Start auf diesem Mac

1. `App/DIRSCHL Backup.app` öffnen.
2. Unter **Ziel** oder beim ersten Klick auf **Jetzt sichern** einen Ordner auf SSD oder NAS auswählen. Im Zieldialog des Profils lässt sich **Sicherung verschlüsseln** einstellen. Das Archivkennwort wird für verschlüsselte Archive gebraucht. Die Sicherung legt im Ziel direkt einen Ordner mit dem Website-Namen an.
3. Beim gewünschten Profil unterhalb der Datenbankeinstellungen auf **Verbindung prüfen** klicken. Im Rechtsklickmenü des Profils lässt sich die Prüfung direkt starten. Die Dateigröße ist eine Schätzung vor Kompression und ohne Datenbank. Die Dateiliste und die Datenbankverbindung werden getrennt geprüft.
4. **Jetzt sichern** starten. Über **Profil → Wiederherstellen** oder das Rechtsklickmenü eines Profils öffnest du die Sicherungsstände. Dort kannst du einen Stand prüfen und in einen neuen lokalen Ordner extrahieren. Im Ordner liegen `site/`, ein gegebenenfalls enthaltener SQL-Export als `database.sql` und `backup.json` mit den Ausschlüssen.

Neue Profile lassen sich in der Seitenleiste anlegen oder aus einem FileZilla-Export importieren. Bestehende Profile werden beim Update übernommen.

## Hilfe und Sprache

Über das Fragezeichen im Fenster oder **Hilfe → DIRSCHL Backup Hilfe** öffnest du den Einrichtungsleitfaden. Die Themen führen vom ersten Profil bis zur Wiederherstellung. **In der App zeigen** wechselt zum passenden Bereich und markiert ihn. Einstellungen und Sicherungsaktionen wählst du dort selbst.

Unter **Einstellungen → Sprache** folgt **System** der bevorzugten unterstützten macOS-Sprache. Englisch ist die Auffangsprache. Die App und ihre Hilfe sind in Deutsch, Englisch, Spanisch, vereinfachtem Chinesisch, Hindi, Französisch, Arabisch, Japanisch und Koreanisch verfügbar.

## Sicherungsstand lokal öffnen

Unter **Profil → Wiederherstellen** öffnet **Lokal öffnen** eine bearbeitbare Kopie im Browser. Bei WordPress und Matomo wählst du einen Stand mit Dateien und Datenbank. Die App importiert den SQL-Export in eine eigene MariaDB. Bei WordPress erzeugt sie eine lokale Konfiguration und passt gespeicherte URLs mit WP-CLI an. Bei Matomo richtet sie die Datenbankverbindung und die lokale Adresse in der Kopie der Matomo-Konfiguration ein.

Bei Profilen mit **Nur Dateien** startet die App den lokalen PHP-Webserver für HTML- und PHP-Websites mit einer Startdatei im Website-Ordner. Der Webserver lauscht auf `127.0.0.1`. Für WordPress ist zusätzlich die PHP-Erweiterung `mysqli` nötig, für Matomo `pdo_mysql`.

Mit **Vorschau beenden** stoppst du die Dienste. Öffnest du denselben Stand später erneut, nutzt die App die bearbeitete Kopie weiter. Du findest sie während der Vorschau über **Arbeitskopie im Finder zeigen**. Neue Kopien liegen unter `~/Library/Application Support/DIRSCHL Backup/Website-Vorschauen`. Vorhandene WordPress-Kopien sind weiter am bisherigen Ort verfügbar.

## Sicherungsstand auf einem Server wiederherstellen

Wähle unter **Profil → Wiederherstellen** beim gewünschten Stand das Paketsymbol **Server-Wiederherstellung vorbereiten**. Die Tour führt von der HTTPS-Zieldomain bis zum Start im Browser.

1. Gib die HTTPS-Zieldomain an. DIRSCHL Backup legt das Paket in seinem privaten Arbeitsbereich auf dem Mac an. Das dortige Paket ist unverschlüsselt.
2. Lade die angezeigte Datei `dirschl-migration.php` mit dem Dateimanager deines Hosters in das leere Web-Stammverzeichnis. Klicke in der App auf **Paket übertragen**. Die App übernimmt den ZIP-Transfer und prüft das Ergebnis.
3. Klicke in der App auf **Schlüssel kopieren und Installer öffnen**. Füge den Einmalschlüssel im Browser ein. Bei einem Stand mit SQL-Daten gibst du zusätzlich die Zugangsdaten einer leeren MySQL- oder MariaDB-Datenbank mit lokalem Zugriff ein. Prüfe den Plan vor dem Start.

Der Zielserver benötigt PHP mit ZipArchive, für einen Datenbankimport zusätzlich mysqli sowie einen beschreibbaren Arbeitsordner außerhalb der Website.

Bei einer einzelnen WordPress-Website kann die App die gespeicherten URLs beim Export mit WP-CLI auf die Zieldomain umstellen. Dafür benötigt der Mac PHP und MariaDB. Der Installer erstellt die neue WordPress-Datenbankkonfiguration. Bei Matomo und anderen Anwendungen mit eigener Datenbankkonfiguration stehen die Dateien im privaten Zielordner zur Anpassung und anschließenden Freigabe bereit.

Bei Dateinamen, die sich nur durch Groß- und Kleinschreibung unterscheiden, verwendet die Vorschau ein eigenes case-sensitives APFS-Abbild. Beim Beenden hängt die App das Abbild aus. Beim erneuten Öffnen verwendet sie die gespeicherte Arbeitskopie im selben Abbild.

## Profile und Arbeitsumgebung

- Ein eingerichtetes Profil öffnet beim ersten Aufrufen **Dateien** und lädt die Serveransicht automatisch. Für ein neues Profil öffnet sich die Zugangseinrichtung. Die App merkt sich die zuletzt ausgewählte Website, Ansicht, Ordner, Sicherungsstände, Sortierungen und Teilung der Dateiansicht.
- **Profil löschen …** steht im Kontextmenü der Website und unter **Profile**. Die Bestätigung zeigt das Sicherungsziel. Die Backups bleiben dort erhalten und lassen sich bei Bedarf manuell löschen. Die App entfernt die im Schlüsselbund hinterlegten Zugangsdaten dieses Profils.
- Findet die App beim Start einer Sicherung einen gleichnamigen Sicherungsordner mit einer anderen Profilkennung, fordert sie eine eindeutige Ordnerzuordnung an. Unter **Profil → Sicherungsumfang → Vorhandenen Sicherungsordner zuordnen …** lässt sich der gewünschte Website-Ordner auswählen, in dem **Sicherungsstände** oder **Verschlüsselt** liegen. Der nächste Lauf übernimmt den letzten passenden Stand als Basis.
- Wenn in einem Profil kein Archivformat gespeichert ist, lässt sich im **Sicherungsumfang** zwischen **Ordnersicherung** und **Verschlüsseltes Archiv** wählen.
- Im Menü **Arbeitsumgebung** speichert **Arbeitsumgebung speichern** den aktuellen Stand auf diesem Mac. Mit **Arbeitsumgebung exportieren …** erstellst du eine JSON-Datei. **Arbeitsumgebung importieren …** übernimmt daraus die Arbeitsansicht und das Sicherungsziel und ergänzt fehlende Profile. Kennwörter bleiben im macOS-Schlüsselbund.

## Auswahl und Zugänge

- Neue Profile sichern standardmäßig alle Dateien und Ordner unter ihrem Website-Pfad. Unter **Profil → Sicherungsumfang → Ordner laden** lassen sich einzelne Ordner oder Unterordner abwählen. Die erweiterten Ausschlussmuster sind optional. Ein vorhandenes Profil behält seine bisherigen Regeln, die in der Ordnerauswahl oder unter den Mustern bearbeitet werden können.
- Vor dem ersten Lauf lässt sich der gewählte Umfang über **Verbindung prüfen** schätzen. Der Datenbankexport wird separat je Profil festgelegt.
- Neben **Jetzt sichern** lassen sich **DB** und **Daten** einzeln oder gemeinsam auswählen. Liegt für das Profil ein Datenbankexport vor, der jünger als fünf Tage ist, sind für den nächsten manuellen Lauf standardmäßig die Dateien ausgewählt. Reine Datenbank- und Dateisicherungen erscheinen als eigene Sicherungsstände in der Wiederherstellung.
- Server, Benutzername, Port und Website-Pfad werden je Verbindungsart gespeichert. Beim Wechsel zwischen SSH und FTPS erscheinen die Werte des gewählten Zugangs.
- SSH nutzt Schlüssel oder Aliase aus `~/.ssh/config`. Bei einem eingetragenen Servernamen kann **SSH-Alias** die zugehörigen Schlüsseloptionen laden. WordPress benötigt für die automatische Erkennung WP-CLI am Hosting-Server. Matomo und Secure Transfer lesen ihre jeweilige Serverkonfiguration. Ein eigener SQL-Zugang lässt sich über SSH oder direkt mit verifiziertem TLS einrichten. Für den direkten Export braucht dieser Mac PHP mit `mysqli` sowie `mariadb-dump`. Alternativ lässt sich ein vorhandener SQL-Export einbinden.
- **SFTP** verwendet die OpenSSH-Konfiguration von macOS mit Schlüssel oder SSH-Alias und normalerweise Port 22. Für Dateisicherungen und Server-Dateiaktionen genügt das SFTP-Subsystem. Der SQL-Export lässt sich separat über das WordPress-Plugin oder bei vorhandenem Shell-Zugang per SSH einrichten.
- FTPS verwendet explizites oder implizites TLS mit Zertifikatsprüfung und `MLSD` für die Dateiliste. Ein FileZilla-XML-Export kann über **Profile** importiert werden. SFTP-Einträge werden dabei als SFTP übernommen. FTPS-Kennwörter werden separat im macOS-Schlüsselbund erfasst.
- Ein wöchentlicher Lauf arbeitet bei geöffneter App. Optional läuft der **Sicherungsdienst im Hintergrund** bei angemeldetem macOS-Benutzer auch mit geschlossener App. Aktiviere ihn unter **Einstellungen → Automatische Sicherung**, wähle den Abstand in Tagen und erlaube den Dienst bei Bedarf in macOS. Ausgeschlossene und pausierte Profile überspringt der Dienst. Unter **Ziel** lässt sich der Start der App bei der Anmeldung aktivieren.
- Manuell gestartete Sicherungen verschiedener Profile können gleichzeitig laufen. Die Seitenleiste markiert laufende Profile. Fortschritt und Pausieren gehören jeweils zum ausgewählten Lauf. Ein Profil und sein zugeordneter Sicherungsordner können jeweils von einem Lauf verwendet werden.
- Während einer Sicherung zeigt die App den aktuellen Schritt, bei bekannter Größe auch Fortschritt und Transferrate. **Pausieren** beendet den laufenden Export oder Transfer. **Fortsetzen** verwendet bereits vollständig übertragene Dateien weiter und prüft einen fertigen SQL-Export des laufenden Auftrags vor der Wiederverwendung. Auch wenn sich die Ordnerauswahl geändert hat, bleibt der Zwischenstand als Basis erhalten. Abgewählte Dateien werden vor dem Fertigstellen aus dem Zwischenstand entfernt. Bei SSH dient sonst der vorige Stand als Basis für die Übertragung geänderter Dateien. FTPS kann fertig übertragene Dateien wiederverwenden, wenn Größe und Änderungszeit übereinstimmen.
- Für verschlüsselte Läufe liegt der private Zwischenordner auf dem Mac. Für lesbare Sicherungsordner liegt er auf dem Zielvolume. Ein abgeschlossener Lauf entfernt ihn. Ordnersicherungen verwenden APFS-Kopien mit Copy-on-Write, falls das Dateisystem sie unterstützt.
- SSH-Dateiübertragungen können beliebig lange laufen. Meldet rsync zehn Minuten ohne Datentransfer, bleibt der Zwischenstand zur Fortsetzung erhalten.
- Vorhandene verschlüsselte Sicherungsstände aus der älteren Ordnerstruktur bleiben über die Wiederherstellung erreichbar. Bei Ordnersicherungen lassen sie sich über **Sicherungsstände laden → Auch verschlüsselte Stände laden** öffnen.
- Die Profilliste lässt sich als JSON exportieren. Sie enthält die Kennungen, mit denen die App die passenden Archive wiederfindet, und keine Kennwörter. Auf einem neuen Mac lassen sich so die bisherigen Profile wieder einlesen. Falls der Mac nicht verfügbar ist, können die Archive auch mit restic und dem Archivkennwort geöffnet werden.

## WordPress-Datenbank über HTTPS sichern

1. Auf der Website **DIRSCHL Backup Connector** aus dem Bereich `wordpress/` installieren und aktivieren. Der Connector benötigt WordPress 6.4 und PHP 8.0 oder neuer.
2. Einen eigenen WordPress-Benutzer mit der Rolle **DIRSCHL Backup** anlegen und für ihn ein **Anwendungskennwort** erzeugen.
3. In der Mac-App unter **Datenbank** die Option **WordPress über HTTPS** wählen. Die endgültige HTTPS-Adresse, den Benutzernamen und das Anwendungskennwort hinterlegen. Die App speichert das Kennwort im macOS-Schlüsselbund. **Verbindung prüfen** testet Datei- und Datenbankzugang getrennt.

**Bei gesperrten Anwendungskennwörtern** wähle unter **Datenbank → WordPress über HTTPS → Anmeldung** den **Connector-Schlüssel**. Die Wordfence-Sperre kann eingeschaltet bleiben. Kopiere den öffentlichen Schlüssel, wähle in WordPress unter **Einstellungen → DIRSCHL Backup** das Backup-Konto und klicke nach dem Einfügen auf **Mac koppeln**. Das Eingabefeld ist für neue Geräte gedacht. Bereits eingerichtete Geräte stehen unter **Gekoppelte Macs**. Prüfe danach die Verbindung in der App. Die Kopplung steht ab Connector 0.1.7 für einzelne WordPress-Installationen mit HTTPS und PHP mit OpenSSL zur Verfügung. Version 0.1.9 enthält die übersetzte Einrichtung.

Der Connector verwendet den vorhandenen Datenbankzugang der Website, um Tabellen mit dem WordPress-Präfix zu exportieren. Der private Connector-Schlüssel bleibt im Schlüsselbund des Macs und wird beim Arbeitsumgebungs- oder Zugangsdatenexport nicht mitgegeben. Ein anderer Mac wird separat gekoppelt. In WordPress kannst du den Zugriff für jeden gekoppelten Mac sowie einzelne Anwendungskennwörter widerrufen.

## Direkter HTTPS-Connector für Dateisicherungen

Für Hosting ohne SSH den Dateizugang **HTTPS Stream** wählen:

1. Die endgültige HTTPS-Adresse des Website-Ordners eintragen und **Connector-Datei exportieren …** wählen.
2. Die exportierte PHP-Datei mit dem Dateimanager des Hosters unter ihrem ursprünglichen Namen in genau diesen Ordner hochladen. Der Webserver muss PHP mit 64-Bit-Unterstützung ausführen.
3. **Installation prüfen** wählen. Anschließend nutzt das Profil HTTPS für Sicherungen, die Ordnerauswahl, die Server-Dateiansicht, Quick Look und Downloads zum Mac. Die Datenbank lässt sich separat über den WordPress-Connector anbinden.

Im HTTPS-Profil bietet **Connector übertragen** die gespeicherten SSH- und FTPS-Zugänge des Profils an. Die App überträgt die PHP-Datei über den gewählten Zugang und prüft sie über die eingetragene HTTPS-Adresse. Der SSH-Weg benötigt PHP-CLI und die Möglichkeit, Hardlinks im Website-Ordner anzulegen. Der FTPS-Weg benötigt einen schreibberechtigten FTPS-Zugang.

Ein vorhandener direkter Connector lässt sich im selben Profil weiterverwenden. Nach dem Wechsel auf **HTTPS Stream** genügt **Installation prüfen**. Verschlüsselte und lesbare Folgesicherungen übernehmen unveränderte Dateien aus dem letzten passenden Sicherungsstand. Ältere Sicherungsstände ohne Zuordnung zum HTTPS-Endpunkt bleiben wiederherstellbar. Der erste Lauf mit dieser Zuordnung liest die Dateien vollständig ein.

### HTTPS-Uploads und Rücksicherung auf den Webspace

Im HTTPS-Profil **Uploads über den Connector freigeben** aktivieren und unter **Connector übertragen** SSH oder FTPS wählen. Beim manuellen Export die Datei im Website-Ordner ablegen oder die bisherige Connector-Datei desselben Profils damit ersetzen. **Installation prüfen** bestätigt die Upload-Freigabe. Der PHP-Prozess benötigt Schreibrechte im Zielordner und Unterstützung für Hardlinks im Zieldateisystem.

Unter **Dateien** rechts den Zielordner öffnen. Links unter **Mac** Dateien oder Ordner auswählen und **Auf den Server kopieren** wählen. Unter **Sicherung** können ausgewählte Dateien und Ordner aus einem Sicherungsstand auf dieselbe Weise wiederhergestellt werden. Vorhandene Ordner lassen sich ergänzen. Namenskonflikte mit vorhandenen Dateien werden übersprungen und im Ergebnis angezeigt. Eine Datei erscheint am Ziel, sobald der Connector ihren Inhalt vollständig empfangen und die Prüfsumme geprüft hat. Je nach Hoster gilt ein Limit für die Größe einer einzelnen HTTPS-Anfrage.

### Serverdateien im lokalen Editor bearbeiten

Im Tab **Dateien** rechts eine Serverdatei per Rechtsklick **Auf dem Server bearbeiten …** und eine Mac-App als Editor auswählen. DIRSCHL Backup öffnet eine lokale Arbeitskopie. Solange DIRSCHL Backup läuft, überträgt die App gespeicherte Änderungen nach einer kurzen Wartezeit zurück. Hat sich die Serverdatei seit dem Öffnen oder letzten erfolgreichen Speichern geändert, hält die Synchronisierung an und die Arbeitskopie bleibt verfügbar. Über das Stiftsymbol lassen sich Arbeitskopien im Finder zeigen oder Bearbeitungen beenden.

SSH-Profile benötigen für die Bearbeitung PHP-CLI auf dem Server. HTTPS-Profile benötigen die aktuelle Connector-Datei mit Upload-Freigabe. Nach dem Austausch der PHP-Datei bestätigt **Installation prüfen**, welche Funktionen bereitstehen.

### Einrichtung bei bestehenden FTPS-Profilen

1. Im FTPS-Profil den Website-Pfad und das FTPS-Kennwort hinterlegen. Das Hosting muss PHP mit 64-Bit-Unterstützung ausführen und das Hochladen von PHP-Dateien erlauben.
2. Unter **Direkter HTTPS-Connector** die endgültige HTTPS-Adresse zu genau diesem Website-Pfad eintragen und **Connector einrichten** wählen.
3. Die App lädt den Connector per FTPS hoch und prüft ihn über HTTPS. Nach erfolgreicher Prüfung verwendet sie ihn für die Ordnerauswahl, die Dateiliste und die Dateisicherung.

Der Connector enthält eine Prüfsumme des App-Schlüssels. Der Schlüssel liegt im macOS-Schlüsselbund. Der Projektordner entspricht dem Ordner, in dem die App den Connector installiert. Die Dateisicherung umfasst reguläre Dateien und Verzeichnisse. Symbolische Links und Connector-Dateien werden ausgelassen.

Große Dateien werden in Abschnitten von 4 MiB geprüft und gestreamt. Bei einer unterbrochenen Verbindung kann der laufende Auftrag an der letzten geprüften Position fortfahren. Für den ersten Test kann unter **Datenbank** die Option **Nur Dateien** gewählt werden. Vorhandene Methoden für den Datenbankexport bleiben verfügbar. Der Schalter **Für Dateisicherungen verwenden** wechselt zwischen HTTPS und FTPS.

Bei kollidierender Groß- und Kleinschreibung verwendet die App für FTPS-, SFTP- und HTTPS-Sicherungen automatisch ein case-sensitives APFS-Abbild. Verschlüsselte Sicherungen verwenden es als Arbeitsvolume und schreiben weiter ins gewählte Archiv. Lesbare Sicherungen speichern betroffene Stände in `Sicherungsstände.apfs.sparsebundle` im selben Profilordner. Die App hängt das Abbild bei Bedarf ein und zeigt seine Stände zusammen mit den bisherigen Sicherungsordnern an. Beim Wiederherstellen solcher Ordner ist ein Ziel erforderlich, das die unterschiedlichen Schreibweisen getrennt speichern kann.

Kann das Dateisystem zwei kanonisch gleiche Unicode-Namen nicht unterscheiden, speichert DIRSCHL Backup beide Einträge. Einer bekommt einen eindeutigen Namen mit dem Präfix `DIRSCHL-Unicode-`. Die Datei `file-names.json` neben `site` enthält die Zuordnung von den exakten Serverpfaden zu den gespeicherten Pfaden. Bei einer Wiederherstellung auf dem Mac bleiben die unterscheidbaren Namen erhalten.

Der Tab **Dateien** öffnet links den zuletzt gewählten Mac-Ordner oder beim ersten Öffnen das Startvolume. Das Menü am Ordnersymbol führt auch direkt zum Startvolume und zum Benutzerordner. Über **Sicherung** lässt sich dort auch ein Sicherungsstand durchsuchen. Rechts zeigen SSH, SFTP, **HTTPS Stream** und FTPS den aktuellen Serverordner. Jede Spalte hat oben einen eigenen Schalter für ihren Ordnerbaum. Die Pfeile zwischen den Spalten kopieren die Auswahl in die angezeigte Richtung. Ein Klick auf **Name**, **Größe** oder **Geändert** sortiert die Liste. Ein weiterer Klick kehrt die Reihenfolge um. **Neuer Ordner …** steht per Rechtsklick in der Liste oder auf der halben Leerzeile unter dem letzten Eintrag bereit.

Der Ordnerbaum zeigt nur Verzeichnisse. Dateien findest du in der Liste darunter. **Umbenennen** im Kontextmenü öffnet die Eingabe direkt in der Baum- oder Tabellenzeile. Unter **Einstellungen** kannst du das Erscheinungsbild auf **System**, **Hell** oder **Dunkel** setzen und Dateiendungen ein- oder ausblenden.

Ordner aus Mac, Sicherung und Server lassen sich pro Website-Profil per Rechtsklick als Favoriten festlegen. Ihre blauen Schaltflächen stehen unter der jeweiligen Liste, für den Server rechtsbündig. Die Transferpfeile sitzen unten an der Mittellinie. Ein Klick öffnet den Ordner. Per Rechtsklick lässt sich ein Favorit entfernen. Ziehe einen Favoriten an die linke oder rechte Kante eines anderen, um ihn davor oder dahinter einzusortieren. Beim Ziehen von Dateien auf einen beschreibbaren Favoritenordner verschiebt die App lokale Dateien innerhalb des Macs und kopiert zwischen Mac, Sicherung und Server, soweit der gewählte Zugang dies unterstützt.

Dateien und Ordner auf dem Mac oder Server lassen sich direkt in der Namensspalte umbenennen. **Umbenennen** im Kontextmenü wählen oder nach dem Auswählen mit kurzer Pause erneut auf den Namen klicken. Enter speichert den Namen, Escape bricht ab. Die Favoriten auf den Ordner und seine Unterordner folgen der Änderung automatisch. Über SSH benötigt die Aktion PHP auf dem Server. Für HTTPS die aktuelle Connector-Datei mit Upload-Freigabe installieren.

Ziehen zwischen Mac und Server kopiert die Auswahl. Ziehen in einen Ordner derselben Seite verschiebt sie, soweit die Dateiseite das Verschieben anbietet. Mit eingerichtetem direktem HTTPS-Connector laufen Serverordnerlisten, Dateivorschau und Downloads zum Mac über HTTPS. Bei einem Fehler in diesen Aktionen meldet die App die Ursache. Ältere Connectoren liefern die benötigten Änderungszeiten über das HTTPS-Inventar. Bei FTPS-Profilen laufen Uploads und Änderungen auf dem Server über FTPS. Das Kontextmenü bietet dort **Verschieben** zwischen Mac und Server und prüft vor dem Löschen zuerst die Kopie am Ziel. Sicherungsstände lassen sich auch bei aktiver Verschlüsselung ohne vollständige Rücksicherung durchsuchen.

## Bauen und prüfen

Der Build setzt Apple Silicon, macOS 14 oder neuer und Apple-Entwicklerwerkzeuge voraus. Er prüft die SHA-256-Prüfsummen für restic 0.20.0 und die portable Python-Laufzeit von Astral. Die fertige App bringt die Python-Laufzeit und ihre Lizenzhinweise mit. Liegt genau eine gültige Apple-Development-Identität vor, signiert der Build die App damit. Bei mehreren Identitäten lässt sich die gewünschte mit `DIRSCHL_BACKUP_SIGNING_IDENTITY` auswählen. Als lokaler Ersatz steht die Ad-hoc-Signatur zur Verfügung.

Der offizielle Release-Build benötigt eine Developer-ID-Application-Identität in `DIRSCHL_BACKUP_SIGNING_IDENTITY`, ein Notarisierungsprofil in `DIRSCHL_BACKUP_NOTARY_PROFILE` und den Sparkle-Schlüssel des Kontos `dirschl-backup.release` im macOS-Schlüsselbund. `scripts/build-release.sh` erzeugt die Downloads, den signierten Update-Feed und die Prüfsummen unter `.build/releases/`. Alternativ nimmt das Skript die bereits mit Xcode notarisierte App als Argument entgegen. Die öffentliche Feed-Adresse bleibt bei `https://www.dirschl.com/updates/dirschl-backup/appcast.xml`. Zuerst werden die passenden Dateien im GitHub-Release bereitgestellt. Danach wird der signierte Feed unverändert auf dirschl.com übernommen.

Ein lokaler Build kann Sparkle über `DIRSCHL_BACKUP_UPDATE_FEED` und `DIRSCHL_BACKUP_UPDATE_PUBLIC_KEY` aktivieren. Verwende für eigene Veröffentlichungen einen eigenen Feed und ein eigenes Schlüsselpaar.

```sh
./build.sh
python3 tests/smoke.py
python3 tests/direct-connector.py
python3 tests/case-sensitive.py
python3 tests/file-browser.py
python3 tests/file-manager.py
```

### Mitgelieferte Komponenten

Der Build bezieht [restic 0.20.0](https://github.com/restic/restic/tree/v0.20.0), [WP-CLI 2.12.0](https://github.com/wp-cli/wp-cli-bundle/tree/v2.12.0), [Argon2 20190702](https://github.com/P-H-C/phc-winner-argon2/tree/20190702) und die [Python-Laufzeit von Astral](https://github.com/astral-sh/python-build-standalone/tree/20261201). Release-Builds mit Updates enthalten [Sparkle 2.10.1](https://github.com/sparkle-project/Sparkle/tree/2.10.1). Die zugehörigen Lizenztexte liegen im App-Infodialog unter **Open-Source-Lizenzen**. ClamAV wird separat installiert und anschließend von DIRSCHL Backup für lokale Scans verwendet.
