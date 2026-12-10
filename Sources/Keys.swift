import AppKit
import CryptoKit
import Darwin
import SwiftUI

struct VaultEntry: Codable, Equatable, Identifiable {
    var id = UUID()
    var name = ""
    var group = ""
    var notes = ""
}

struct KeysArchive: Codable {
    var entries: [VaultEntry] = []
    private var order: [String: [UUID]] = [:]

    func entry(_ id: UUID) -> VaultEntry? { entries.first { $0.id == id } }

    func transferSelection(_ includes: (UUID) -> Bool) -> Self {
        var result = self
        result.entries = groups.flatMap { sortedEntries(in: $0) }.filter { includes($0.id) }
        result.order = order.mapValues { $0.filter(includes) }.filter { !$0.value.isEmpty }
        return result
    }

    mutating func applyTransfer(_ changes: [(VaultEntry, VaultEntry?)]) throws {
        let existingGroups = Set(groups)
        for (entry, original) in changes { try save(entry, original: original) }
        for group in groups where !existingGroups.contains(group) {
            let incoming = changes.map(\.0).filter { $0.group == group }.map(\.id)
            if incoming.count > 1 { order[group] = incoming }
        }
    }

    var groups: [String] {
        Set(entries.map(\.group)).sorted { lhs, rhs in
            let comparison = lhs.localizedStandardCompare(rhs)
            return comparison == .orderedSame ? lhs < rhs : comparison == .orderedAscending
        }
    }

    func sortedEntries(in group: String) -> [VaultEntry] {
        let positions = Dictionary((order[group] ?? []).enumerated().map { ($0.element, $0.offset) },
                                   uniquingKeysWith: { first, _ in first })
        return entries.filter { $0.group == group }.sorted { lhs, rhs in
            let left = positions[lhs.id] ?? Int.max
            let right = positions[rhs.id] ?? Int.max
            if left != right { return left < right }
            let comparison = lhs.name.localizedStandardCompare(rhs.name)
            return comparison == .orderedSame ? lhs.id.uuidString < rhs.id.uuidString : comparison == .orderedAscending
        }
    }

    mutating func save(_ entry: VaultEntry, original: VaultEntry?) throws {
        if let index = entries.firstIndex(where: { $0.id == entry.id }) {
            guard entries[index] == original else { throw AppError(localized("Dieser Key wurde inzwischen geändert.")) }
            if entries[index].group != entry.group { removeOrder(entry.id, from: entries[index].group) }
            entries[index] = entry
        } else {
            guard original == nil else { throw AppError(localized("Dieser Key wurde inzwischen geändert.")) }
            entries.append(entry)
        }
    }

    mutating func remove(_ entry: VaultEntry) throws {
        guard self.entry(entry.id) == entry else { throw AppError(localized("Dieser Key wurde inzwischen geändert.")) }
        entries.removeAll { $0.id == entry.id }
        removeOrder(entry.id, from: entry.group)
    }

    mutating func move(_ source: UUID, relativeTo target: UUID, edge: ProfileInsertionEdge) -> Bool {
        guard source != target, let group = entry(source)?.group, entry(target)?.group == group else { return false }
        let before = sortedEntries(in: group).map(\.id)
        var after = before.filter { $0 != source }
        guard let position = after.firstIndex(of: target) else { return false }
        after.insert(source, at: position + (edge == .after ? 1 : 0))
        guard before != after else { return false }
        order[group] = after
        return true
    }

    private mutating func removeOrder(_ id: UUID, from group: String) {
        order[group]?.removeAll { $0 == id }
        if order[group]?.isEmpty == true { order[group] = nil }
    }
}

struct KeysStorage {
    let url: URL
    var service = "com.dirschl.backup.local.keys"
    private static let context = Data("com.dirschl.backup.keys.v1".utf8)

    func read() throws -> KeysArchive { try decrypt().archive }

    private func decrypt() throws -> (archive: KeysArchive, key: SymmetricKey?) {
        let data: Data
        do { data = try Data(contentsOf: url) }
        catch let error as CocoaError where error.code == .fileReadNoSuchFile { return (KeysArchive(), nil) }
        let key = try encryptionKey(create: false)
        do {
            let box = try AES.GCM.SealedBox(combined: data)
            let contents = try AES.GCM.open(box, using: key, authenticating: Self.context)
            return (try JSONDecoder().decode(KeysArchive.self, from: contents), key)
        } catch { throw AppError(localized("Die Keys-Datei konnte nicht entschlüsselt werden.")) }
    }

