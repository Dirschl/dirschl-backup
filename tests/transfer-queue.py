#!/usr/bin/env python3
"""Drive the Swift transfer queue with isolated profiles and a deterministic subprocess."""

import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
BUNDLE = Path(os.environ.get("DIRSCHL_BACKUP_BUNDLE", PROJECT / "App" / "DIRSCHL Backup.app"))
DRIVER = r"""
extension Credential {
    static func cacheTestConnector(_ id: UUID) {
        sessionValues.withLock { $0["direct-\(id)"] = String(repeating: "a", count: 64) }
    }
}

extension BackupModel {
    var historyCounts: [Int] { [localUndo.count, localRedo.count] }

    func addTestHistory(_ profile: Profile) {
        let change = LocalFileChange(source: "/probe/old", target: "/probe/new", identity: ["test"])
        let action = ManagerFileAction(command: "rename", side: "local", directory: "", localRoot: "/probe")
        for _ in 0..<11 { updateLocalHistory([change], action: action, undo: nil, profileID: profile.id) }
    }
}

extension BackupFileBrowser {
    static func testFavoriteDrop(on profile: Profile, model: BackupModel, name: String, into target: String) -> Bool {
        var browser = BackupFileBrowser(profile: profile, model: model)
        browser._session = State(initialValue: UUID())
        let directory = browser.path(for: .local)
        let path = directory.isEmpty ? name : directory + "/" + name
        let item = ManagerDrag(session: browser.session, side: .local, directory: directory, paths: [path])
        return browser.receiveFavoriteDrop([item], destination: BrowserFavorite(side: .remote, path: target, snapshot: nil))
    }

    static func testTreeMove(on profile: Profile, model: BackupModel, side: ManagerSide) -> Bool {
        var browser = BackupFileBrowser(profile: profile, model: model)
        browser._session = State(initialValue: UUID())
        var folderState = ManagerPaneState(path: "Aktuell")
        let entry = BrowserEntry(path: "Quelle/Projekt", name: "Projekt", directory: true, size: nil, modified: nil)
        folderState.listings["Quelle"] = [entry]
        if side == .local { browser._mac = State(initialValue: folderState) }
        else { browser._server = State(initialValue: folderState) }
        let drag = ManagerDrag(session: browser.session, side: side, directory: entry.parentDirectory, paths: [entry.path])
        guard let item = drag.pasteboardItem() else { return false }
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        pasteboard.writeObjects([item])
        let items = ManagerDrag.read(from: pasteboard)
        precondition(browser.dropOperation(items, on: side, at: "Quelle").isEmpty)
        precondition(browser.dropOperation(items, on: side, at: "Quelle/Projekt/Unterordner").isEmpty)
        precondition(browser.dropOperation(items, on: side, at: "Ziel") == .move)
        return browser.receive(items, on: side, at: "Ziel")
    }
}

extension ServerTrashView {
    static func testView(profile: Profile, model: BackupModel) -> ServerTrashView {
        var view = ServerTrashView(profile: .constant(profile), model: model)
        view._browsedID = State(initialValue: "folder")
        view._records = State(initialValue: [
            ServerTrashRecord(id: "folder", path: "Ordner", bytes: 3, expires: 2_000_000_000, directory: true, link: false)
        ])
        return view
    }
}

@main
struct TransferQueueTest {
    @MainActor
    static func main() async throws {
        let history = BackupPathHistory(snapshotID: "test", address: [], moves: [
            MovedBrowserEntry(source: "old", target: "renamed"),
            MovedBrowserEntry(source: "renamed", target: "archive/renamed"),
            MovedBrowserEntry(source: "archive/renamed/a.jpg", target: "archive/renamed/b.jpg"),
        ])
        precondition(history.archivedPath(for: "archive/renamed/b.jpg") == "old/a.jpg")
        precondition(history.archivedPath(for: "old/a.jpg") == nil)
        precondition(history.archivedPath(for: "archive/renamed/a.jpg") == nil)
        precondition(history.archivedPath(for: "old-folder/a.jpg") == "old-folder/a.jpg")
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let settingsURL = directory.appending(path: "profiles.json")
        var first = Profile(name: "Erster Testserver")
        first.fileTransport = .ssh
        first.host = "first.test"
        var second = Profile(name: "Zweiter Testserver")
        second.fileTransport = .sftp
        second.host = "second.test"
        try JSONEncoder().encode(Settings(profiles: [first, second])).write(to: settingsURL)
        let model = BackupModel(settingsURL: settingsURL, runsInBackground: true)

        func enqueue(_ path: String, on profile: Profile, target: String = "upload", root: String = "/test/mac",
                     isFolder: Bool = false) {
            let action = ManagerFileAction(command: "copy", side: "local", directory: "source",
                                           localRoot: root, paths: ["source/" + path], targetDirectory: target)
            let entry = BrowserEntry(path: "source/" + path, name: path, directory: isFolder,
                                     size: isFolder ? nil : 100, modified: nil)
            model.enqueueFileTransfer(action, for: profile, snapshot: nil, estimatedBytes: entry.size, sourceEntries: [entry])
        }

        func uploadRows(_ profile: Profile, _ folder: String = "upload", entries: [BrowserEntry] = []) -> ServerUploadRows {
            model.serverUploadRows(for: profile, folder: folder, entries: entries)
        }

        func waitUntil(_ condition: () -> Bool) async throws {
            let deadline = ContinuousClock.now.advanced(by: .seconds(15))
            while !condition() && ContinuousClock.now < deadline {
                try await Task.sleep(for: .milliseconds(20))
            }
            precondition(condition(), "The transfer queue did not reach the expected state.")
        }

        model.setFileTransferQueuePaused(true)
        enqueue("remove-before-start", on: first, isFolder: true)
        precondition(model.fileTransfers.map(\.state) == [.waiting] && model.foregroundJob(for: first.id) == nil)
        let waiting = uploadRows(first)
        let folderKey = Data("upload/remove-before-start".utf8)
        precondition(waiting.virtualEntries.first?.directory == true)
        precondition(waiting.annotations[folderKey] == ServerUploadAnnotation(status: .waiting, virtual: true))
        precondition(uploadRows(second).virtualEntries.isEmpty)
        let existingFolder = BrowserEntry(path: "upload", name: "upload", directory: true, size: nil, modified: nil)
        let parent = uploadRows(first, "", entries: [existingFolder])
        precondition(parent.virtualEntries.isEmpty)
        precondition(parent.annotations[Data("upload".utf8)] == ServerUploadAnnotation(status: .waiting, virtual: false))

        _ = NSApplication.shared
        let nativeTable = NSTableView(frame: .zero)
        let uploadTable = ManagerNativeTable(entries: [existingFolder] + waiting.virtualEntries,
                                             selection: .constant([]), sort: .constant(BrowserSort()), allowsDrop: false,
                                             payload: { _ in preconditionFailure("Only real entries may be dragged.") },
                                             dropOperation: { _, _ in [] }, performDrop: { _, _ in false },
                                             open: { _ in }, favoritePaths: [], actions: { _ in [] }, canRename: true,
                                             renameRequest: nil, consumeRenameRequest: { _ in }, rename: { _, _ in },
                                             uploadAnnotations: parent.annotations.merging(waiting.annotations) { _, last in last })
        let coordinator = uploadTable.makeCoordinator()
        let proposed = coordinator.tableView(nativeTable, selectionIndexesForProposedSelection: IndexSet([0, 1]))
        precondition(proposed == IndexSet(integer: 0))
        precondition(coordinator.tableView(nativeTable, pasteboardWriterForRow: 1) == nil)
        precondition(coordinator.menu(in: nativeTable, row: 1) == nil)
        let nameColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("name"))
        let cell = coordinator.tableView(nativeTable, viewFor: nameColumn, row: 1) as? ManagerFileCell
        precondition(cell?.uploadLabel.stringValue == ServerUploadStatus.waiting.title && cell?.uploadLabel.isHidden == false)

        model.removeFileTransfer(model.fileTransfers[0].id)
        precondition(uploadRows(first).virtualEntries.isEmpty)
        model.setFileTransferQueuePaused(false)
        precondition(model.fileTransfers.isEmpty && !model.hasActiveJobs)

        enqueue("first", on: first)
        let firstUpload = BrowserEntry(path: "upload/first", name: "first", directory: false, size: 100, modified: 123)
        let firstKey = Data(firstUpload.path.utf8)
        precondition(uploadRows(first).annotations[firstKey]?.status == .uploading)
        precondition(uploadRows(first, entries: [firstUpload]).annotations[firstKey] == nil)
        enqueue("retry", on: first)
        enqueue("remove", on: first)
        enqueue("changed", on: second)
        var view = model.profileView(first.id)
        view.macPath = "source"
        model.setProfileView(view, for: first.id)
        model.workspace.macRoot = "/captured/mac"
        precondition(BackupFileBrowser.testFavoriteDrop(on: first, model: model, name: "last", into: "another/folder"))
        precondition(model.fileTransfers.map(\.state) == [.running, .waiting, .waiting, .waiting, .waiting])
        precondition(model.fileTransfers.last?.action.directory == "source")
        precondition(model.hasActiveJobs)
        model.removeFileTransfer(model.fileTransfers[2].id)
        model.removeFileTransfer(model.fileTransfers[0].id)
        precondition(model.fileTransfers.count == 4)
        model.settings.profiles[1].host = "changed.test"
        model.selection = second.id
        model.workspace.macRoot = "/somewhere/else"

        model.setFileTransferQueuePaused(true)
        try Data().write(to: directory.appending(path: "release"))
        try await waitUntil { model.fileTransfers.first?.state == .completed("copied") }
        precondition(uploadRows(first).annotations[firstKey]?.status == .confirming)
        model.confirmServerUploadListing(model.uploadsAwaitingListing(for: first, folder: "upload"))
        precondition(uploadRows(first).annotations[firstKey] == nil)
        precondition(model.fileTransfers.dropFirst().allSatisfy { $0.state == .waiting })
        model.setFileTransferQueuePaused(false)
        try await waitUntil { !model.hasActiveJobs }
        let outcomes = model.fileTransfers.map(\.state)
        precondition(outcomes == [.completed("copied"), .failed("synthetic transfer failure"),
                                  .failed("Dateizugang oder Sicherungsziel wurde geändert. Auftrag erneut hinzufügen."),
                                  .completed("copied")])
        model.retryFileTransfer(model.fileTransfers[1].id)
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.fileTransfers.last?.state == .completed("copied"))
        var stream = Profile(name: "HTTPS-Testserver")
        stream.fileTransport = .https
        stream.directConnectorUploads = true
        stream.directConnectorURL = "https://queue.test/"
        Credential.cacheTestConnector(stream.id)
        model.settings.profiles.append(stream)

        enqueue("stream-first", on: stream)
        try await waitUntil { model.fileTransferProgress?.done == 60 }
        let sessionStart = model.fileTransferSession?.startedAt
        let serverRevision = model.serverFileRevision
        let target = Data("upload".utf8)
        precondition(model.fileTransferProgress?.total == 100)
        try await waitUntil { model.uploadListingChanges[stream.id]?[target] != nil }
        let firstUpdate = model.uploadListingChanges[stream.id]?[target]
        precondition(model.fileTransfers.last?.state == .running && model.serverFileRevision == serverRevision)
        precondition(model.uploadListingChanges[first.id] == nil)
        enqueue("stream-queued-a", on: stream)
        enqueue("stream-removed", on: stream)
        enqueue("stream-queued-b", on: stream)
        precondition(model.fileTransferProgress?.done == 60 && model.fileTransferProgress?.total == 400)
        let removable = model.fileTransfers.first { $0.name == "stream-removed" }!
        model.removeFileTransfer(removable.id)
        precondition(model.fileTransferProgress?.total == 300)
        try Data().write(to: directory.appending(path: "release-stream-first"))
        try await waitUntil { model.fileTransferProgress?.done == 150 }
        precondition(model.fileTransferSession?.startedAt == sessionStart, "The session restarted between groups.")
        precondition(model.serverFileRevision == serverRevision, "The file view reloaded during the session.")
        precondition(model.fileTransferProgress?.total == 300)
        try await waitUntil { model.uploadListingChanges[stream.id]?[target] != firstUpdate }
        precondition(model.uploadListingChanges[stream.id]?[target] != nil)
        try Data().write(to: directory.appending(path: "release-stream-group"))
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.fileTransferSession == nil)
        precondition(model.serverFileRevision != serverRevision)
        precondition(model.uploadListingChanges[stream.id] == nil)
        let completedUploads = uploadRows(stream)
        precondition(completedUploads.virtualEntries.count == 3 && completedUploads.annotations.values.allSatisfy {
            $0.status == .confirming
        })
        precondition(uploadRows(stream, "", entries: [existingFolder]).annotations.isEmpty)
        enqueue("folder-conflict", on: first, isFolder: true)
        try await waitUntil { model.fileConflictPrompt != nil }
        let folderConflict = model.fileConflictPrompt!
        precondition(folderConflict.choices == [.skip, .merge, .rename])
        model.resolveFileConflict(folderConflict, choice: .merge, name: "", applyToTransfer: false)
        try await waitUntil { model.fileConflictPrompt != nil }
        let fileConflict = model.fileConflictPrompt!
        precondition(fileConflict.choices.contains(.replace) && !fileConflict.choices.contains(.merge))
        precondition(fileConflict.sourcePath.hasSuffix("/source/folder-conflict/Datei.txt"))
        precondition(fileConflict.targetPath.hasSuffix("/upload/folder-conflict/Datei.txt"))
        model.resolveFileConflict(fileConflict, choice: .rename, name: "Kopie.txt", applyToTransfer: false)
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.fileConflictPrompt == nil)
        precondition(model.fileTransfers.contains { $0.name == "Kopie.txt" && $0.state == .completed("copied") })
        var treeView = model.profileView(first.id)
        let local = BrowserFavorite(side: .local, path: "/somewhere/else/Quelle/Projekt", snapshot: nil)
        let remote = BrowserFavorite(side: .remote, path: "Quelle/Projekt", snapshot: nil)
        precondition(treeView.addFavorite(local) && treeView.addFavorite(remote))
        model.setProfileView(treeView, for: first.id)
        precondition(BackupFileBrowser.testTreeMove(on: first, model: model, side: .local))
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.completedRenames.first?.target == "Ziel/Projekt")
        precondition(model.profileView(first.id).favorites(on: .local).first?.path == "/somewhere/else/Ziel/Projekt")
        precondition(model.historyCounts == [1, 0])
        model.replayLocalHistory(undo: true)
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.historyCounts == [0, 1])
        precondition(model.profileView(first.id).favorites(on: .local).first?.path == local.path)
        model.replayLocalHistory(undo: false)
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.historyCounts == [1, 0])
        precondition(model.profileView(first.id).favorites(on: .local).first?.path == "/somewhere/else/Ziel/Projekt")
        precondition(BackupFileBrowser.testTreeMove(on: first, model: model, side: .remote))
        try await waitUntil { !model.hasActiveJobs }
        precondition(model.profileView(first.id).favorites(on: .remote).first?.path == "Ziel/Projekt")
        precondition(model.historyCounts == [1, 0])
        model.addTestHistory(first)
        precondition(model.historyCounts == [10, 0])

        model.selection = first.id
        model.setProfilePane(.scope, for: first.id)
        model.setProfilePane(.restore, for: second.id)
        var savedSecond = model.profileView(second.id)
        savedSecond.serverPath = "archive"
        model.setProfileView(savedSecond, for: second.id)
        precondition(!model.keepsProfilePane && model.profilePane(for: second) == .restore)
        model.keepsProfilePane = true
        model.selection = second.id
        precondition(model.profilePane(for: second) == .scope)
        model.setProfilePane(.notes, for: second.id)
        model.selection = first.id
        precondition(model.profilePane(for: first) == .notes)
        model.showServerTrash(for: first)
        precondition(model.profilePane(for: first) == .trash)
        model.selection = second.id
        precondition(model.profilePane(for: second) == .profile && model.profilePane(for: first) == .trash)
        model.saveWorkspace()
        let reopened = BackupModel(settingsURL: settingsURL, runsInBackground: true)
        precondition(reopened.keepsProfilePane && reopened.profilePane(for: first) == .trash)
        model.keepsProfilePane = false
        precondition(model.profilePane(for: first) == .scope && model.profileView(second.id) == savedSecond)

        first.serverTrashDirectory = "/fixture"
        let host = NSHostingView(rootView: ServerTrashView.testView(profile: first, model: model))
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 850, height: 610),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer { window.orderOut(nil) }
        func tables(in view: NSView) -> [NSTableView] {
            if let table = view as? NSTableView { return [table] }
            return view.subviews.flatMap(tables(in:))
        }
        try await waitUntil { tables(in: host).filter { $0.numberOfRows == 3 }.count == 2 }
        for table in tables(in: host) {
            precondition(table.allowsMultipleSelection)
            precondition(window.makeFirstResponder(table))
            table.selectRowIndexes(IndexSet(integer: 0), byExtendingSelection: false)
            let down = String(UnicodeScalar(NSDownArrowFunctionKey)!)
            let shiftDown = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .shift,
                                            timestamp: 0, windowNumber: window.windowNumber, context: nil,
                                            characters: down, charactersIgnoringModifiers: down,
                                            isARepeat: false, keyCode: 125)!
            table.keyDown(with: shiftDown)
            precondition(table.selectedRowIndexes == IndexSet(integersIn: 0..<2))
            table.selectAll(nil)
            precondition(table.selectedRowIndexes == IndexSet(integersIn: 0..<3))
        }
        print("Warteschlange, Drag-and-drop, Favoriten, Undo und Papierkorb-Mehrfachauswahl geprüft.")
    }
}
"""

