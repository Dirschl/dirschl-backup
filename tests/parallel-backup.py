#!/usr/bin/env python3
"""Exercise concurrent profile jobs and independent cancellation in the Swift model."""
import os
import plistlib
from pathlib import Path
import subprocess
import tempfile


project = Path(__file__).resolve().parents[1]
source = (project / 'Sources/BackupApp.swift').read_text()
entry = '@main\nstruct DirschlBackupEntry'
assert source.count(entry) == 1
source = source.replace(entry, 'struct DirschlBackupEntry', 1)
engine = '''import json, signal, sys, time
from pathlib import Path

request = json.load(sys.stdin)
profile = request['profile']
root = Path(profile['root'])
if request['action'] == 'snapshots':
    assert not request.get('repositoryPassword') and request['includeEncryptedSnapshots'] is False
    snapshots = [{'id': 'plain-legacy', 'time': '2026-12-01T10:00:00Z', 'tag': 'nur-dateien'}] if profile['name'] == 'Gleiches Archiv' else []
    if profile.get('linkedBackupFolder', {}).get('name') == 'Vorhandener Ordner':
        snapshots = [{'id': 'linked-archive', 'time': '2026-12-03T10:00:00Z', 'tag': 'nur-dateien'}]
    elif (root / 'delay-history').exists():
        (root / 'history-started').touch()
        deadline = time.monotonic() + 8
        while not (root / 'finish-history').exists():
            if time.monotonic() > deadline:
                raise RuntimeError('Veraltete Abfrage wurde nicht freigegeben.')
            time.sleep(0.02)
        snapshots = [{'id': 'stale-archive', 'time': '2026-12-02T10:00:00Z', 'tag': 'nur-dateien'}]
    print(json.dumps({'snapshots': snapshots}))
    sys.exit(0)
if request['action'] == 'probe':
    print(json.dumps({'message': 'Testverbindung geprüft.'}))
    sys.exit(0)
if request['action'] == 'manageFiles':
    command = request['fileAction']['command']
    if command == 'list':
        print(json.dumps({'entries': []}))
        sys.exit(0)
    assert command == 'mkdir' and len(request['activeBackupTargets']) == 2
    print(json.dumps({'progress': {'phase': 'Dateiaktion', 'done': 1, 'total': 4}}), flush=True)
    deadline = time.monotonic() + 8
    while not (root / 'finish-files').exists():
        if time.monotonic() > deadline:
            raise RuntimeError('Dateiaktion wurde nicht freigegeben.')
        time.sleep(0.02)
    print(json.dumps({'message': 'Testordner angelegt.'}))
    sys.exit(0)
assert request['action'] == 'backup'
if (root / 'expected-scope.json').is_file():
    assert request['backupScope'] == json.loads((root / 'expected-scope.json').read_text())

def pause(signum, frame):
    print(json.dumps({'paused': True, 'message': 'Test pausiert.'}), flush=True)
    sys.exit(0)

signal.signal(signal.SIGTERM, pause)
(root / 'started').touch()
if (root / 'hold-progress').exists():
    print(json.dumps({'progress': {'phase': 'Vorbereitung', 'done': 0, 'total': 2}}), flush=True)
    deadline = time.monotonic() + 8
    while not (root / 'advance').exists():
        if time.monotonic() > deadline:
            raise RuntimeError('Testfortschritt wurde nicht freigegeben.')
        time.sleep(0.02)
print(json.dumps({'progress': {'phase': profile['name'], 'done': 1, 'total': 2}}), flush=True)
deadline = time.monotonic() + 10
while not (root / 'finish').exists():
    if time.monotonic() > deadline:
        raise RuntimeError('Testlauf wurde nicht freigegeben.')
    time.sleep(0.02)
print(json.dumps({'message': 'Test gesichert.'}), flush=True)
'''
driver = r'''
private var protectedAccounts: Set<String> = []
private var credentialRequests: [String: [Bool]] = [:]
private var keychainInteractionAllowed = true

func SecKeychainGetUserInteractionAllowed(_ allowed: UnsafeMutablePointer<DarwinBoolean>) -> OSStatus {
    allowed.pointee = DarwinBoolean(keychainInteractionAllowed)
    return errSecSuccess
}

func SecKeychainSetUserInteractionAllowed(_ allowed: Bool) -> OSStatus {
    keychainInteractionAllowed = allowed
    return errSecSuccess
}

func SecItemCopyMatching(_ query: CFDictionary, _ result: UnsafeMutablePointer<CFTypeRef?>?) -> OSStatus {
    let attributes = query as NSDictionary
    guard let account = attributes[kSecAttrAccount as String] as? String, protectedAccounts.contains(account) else {
        return errSecItemNotFound
    }
    let interactive = keychainInteractionAllowed && attributes[kSecUseAuthenticationContext as String] == nil
    credentialRequests[account, default: []].append(interactive)
    guard interactive else { return errSecAuthFailed }
    result?.pointee = Data("fixture".utf8) as CFData
    return errSecSuccess
}

@main
struct ParallelBackupTest {
    @MainActor
    static func main() async throws {
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let settingsFile = directory.appendingPathComponent("profiles.json")
        func profile(_ name: String) throws -> Profile {
            let folder = directory.appendingPathComponent(name, isDirectory: true)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            return Profile(name: name, transport: .local, root: folder.path, databaseMode: .none, encryptArchive: false)
        }
        var first = try profile("Erste Website")
        first.lastResult = "Sicherung fehlgeschlagen. Testfehler."
        let second = try profile("Zweite Website")
        let reassigned = try profile("Dritte Website")
        var alias = try profile("Gleiches Archiv")
        alias.linkedBackupFolder = LinkedBackupFolder(owner: first.id, name: first.name)
        let settings = Settings(profiles: [first, second, alias, reassigned], destination: directory.path, workspace: WorkspaceViewSettings())
        try JSONEncoder().encode(settings).write(to: settingsFile)
        let model = BackupModel(settingsURL: settingsFile)
        let ageDate = ISO8601DateFormatter().date(from: "2026-12-05T13:00:00Z")!
        await model.loadSidebarBackupDates()
        precondition(model.latestBackupDate(for: alias) == ISO8601DateFormatter().date(from: "2026-12-01T10:00:00Z"))
        precondition(model.backupAge(for: alias, at: ageDate) == 4)
        precondition(model.backupAge(for: first, at: ageDate) == nil)
        var indicator = ProfileJob(action: "backup", archiveOwner: first.id)
        precondition(indicator.sidebarNumber == nil)
        indicator.progress = JobProgress(phase: "Vorbereitung", done: 0, total: 4, speed: nil, fileListing: nil)
        precondition(indicator.sidebarNumber == nil)
        indicator.progress = JobProgress(phase: "Datenbank", done: 1, total: nil, speed: nil, fileListing: nil)
        precondition(indicator.sidebarNumber == 1)
        indicator.progress = JobProgress(phase: "Übertragung", done: 2, total: 4, speed: nil, fileListing: nil)
        precondition(indicator.sidebarNumber == 50)
        indicator.progress = JobProgress(phase: "Prüfen", done: nil, total: nil, speed: nil, fileListing: nil)
        precondition(indicator.sidebarNumber == 50)
        indicator.progress = JobProgress(phase: "Übertragung", done: 4, total: 4, speed: nil, fileListing: nil)
        precondition(indicator.sidebarNumber == 100)

        func wait(_ condition: () -> Bool) async throws {
            let deadline = ContinuousClock.now.advanced(by: .seconds(8))
            while !condition() {
                guard ContinuousClock.now < deadline else { throw AppError("Testzustand wurde nicht erreicht.") }
                try await Task.sleep(for: .milliseconds(20))
            }
        }

        model.launch("backup", profile: first)
        let firstJob = model.job(for: first.id)?.id
        precondition(firstJob != nil && model.canStartBackup(for: second))
        precondition(!model.canStartBackup(for: alias) && !model.canStartBackup(for: first))
        model.launch("backup", profile: first)
        model.launch("backup", profile: alias)
        model.launch("backup", profile: second)
        precondition(model.job(for: first.id)?.id == firstJob && model.job(for: alias.id) == nil)
        try await wait {
            model.job(for: first.id)?.progress?.phase == first.name && model.job(for: second.id)?.progress?.phase == second.name
        }
        precondition(model.job(for: first.id)?.sidebarNumber == 50 && model.job(for: second.id)?.sidebarNumber == 50)

        let oldArchive = directory.appendingPathComponent("Vorhandener Ordner", isDirectory: true)
        try FileManager.default.createDirectory(at: oldArchive, withIntermediateDirectories: false)
        let archiveOwner = UUID()
        try JSONEncoder().encode(["id": archiveOwner.uuidString, "name": reassigned.name])
            .write(to: oldArchive.appendingPathComponent(".dirschl-backup-profile.json"))
        precondition(!model.canLinkBackupFolder(for: first.id))
        do {
            try model.linkBackupFolder(oldArchive, to: first.id)
            preconditionFailure("Die Zuordnung darf eine laufende Sicherung desselben Profils nicht umleiten.")
        } catch let error as AppError {
            precondition(error.localizedDescription.contains(first.name))
        }
        let reassignedRoot = URL(fileURLWithPath: reassigned.root)
        try Data().write(to: reassignedRoot.appendingPathComponent("delay-history"))
        model.launch("snapshots", profile: reassigned, includeEncryptedSnapshots: false)
        try await wait { FileManager.default.fileExists(atPath: reassignedRoot.appendingPathComponent("history-started").path) }
        try model.linkBackupFolder(oldArchive, to: reassigned.id)
        let updated = model.settings.profiles[3]
        precondition(updated.linkedBackupFolder?.name == oldArchive.lastPathComponent)
        precondition(updated.linkedBackupFolder?.owner == archiveOwner)
        try Data().write(to: reassignedRoot.appendingPathComponent("finish-history"))
        await model.loadSnapshotsWhenAvailable(updated)
        precondition(model.snapshots[reassigned.id]?.map(\.id) == ["linked-archive"])

        await model.loadSnapshotsWhenAvailable(first)
        precondition(model.snapshots[first.id]?.isEmpty == true)
        precondition(model.latestBackupDate(for: first) == nil)
        precondition(model.statuses[first.id] == nil && model.settings.profiles[0].lastResult == first.lastResult)
        let mkdir = ManagerFileAction(command: "mkdir", side: "local", directory: "", localRoot: first.root, name: "Ordner")
        model.launch("manageFiles", profile: first, fileAction: mkdir)
        try await wait { model.foregroundJob(for: first.id)?.progress?.phase == "Dateiaktion" }
        precondition(model.backupJob(for: first.id)?.id == firstJob)
        precondition(model.backupJob(for: first.id)?.sidebarNumber == 50)
        let list = ManagerFileAction(command: "list", side: "local", directory: "", localRoot: first.root)
        let entries = try await model.managerEntries(in: first, action: list)
        precondition(entries.isEmpty)
        model.launch("probe", profile: alias)
        try await wait { model.connectionChecks[alias.id] == "Testverbindung geprüft." }
        model.pauseBackup(first.id)
        try await wait { model.backupJob(for: first.id) == nil }
        precondition(model.foregroundJob(for: first.id)?.action == "manageFiles")
        try Data().write(to: URL(fileURLWithPath: first.root).appendingPathComponent("finish-files"))
        try await wait { model.foregroundJob(for: first.id) == nil }
        precondition(model.settings.profiles[0].pausedBackup == true)
        precondition(model.backupJob(for: second.id)?.pausing == false)
        try Data().write(to: URL(fileURLWithPath: second.root).appendingPathComponent("finish"))
        try await wait { !model.hasActiveJobs }
        let saved = try JSONDecoder().decode(Settings.self, from: Data(contentsOf: settingsFile))
        precondition(saved.profiles[0].pausedBackup == true && saved.profiles[1].lastResult == "Test gesichert.")
        precondition(saved.profiles[3].linkedBackupFolder?.owner == archiveOwner)
        precondition(model.backupAge(for: saved.profiles[1], at: .now) == 0)
        precondition(model.canStartBackup(for: first))

        var excluded = try profile("Nur einzeln sichern")
        excluded.excludeFromAutomaticBackups = true
        excluded.nextRun = .distantPast
        let batchFiles = try profile("Dateien im Sammelstart")
        var batchDatabase = try profile("Datenbank im Sammelstart")
        batchDatabase.databaseMode = .manual
        var incomplete = try profile("Archiveinrichtung fehlt")
        incomplete.encryptArchive = nil
        let batchSettingsFile = directory.appendingPathComponent("batch-profiles.json")
        try JSONEncoder().encode(Settings(profiles: [excluded, batchFiles, batchDatabase, incomplete],
                                          destination: directory.path, workspace: WorkspaceViewSettings()))
            .write(to: batchSettingsFile)
        let batch = BackupModel(settingsURL: batchSettingsFile)
        let filesRoot = URL(fileURLWithPath: batchFiles.root)
        let databaseRoot = URL(fileURLWithPath: batchDatabase.root)
        try Data().write(to: filesRoot.appendingPathComponent("hold-progress"))
        try Data().write(to: databaseRoot.appendingPathComponent("hold-progress"))
        try Data().write(to: databaseRoot.appendingPathComponent("delay-history"))
        batch.loadDueBackups()
        precondition(!batch.hasActiveJobs && batch.canStartBackup(for: excluded))
        batch.startBackupBatch()
        precondition(batch.isStartingBackupBatch && !batch.canStartBackupBatch)
        precondition(batch.pendingBackupStarts == [batchFiles.id, batchDatabase.id])
        precondition(batch.error?.contains(incomplete.name) == true && batch.error?.contains(excluded.name) == false)
        try await wait {
            batch.backupJob(for: batchFiles.id)?.progress?.done == 0
                && FileManager.default.fileExists(atPath: databaseRoot.appendingPathComponent("history-started").path)
        }
        precondition(batch.isStartingBackupBatch && batch.backupJob(for: batchFiles.id)?.sidebarNumber == nil)
        precondition(batch.backupJob(for: batchDatabase.id) == nil)
        try Data().write(to: filesRoot.appendingPathComponent("advance"))
        try await wait { !batch.isStartingBackupBatch && batch.backupJob(for: batchFiles.id)?.sidebarNumber == 50 }
        precondition(batch.pendingBackupStarts.contains(batchDatabase.id))
        try Data().write(to: databaseRoot.appendingPathComponent("finish-history"))
        try await wait { batch.backupJob(for: batchDatabase.id)?.progress?.done == 0 }
        precondition(batch.backupJob(for: batchFiles.id) != nil && batch.backupJob(for: excluded.id) == nil)
        precondition(batch.backupJob(for: incomplete.id) == nil)
        precondition(batch.error?.contains(incomplete.name) == true)
        try Data().write(to: databaseRoot.appendingPathComponent("advance"))
        try Data().write(to: filesRoot.appendingPathComponent("finish"))
        try Data().write(to: databaseRoot.appendingPathComponent("finish"))
        try await wait { !batch.hasActiveJobs }
        precondition(batch.settings.profiles[1].lastBackup != nil && batch.settings.profiles[2].lastBackup != nil)
        precondition(batch.settings.profiles[0].lastBackup == nil && batch.settings.profiles[0].excludeFromAutomaticBackups == true)
        let excludedRoot = URL(fileURLWithPath: excluded.root)
        try Data().write(to: excludedRoot.appendingPathComponent("finish"))
        batch.queueManualBackup(excluded)
        try await wait { !batch.hasActiveJobs }
        precondition(batch.settings.profiles[0].lastBackup != nil && batch.settings.profiles[0].excludeFromAutomaticBackups == true)

        let unlocked = try profile("Direkt verfügbare Sicherung")
        var protectedOne = try profile("Erste Sicherung mit Schlüsselbundfreigabe")
        var protectedTwo = try profile("Zweite Sicherung mit Schlüsselbundfreigabe")
        protectedOne.transport = .ftps
        protectedTwo.transport = .ftps
        protectedAccounts = Set([protectedOne, protectedTwo].map { "ftp-\($0.id)" })
        let credentialSettings = directory.appendingPathComponent("credential-batch.json")
        try JSONEncoder().encode(Settings(profiles: [unlocked, protectedOne, protectedTwo], destination: directory.path))
            .write(to: credentialSettings)
        let credentialBatch = BackupModel(settingsURL: credentialSettings)
        let unlockedRoot = URL(fileURLWithPath: unlocked.root)
        try Data().write(to: unlockedRoot.appendingPathComponent("finish"))
        credentialBatch.startBackupBatch()
        try await wait { !credentialBatch.hasActiveJobs }
        precondition(credentialBatch.backupBatchWaitingForKeychainCount == 2 && credentialBatch.canAuthorizeBackupBatch)
        precondition(credentialBatch.error == nil && credentialBatch.settings.profiles[0].lastBackup != nil)
        precondition(protectedAccounts.allSatisfy { credentialRequests[$0] == [false] })
        try FileManager.default.removeItem(at: unlockedRoot.appendingPathComponent("started"))
        for profile in [protectedOne, protectedTwo] {
            try Data().write(to: URL(fileURLWithPath: profile.root).appendingPathComponent("finish"))
        }
        credentialBatch.authorizeBackupBatch()
        try await wait { !credentialBatch.hasActiveJobs }
        precondition(credentialBatch.backupBatchWaitingForKeychainCount == 0)
        precondition(credentialBatch.settings.profiles.allSatisfy { $0.lastBackup != nil })
        precondition(protectedAccounts.allSatisfy { credentialRequests[$0] == [false, true] })
        precondition(!FileManager.default.fileExists(atPath: unlockedRoot.appendingPathComponent("started").path))

        var foregroundFirst = try profile("Fällige Sicherung in der App")
        foregroundFirst.automaticBackupEnabled = true
        var foregroundSecond = try profile("Weitere fällige Sicherung in der App")
        foregroundSecond.automaticBackupEnabled = true
        var foregroundAlias = try profile("Fällige Sicherung im selben Archiv")
        foregroundAlias.automaticBackupEnabled = true
        foregroundAlias.linkedBackupFolder = LinkedBackupFolder(owner: foregroundFirst.id, name: foregroundFirst.name)
        var late = try profile("Während des Laufs fällige Sicherung")
        late.automaticBackupEnabled = true
        late.lastBackup = .now
        let foregroundSettings = directory.appendingPathComponent("foreground-profiles.json")
        try JSONEncoder().encode(Settings(profiles: [foregroundFirst, foregroundSecond, foregroundAlias, late],
                                          destination: directory.path)).write(to: foregroundSettings)
        let foreground = BackupModel(settingsURL: foregroundSettings)
        foreground.loadDueBackups()
        precondition(foreground.backupJob(for: foregroundFirst.id) != nil)
        precondition(foreground.backupJob(for: foregroundSecond.id) != nil)
        precondition(foreground.backupJob(for: foregroundAlias.id) == nil)
        precondition(foreground.backupJob(for: late.id) == nil)
        let busyLock = try ScheduledBackupService.acquireLock(for: foregroundSettings)
        precondition(busyLock == nil)
        foreground.settings.profiles[3].lastBackup = nil
        foreground.loadDueBackups()
        precondition(foreground.backupJob(for: late.id) != nil)
        precondition(foreground.backupJob(for: foregroundAlias.id) == nil)
        try Data().write(to: URL(fileURLWithPath: foregroundSecond.root).appendingPathComponent("finish"))
        try await wait { foreground.backupJob(for: foregroundSecond.id) == nil }
        let lockWithJobsRemaining = try ScheduledBackupService.acquireLock(for: foregroundSettings)
        precondition(lockWithJobsRemaining == nil)
        for profile in [foregroundFirst, late] {
            try Data().write(to: URL(fileURLWithPath: profile.root).appendingPathComponent("finish"))
        }
        try await wait { !foreground.hasActiveJobs }
        let releasedLock = try ScheduledBackupService.acquireLock(for: foregroundSettings)
        precondition(releasedLock != nil)
        if let releasedLock { close(releasedLock) }

        var serviceProfile = try profile("Fällige Hintergrundsicherung")
        serviceProfile.databaseMode = .manual
        serviceProfile.backupContent = .database
        serviceProfile.pendingBackupScope = .filesOnly
        serviceProfile.automaticBackupEnabled = true
        serviceProfile.automaticBackupIntervalDays = 3
        var anotherServiceProfile = try profile("Zweite fällige Hintergrundsicherung")
        anotherServiceProfile.automaticBackupEnabled = true
        var serviceAlias = try profile("Hintergrundsicherung im selben Archiv")
        serviceAlias.automaticBackupEnabled = true
        serviceAlias.linkedBackupFolder = LinkedBackupFolder(owner: serviceProfile.id, name: serviceProfile.name)
        var recent = try profile("Aktuelle Hintergrundsicherung")
        recent.lastBackup = .now
        let serviceSettings = directory.appendingPathComponent("service-profiles.json")
        let serviceConfig = try JSONEncoder().encode(Settings(profiles: [excluded, recent, serviceProfile, anotherServiceProfile, serviceAlias],
                                                              destination: directory.path))
        try serviceConfig.write(to: serviceSettings)
        let serviceRoot = URL(fileURLWithPath: serviceProfile.root)
        let anotherServiceRoot = URL(fileURLWithPath: anotherServiceProfile.root)
        let serviceAliasRoot = URL(fileURLWithPath: serviceAlias.root)
        let started = serviceRoot.appendingPathComponent("started")
        let anotherStarted = anotherServiceRoot.appendingPathComponent("started")
        let aliasStarted = serviceAliasRoot.appendingPathComponent("started")
        try JSONEncoder().encode(BackupScope.databaseOnly).write(to: serviceRoot.appendingPathComponent("expected-scope.json"))
        try await ScheduledBackupService.run(profilesFile: serviceSettings, interval: 3) { false }
        precondition(!FileManager.default.fileExists(atPath: started.path))
        let runningService = Task { try await ScheduledBackupService.run(profilesFile: serviceSettings, interval: 7) { true } }
        try await wait { FileManager.default.fileExists(atPath: started.path)
            && FileManager.default.fileExists(atPath: anotherStarted.path) }
        precondition(!FileManager.default.fileExists(atPath: aliasStarted.path))
        try Data().write(to: anotherServiceRoot.appendingPathComponent("finish"))
        try await wait {
            let results = ScheduledBackupService.readResults(for: serviceSettings)
            return results[anotherServiceProfile.id.uuidString]?.lastSuccess != nil && results[serviceProfile.id.uuidString] == nil
        }
        try Data().write(to: serviceRoot.appendingPathComponent("finish"))
        try await wait { FileManager.default.fileExists(atPath: aliasStarted.path) }
        try Data().write(to: serviceAliasRoot.appendingPathComponent("finish"))
        try await runningService.value
        let savedConfig = try Data(contentsOf: serviceSettings)
        precondition(savedConfig == serviceConfig)
        let serviceResults = ScheduledBackupService.readResults(for: serviceSettings)
        precondition(serviceResults.count == 3 && serviceResults[serviceProfile.id.uuidString]?.lastSuccess != nil)
        precondition(!FileManager.default.fileExists(atPath: recent.root + "/started"))
        let serviceResult = serviceResults[serviceProfile.id.uuidString]!
        precondition(!ScheduledBackupService.isDue(serviceProfile, destination: directory.path, result: serviceResult,
                                                 interval: 7, now: serviceResult.attemptedAt.addingTimeInterval(2 * 86400)))
        precondition(ScheduledBackupService.isDue(serviceProfile, destination: directory.path, result: serviceResult,
                                                interval: 7, now: serviceResult.attemptedAt.addingTimeInterval(4 * 86400)))
        try FileManager.default.removeItem(at: started)
        try await ScheduledBackupService.run(profilesFile: serviceSettings, interval: 3) { true }
        precondition(!FileManager.default.fileExists(atPath: started.path))
        let serviceReader = BackupModel(settingsURL: serviceSettings)
        precondition(serviceReader.latestBackupDate(for: serviceProfile) == serviceResult.lastSuccess)

        var original = recent
        original.group = "DIRSCHL"
        original.savedFileAccess = ["ftps": FileAccessConfiguration(host: "example.com", user: "account", root: "/web")]
        original.directConnectorIdentity = "verified-source"
        original.directConnectorURL = "https://example.com/"
        original.savedConnectorVerification = ["ftps": ConnectorVerification(identity: "verified-ftps", enabled: true)]
        original.linkedBackupFolder = LinkedBackupFolder(owner: archiveOwner, name: "Existing")
        original.lastResult = "Test gesichert."
        original.pausedBackup = true
        original.pendingBackupScope = .filesOnly
        original.nextRun = .now
        let copy = original.duplicate(named: original.name + " (Kopie)")
        precondition(copy.id != original.id && copy.name.hasSuffix(" (Kopie)") && copy.group == original.group)
        precondition(copy.root == original.root && copy.encryptArchive == original.encryptArchive)
        precondition(copy.savedFileAccess == original.savedFileAccess && copy.directConnectorURL == original.directConnectorURL)
        precondition(copy.linkedBackupFolder == nil && copy.lastBackup == nil && copy.lastResult == nil)
        precondition(copy.pausedBackup == nil && copy.pendingBackupScope == nil && copy.nextRun == nil)
        precondition(copy.excludeFromAutomaticBackups == true)
        precondition(copy.directConnectorIdentity == nil && copy.savedConnectorVerification == nil)

        let sidebarSettings = directory.appendingPathComponent("sidebar-profiles.json")
        try JSONEncoder().encode(Settings(profiles: [original, serviceProfile, copy], workspace: WorkspaceViewSettings()))
            .write(to: sidebarSettings)
        let sidebar = BackupModel(settingsURL: sidebarSettings)
        sidebar.selection = copy.id
        let historyKey = sidebar.sidebarHistoryKey
        sidebar.moveProfile(copy.id, relativeTo: original.id, edge: .before)
        precondition(sidebar.settings.profiles.map(\.id) == [copy.id, original.id, serviceProfile.id])
        sidebar.moveProfile(original.id, relativeTo: copy.id, edge: .before)
        precondition(sidebar.settings.profiles.map(\.id) == [original.id, copy.id, serviceProfile.id])
        sidebar.moveProfile(original.id, relativeTo: serviceProfile.id, edge: .after)
        precondition(sidebar.settings.profiles.map(\.id) == [copy.id, serviceProfile.id, original.id])
        precondition(sidebar.sidebarHistoryKey == historyKey)
        sidebar.moveProfile(copy.id, relativeTo: copy.id, edge: .after)
        let reopened = BackupModel(settingsURL: sidebarSettings)
        precondition(reopened.settings.profiles.map(\.id) == [copy.id, serviceProfile.id, original.id])
        precondition(reopened.settings.profiles.last?.group == serviceProfile.group && reopened.selection == copy.id)
        print("Parallele Sicherungen, Sammelstart, Profilausschluss, Zeitintervall und Sicherungsdienst geprüft.")
        print("Unabhängige Profilkopien und dauerhaft gespeicherte Profilreihenfolge geprüft.")
    }
}
'''

