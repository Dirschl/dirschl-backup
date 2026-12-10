import AppKit
import CryptoKit
import Darwin
import DirschlArgon2
import SwiftUI
import UniformTypeIdentifiers

// Each credential is tied to the endpoint configured for its own protocol.
enum TransferCredential: String, Codable, CaseIterable, CodingKeyRepresentable {
    case ftp, sftp, webdav, s3, db, wp, direct, notes

    var title: String {
        switch self {
        case .ftp: Transport.ftps.label
        case .sftp: Transport.sftp.label
        case .webdav: Transport.webdav.label
        case .s3: Transport.s3.label
        case .db: localized("Datenbank")
        case .wp: DatabaseMode.wordpressHTTPS.label
        case .direct: localized("Direkter HTTPS-Connector")
        case .notes: localized("Notizen")
        }
    }

    func account(_ id: UUID) -> String { "\(rawValue)-\(id)" }
}

struct TransferProfile: Codable, Identifiable {
    let profile: Profile
    var credentials: [TransferCredential: String]
    var id: UUID { profile.id }
}

struct TransferPayload: Codable {
    var profiles: [TransferProfile]
    var keys: KeysArchive
    var archivePassword: String?

    func validate() throws -> Self {
        guard Set(profiles.map(\.id)).count == profiles.count,
              Set(keys.entries.map(\.id)).count == keys.entries.count,
              profiles.allSatisfy({ !$0.profile.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }),
              keys.entries.allSatisfy({ !$0.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) else {
            throw AppError(localized("Die Übertragungsdatei hat ein ungültiges Format."))
        }
        return self
    }
}

struct AccessTransferFile: Codable {
    private var format = "DIRSCHL Backup Transfer"
    private var version = 1
    let payload: TransferPayload?
    private let salt: Data?
    private let sealed: Data?
    static let maxBytes = 32 * 1024 * 1024
    private static let context = Data("DIRSCHL Backup Transfer v1".utf8)
    var encrypted: Bool { salt != nil }

    init(payload: TransferPayload, password: String?) throws {
        if let password {
            let salt = SymmetricKey(size: .bits128).withUnsafeBytes { Data($0) }
            let key = try Self.deriveKey(password: password, salt: salt)
            let data = try JSONEncoder().encode(payload)
            let box = try AES.GCM.seal(data, using: key, authenticating: Self.context)
            guard let combined = box.combined else { throw AppError(localized("Die Übertragungsdatei konnte nicht verschlüsselt werden.")) }
            self.payload = nil
            self.salt = salt
            self.sealed = combined
        } else {
            self.payload = payload
            self.salt = nil
            self.sealed = nil
        }
    }

    static func decode(_ data: Data) throws -> Self {
        do {
            guard data.count <= maxBytes else { throw CocoaError(.fileReadTooLarge) }
            let file = try JSONDecoder().decode(Self.self, from: data)
            guard file.format == "DIRSCHL Backup Transfer", file.version == 1,
                  (file.payload != nil && file.salt == nil && file.sealed == nil)
                    || (file.payload == nil && file.salt?.count == 16 && (file.sealed?.count ?? 0) >= 28) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            _ = try file.payload?.validate()
            return file
        } catch { throw AppError(localized("Die Übertragungsdatei hat ein ungültiges Format.")) }
    }

    func unlock(password: String) throws -> TransferPayload {
        if let payload { return payload }
        do {
            guard let salt, let sealed else { throw CocoaError(.fileReadCorruptFile) }
            let key = try Self.deriveKey(password: password, salt: salt)
            let contents = try AES.GCM.open(AES.GCM.SealedBox(combined: sealed), using: key, authenticating: Self.context)
            return try JSONDecoder().decode(TransferPayload.self, from: contents).validate()
        } catch { throw AppError(localized("Passwort falsch oder Übertragungsdatei beschädigt.")) }
    }

    static func write(_ data: Data, to url: URL) throws {
        guard data.count <= maxBytes else { throw CocoaError(.fileWriteOutOfSpace) }
        let folder = url.deletingLastPathComponent().appendingPathComponent(".dirschl-transfer-\(UUID())", isDirectory: true)
        let manager = FileManager.default
        try manager.createDirectory(at: folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? manager.removeItem(at: folder) }
        let file = folder.appendingPathComponent("export.json")
        try data.write(to: file)
        try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        guard rename(file.path, url.path) == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
    }