ENGINE = r"""
import fcntl
import json
import os
from pathlib import Path
import sys
import time

root = Path(os.environ["DIRSCHL_QUEUE_TEST"])
request = json.load(sys.stdin)
action = request["fileAction"]
if action["command"] == "serverTrashList":
    print(json.dumps({"trashRecords":[
        {"id":name,"path":name,"bytes":3,"expires":2_000_000_000,"directory":name == "folder","link":False}
        for name in ("folder","a.txt","b.txt")
    ]}))
    sys.exit(0)
if action["command"] == "serverTrashContents":
    print(json.dumps({"entries":[{"path":"data/"+name,"name":name,"directory":False,"size":1}
                                 for name in ("a.txt","b.txt","c.txt")]}))
    sys.exit(0)
if action["command"] == "replayLocal":
    changed = [{"source":item["target"], "target":item["source"], "identity":item["identity"]}
               for item in reversed(action["historyChanges"])]
    print(json.dumps({"message":"replayed", "localChanges":changed}))
    sys.exit(0)
name = action["paths"][0].split("/")[-1]
if name == "folder-conflict":
    assert action["reportFileConflicts"] is True
    decision = action.get("fileConflictDecision")
    if decision and decision.get("name"):
        assert decision["name"] == "Kopie.txt" and not decision["merge"]
        assert decision["source"]["path"] == "source/folder-conflict/Datei.txt"
        print(json.dumps({"message":"copied"}))
    else:
        directory = decision is None
        if decision:
            assert decision["merge"] is True and decision["source"]["directory"] is True
        prefix = "folder-conflict" if directory else "folder-conflict/Datei.txt"
        entry = {"directory":directory, "name":prefix.rsplit("/", 1)[-1],
                 "size":None if directory else 10, "modified":1_700_000_000}
        print(json.dumps({"message":"conflict", "fileConflicts":[
            {"source":{**entry, "path":"source/" + prefix}, "target":{**entry, "path":"upload/" + prefix}}]}))
    sys.exit(0)
with (root / "worker.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if action["command"] == "relocate":
        with (root / "moves").open("a") as log:
            log.write(json.dumps([action["side"], action["directory"], action["paths"], action["targetDirectory"]]) + "\n")
        reply = {"message":"moved", "movedEntries":[{"source":action["paths"][0],"target":"Ziel/Projekt"}]}
        if action["side"] == "local":
            reply["localChanges"] = [{"source":action["localRoot"]+"/"+action["paths"][0],
                                      "target":action["localRoot"]+"/Ziel/Projekt", "identity":["test"]}]
        print(json.dumps(reply))
        sys.exit(0)
    if jobs := request.get("queuedUploads"):
        names = [job["action"]["paths"][0].split("/")[-1] for job in jobs]
        with (root / "upload-groups").open("a") as log:
            log.write(json.dumps(names) + "\n")
        first = names == ["stream-first"]
        total = 100 * len(names)
        print(json.dumps({"progress":{"phase":"Dateien über HTTPS hochladen","done":60 if first else 50,
                                      "total":total,"speed":100}}), flush=True)
        print(json.dumps({"serverUploadDirectories":["upload"]}), flush=True)
        marker = root / ("release-stream-first" if first else "release-stream-group")
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists()
        print(json.dumps({"uploadResults":{job["id"]:{"message":"copied"} for job in jobs},
                          "transferredBytes":total}))
        sys.exit(0)
    with (root / "requests").open("a") as log:
        log.write(json.dumps([name, action["directory"], action["localRoot"], action["targetDirectory"]]) + "\n")
    if name == "first":
        deadline = time.monotonic() + 10
        while not (root / "release").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (root / "release").exists()
    if name == "retry" and not (root / "retried").exists():
        (root / "retried").touch()
        print(json.dumps({"error": "synthetic transfer failure"}))
    else:
        print(json.dumps({"message": "copied"}))
"""