    func update(_ change: (inout KeysArchive) throws -> Bool) throws -> KeysArchive {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let lock = open(url.appendingPathExtension("lock").path, O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard lock >= 0 else { throw AppError(localized("Keys konnten nicht gespeichert werden.")) }
        defer { close(lock) }
        guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw AppError(localized("Keys werden gerade gespeichert. Erneut versuchen.")) }
        var (archive, existingKey) = try decrypt()
        guard try change(&archive) else { return archive }
        let key = try existingKey ?? encryptionKey(create: true)
        let box = try AES.GCM.seal(JSONEncoder().encode(archive), using: key, authenticating: Self.context)
        guard let combined = box.combined else { throw AppError(localized("Keys konnten nicht gespeichert werden.")) }
        try combined.write(to: url, options: .atomic)
        return archive
    }

    private func encryptionKey(create: Bool) throws -> SymmetricKey {
        let item = LocalKeychainItem(service: service, account: "vault-key")
        if let data = try item.read() {
            guard data.count == 32 else {
                throw AppError(localized("Der Schlüssel für Keys konnte nicht gelesen werden."))
            }
            return SymmetricKey(data: data)
        }
        if create {
            let key = SymmetricKey(size: .bits256)
            if try item.create(key.withUnsafeBytes { Data($0) }) { return key }
            return try encryptionKey(create: false)
        }
        throw AppError(localized("Der Schlüssel für Keys konnte nicht gelesen werden."))
    }
}

@MainActor
final class KeysVault: ObservableObject {
    @Published private(set) var archive: KeysArchive?
    @Published var error: String?
    private let storage: KeysStorage

    init(storage: KeysStorage = KeysStorage(url: BackupModel.profilesFile.deletingLastPathComponent().appendingPathComponent("Keys.vault"))) {
        self.storage = storage
    }

    func load() {
        do { archive = try storage.read() }
        catch {
            archive = nil
            self.error = error.localizedDescription
        }
    }

    func readForTransfer() throws -> KeysArchive { try storage.read() }

    func applyTransfer(_ changes: [(VaultEntry, VaultEntry?)]) throws {
        archive = try storage.update { archive in
            try archive.applyTransfer(changes)
            return true
        }
    }

    func save(_ draft: KeyDraft) -> Bool {
        var entry = draft.entry
        entry.name = entry.name.trimmingCharacters(in: .whitespacesAndNewlines)
        entry.group = entry.group.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !entry.name.isEmpty else { return false }
        return update { archive in
            try archive.save(entry, original: draft.original)
            return true
        }
    }

    func remove(_ entry: VaultEntry) -> Bool {
        update { archive in
            try archive.remove(entry)
            return true
        }
    }

    func move(_ source: UUID, relativeTo target: UUID, edge: ProfileInsertionEdge) {
        _ = update { $0.move(source, relativeTo: target, edge: edge) }
    }

    private func update(_ change: (inout KeysArchive) throws -> Bool) -> Bool {
        do {
            archive = try storage.update(change)
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }
}

struct KeyDraft {
    var entry: VaultEntry
    let original: VaultEntry?
}

struct KeysSelection {
    var selected: UUID?
    var newEntry: UUID?
    var drafts: [UUID: KeyDraft] = [:]

    mutating func startNew(in group: String) {
        if let newEntry {
            selected = newEntry
            return
        }
        let entry = VaultEntry(group: group)
        drafts[entry.id] = KeyDraft(entry: entry, original: nil)
        newEntry = entry.id
        selected = entry.id
    }

    mutating func clearDraft(_ id: UUID) {
        drafts[id] = nil
        if newEntry == id { newEntry = nil }
    }
}

struct KeysSidebar: View {
    @ObservedObject var vault: KeysVault
    @Binding var selection: KeysSelection
    let search: ProfileListSearch
    @State private var sorting = SidebarSortGesture()
    @State private var deleting: VaultEntry?