    private static func deriveKey(password: String, salt: Data) throws -> SymmetricKey {
        let input = Data(password.utf8)
        guard !input.isEmpty, input.count <= 4096 else { throw AppError(localized("Die Übertragungsdatei konnte nicht verschlüsselt werden.")) }
        var output = Data(count: 32)
        let status = output.withUnsafeMutableBytes { digest in
            input.withUnsafeBytes { phrase in
                salt.withUnsafeBytes { random in
                    // RFC 9106's second recommended Argon2id profile. Version 1 fixes these parameters.
                    argon2id_hash_raw(3, 65536, 4, phrase.baseAddress, phrase.count, random.baseAddress, random.count,
                                      digest.baseAddress, digest.count)
                }
            }
        }
        guard status == 0 else { throw AppError(localized("Die Übertragungsdatei konnte nicht verschlüsselt werden.")) }
        return SymmetricKey(data: output)
    }
}

enum TransferItem: Hashable {
    case profile(UUID), credential(UUID, TransferCredential), key(UUID), archivePassword
}

struct TransferRow: Identifiable {
    enum Status { case available, conflict, unavailable }
    let id: TransferItem
    let title: String
    var detail = ""
    var status = Status.available
    var targetAccount: String?
    var originalSecret: String?
    var originalKey: VaultEntry?
}

struct TransferGroup: Identifiable {
    let id: String
    let title: String
    var rows: [TransferRow] = []
    var children: [TransferGroup] = []
    var allRows: [TransferRow] { rows + children.flatMap(\.allRows) }
}

struct TransferImport {
    let payload: TransferPayload
    let groups: [TransferGroup]
    let targets: [UUID: UUID]
    var rows: [TransferRow] { groups.flatMap(\.allRows) }

    init(_ payload: TransferPayload, profiles: [Profile], keys: KeysArchive,
         readSecret: (String) throws -> String = Credential.transferRead) throws {
        self.payload = payload
        var rows: [TransferItem: TransferRow] = [:]
        var targets: [UUID: UUID] = [:]
        for item in payload.profiles {
            let exact = profiles.first { $0.id == item.id }
            let matches = profiles.filter { $0.name == item.profile.name && $0.matchesTransferTarget(item.profile) }
            let target = exact ?? (matches.count == 1 ? matches.first : nil)
            let id = target?.id ?? item.id
            targets[item.id] = id
            rows[.profile(item.id)] = TransferRow(id: .profile(item.id), title: localized("Profil anlegen"),
                                                     status: target == nil ? .available : .unavailable)
            for (type, value) in item.credentials where !value.isEmpty {
                let itemID = TransferItem.credential(item.id, type)
                let account = type.account(id)
                let sameTarget = target.map { $0.matchesTransferCredential(type, from: item.profile) } ?? true
                let existing = sameTarget ? try readSecret(account) : ""
                rows[itemID] = TransferRow(id: itemID, title: type.title,
                                            detail: !sameTarget ? localized("Anderes Verbindungsziel") : "",
                                            status: !sameTarget || existing == value ? .unavailable : existing.isEmpty ? .available : .conflict,
                                            targetAccount: account, originalSecret: existing)
            }
        }
        for entry in payload.keys.entries {
            let itemID = TransferItem.key(entry.id)
            let matches = keys.entries.filter { $0.group == entry.group && $0.name == entry.name }
            let existing = keys.entry(entry.id) ?? (matches.count == 1 ? matches.first : nil)
            let identical = existing.map { $0.name == entry.name && $0.group == entry.group && $0.notes == entry.notes } == true
            rows[itemID] = TransferRow(id: itemID, title: entry.name, status: identical ? .unavailable : existing == nil ? .available : .conflict,
                                       originalKey: existing)
        }
        if let password = payload.archivePassword, !password.isEmpty {
            let name = Credential.archiveKey
            let existing = try readSecret(name)
            rows[.archivePassword] = TransferRow(id: .archivePassword, title: localized("Archivkennwort"),
                                                 status: existing == password ? .unavailable : existing.isEmpty ? .available : .conflict,
                                                 targetAccount: name, originalSecret: existing)
        }
        groups = Self.groups(profiles: payload.profiles.map(\.profile), keys: payload.keys, rows: rows)
        self.targets = targets
    }