with tempfile.TemporaryDirectory(prefix="dirschl-transfer-queue-") as tmp:
    root = Path(tmp)
    app = root / "QueueTest.app" / "Contents"
    (app / "MacOS").mkdir(parents=True)
    (app / "Resources").mkdir()
    shutil.copytree(BUNDLE / "Contents" / "Resources" / "Python", app / "Resources" / "Python", symlinks=True)
    shutil.copytree(BUNDLE / "Contents" / "Helpers", app / "Helpers", symlinks=True)
    with (app / "Info.plist").open("wb") as stream:
        plistlib.dump({"CFBundleIdentifier": "com.dirschl.backup.queue-test",
                       "CFBundleExecutable": "QueueTest", "CFBundlePackageType": "APPL"}, stream)
    (app / "Resources" / "backup.py").write_text(ENGINE)
    source = (PROJECT / "Sources" / "BackupApp.swift").read_text()
    swift = root / "Driver.swift"
    swift.write_text(source.replace("@main\n", "", 1) + DRIVER)
    binary = app / "MacOS" / "QueueTest"
    subprocess.run(["/usr/bin/swiftc", "-parse-as-library", "-module-cache-path", str(root / "module-cache"),
                    str(swift), str(PROJECT / "Sources" / "BackupHelp.swift"), str(PROJECT / "Sources" / "Keys.swift"),
                    str(PROJECT / 'Sources' / 'AccessTransfer.swift'), '-I', str(PROJECT / 'Sources' / 'Argon2'),
                    str(Path(subprocess.check_output([str(PROJECT / 'scripts' / 'build-argon2.sh')], text=True).strip()) / 'libargon2.a'),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary), str(root)], env={**os.environ, "DIRSCHL_QUEUE_TEST": str(root)}, check=True, timeout=30)
    requests = [json.loads(line) for line in (root / "requests").read_text().splitlines()]
    assert [row[0] for row in requests] == ["first", "retry", "last", "retry"], requests
    assert requests[2] == ["last", "source", "/captured/mac", "another/folder"]
    groups = [json.loads(line) for line in (root / "upload-groups").read_text().splitlines()]
    assert groups == [["stream-first"], ["stream-queued-a", "stream-queued-b"]], groups
    moves = [json.loads(line) for line in (root / "moves").read_text().splitlines()]
    assert moves == [[side, "Quelle", ["Quelle/Projekt"], "Ziel"] for side in ("local","remote")]