    var body: some View {
        List(selection: $selection.selected) {
            if let id = selection.newEntry {
                Label(localized("Neuer Key"), systemImage: "plus").tag(id)
            }
            if let archive = vault.archive {
                ForEach(archive.groups, id: \.self) { group in
                    let entries = archive.sortedEntries(in: group).filter(search.matches)
                    if !entries.isEmpty {
                        Section(group.isEmpty ? localized("Ohne Gruppe") : group) {
                            ForEach(entries) { entry in
                                Label {
                                    SidebarRowTitle(id: entry.id, sorting: sorting, title: entry.name, sortGroup: group, select: {
                                        selection.selected = entry.id
                                    }, move: { source, edge in
                                        vault.move(source, relativeTo: entry.id, edge: edge)
                                    })
                                    .help(entry.name)
                                } icon: {
                                    Image(systemName: "key").foregroundStyle(.secondary)
                                }
                                .tag(entry.id)
                                .contextMenu {
                                    Button(localized("Key löschen …"), role: .destructive) { deleting = entry }
                                }
                            }
                        }
                    }
                }
            }
        }
        .overlay {
            if search.isActive && selection.newEntry == nil,
               vault.archive?.entries.contains(where: search.matches) == false {
                Text(localized("Keine Treffer.")).foregroundStyle(.secondary).allowsHitTesting(false)
            }
        }
        .task {
            if vault.archive == nil { vault.load() }
            if selection.selected == nil, let archive = vault.archive, let group = archive.groups.first {
                selection.selected = archive.sortedEntries(in: group).first?.id
            }
        }
        .alert(localized("Key „{0}“ löschen?", deleting?.name ?? ""), isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }
        ), presenting: deleting) { entry in
            Button(localized("Key löschen"), role: .destructive) {
                if vault.remove(entry) {
                    selection.clearDraft(entry.id)
                    if selection.selected == entry.id { selection.selected = nil }
                }
            }
            Button(localized("Abbrechen"), role: .cancel) {}
        } message: { _ in
            Text(localized("Name, Gruppe und Notizen dieses Keys werden gelöscht."))
        }
    }
}

struct KeysDetail: View {
    @ObservedObject var vault: KeysVault
    @Binding var selection: KeysSelection

    var body: some View {
        Group {
            if vault.archive == nil {
                Button(localized("Erneut versuchen"), action: vault.load)
            } else if let id = selection.selected, let draft = draft(for: id) {
                editor(for: id, current: draft).id(id)
            } else {
                ContentUnavailableView(localized("Key auswählen"), systemImage: "key")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .alert(localized("Keys"), isPresented: Binding(
            get: { vault.error != nil }, set: { if !$0 { vault.error = nil } }
        )) {
            Button("OK") { vault.error = nil }
        } message: { Text(vault.error ?? "") }
    }

    private func draft(for id: UUID) -> KeyDraft? {
        if let draft = selection.drafts[id] { return draft }
        return vault.archive?.entry(id).map { KeyDraft(entry: $0, original: $0) }
    }

    private func editor(for id: UUID, current: KeyDraft) -> some View {
        let entry = Binding<VaultEntry>(get: { draft(for: id)?.entry ?? current.entry }, set: {
            guard var draft = draft(for: id) else { return }
            draft.entry = $0
            selection.drafts[id] = draft
        })
        return VStack(alignment: .leading, spacing: 16) {
            Text(current.original?.name ?? localized("Neuer Key")).font(.title2.weight(.semibold)).lineLimit(1)
            HStack(spacing: 16) {
                metadataField(localized("Name"), text: entry.name)
                metadataField(localized("Gruppe"), text: entry.group)
            }
            Text(localized("Notizen")).font(.headline)
            ProfileNotesEditor(text: entry.notes, editable: true)
                .frame(minHeight: 180, maxHeight: .infinity)
                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
            HStack {
                Spacer()
                if current.entry != current.original {
                    Button(localized("Abbrechen")) {
                        selection.clearDraft(id)
                        if current.original == nil { selection.selected = nil }
                    }
                }
                Button(localized("Speichern")) {
                    if let draft = draft(for: id), vault.save(draft) { selection.clearDraft(id) }
                }
                .buttonStyle(.borderedProminent)
                .disabled(current.entry == current.original || current.entry.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(28)
        .frame(maxWidth: 850, maxHeight: .infinity)
    }

    private func metadataField(_ title: String, text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title).font(.callout)
            TextField(title, text: text)
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .disableAutocorrection(true)
        }
        .frame(maxWidth: .infinity)
    }
}