with tempfile.TemporaryDirectory(prefix='dirschl-parallel-test-') as name:
    root = Path(name).resolve()
    app = root / 'ParallelBackupTest.app' / 'Contents'
    binary = app / 'MacOS' / 'ParallelBackupTest'
    binary.parent.mkdir(parents=True)
    resources = app / 'Resources'
    resources.mkdir()
    (app / 'Helpers').mkdir()
    (resources / 'backup.py').write_text(engine)
    (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'com.dirschl.backup.parallel-test',
                                                   'CFBundleExecutable': binary.name, 'CFBundlePackageType': 'APPL'}))
    subprocess.run([str(project / 'scripts/bundle-python.sh'), str(app.parent)], cwd=project, check=True)
    test_source = root / 'ParallelBackupTest.swift'
    test_source.write_text(source + '\n' + driver)
    compiler_options = ['-disable-sandbox'] if os.environ.get('DIRSCHL_BACKUP_CONSTRAINED_BUILD') == '1' else []
    subprocess.run(['/usr/bin/swiftc', '-parse-as-library', '-module-cache-path', str(root / 'cache'),
                    *compiler_options,
                    str(test_source), str(project / 'Sources/BackupHelp.swift'), str(project / 'Sources/Keys.swift'),
                    str(project / 'Sources' / 'AccessTransfer.swift'), '-I', str(project / 'Sources' / 'Argon2'),
                    str(Path(subprocess.check_output([str(project / 'scripts' / 'build-argon2.sh')], text=True).strip()) / 'libargon2.a'),
                    '-o', str(binary)], check=True)
    subprocess.run([str(binary), str(root)], check=True, timeout=15)