    static func exportGroups(profiles: [Profile], keys: KeysArchive) -> [TransferGroup] {
        var rows: [TransferItem: TransferRow] = [:]
        for profile in profiles {
            rows[.profile(profile.id)] = TransferRow(id: .profile(profile.id), title: localized("Profil-Einstellungen"))
            for type in TransferCredential.allCases {
                let id = TransferItem.credential(profile.id, type)
                rows[id] = TransferRow(id: id, title: type.title)
            }
        }
        for entry in keys.entries {
            rows[.key(entry.id)] = TransferRow(id: .key(entry.id), title: entry.name)
        }
        rows[.archivePassword] = TransferRow(id: .archivePassword, title: localized("Archivkennwort"))
        return groups(profiles: profiles, keys: keys, rows: rows)
    }

    private static func groups(profiles: [Profile], keys: KeysArchive, rows: [TransferItem: TransferRow]) -> [TransferGroup] {
        var groups: [TransferGroup] = []
        let profileGroups = Set(profiles.map(\.group)).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        if !profileGroups.isEmpty {
            groups.append(TransferGroup(id: "profiles", title: localized("Profile"), children: profileGroups.map { group in
                TransferGroup(id: "profiles/\(group)", title: group.isEmpty ? localized("Ohne Gruppe") : localized(group),
                              children: profiles.filter { $0.group == group }.map { profile in
                    let items: [TransferItem] = [.profile(profile.id)] + TransferCredential.allCases.map { .credential(profile.id, $0) }
                    return TransferGroup(id: profile.id.uuidString, title: profile.name, rows: items.compactMap { rows[$0] })
                })
            }))
        }
        if !keys.entries.isEmpty {
            groups.append(TransferGroup(id: "keys", title: localized("Keys"), children: keys.groups.map { group in
                TransferGroup(id: "keys/\(group)", title: group.isEmpty ? localized("Ohne Gruppe") : group,
                              rows: keys.sortedEntries(in: group).compactMap { rows[.key($0.id)] })
            }))
        }
        if let password = rows[.archivePassword] {
            groups.append(TransferGroup(id: "archive", title: localized("Archivformat"), rows: [password]))
        }
        return groups
    }

    static func export(profiles: [Profile], keys: KeysArchive, selected: Set<TransferItem>) throws -> TransferPayload {
        let selectedProfiles = try profiles.compactMap { profile -> TransferProfile? in
            let types = TransferCredential.allCases.filter { selected.contains(.credential(profile.id, $0)) }
            guard !types.isEmpty || selected.contains(.profile(profile.id)) else { return nil }
            var credentials: [TransferCredential: String] = [:]
            for type in types {
                let value = try Credential.transferRead(type.account(profile.id))
                if !value.isEmpty { credentials[type] = value }
            }
            guard !credentials.isEmpty || selected.contains(.profile(profile.id)) else { return nil }
            return TransferProfile(profile: profile.forAccessTransfer, credentials: credentials)
        }
        let password = selected.contains(.archivePassword) ? try Credential.transferRead(Credential.archiveKey) : ""
        return TransferPayload(profiles: selectedProfiles, keys: keys.transferSelection { selected.contains(.key($0)) },
                               archivePassword: password.isEmpty ? nil : password)
    }
}

struct AccessTransferSettings: View {
    enum Operation: Identifiable {
        case export
        case `import`(AccessTransferFile)

        var id: String {
            if case .export = self { return "export" }
            return "import"
        }

        var file: AccessTransferFile? {
            if case .import(let file) = self { return file }
            return nil
        }
    }

    @ObservedObject var model: BackupModel
    @ObservedObject var keys: KeysVault
    var helpTarget: BackupHelpTarget?
    @State private var operation: Operation?
    @State private var error: String?

    var body: some View {
        Section(localized("Datenübertragung")) {
            Button(localized("Zugangsdaten und Keys exportieren …")) { operation = .export }
            Button(localized("Zugangsdaten und Keys importieren …"), action: open)
                .disabled(model.hasActiveJobs)
                .guideHighlight(.transfer, active: helpTarget)
        }
        .sheet(item: $operation) { operation in
            AccessTransferDialog(model: model, keys: keys, operation: operation)
        }
        .alert(localized("Datenübertragung"), isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
            Button("OK") { error = nil }
        } message: { Text(error ?? "") }
    }

