#!/usr/bin/env python3
"""Exercise Swift's real subprocess reply parser with the released Python engine."""
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

project=Path(__file__).resolve().parents[1]
bundle=Path(os.environ.get('DIRSCHL_BACKUP_BUNDLE',project/'App'/'DIRSCHL Backup.app'))
identifier='ba91eb5b-1e43-4fc6-8810-fbf71614beda'
snapshot='plain-'+'a'*32
source=(project/'Sources'/'BackupApp.swift').read_text()
entry='@main\nstruct DirschlBackupEntry'
assert source.count(entry)==1
source=source.replace(entry, 'struct DirschlBackupEntry', 1)
driver=r"""
final class FooterTestRows: NSObject, NSTableViewDataSource {
    func numberOfRows(in tableView: NSTableView) -> Int { 12 }
}

@main
struct BrowserReplyTest {
    @MainActor
    static func main() throws {
        var profile = Profile(name: "Browser Reply")
        profile.id = UUID(uuidString: "ba91eb5b-1e43-4fc6-8810-fbf71614beda")!
        profile.transport = .local
        profile.databaseMode = .none
        let destination = CommandLine.arguments[1]

        let alpha = VaultEntry(name: "Alpha", group: "Agentur", notes: "synthetische Notiz")
        let zeta = VaultEntry(name: "Zeta", group: "Agentur")
        let other = VaultEntry(name: "Beta", group: "Privat")
        let emptySearch = ProfileListSearch("  ")
        let defaultThreshold = ProfileListSearch.defaultThreshold
        precondition(defaultThreshold == 20 && !emptySearch.showsField(count: 19, threshold: defaultThreshold))
        precondition(emptySearch.showsField(count: 20, threshold: defaultThreshold))
        precondition(emptySearch.showsField(count: 4, threshold: 4) && !emptySearch.showsField(count: 4, threshold: 5))
        let searchProfile = Profile(name: "Café am Inn", group: "Vereine", websiteURL: "https://example.net/",
                                    transport: .ftps, host: "files.example.org")
        precondition(ProfileListSearch("  CAFE ").matches(searchProfile))
        precondition(ProfileListSearch("Vereine").matches(searchProfile))
        precondition(ProfileListSearch("example.net").matches(searchProfile))
        precondition(ProfileListSearch("files.example").matches(searchProfile))
        precondition(ProfileListSearch("Agentur").matches(alpha) && !ProfileListSearch("Agentur").matches(other))
        precondition(ProfileListSearch("ALPHA").matches(alpha) && !ProfileListSearch("synthetische Notiz").matches(alpha))
        precondition(ProfileListSearch("Agentur").showsField(count: 1, threshold: defaultThreshold))
        var keys = KeysArchive()
        try keys.save(zeta, original: nil)
        try keys.save(alpha, original: nil)
        try keys.save(other, original: nil)
        precondition(keys.groups == ["Agentur", "Privat"])
        precondition(keys.sortedEntries(in: "Agentur").map(\.id) == [alpha.id, zeta.id])
        precondition(!keys.move(alpha.id, relativeTo: other.id, edge: .before))
        precondition(keys.move(zeta.id, relativeTo: alpha.id, edge: .before))
        keys = try JSONDecoder().decode(KeysArchive.self, from: JSONEncoder().encode(keys))
        precondition(keys.sortedEntries(in: "Agentur").map(\.id) == [zeta.id, alpha.id])
        var movedKey = zeta
        movedKey.group = "Privat"
        try keys.save(movedKey, original: zeta)
        precondition(keys.sortedEntries(in: "Privat").map(\.id) == [other.id, zeta.id])
        try keys.remove(movedKey)
        precondition(keys.entry(zeta.id) == nil && keys.entry(alpha.id)?.notes == alpha.notes)

        do {
            let folder = URL(fileURLWithPath: destination, isDirectory: true)
            let profile = Profile(name: "transfer.example.org", transport: .ftps, host: "transfer.example.org",
                                  user: "fixture-user", root: "/public", databaseMode: .directTLS,
                                  dbName: "fixture-db", dbUser: "fixture-db-user")
            let types: [TransferCredential: String] = [.ftp: "fixture-file-secret", .db: "fixture-db-secret"]
            let incoming = TransferPayload(profiles: [TransferProfile(profile: profile, credentials: types)],
                                           keys: keys, archivePassword: "fixture-archive-secret")
            let password = "fixture portable passphrase"
            let file = try AccessTransferFile(payload: incoming, password: password)
            let encrypted = try JSONEncoder().encode(file)
            let second = try JSONEncoder().encode(AccessTransferFile(payload: incoming, password: password))
            precondition(encrypted != second)
            for value in ["transfer.example.org", "fixture-file-secret", "fixture-archive-secret", alpha.notes] {
                precondition(!String(decoding: encrypted, as: UTF8.self).contains(value))
            }
            let decoded = try AccessTransferFile.decode(encrypted)
            let restored = try decoded.unlock(password: password)
            precondition(restored.profiles.first?.credentials == types && restored.keys.entry(alpha.id) == alpha)
            precondition((try? decoded.unlock(password: "wrong")) == nil)
            var envelope = try JSONSerialization.jsonObject(with: encrypted) as! [String: Any]
            var ciphertext = Data(base64Encoded: envelope["sealed"] as! String)!
            ciphertext[ciphertext.count - 1] ^= 1
            envelope["sealed"] = ciphertext.base64EncodedString()
            let damaged = try AccessTransferFile.decode(JSONSerialization.data(withJSONObject: envelope))
            precondition((try? damaged.unlock(password: password)) == nil)
            let plain = try JSONEncoder().encode(AccessTransferFile(payload: incoming, password: nil))
            precondition(String(decoding: plain, as: UTF8.self).contains("fixture-db-secret"))
            let fileURL = folder.appendingPathComponent("transfer-fixture.json")
            try AccessTransferFile.write(plain, to: fileURL)
            let mode = try FileManager.default.attributesOfItem(atPath: fileURL.path)[.posixPermissions] as? NSNumber
            precondition(mode?.intValue == 0o600)
            let plan = try TransferImport(restored, profiles: [profile], keys: keys) { account in
                account == TransferCredential.ftp.account(profile.id) ? "keep-this" : ""
            }
            precondition(plan.rows.first { $0.id == .credential(profile.id, .ftp) }?.status == .conflict)
            precondition(plan.rows.first { $0.id == .credential(profile.id, .db) }?.status == .available)
            var moved = profile
            moved.root = "/different"
            let mismatched = try TransferImport(restored, profiles: [moved], keys: keys) { _ in "" }
            precondition(mismatched.rows.first { $0.id == .credential(profile.id, .ftp) }?.status == .unavailable)
            precondition(mismatched.rows.first { $0.id == .credential(profile.id, .db) }?.status == .available)
        }

        let measuredAt = Date(timeIntervalSince1970: 100)
        func storageRow(_ bytes: Int64?, id: String? = nil, status: ProfileArchiveOverview.Status,
                        machine: Profile = Profile(name: "Storage"), measured: Date? = nil) -> ProfileOverviewRow {
            ProfileOverviewRow(profile: machine, archive: ProfileArchiveOverview(status: status),
                               measurement: bytes.map { ProfileArchiveMeasurement(bytes: $0, time: measured ?? measuredAt,
                                                                                   storageID: id) },
                               count: nil, latest: nil, next: nil)
        }
        var storageOnly = Profile(name: "Cloud")
        storageOnly.transport = .s3
        let total = ProfileBackupStorageTotal(rows: [
            storageRow(100, id: "shared", status: .available),
            storageRow(80, id: "shared", status: .offline, measured: Date(timeIntervalSince1970: 50)),
            storageRow(30, id: "independent", status: .offline),
            storageRow(10, status: .offline), // Older cached measurements lack a physical storage identity.
            storageRow(nil, status: .noDestination),
            storageRow(nil, status: .unavailable, machine: storageOnly),
        ])
        precondition(total.bytes == 130 && total.unmeasuredProfiles == 1 && total.includesLastMeasurements)
        precondition(ProfileBackupStorageTotal(rows: [storageRow(nil, status: .offline)]).bytes == nil)
        precondition(ProfileBackupStorageTotal(rows: [storageRow(nil, status: .noDestination)]).bytes == 0)
        precondition(ProfileOverviewRow.countText(0) == "—" && ProfileOverviewRow.countText(nil) == "—")

        let scopeDate = ISO8601DateFormatter().date(from: "2026-12-04T10:00:00Z")!
        let nextDate = Calendar.current.date(byAdding: .day, value: 3, to: scopeDate)!
        var classified = Profile(name: "matomo.example.org", databaseMode: .matomo)
        precondition(classified.kindForDisplay == .matomo && classified.publicWebsiteURL?.absoluteString == "https://matomo.example.org")
        classified.websiteURL = "https://example.org/stats/"
        precondition(classified.publicWebsiteURL?.absoluteString == "https://example.org/stats/")
        classified.websiteURL = "https://user:password@example.org"
        precondition(classified.publicWebsiteURL == nil)
        let complete = Snapshot(id: "complete", time: "2026-12-04T10:00:00Z", tag: "dateien-und-datenbank")
        classified.kind = .applicationWithDatabase
        precondition(!classified.canPreview(complete))
        classified.kind = .wordpress
        precondition(classified.canPreview(complete))
        classified.automaticBackupEnabled = true
        classified.automaticBackupIntervalDays = 3
        classified.backupContent = .database
        classified.lastBackup = scopeDate
        precondition(classified.nextBackupScope(in: [], now: scopeDate) == .databaseOnly)
        classified.pendingBackupScope = .filesOnly
        precondition(classified.nextBackupScope(in: [], now: scopeDate) == .filesOnly)
        precondition(classified.configuredBackupContent.scope == .databaseOnly)
        precondition(classified.scheduledBackupDate(lastSuccess: nil, defaultDays: 7, legacyServiceEnabled: false) == nextDate)
        classified.automaticBackupEnabled = false
        precondition(classified.scheduledBackupDate(lastSuccess: nil, defaultDays: 7, legacyServiceEnabled: true) == nil)
        precondition(!classified.includesInBackupBatch)
        var weekly = Profile(name: "Weekly", databaseMode: .none)
        weekly.nextRun = nextDate
        precondition(weekly.scheduledBackupDate(lastSuccess: nil, defaultDays: 2, legacyServiceEnabled: false) == nextDate)
        let oldProfile = Profile(name: "Old")
        precondition(!oldProfile.automaticBackupIsEnabled(legacyServiceEnabled: false) && oldProfile.includesInBackupBatch)

        var dbProfile = Profile(name: "Sicherungsumfang")
        dbProfile.databaseMode = .wordpressHTTPS
        dbProfile.wordpressURL = "https://example.test/"
        let freshDB = Snapshot(id: "recent", time: "2026-12-04T09:00:00Z", tag: "nur-datenbank",
                               databaseDate: "2026-12-03T11:00:00Z", databaseIdentity: dbProfile.databaseIdentity)
        let staleDB = Snapshot(id: "older", time: "2026-12-04T09:00:00Z", tag: "dateien-und-datenbank",
                               databaseDate: "2026-11-29T10:00:00Z")
        let files = Snapshot(id: "files", time: "2026-12-04T09:30:00Z", tag: "nur-dateien")
        precondition(!freshDB.containsFiles && files.containsFiles && freshDB.scope == "Datenbank")
        precondition(complete.localSaveTitle == localized("DB und Daten lokal speichern"))
        precondition(freshDB.localSaveTitle == localized("DB lokal speichern"))
        precondition(files.localSaveTitle == localized("Daten lokal speichern"))
        do {
            let settingsURL = URL(fileURLWithPath: destination).appending(path: "snapshot-navigation.json")
            var view = ProfileWorkspace(pane: .restore, snapshot: complete.id, macPath: "local", archivePath: "old",
                                        serverPath: "uploads", expandedArchive: ["", "old"])
            let workspace = WorkspaceViewSettings(views: [profile.id.uuidString: view])
            try JSONEncoder().encode(Settings(profiles: [profile], workspace: workspace)).write(to: settingsURL)
            let model = BackupModel(settingsURL: settingsURL, runsInBackground: true)
            model.snapshots[profile.id] = [complete, freshDB, files]
            model.openSnapshotFiles(freshDB, for: profile.id)
            precondition(model.profilePane(for: profile) == .restore && model.profileView(profile.id) == view)
            model.openSnapshotFiles(files, for: profile.id)
            view.pane = .files
            view.showsArchive = true
            view.snapshot = files.id
            view.archivePath = ""
            view.expandedArchive = [""]
            precondition(model.profilePane(for: profile) == .files && model.profileView(profile.id) == view)
            model.keepsProfilePane = true
            model.setProfilePane(.restore, for: profile.id)
            model.openSnapshotFiles(complete, for: profile.id)
            precondition(model.workspace.sharedProfilePane == .files && model.profileView(profile.id).snapshot == complete.id)
        }
        precondition(dbProfile.nextBackupScope(in: [files, freshDB], now: scopeDate) == .filesOnly)
        precondition(dbProfile.nextBackupScope(in: [files, staleDB], now: scopeDate) == .all)
        dbProfile.pausedBackup = true
        let legacyDB = Snapshot(id: "old-format", time: "2026-12-03T14:46:24.767071+00:00", tag: "dateien-und-datenbank")
        precondition(dbProfile.nextBackupScope(in: [legacyDB], now: scopeDate) == .filesOnly)
        precondition(dbProfile.nextBackupScope(in: [staleDB], now: scopeDate) == .all)
        dbProfile.pendingBackupScope = .all
        precondition(dbProfile.nextBackupScope(in: [legacyDB], now: scopeDate) == .all)
        dbProfile.pendingBackupScope = nil
        dbProfile.wordpressURL = "https://new-site.test/"
        precondition(dbProfile.nextBackupScope(in: [freshDB], now: scopeDate) == .all)
        dbProfile.pendingBackupScope = BackupScope(database: true, files: false)
        precondition(dbProfile.nextBackupScope(in: [freshDB], now: scopeDate) == dbProfile.pendingBackupScope)
        precondition(!BackupScope(database: false, files: false).hasSelection)

        func list(_ directory: String, action: String = "browseArchive") throws -> [BrowserEntry] {
            let request = Request(action: action, profile: profile, destination: destination,
                                  repositoryPassword: "", ftpPassword: "", databasePassword: "",
                                  snapshot: "plain-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", restoreDestination: nil,
                                  directory: directory)
            let result = try runEngine(request, control: JobControl()) { _ in }
            guard let entries = result.entries else { throw AppError("Missing browser entries") }
            return entries
        }

        let entries = try list("")
        precondition(entries.map(\.name) == ["leer", "index.html"])
        precondition(entries[1].displayName(showsFileExtensions: true) == "index.html")
        precondition(entries[1].displayName(showsFileExtensions: false) == "index")
        let dottedFolder = BrowserEntry(path: "uploads.v2", name: "uploads.v2", directory: true, size: nil, modified: nil)
        let hiddenFile = BrowserEntry(path: "wp/.htaccess", name: ".htaccess", directory: false, size: nil, modified: nil)
        precondition(dottedFolder.displayName(showsFileExtensions: false) == "uploads.v2")
        precondition(hiddenFile.displayName(showsFileExtensions: false) == ".htaccess" && hiddenFile.parentDirectory == "wp")
        precondition(entries[0].directory && entries[1].size == 4)
        func entry(_ name: String, size: Int64 = 10, time: Double = 10, directory: Bool = false) -> BrowserEntry {
            BrowserEntry(path: "wp/" + name, name: name, directory: directory, size: directory ? nil : size, modified: time)
        }
        let differences = SyncedFolderDifferences(
            archive: [entry("alt.php"), entry("plugin.php"), entry("gleich.php", time: 10.5), entry("ordner", directory: true)],
            server: [entry("neu.php"), entry("plugin.php", size: 12), entry("gleich.php"), entry("ordner", time: 20, directory: true)],
            directory: "wp"
        )
        precondition(differences.count == 3)
        precondition(differences.archive == [Data("wp/alt.php".utf8): .archiveOnly, Data("wp/plugin.php".utf8): .changedInSync])
        precondition(differences.server == [Data("wp/neu.php".utf8): .serverOnly, Data("wp/plugin.php".utf8): .changedInSync])
        let sameNameOtherKind = SyncedFolderDifferences(archive: [entry("a", directory: true)], server: [entry("a")], directory: "wp")
        precondition(sameNameOtherKind.count == 1 && sameNameOtherKind.server[Data("wp/a".utf8)] == .changedInSync)
        let distinctNames = SyncedFolderDifferences(archive: [entry("café.php")], server: [entry("cafe\u{301}.php")], directory: "wp")
        precondition(distinctNames.count == 2)
        let before = [entry("ordner", directory: true), entry("ordner/tief/vorher"), entry("weg", directory: true),
                      entry("weg/datei"), entry("woanders", directory: true), entry("woanders/datei")]
        let after = [entry("ordner", directory: true), entry("ordner/tief/nachher"), entry("neu", directory: true),
                     entry("leer", directory: true), entry("hier", directory: true), entry("hier/datei")]
        let history = BackupPathHistory(snapshotID: "test", address: [], moves: [.init(source: "wp/woanders", target: "wp/hier")])
        let recursive = SyncedFolderDifferences(archive: before, server: after, directory: "wp", latest: true, moves: history)
        precondition(recursive.count == 4)
        precondition(recursive.server == [Data("wp/ordner".utf8): .modified, Data("wp/neu".utf8): .missing, Data("wp/leer".utf8): .missing])
        precondition(recursive.archive == [Data("wp/ordner".utf8): .modified, Data("wp/weg".utf8): .archiveOnly])
        let recursiveEntries = try list("", action: "compareArchiveTree")
        precondition(Set(recursiveEntries.map(\.path)) == ["leer", "index.html"])
        var savedView = try JSONDecoder().decode(ProfileWorkspace.self, from: JSONEncoder().encode(ProfileWorkspace()))
        precondition(savedView.syncArchiveFolder == nil)
        savedView.syncArchiveFolder = true
        let decodedView = try JSONDecoder().decode(ProfileWorkspace.self, from: JSONEncoder().encode(savedView))
        precondition(decodedView.syncArchiveFolder == true)
        let empty = try list("leer")
        precondition(empty.isEmpty)
        let examples = [
            BrowserEntry(path: "Ordner", name: "Ordner", directory: true, size: nil, modified: nil),
            BrowserEntry(path: "a10", name: "a10", directory: false, size: 2, modified: nil),
            BrowserEntry(path: "a2", name: "a2", directory: false, size: 10, modified: 8),
        ]
        precondition(BrowserSort().ordered(examples).map(\.path) == ["Ordner", "a2", "a10"])
        precondition(BrowserSort(ascending: false).ordered(examples).map(\.path) == ["Ordner", "a10", "a2"])
        precondition(BrowserSort(column: .size).ordered(examples).map(\.path) == ["Ordner", "a10", "a2"])
        precondition(BrowserSort(column: .date, ascending: false).ordered(examples).map(\.path) == ["Ordner", "a2", "a10"])
        let oldSettings = try JSONDecoder().decode(Settings.self, from: Data(#"{"profiles":[],"destination":""}"#.utf8))
        precondition(oldSettings.workspace == nil)
        let oldCheckPane = try JSONDecoder().decode(ProfilePane.self, from: Data(#""Verbindung prüfen""#.utf8))
        let encodedProfilePane = try JSONEncoder().encode(ProfilePane.profile)
        precondition(oldCheckPane == .profile && String(decoding: encodedProfilePane, as: UTF8.self) == #""Profil""#)
        let legacyAccess = Profile(name: "Zugänge", host: "ssh.example.com", user: "shell-user",
                                   sshAlias: "site-shell", port: 2222, root: "/srv/site")
        let legacyData = try JSONEncoder().encode(legacyAccess)
        var access = try JSONDecoder().decode(Profile.self, from: legacyData)
        precondition(access.savedFileAccess == nil && access.user == "shell-user")
        access.fileTransport = .ftps
        precondition(access.host.isEmpty && access.user.isEmpty && access.port == nil && access.root.isEmpty)
        access.host = "ftp.example.com"
        access.user = "ftp-user"
        access.port = 990
        access.implicitTLS = true
        access.root = "/httpdocs"
        access.fileTransport = .ssh
        precondition(access.host == "ssh.example.com" && access.user == "shell-user" && access.port == 2222)
        precondition(access.root == "/srv/site" && access.sshAlias == "site-shell" && access.implicitTLS == nil)
        access.fileTransport = .https
        precondition(access.connectorAccess(via: .ssh)?.user == "shell-user")
        precondition(access.connectorAccess(via: .ftps)?.user == "ftp-user")
        access.directConnectorIdentity = "https-check"
        access.directConnectorUploads = true
        let savedAccess = try JSONEncoder().encode(access)
        access = try JSONDecoder().decode(Profile.self, from: savedAccess)
        access.fileTransport = .ftps
        precondition(access.directConnectorIdentity == nil)
        access.directConnectorIdentity = "ftps-check"
        access.directConnectorEnabled = true
        precondition(access.host == "ftp.example.com" && access.user == "ftp-user" && access.port == 990)
        precondition(access.root == "/httpdocs" && access.implicitTLS == true)
        access.user = "updated-ftp-user"
        access.fileTransport = .ftps
        precondition(access.user == "updated-ftp-user")
        access.fileTransport = .ssh
        precondition(access.user == "shell-user")
        access.fileTransport = .ftps
        precondition(access.user == "updated-ftp-user")
        let request = Request(action: "probe", profile: access, destination: "", repositoryPassword: "",
                              ftpPassword: "", databasePassword: "", snapshot: nil, restoreDestination: nil)
        let wire = try JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as! [String: Any]
        let activeProfile = wire["profile"] as! [String: Any]
        precondition(activeProfile["user"] as? String == "updated-ftp-user" && activeProfile["root"] as? String == "/httpdocs")
        access.fileTransport = .https
        precondition(access.directConnectorIdentity == "https-check" && access.directConnectorUploads == true)
        access.fileTransport = .ftps
        precondition(access.directConnectorIdentity == "ftps-check" && access.usesDirectConnector)

        var legacyHTTPS = Profile(name: "Alter Connector", transport: .https, host: "previous.example.com",
                                  user: "previous-user", root: "/www/website")
        precondition(legacyHTTPS.connectorAccess(via: .ssh) == nil)
        legacyHTTPS.sshAlias = "previous-shell"
        precondition(legacyHTTPS.connectorAccess(via: .ssh)?.root == "/www/website")
        legacyHTTPS.fileTransport = .ftps
        precondition(legacyHTTPS.user.isEmpty && legacyHTTPS.root.isEmpty)
        legacyHTTPS.user = "set-up-ftps"
        legacyHTTPS.fileTransport = .https
        precondition(legacyHTTPS.connectorAccess(via: .ssh)?.user == "previous-user")
        legacyHTTPS.fileTransport = .ssh
        precondition(legacyHTTPS.root == "/www/website" && legacyHTTPS.user == "previous-user")
        legacyHTTPS.fileTransport = .ftps
        precondition(legacyHTTPS.user == "set-up-ftps")

        let view = ProfileWorkspace(pane: .files, showsArchive: true, snapshot: "plain-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                                    archivePath: "leer", serverPath: "uploads", serverSort: BrowserSort(column: .size, ascending: false),
                                    expandedArchive: ["", "leer"], favorites: [
                                        BrowserFavorite(side: .local, path: destination, snapshot: nil),
                                        BrowserFavorite(side: .archive, path: "leer", snapshot: "plain-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
                                        BrowserFavorite(side: .remote, path: "uploads", snapshot: nil),
                                    ])
        let workspace = WorkspaceViewSettings(selectedProfile: profile.id, profileSidebarWidth: 345,
                                              macRoot: destination, folderTree: true,
                                              sourceFolderTree: false, serverFolderTree: true,
                                              views: [profile.id.uuidString: view], fileDivider: 0.6)
        let saved = SavedWorkspace(settings: Settings(profiles: [profile], destination: destination, workspace: workspace))
        let decoded = try JSONDecoder().decode(SavedWorkspace.self, from: JSONEncoder().encode(saved))
        precondition(decoded.version == 1 && decoded.settings.workspace == workspace)
        var existingProfile = profile
        existingProfile.name = "Lokal bearbeitet"
        let extra = Profile(name: "Zusätzliche Website")
        let restored = try decoded.restored(over: Settings(profiles: [extra, existingProfile]))
        precondition(restored.workspace == workspace && restored.destination == destination)
        precondition(restored.profiles.map(\.name) == ["Lokal bearbeitet", "Zusätzliche Website"])
        var oldWorkspace = saved
        oldWorkspace.settings.workspace?.profileSidebarWidth = nil
        let restoredWidth = try oldWorkspace.restored(over: saved.settings).workspace?.profileSidebarWidth
        precondition(restoredWidth == 345)
        var renamed = workspace
        renamed.views[extra.id.uuidString] = view
        renamed.views[profile.id.uuidString]?.favorites?.append(BrowserFavorite(side: .remote, path: "uploads/2026", snapshot: nil))
        renamed.views[profile.id.uuidString]?.favorites?.append(BrowserFavorite(side: .remote, path: "uploads-alt", snapshot: nil))
        renamed.renameFavorites(on: .remote, profile: profile.id, from: "uploads", to: "Material")
        precondition(renamed.views[profile.id.uuidString]?.favorites?.filter { $0.side == .remote }.map(\.path)
                     == ["Material", "Material/2026", "uploads-alt"])
        precondition(renamed.views[extra.id.uuidString] == view)
        renamed.renameFavorites(on: .local, profile: profile.id, from: destination, to: destination + "-neu")
        precondition(renamed.views[profile.id.uuidString]?.favorites?.first?.path == destination + "-neu")
        precondition(renamed.views[extra.id.uuidString]?.favorites?.first?.path == destination + "-neu")
        var reordered = renamed.views[profile.id.uuidString]!
        let serverFavorites = reordered.favorites!.filter { $0.side == .remote }
        let sourceFavorites = reordered.favorites!.filter { $0.side != .remote }
        precondition(reordered.moveFavorite(serverFavorites[2], relativeTo: serverFavorites[0], after: false))
        precondition(reordered.favorites!.filter { $0.side == .remote } == [serverFavorites[2], serverFavorites[0], serverFavorites[1]])
        precondition(reordered.moveFavorite(serverFavorites[2], relativeTo: serverFavorites[1], after: true))
        precondition(reordered.favorites!.filter { $0.side == .remote } == serverFavorites)
        precondition(reordered.favorites!.filter { $0.side != .remote } == sourceFavorites)
        precondition(!reordered.moveFavorite(serverFavorites[0], relativeTo: sourceFavorites[0], after: true))
        precondition(!reordered.moveFavorite(serverFavorites[0], relativeTo: serverFavorites[1], after: false))

        var cappedFavorites = ProfileWorkspace()
        for index in 0..<ProfileWorkspace.favoriteLimit {
            precondition(cappedFavorites.addFavorite(BrowserFavorite(side: .remote, path: "Ordner \(index)", snapshot: nil)))
        }
        precondition(!cappedFavorites.addFavorite(BrowserFavorite(side: .remote, path: "Weiterer Ordner", snapshot: nil)))
        precondition(cappedFavorites.addFavorite(BrowserFavorite(side: .archive, path: "Ordner", snapshot: view.snapshot)))
        precondition(cappedFavorites.addFavorite(BrowserFavorite(side: .local, path: destination, snapshot: nil)))
        precondition(!cappedFavorites.addFavorite(BrowserFavorite(side: .local, path: destination, snapshot: nil)))

        let otherProfile = UUID()
        var shared = WorkspaceViewSettings()
        shared.systemFavorites = [BrowserFavorite(side: .local, path: "/system", snapshot: nil, system: true, file: true)]
        shared.views[profile.id.uuidString] = cappedFavorites
        shared.views[profile.id.uuidString]?.macFavoriteOrder = [destination, "/system"]
        precondition(shared.macFavorites(for: profile.id).map(\.path) == [destination, "/system"])
        precondition(shared.macFavorites(for: otherProfile).map(\.path) == ["/system"])
        precondition(shared.macFavorites(for: otherProfile).first?.system == true)
        precondition(shared.macFavorites(for: otherProfile).first?.file == true)
        for index in 0..<8 {
            precondition(shared.views[profile.id.uuidString]!.addFavorite(.init(side: .local, path: "/favorite/\(index)", snapshot: nil)))
        }
        precondition(shared.macFavorites(for: profile.id).count == 10)
        precondition(!shared.canAddSystemFavorite("/one-more"))
        precondition(shared.canAddSystemFavorite(destination))
        shared.renameFavorites(on: .local, profile: otherProfile, from: "/system", to: "/renamed")
        let decodedShared = try JSONDecoder().decode(WorkspaceViewSettings.self, from: JSONEncoder().encode(shared))
        precondition(decodedShared.macFavorites(for: otherProfile).map(\.path) == ["/renamed"])
        precondition(decodedShared.macFavorites(for: otherProfile).first?.file == true)
        precondition(decodedShared.macFavorites(for: profile.id).prefix(2).map(\.path) == [destination, "/renamed"])

        let row = FavoriteRow()
        for count in 1...ProfileWorkspace.favoriteLimit {
            let frames = row.frames(count: count, in: 310)
            precondition(frames.count == count && frames.first?.minX == 0)
            let rows = Dictionary(grouping: frames, by: \.minY)
            precondition(rows.count == (count > 5 ? 2 : 1))
            if count > 5 {
                precondition(rows[0]?.count == count / 2 && rows[53]?.count == count - count / 2)
            }
            for frames in rows.values {
                precondition(frames.first?.minX == 0 && abs(frames.last!.maxX - 310) < 0.01)
                precondition(frames.allSatisfy { $0.height == (count > 5 ? 48 : 60) && $0.width == frames.first?.width })
            }
        }
        precondition(row.frames(count: 4, in: 190).filter { $0.minY == 0 }.count == 2)
        let compactRow = FavoriteRow(compact: true)
        precondition(compactRow.frames(count: 5, in: 310).allSatisfy { $0.height == 48 && $0.minY == 0 })
        var pane = ManagerPaneState()
        pane.listings[""] = entries
        pane.listings["leer"] = empty
        pane.path = "leer"
        pane.reveal(pane.path)
        precondition(pane.expanded == ["", "leer"] && pane.parentPath == "")
        pane.beginLoading(cached: pane.listings[""]!)
        precondition(pane.entries.map(\.name) == ["leer", "index.html"])
        let generation = pane.generation
        pane.resetListings(for: ["another-snapshot"])
        precondition(pane.listings.isEmpty && pane.expanded == [""] && pane.generation != generation)
        let session = UUID()
        let one = ManagerDrag(session:session,side:.remote,directory:"uploads",paths:["uploads/a","uploads/b"])
        let two = ManagerDrag(session:session,side:.remote,directory:"uploads",paths:["uploads/b","uploads/c"])
        precondition(ManagerDrag.combined([one,two],in:session)?.paths == ["uploads/a","uploads/b","uploads/c"])
        precondition(ManagerDrag.combined([one,two],in:UUID()) == nil)
        let unchanged = EditFileStamp(modified: Date(timeIntervalSince1970: 1), size: 12, inode: 1)
        let changed = EditFileStamp(modified: Date(timeIntervalSince1970: 2), size: 12, inode: 2)
        var edit = RemoteEditSession(profileID: profile.id, address: profile.editAddress, path: "test.txt",
                                     file: URL(fileURLWithPath: destination), editor: URL(fileURLWithPath: "/Applications/TextEdit.app"),
                                     digest: "test", savedStamp: unchanged)
        let now = ContinuousClock.now
        precondition(edit.readyStamp(now: now, current: unchanged) == nil)
        precondition(edit.readyStamp(now: now, current: changed) == nil)
        precondition(edit.readyStamp(now: now + .milliseconds(500), current: changed) == nil)
        precondition(edit.readyStamp(now: now + .seconds(1), current: changed) == changed)
        edit.paused = true
        precondition(edit.readyStamp(now: now + .seconds(2), current: changed) == nil)
        _ = NSApplication.shared
        precondition(SnapshotAction.allCases.allSatisfy {
            NSImage(systemSymbolName: $0.symbol, accessibilityDescription: nil) != nil
        })
        let scroll = ManagerDropScrollView(frame: NSRect(x: 0, y: 0, width: 220, height: 110))
        let table = NSTableView(frame: scroll.contentView.bounds)
        let rows = FooterTestRows()
        table.dataSource = rows
        table.rowHeight = 24
        table.addTableColumn(NSTableColumn(identifier: NSUserInterfaceItemIdentifier("name")))
        scroll.documentView = table
        table.reloadData()
        scroll.fitDocumentHeight()
        let lastRowBottom = table.rect(ofRow: table.numberOfRows - 1).maxY
        precondition(table.frame.height == ceil(lastRowBottom + table.rowHeight / 2))
        precondition(table.row(at: NSPoint(x: 5, y: lastRowBottom + 6)) == -1)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 160),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = scroll
        let entry = entries[1]
        var submitted: [String] = []
        func manager(_ request: ManagerRenameRequest?, showsExtensions: Bool = true, favorites: Set<String> = [],
                     differences: [Data: BackupFileDifference] = [:]) -> ManagerNativeTable {
            ManagerNativeTable(entries: entries, selection: .constant([entry.path]), sort: .constant(BrowserSort()),
                               allowsDrop: false, payload: { _ in nil }, dropOperation: { _, _ in [] },
                               performDrop: { _, _ in false }, open: { _ in }, favoritePaths: favorites, actions: { _ in [] },
                               canRename: true, renameRequest: request, consumeRenameRequest: { _ in },
                               rename: { _, name in submitted.append(name) }, showsFileExtensions: showsExtensions,
                               backupDifferences: differences)
        }
        let coordinator = manager(nil).makeCoordinator()
        table.dataSource = coordinator
        table.delegate = coordinator
        table.reloadData()
        table.selectRowIndexes([1], byExtendingSelection: false)
        let cell = table.view(atColumn: 0, row: 1, makeIfNecessary: true) as! ManagerFileCell
        func beginRename() {
            coordinator.parent = manager(ManagerRenameRequest(side: .local, path: entry.path))
            coordinator.requestRename(in: table)
            RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        }
        beginRename()
        let editor = cell.label.currentEditor() as! NSTextView
        precondition(editor.selectedRange() == NSRange(location: 0, length: 5))
        editor.insertText("start", replacementRange: editor.selectedRange())
        func key(_ characters: String, code: UInt16) -> NSEvent {
            NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
                             windowNumber: window.windowNumber, context: nil, characters: characters,
                             charactersIgnoringModifiers: characters, isARepeat: false, keyCode: code)!
        }
        editor.keyDown(with: key("\r", code: 36))
        precondition(submitted == ["start.html"])
        beginRename()
        let cancelEditor = cell.label.currentEditor() as! NSTextView
        cancelEditor.insertText("cancel", replacementRange: cancelEditor.selectedRange())
        cancelEditor.keyDown(with: key("\u{1B}", code: 53))
        precondition(cell.label.currentEditor() == nil && cell.label.stringValue == entry.name)
        precondition(submitted == ["start.html"])
        let clickPoint = cell.label.convert(NSPoint(x: cell.label.bounds.midX, y: cell.label.bounds.midY), to: nil)
        func click(_ count: Int, at time: TimeInterval) {
            let event = NSEvent.mouseEvent(with: .leftMouseDown, location: clickPoint, modifierFlags: [], timestamp: time,
                                           windowNumber: window.windowNumber, context: nil, eventNumber: count,
                                           clickCount: count, pressure: 1)!
            coordinator.trackNameClick(event, in: table)?()
        }
        let interval = NSEvent.doubleClickInterval
        click(1, at: 1)
        click(1, at: 2 + interval)
        click(2, at: 2 + interval + 0.01)
        RunLoop.current.run(until: Date().addingTimeInterval(interval + 0.05))
        precondition(cell.label.currentEditor() == nil)
        click(1, at: 4 + interval)
        click(1, at: 5 + 2 * interval)
        RunLoop.current.run(until: Date().addingTimeInterval(interval + 0.05))
        precondition(cell.label.currentEditor() != nil)
        coordinator.cancelRename(in: table)
        coordinator.parent = manager(ManagerRenameRequest(side: .local, path: entry.path), showsExtensions: false)
        coordinator.requestRename(in: table)
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        precondition((cell.label.currentEditor() as? NSTextView)?.string == entry.name)
        coordinator.cancelRename(in: table)
        precondition(cell.label.stringValue == "index")
        let nameColumn = table.tableColumns[0]
        let ordinaryFolder = coordinator.tableView(table, viewFor: nameColumn, row: 0) as! ManagerFileCell
        precondition(ordinaryFolder.icon.contentTintColor == .secondaryLabelColor && ordinaryFolder.differenceBadge.isHidden)
        coordinator.parent = manager(nil, favorites: [entry.path], differences: [Data(entries[0].path.utf8): .modified])
        let changedFolder = coordinator.tableView(table, viewFor: nameColumn, row: 0) as! ManagerFileCell
        precondition(changedFolder.icon.contentTintColor == .labelColor && !changedFolder.differenceBadge.isHidden)
        precondition(changedFolder.differenceBadge.constraints.contains { $0.firstAttribute == .width && $0.constant == 14 })
        let favoredFile = coordinator.tableView(table, viewFor: nameColumn, row: 1) as! ManagerFileCell
        precondition(favoredFile.icon.contentTintColor == .systemBlue && favoredFile.differenceBadge.isHidden)
        let mkdir = ManagerFileAction(command: "mkdir", side: "local", directory: "", localRoot: destination, name: "Auswahl")
        precondition(mkdir.changesLocalFiles && !mkdir.changesServerFiles)
        precondition(mkdir.transferDirection == nil)
        for (command, side, expected) in [("copy", "local", FileTransferDirection.toServer),
                                          ("copy", "archive", .toServer), ("move", "remote", .toMac)] {
            precondition(ManagerFileAction(command: command, side: side, directory: "", localRoot: destination)
                .transferDirection == expected)
        }
        let mkdirRequest = Request(action: "manageFiles", profile: profile, destination: destination,
                                   repositoryPassword: "", ftpPassword: "", databasePassword: "",
                                   snapshot: nil, restoreDestination: nil, fileAction: mkdir)
        let created = try runEngine(mkdirRequest, control: JobControl()) { _ in }
        precondition(created.message?.contains("angelegt") == true)
        precondition(FileManager.default.fileExists(atPath: destination + "/Auswahl"))
        var newFile = ManagerFileAction(command: "createFile", side: "local", directory: "Auswahl",
                                        localRoot: destination, name: "Notiz.txt")
        precondition(newFile.changesLocalFiles && !newFile.changesServerFiles)
        let mkfileRequest = Request(action: "manageFiles", profile: profile, destination: destination,
                                    repositoryPassword: "", ftpPassword: "", databasePassword: "",
                                    snapshot: nil, restoreDestination: nil, fileAction: newFile)
        let fileResult = try runEngine(mkfileRequest, control: JobControl()) { _ in }
        let file = try Data(contentsOf: URL(fileURLWithPath: destination + "/Auswahl/Notiz.txt"))
        precondition(fileResult.message?.contains("angelegt") == true && file.isEmpty)
        newFile = ManagerFileAction(command: "createFile", side: "remote", directory: "Auswahl",
                                    localRoot: "", name: "Notiz.txt")
        precondition(!newFile.changesLocalFiles && newFile.changesServerFiles)

        var layoutProfile = Profile(name: "Split layout")
        layoutProfile.transport = .https
        layoutProfile.databaseMode = .none
        let favorites = (1...6).map { BrowserFavorite(side: .local, path: destination + "/Mac-\($0)", snapshot: nil) }
            + (1...5).map { BrowserFavorite(side: .remote, path: "Server-\($0)", snapshot: nil) }
        var layoutWorkspace = WorkspaceViewSettings(macRoot: destination, sourceFolderTree: true, serverFolderTree: true,
                                                   views: [layoutProfile.id.uuidString: ProfileWorkspace(favorites: favorites)])
        layoutWorkspace.sourceTreeDivider = 0.30
        layoutWorkspace.serverTreeDivider = 0.50
        let layoutSettings = URL(fileURLWithPath: destination).appending(path: "browser-layout.json")
        try JSONEncoder().encode(Settings(profiles: [layoutProfile], destination: destination, workspace: layoutWorkspace))
            .write(to: layoutSettings)
        let layoutModel = BackupModel(settingsURL: layoutSettings, runsInBackground: true)
        let browserHost = NSHostingView(rootView: BackupFileBrowser(profile: layoutProfile, model: layoutModel))
        window.contentView = browserHost
        window.setContentSize(NSSize(width: 1000, height: 620))
        window.makeKeyAndOrderFront(nil)
        window.layoutIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.35))
        func views<T: NSView>(_ type: T.Type, in view: NSView) -> [T] {
            ((view as? T).map { [$0] } ?? []) + view.subviews.flatMap { views(type, in: $0) }
        }
        let copyPath = localized("Pfad kopieren")
        let openFinder = localized("Im Finder öffnen")
        let treeButtons = views(FolderTreeButton.Control.self, in: browserHost)
        let sourceRoot = treeButtons.first { $0.title == "backup" }!
        let serverRoot = treeButtons.first { $0.title == layoutProfile.name }!
        precondition(Set(sourceRoot.actions.map(\.title)).isSuperset(of: [copyPath, openFinder]))
        precondition(serverRoot.actions.contains { $0.title == copyPath } && !serverRoot.actions.contains { $0.title == openFinder })
        let localTable = views(ManagerNSTableView.self, in: browserHost).first { $0.numberOfRows > 0 }!
        for row in [-1, 0] {
            let items = localTable.menuForRow?(row)?.items.map(\.title) ?? []
            precondition(Set(items).isSuperset(of: [copyPath, openFinder]))
        }
        let rendered = views(FavoriteDropButton.Control.self, in: browserHost)
        func frame(for title: String) -> CGRect {
            let button = rendered.first { $0.title == title }!
            return button.convert(button.alignmentRect(forFrame: button.bounds), to: browserHost)
        }
        let sourceTop = frame(for: "Mac-1")
        let sourceBottom = frame(for: "Mac-4")
        let serverFavorite = frame(for: "Server-1")
        let dropFrames = rendered.map { "\($0.title): \(frame(for: $0.title))" }
        precondition(rendered.count == 11 && rendered.allSatisfy { abs(frame(for: $0.title).height - 48) < 1 },
                     "Drop zones must all use the compact height. \(dropFrames)")
        precondition(abs(abs(sourceTop.midY - sourceBottom.midY) - 53) < 1, "The Mac has two rows. \(dropFrames)")
        precondition(abs(sourceBottom.midY - serverFavorite.midY) < 1, "The bottom rows must line up. \(dropFrames)")

        let treeSplits = views(NSSplitView.self, in: browserHost).filter { !$0.isVertical }.sorted {
            $0.convert(.zero, to: nil).x < $1.convert(.zero, to: nil).x
        }
        precondition(treeSplits.count == 2)
        let (sourceTree, serverTree) = (treeSplits[0], treeSplits[1])
        func dividerY(_ split: NSSplitView) -> CGFloat {
            let first = split.arrangedSubviews[0].frame
            return split.convert(NSPoint(x: split.bounds.minX, y: split.isFlipped ? first.maxY : first.minY), to: nil).y
        }
        let grip = views(SharedFolderTreeDivider.Grip.self, in: browserHost).first!
        let initialLine = dividerY(sourceTree)
        precondition(abs(dividerY(serverTree) - initialLine) > 20)
        let gripX = grip.convert(NSPoint(x: grip.bounds.midX, y: 0), to: nil).x
        func sendGripEvent(_ type: NSEvent.EventType, at y: CGFloat) {
            window.sendEvent(NSEvent.mouseEvent(with: type, location: NSPoint(x: gripX, y: y), modifierFlags: [],
                                               timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                                               context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!)
        }
        sendGripEvent(.leftMouseDown, at: initialLine)
        let hitPoint = NSPoint(x: gripX, y: initialLine)
        let hit = browserHost.hitTest(browserHost.superview!.convert(hitPoint, from: nil))
        precondition(abs(dividerY(serverTree) - dividerY(sourceTree)) < 1,
                     "Center press at \(hitPoint). Hit \(String(describing: hit.map { type(of: $0) })). "
                     + "Grip \(grip.accessibilityFrame()). Left \(dividerY(sourceTree)), right \(dividerY(serverTree)).")
        sendGripEvent(.leftMouseDragged, at: initialLine - 30)
        sendGripEvent(.leftMouseUp, at: initialLine - 30)
        precondition(abs(dividerY(sourceTree) - (initialLine - 30)) < 1 && abs(dividerY(sourceTree) - dividerY(serverTree)) < 1)
        let sourceList = sourceTree.arrangedSubviews[1]
        let serverList = serverTree.arrangedSubviews[1]
        precondition(abs(serverList.frame.height - sourceList.frame.height - 53) < 1)
        precondition(abs((layoutModel.workspace.sourceTreeDivider ?? 0) - sourceTree.arrangedSubviews[0].frame.height / sourceTree.bounds.height) < 0.002)
        precondition(abs((layoutModel.workspace.serverTreeDivider ?? 0) - serverTree.arrangedSubviews[0].frame.height / serverTree.bounds.height) < 0.002)
        let serverLine = dividerY(serverTree)
        sourceTree.setPosition(sourceTree.arrangedSubviews[0].frame.height + 16, ofDividerAt: 0)
        precondition(abs(dividerY(serverTree) - serverLine) < 1 && abs(dividerY(sourceTree) - serverLine) > 10)

        let sidebarSettings = URL(fileURLWithPath: destination).appending(path: "sidebar-width.json")
        let sidebarModel = BackupModel(settingsURL: sidebarSettings)
        let sidebarKeys = KeysVault(storage: KeysStorage(url: sidebarSettings.deletingLastPathComponent().appending(path: "Keys.vault")))
        func sidebarWindow(for model: BackupModel) -> NSWindow {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1060, height: 610),
                                  styleMask: [.titled, .resizable], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = NSHostingView(rootView: BackupWindow(model: model, keys: sidebarKeys))
            window.makeKeyAndOrderFront(nil)
            RunLoop.current.run(until: Date().addingTimeInterval(0.25))
            return window
        }
        func findSplit(in view: NSView) -> NSSplitView? {
            if let split = view as? NSSplitView { return split }
            return view.subviews.lazy.compactMap { findSplit(in: $0) }.first
        }
        let sidebar = sidebarWindow(for: sidebarModel)
        let split = findSplit(in: sidebar.contentView!)!
        let initialWidth = split.arrangedSubviews[0].frame.width
        precondition(abs(initialWidth - 290) < 1, "The default sidebar opened at \(initialWidth) points.")
        let divider = split.convert(NSPoint(x: split.arrangedSubviews[0].frame.maxX + 1, y: split.bounds.midY), to: nil)
        DispatchQueue.main.async {
            let drag: [(NSEvent.EventType, CGFloat)] = [(.leftMouseDown, 0), (.leftMouseDragged, 25),
                                                      (.leftMouseDragged, 55), (.leftMouseUp, 55)]
            for (index, (type, offset)) in drag.enumerated() {
                let point = NSPoint(x: divider.x + offset, y: divider.y)
                let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                                               timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: sidebar.windowNumber,
                                               context: nil, eventNumber: index, clickCount: 1, pressure: 1)!
                NSApp.postEvent(event, atStart: false)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                NSApp.stop(nil)
                let wake = NSEvent.otherEvent(with: .applicationDefined, location: .zero, modifierFlags: [],
                                              timestamp: 0, windowNumber: 0, context: nil, subtype: 0, data1: 0, data2: 0)!
                NSApp.postEvent(wake, atStart: false)
            }
        }
        NSApp.run()
        let savedWidth = sidebarModel.workspace.profileSidebarWidth ?? 0
        precondition(savedWidth > initialWidth + 40 && abs(savedWidth - split.arrangedSubviews[0].frame.width) < 1,
                     "After dragging, the sidebar is \(split.arrangedSubviews[0].frame.width) points with \(savedWidth) saved.")
        sidebar.close()
        let reopenedModel = BackupModel(settingsURL: sidebarSettings, runsInBackground: true)
        let reopenedSidebar = sidebarWindow(for: reopenedModel)
        let reopenedSplit = findSplit(in: reopenedSidebar.contentView!)!
        precondition(abs(reopenedSplit.arrangedSubviews[0].frame.width - savedWidth) < 1,
                     "The sidebar reopened at \(reopenedSplit.arrangedSubviews[0].frame.width) points with \(savedWidth) saved.")
        reopenedSidebar.close()

        let searchSettings = URL(fileURLWithPath: destination).appending(path: "profile-search.json")
        let sampleProfiles = (1...19).map { Profile(name: "Profile \($0)", transport: .local, databaseMode: .none) }
        try JSONEncoder().encode(Settings(profiles: sampleProfiles)).write(to: searchSettings)
        let searchModel = BackupModel(settingsURL: searchSettings, runsInBackground: true)
        let suite = "com.dirschl.backup.search-test.\(UUID())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let searchHost = NSHostingView(rootView: BackupWindow(model: searchModel, keys: sidebarKeys).defaultAppStorage(defaults))
        let searchWindow = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1060, height: 610),
                                    styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        searchWindow.isReleasedWhenClosed = false
        searchWindow.contentView = searchHost
        searchWindow.makeKeyAndOrderFront(nil)
        func searchField(in host: NSView) -> NSTextField? {
            views(NSTextField.self, in: host).first { $0.placeholderString == localized("Profile suchen") }
        }
        func updateSearchWindow() {
            RunLoop.current.run(until: Date().addingTimeInterval(0.25))
            searchWindow.layoutIfNeeded()
        }
        updateSearchWindow()
        precondition(searchField(in: searchHost) == nil, "The compact search is hidden at 19 profiles by default.")
        defaults.set(19, forKey: ProfileListSearch.preferenceKey)
        updateSearchWindow()
        guard let compactSearch = searchField(in: searchHost) else {
            preconditionFailure("Compact search did not appear at the configured threshold.")
        }
        let match = Profile(name: "Café Test", transport: .local, databaseMode: .none)
        searchModel.settings.profiles.append(match)
        searchWindow.makeFirstResponder(compactSearch)
        guard let searchEditor = compactSearch.currentEditor() as? NSTextView else { preconditionFailure("No search editor.") }
        searchEditor.insertText("CAFE", replacementRange: searchEditor.selectedRange())
        updateSearchWindow()
        let visibleProfileIDs = views(SidebarRowTitle.Control.self, in: searchHost)
            .filter { !$0.isHiddenOrHasHiddenAncestor && $0.row?.isGroupHeader == false }.compactMap { $0.row?.id }
        precondition(visibleProfileIDs == [match.id], "Compact search results: \(visibleProfileIDs).")
        let overviewHost = NSHostingView(rootView: ProfileOverviewView(model: searchModel, sort: .constant([])) { _, _ in }
            .defaultAppStorage(defaults))
        searchWindow.contentView = overviewHost
        updateSearchWindow()
        precondition(searchField(in: overviewHost) != nil, "The overview uses the same threshold.")
        defaults.set(21, forKey: ProfileListSearch.preferenceKey)
        updateSearchWindow()
        precondition(searchField(in: overviewHost) == nil, "Raising the threshold also hides the overview field.")
        searchWindow.close()

        let websiteSettings = URL(fileURLWithPath: destination).appending(path: "website-preview-test.json")
        try JSONEncoder().encode(Settings(profiles: [profile], destination: destination)).write(to: websiteSettings)
        let websiteModel = BackupModel(settingsURL: websiteSettings, runsInBackground: true)
        let first = "plain-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        let newest = "plain-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        let websiteHistory = URL(fileURLWithPath: destination).appending(path: "Browser-Reply/Sicherungsstände")
        let events = URL(fileURLWithPath: ProcessInfo.processInfo.environment["DIRSCHL_BACKUP_WORK_DIR"]!)
            .appending(path: "preview-events")
        func recordedEvents() -> [String] {
            ((try? String(contentsOf: events, encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
        }
        func waitForPreview(_ condition: () -> Bool) {
            let deadline = Date().addingTimeInterval(10)
            while !condition(), Date() < deadline {
                RunLoop.current.run(until: Date().addingTimeInterval(0.025))
            }
            precondition(condition(), "Preview events: \(recordedEvents()); error: \(websiteModel.error ?? "none")")
        }
        let oldFolder = websiteHistory.appending(path: first)
        websiteModel.snapshots[profile.id] = [
            Snapshot(id: first, time: "2026-12-01T10:00:00Z", tag: "nur-dateien", folder: oldFolder.path)
        ]
        websiteModel.openLatestWebsitePreview(for: profile)
        waitForPreview { recordedEvents() == ["start " + first] }
        for (id, day) in [(first, "01"), (newest, "02")] {
            let folder = websiteHistory.appending(path: id)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let metadata: [String: Any] = ["date": "2026-12-\(day)T10:00:00Z", "databaseIncluded": false]
            try JSONSerialization.data(withJSONObject: metadata).write(to: folder.appending(path: "backup.json"))
        }
        websiteModel.openLatestWebsitePreview(for: profile, reload: true)
        waitForPreview { recordedEvents() == ["start " + first, "stop " + first, "start " + newest] }
        precondition(websiteModel.websitePreviews[profile.id]?.snapshot == newest)
        websiteModel.stopWebsitePreview(for: profile.id)
        waitForPreview { websiteModel.websitePreviews[profile.id] == nil && recordedEvents().last == "stop " + newest }
        print("Ordnerlisten, automatischer Abgleich, Arbeitsumgebung, Inline-Umbenennung, Favoriten und getrennte Dateizugänge geprüft.")
    }
}
"""