    private func open() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            guard try (url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0) <= AccessTransferFile.maxBytes else {
                throw AppError(localized("Die Übertragungsdatei hat ein ungültiges Format."))
            }
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            let file = try AccessTransferFile.decode(handle.read(upToCount: AccessTransferFile.maxBytes + 1) ?? Data())
            operation = .import(file)
        } catch { self.error = error.localizedDescription }
    }
}

private struct AccessTransferDialog: View {
    let model: BackupModel
    let keys: KeysVault
    let operation: AccessTransferSettings.Operation
    @Environment(\.dismiss) private var dismiss
    @State private var groups: [TransferGroup] = []
    @State private var selected = Set<TransferItem>()
    @State private var expanded = Set<String>()
    @State private var archive: KeysArchive?
    @State private var plan: TransferImport?
    @State private var encrypted = true
    @State private var password = ""
    @State private var confirmation = ""
    @State private var busy = false
    @State private var warnPlain = false
    @State private var error: String?
    @State private var completion: String?

    private var file: AccessTransferFile? { operation.file }
    private var exporting: Bool { file == nil }
    private var showPassword: Bool { !exporting && plan == nil && file?.encrypted == true }
    private var available: Set<TransferItem> { Set(groups.flatMap(\.allRows).filter { $0.status == .available }.map(\.id)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            Text(exporting ? localized("Zugangsdaten und Keys exportieren …") : localized("Zugangsdaten und Keys importieren …"))
                .font(.title2.weight(.semibold))
            if showPassword {
                SecureField(localized("Exportpasswort"), text: $password).textFieldStyle(.roundedBorder)
                Spacer()
            } else {
                if exporting {
                    Picker(localized("Dateiformat"), selection: $encrypted) {
                        Text(localized("Mit Passwort verschlüsselt")).tag(true)
                        Text(localized("Klartext (JSON)")).tag(false)
                    }.pickerStyle(.segmented)
                    if encrypted {
                        HStack {
                            SecureField(localized("Exportpasswort"), text: $password)
                            SecureField(localized("Passwort wiederholen"), text: $confirmation)
                        }.textFieldStyle(.roundedBorder)
                    } else {
                        Text(localized("Die Datei enthält lesbare Passwörter und API-Schlüssel.")).foregroundStyle(.red)
                    }
                } else {
                    Text(localized("Vorhandene Werte werden nur ersetzt, wenn du „Ersetzen“ auswählst.")).foregroundStyle(.secondary)
                }
                HStack {
                    Button(localized("Alles auswählen")) { selected.formUnion(available) }
                    Button(localized("Auswahl aufheben")) { selected.removeAll() }
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 9) {
                        ForEach(groups) { group in
                            TransferGroupView(group: group, selected: $selected, expanded: $expanded)
                        }
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 6))
            }
            if let error { Text(error).font(.callout).foregroundStyle(.red) }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button(localized("Abbrechen")) { dismiss() }.keyboardShortcut(.cancelAction).disabled(busy)
                if exporting {
                    Button(localized("Exportieren")) {
                        if encrypted { export() } else { warnPlain = true }
                    }
                    .disabled(busy || archive == nil || selected.isEmpty || (encrypted && (password.isEmpty || password != confirmation)))
                    .keyboardShortcut(.defaultAction)
                } else if showPassword {
                    Button(localized("Entschlüsseln"), action: unlock).disabled(busy || password.isEmpty).keyboardShortcut(.defaultAction)
                } else {
                    Button(localized("Importieren"), action: apply)
                        .disabled(busy || plan == nil || selected.isEmpty || model.hasActiveJobs).keyboardShortcut(.defaultAction)
                }
            }
        }
        .padding(23)
        .frame(width: 640, height: showPassword ? 190 : 535)
        .interactiveDismissDisabled(busy)
        .task {
            guard groups.isEmpty else { return }
            do {
                if exporting {
                    let saved = try keys.readForTransfer()
                    archive = saved
                    setup(TransferImport.exportGroups(profiles: model.settings.profiles, keys: saved))
                } else if let payload = file?.payload { try prepare(payload) }
            } catch { self.error = error.localizedDescription }
        }
        .alert(localized("In Klartext exportieren?"), isPresented: $warnPlain) {
            Button(localized("Abbrechen"), role: .cancel) {}
            Button(localized("In Klartext exportieren"), role: .destructive, action: export)
        } message: { Text(localized("Die Datei enthält lesbare Passwörter und API-Schlüssel.")) }
        .alert(localized("Datenübertragung"), isPresented: Binding(get: { completion != nil }, set: { if !$0 { completion = nil } })) {
            Button("OK") { dismiss() }
        } message: { Text(completion ?? "") }
    }

    private func setup(_ groups: [TransferGroup]) {
        self.groups = groups
        expanded = Set(groups.map(\.id))
        selected = available
    }

    private func prepare(_ payload: TransferPayload) throws {
        let plan = try TransferImport(payload, profiles: model.settings.profiles, keys: keys.readForTransfer())
        self.plan = plan
        setup(plan.groups)
    }

    private func unlock() {
        guard let file else { return }
        let passphrase = password
        busy = true
        error = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                let payload = try await Task.detached { try file.unlock(password: passphrase) }.value
                try prepare(payload)
                password = ""
            } catch { self.error = error.localizedDescription }
        }
    }

    private func export() {
        guard let archive else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = encrypted ? "DIRSCHL-Backup-Transfer.json" : "DIRSCHL-Backup-KLARTEXT.json"
        panel.allowedContentTypes = [.json]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            let payload = try TransferImport.export(profiles: model.settings.profiles, keys: archive, selected: selected)
            guard !payload.profiles.isEmpty || !payload.keys.entries.isEmpty || payload.archivePassword != nil else {
                throw AppError(localized("Die Auswahl enthält keine gespeicherten Werte."))
            }
            let passphrase = encrypted ? password : nil
            busy = true
            error = nil
            Task { @MainActor in
                defer { busy = false }
                do {
                    try await Task.detached {
                        let file = try AccessTransferFile(payload: payload, password: passphrase)
                        let encoder = JSONEncoder()
                        if passphrase == nil { encoder.outputFormatting = [.prettyPrinted, .sortedKeys] }
                        try AccessTransferFile.write(encoder.encode(file), to: url)
                    }.value
                    password = ""
                    confirmation = ""
                    completion = localized("Die Übertragungsdatei wurde gespeichert.")
                } catch { self.error = error.localizedDescription }
            }
        } catch { self.error = error.localizedDescription }
    }

    private func apply() {
        guard let plan else { return }
        do {
            let count = try model.applyAccessTransfer(plan, selected: selected, keys: keys)
            completion = localized("Übernommene Einträge: {0}", count)
        } catch { self.error = error.localizedDescription }
    }
}