with tempfile.TemporaryDirectory(prefix='dirschl-browser-reply-test-') as name:
    root=Path(name).resolve()
    app=root/'BrowserReplyTest.app'/'Contents'
    binary=app/'MacOS'/'BrowserReplyTest'
    binary.parent.mkdir(parents=True)
    resources=app/'Resources'
    resources.mkdir()
    with (app/'Info.plist').open('wb') as info:
        plistlib.dump({'CFBundleIdentifier':'com.dirschl.backup.reply-test',
                       'CFBundleExecutable':'BrowserReplyTest','CFBundlePackageType':'APPL'},info)
    shutil.copyfile(project/'Resources'/'backup.py', resources/'backup.py')
    (resources/'wordpress_preview.py').write_text("""
import json, os, signal, sys, time
from pathlib import Path

def stop(signum, frame):
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
snapshot = json.load(sys.stdin)['snapshot']
events = Path(os.environ['DIRSCHL_BACKUP_WORK_DIR']) / 'preview-events'
events.parent.mkdir(exist_ok=True)
def record(verb):
    with events.open('a') as log:
        log.write(verb + ' ' + snapshot + '\\n')
record('start')
try:
    while True:
        time.sleep(0.1)
finally:
    time.sleep(0.15)
    record('stop')
""")
    shutil.copytree(bundle/'Contents'/'Resources'/'Python', resources/'Python', symlinks=True)
    shutil.copytree(bundle/'Contents'/'Helpers', app/'Helpers', symlinks=True)
    destination=root/'backup'
    profile=destination/'Browser-Reply'
    tree=profile/'Sicherungsstände'/snapshot/'site'
    (tree/'leer').mkdir(parents=True)
    (tree/'index.html').write_bytes(b'test')
    (profile/'.dirschl-backup-profile.json').write_text(json.dumps({'id':identifier}))
    test_source=root/'BrowserReplyTest.swift'
    test_source.write_text(source+'\n'+driver)
    subprocess.run(['/usr/bin/swiftc','-parse-as-library','-module-cache-path',str(root/'cache'),
                    str(test_source),str(project/'Sources'/'BackupHelp.swift'),str(project/'Sources'/'Keys.swift'),
                    str(project / 'Sources' / 'AccessTransfer.swift'), '-I', str(project / 'Sources' / 'Argon2'),
                    str(Path(subprocess.check_output([str(project / 'scripts' / 'build-argon2.sh')], text=True).strip()) / 'libargon2.a'),
                    '-o',str(binary)],check=True)
    subprocess.run([str(binary),str(destination)],check=True,env={**os.environ,'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')})