private struct TransferGroupView: View {
    let group: TransferGroup
    @Binding var selected: Set<TransferItem>
    @Binding var expanded: Set<String>

    var body: some View {
        let items = Set(group.allRows.filter { $0.status == .available }.map(\.id))
        DisclosureGroup(isExpanded: binding(group.id, in: $expanded)) {
            VStack(alignment: .leading, spacing: 7) {
                ForEach(group.rows) { row in
                    HStack {
                        Text(row.title)
                        Spacer()
                        if !row.detail.isEmpty { Text(row.detail).foregroundStyle(.secondary) }
                        if row.status == .conflict {
                            Toggle(localized("Ersetzen"), isOn: binding(row.id, in: $selected)).toggleStyle(.checkbox)
                        } else {
                            Toggle(row.title, isOn: binding(row.id, in: $selected))
                                .labelsHidden().toggleStyle(.checkbox).disabled(row.status == .unavailable)
                        }
                    }
                    .foregroundStyle(row.status == .unavailable ? .secondary : .primary)
                }
                ForEach(group.children) { child in
                    TransferGroupView(group: child, selected: $selected, expanded: $expanded)
                }
            }
            .padding(.leading, 7)
        } label: {
            Toggle(group.title, isOn: Binding(get: { !items.isEmpty && items.isSubset(of: selected) }, set: { enabled in
                if enabled { selected.formUnion(items) } else { selected.subtract(items) }
            }))
            .toggleStyle(.checkbox)
            .disabled(items.isEmpty)
        }
    }

    private func binding<T: Hashable>(_ item: T, in set: Binding<Set<T>>) -> Binding<Bool> {
        Binding(get: { set.wrappedValue.contains(item) }, set: { enabled in
            if enabled { set.wrappedValue.insert(item) } else { set.wrappedValue.remove(item) }
        })
    }
}
