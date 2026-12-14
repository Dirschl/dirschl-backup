import AppKit
import CryptoKit
import CoreText
import Darwin
import Foundation
import LocalAuthentication
import os
import QuickLookUI
import Security
import ServiceManagement
import SwiftUI
import UniformTypeIdentifiers

enum AppLanguage: String, CaseIterable {
    case system, en, es, zhHans = "zh-Hans", hi, fr, ar, ja, ko, de

    static let preferenceKey = "backupAppLanguage"

    var title: String {
        switch self {
        case .system: localized("System")
        case .en: "English"
        case .es: "Español"
        case .zhHans: "简体中文"
        case .hi: "हिन्दी"
        case .fr: "Français"
        case .ar: "العربية"
        case .ja: "日本語"
        case .ko: "한국어"
        case .de: "Deutsch"
        }
    }

    func resolved(preferred: [String] = Locale.preferredLanguages) -> AppLanguage {
        guard self == .system else { return self }
        for preference in preferred {
            let code = preference.lowercased().replacingOccurrences(of: "_", with: "-")
            if code == "zh" || code.hasPrefix("zh-") { return .zhHans }
            if let short = code.split(separator: "-").first, let language = AppLanguage(rawValue: String(short)),
               language != .system { return language }
        }
        return .en
    }
}

enum AppLocalization {
    static var language: AppLanguage {
        let preference = UserDefaults.standard.string(forKey: AppLanguage.preferenceKey) ?? AppLanguage.system.rawValue
        return (AppLanguage(rawValue: preference) ?? .system).resolved()
    }

    static var locale: Locale { Locale(identifier: language.rawValue) }

    static func resource(_ name: String, for language: AppLanguage) -> URL? {
        Bundle.main.resourceURL?.appendingPathComponent("\(language.rawValue).lproj", isDirectory: true)
            .appendingPathComponent(name)
    }

    private static let catalogs: [AppLanguage: [String: String]] = Dictionary(uniqueKeysWithValues:
        AppLanguage.allCases.compactMap { language in
            guard language != .system, let url = resource("Interface.json", for: language),
                  let data = try? Data(contentsOf: url),
                  let catalog = try? JSONDecoder().decode([String: String].self, from: data) else { return nil }
            return (language, catalog)
        })

    static func text(_ key: String, _ arguments: [Any] = [], language: AppLanguage = Self.language) -> String {
        let template = catalogs[language]?[key] ?? (language == .de ? key : catalogs[.en]?[key] ?? key)
        guard !arguments.isEmpty else { return template }
        return template.split(separator: "{", omittingEmptySubsequences: false).enumerated().map { index, part in
            guard index > 0 else { return String(part) }
            guard let end = part.firstIndex(of: "}"), let argument = Int(part[..<end]), arguments.indices.contains(argument)
            else { return "{" + part }
            return String(describing: arguments[argument]) + part[part.index(after: end)...]
        }.joined()
    }

    private static let messagePatterns: [(String, NSRegularExpression)] = (catalogs[.en] ?? [:]).keys.compactMap { key in
        let parts = key.components(separatedBy: #"{"#)
        guard parts.count > 1, parts.contains(where: { $0.count > 10 }) else { return nil }
        let body = parts.enumerated().map { index, part in
            guard index > 0, let end = part.firstIndex(of: "}"), Int(part[..<end]) != nil else {
                return NSRegularExpression.escapedPattern(for: part)
            }
            return "(.+?)" + NSRegularExpression.escapedPattern(for: String(part[part.index(after: end)...]))
        }.joined()
        return (try? NSRegularExpression(pattern: "^" + body + "$", options: .dotMatchesLineSeparators)).map { (key, $0) }
    }.sorted { $0.0.count > $1.0.count }

    static func message(_ source: String) -> String {
        guard language != .de else { return source }
        let exact = text(source)
        if exact != source { return exact }
        for (key, pattern) in messagePatterns {
            guard let match = pattern.firstMatch(in: source, range: NSRange(source.startIndex..., in: source)) else { continue }
            let arguments = (1..<match.numberOfRanges).compactMap { index in
                Range(match.range(at: index), in: source).map { message(String(source[$0])) }
            }
            return text(key, arguments)
        }
        return source
    }

    static func date(_ date: Date) -> String {
        date.formatted(Date.FormatStyle(date: .abbreviated, time: .shortened).locale(locale))
    }
}

func localized(_ key: String, _ arguments: Any...) -> String {
    AppLocalization.text(key, arguments)
}

enum BackupHelpTarget: String, Identifiable {
    case profiles, destination, connection, database, scope, check, backup, batch, files, restore, schedule
    case groups, compare, trash, security, keys, transfer
    var id: String { rawValue }
}

enum SnapshotAction: String, CaseIterable, Identifiable {
    case security, local, online, transfer, save, delete

    var id: String { rawValue }

    var title: String {
        switch self {
        case .security: localized("Sicherheitsprüfung starten")
        case .local: localized("Lokal öffnen")
        case .online: localized("Online öffnen")
        case .transfer: localized("Daten übertragen")
        case .save: localized("Sicherungsstand lokal speichern")
        case .delete: localized("Sicherungsstand löschen")
        }
    }

    var symbol: String {
        switch self {
        case .security: "shield"
        case .local: "laptopcomputer"
        case .online: "globe"
        case .transfer: "tray.and.arrow.up"
        case .save: "tray.and.arrow.down"
        case .delete: "trash"
        }
    }
}

// MARK: - Profiles and encrypted credentials

enum Transport: String, Codable, CaseIterable {
    case ssh, sftp, https, ftps, webdav, s3, local
    var usesSSH: Bool { self == .ssh || self == .sftp }
    var isCloudStorage: Bool { self == .webdav || self == .s3 }

    var label: String {
        switch self {
        case .ssh: localized("SSH mit rsync")
        case .sftp: "SFTP"
        case .https: "HTTPS Stream"
        case .ftps: localized("FTP mit TLS")
        case .webdav: "WebDAV"
        case .s3: "S3"
        case .local: localized("Lokaler Ordner")
        }
    }
}

enum DatabaseMode: String, Codable, CaseIterable {
    case wordpress, wordpressHTTPS, matomo, secureTransfer, explicitSSH, directTLS, manual, none
    var requiresShell: Bool { [.wordpress, .matomo, .secureTransfer, .explicitSSH].contains(self) }
    var label: String {
        switch self {
        case .wordpress: localized("WordPress automatisch per SSH")
        case .wordpressHTTPS: localized("WordPress über HTTPS")
        case .matomo: localized("Matomo automatisch per SSH")
        case .secureTransfer: localized("Secure Transfer automatisch per SSH")
        case .explicitSSH: localized("Eigene Datenbank per SSH")
        case .directTLS: localized("Direkte Verbindung mit TLS")
        case .manual: localized("Vorhandene SQL-Datei")
        case .none: localized("Nur Dateien")
        }
    }
}

enum WordPressAuthentication: String, Codable, CaseIterable {
    case applicationPassword, connectorKey

    var label: String {
        switch self {
        case .applicationPassword: localized("Anwendungskennwort")
        case .connectorKey: localized("Connector-Schlüssel")
        }
    }
}

enum ProfileKind: String, Codable, CaseIterable {
    case wordpress, matomo, storage, application, applicationWithDatabase, database

    var title: String {
        switch self {
        case .wordpress: "WordPress"
        case .matomo: "Matomo"
        case .storage: localized("Datenspeicher")
        case .application: localized("Anwendung ohne Datenbank")
        case .applicationWithDatabase: localized("Anwendung mit Datenbank")
        case .database: localized("Datenbank")
        }
    }

    var imageName: String { "profile-kind-" + rawValue }
    var supportsLocalPreview: Bool { self == .wordpress || self == .matomo || self == .application }
}

struct LinkedBackupFolder: Codable, Equatable {
    let owner: UUID
    let name: String
}

struct FileAccessConfiguration: Codable, Equatable {
    var host = ""
    var user = ""
    var port: Int?
    var implicitTLS: Bool?
    var root = ""
}

struct DatabaseSSHConfiguration: Codable, Equatable {
    var host = ""
    var user = ""
    var port: Int?
    var sshAlias: String?
    var root = ""

    var address: [String] { [host, String(port ?? 22), user, sshAlias ?? "", root] }
}

struct ConnectorVerification: Codable {
    var identity: String?
    var enabled: Bool?
    var uploads: Bool?
    var edits: Bool?
}

struct DirectConnectorStatus: Codable, Sendable {
    let version: String?
    let uploads: Bool
    let coreRemoval: Bool

    static let bundledRelease: String? = {
        guard let url = Bundle.main.url(forResource: "ConnectorVersion", withExtension: "txt"),
              let value = try? String(contentsOf: url, encoding: .utf8) else { return nil }
        return value.trimmingCharacters(in: .whitespacesAndNewlines)
    }()

    func needsUpdate(comparedWith bundledVersion: String?) -> Bool {
        guard let version else { return true }
        guard let bundledVersion, !bundledVersion.isEmpty else { return false }
        return version.compare(bundledVersion, options: .numeric) == .orderedAscending
    }
}

struct CheckedConnector: Codable {
    let address: String
    let status: DirectConnectorStatus
    let checkedAt: Date
}

struct BackupScope: Codable, Equatable {
    var database: Bool
    var files: Bool

    static let all = Self(database: true, files: true)
    static let filesOnly = Self(database: false, files: true)
    static let databaseOnly = Self(database: true, files: false)

    var hasSelection: Bool { database || files }
}

enum ProfileBackupContent: String, Codable, CaseIterable {
    case all, files, database

    var scope: BackupScope {
        switch self {
        case .all: .all
        case .files: .filesOnly
        case .database: .databaseOnly
        }
    }

    var title: String {
        switch self {
        case .all: localized("Daten und Datenbank")
        case .files: localized("Daten")
        case .database: localized("Nur Datenbank")
        }
    }
}

struct Profile: Codable, Identifiable {
    var id = UUID()
    var name: String
    var group = "Websites"
    var kind: ProfileKind?
    var websiteURL: String?
    var transport: Transport = .ssh
    var sftpEnabled: Bool?
    var fileTransport: Transport {
        get { transport == .ssh && sftpEnabled == true ? .sftp : transport }
        set {
            let previous = fileTransport
            guard previous != newValue else { return }
            if previous.usesSSH && !newValue.usesSSH && databaseMode.requiresShell && databaseSSHAccess == nil {
                databaseSSHAccess = reusableDatabaseSSHAccess
            }
            // Older versions can still read the profile and its SSH settings.
            transport = newValue == .sftp ? .ssh : newValue
            sftpEnabled = newValue == .sftp ? true : nil
            switchFileAccess(from: previous)
            switchConnectorVerification(from: previous)
        }
    }
    var host = ""
    var user = ""
    var sshAlias: String?
    var port: Int?
    var implicitTLS: Bool?
    var root = ""
    var savedFileAccess: [String: FileAccessConfiguration]?
    var s3Region: String?
    var databaseMode: DatabaseMode = .wordpress
    var databaseSSHAccess: DatabaseSSHConfiguration?
    var dbHost = "localhost"
    var dbPort: Int? = 3306
    var dbName = ""
    var dbUser = ""
    var wordpressURL: String?
    var wordpressUser: String?
    var wordpressAuthentication: WordPressAuthentication?
    var directConnectorURL: String?
    var directConnectorIdentity: String?
    var directConnectorEnabled: Bool?
    var directConnectorWriteRequested: Bool?
    var directConnectorUploads: Bool?
    var directConnectorEdits: Bool?
    var connectorCheck: CheckedConnector?
    var serverTrashDirectory: String?
    var serverTrashResolvedDirectory: String?
    var serverTrashSetupError: String?
    var serverTrashResolvedEndpoint: String?
    var serverTrashCapacityMB: Int64?
    var serverTrashFileLimitMB: Int64?
    var serverTrashRetentionDays: Int64?
    var backupPathHistory: BackupPathHistory?
    var savedConnectorVerification: [String: ConnectorVerification]?
    var manualDump = ""
    var includePlugins: Bool?
    var excludeDownloads: Bool?
    var excludeWAV: Bool?
    var excludeAlbumZIPs: Bool?
    var excludedFolders: [String]? = []
    var excludedFiles: [String]?
    var ignoredMalwareGaps: [String]?
    var ignoredMissingWordPressFiles: [String]?
    var encryptArchive: Bool?
    var backupDestination: String?
    var linkedBackupFolder: LinkedBackupFolder?
    var excludes = ""
    var nextRun: Date?
    var excludeFromAutomaticBackups: Bool?
    var automaticBackupEnabled: Bool?
    var automaticBackupIntervalDays: Int?
    var backupContent: ProfileBackupContent?
    var lastBackup: Date?
    var lastBackupSnapshot: String?
    var lastSnapshotDeletion: Date?
    var lastResult: String?
    var pausedBackup: Bool?
    var pendingBackupScope: BackupScope?
    var usesEncryption: Bool { encryptArchive == true }
    var supportsBackups: Bool { !fileTransport.isCloudStorage }
    var kindForDisplay: ProfileKind {
        if let kind { return kind }
        if fileTransport.isCloudStorage { return .storage }
        switch databaseMode {
        case .wordpress, .wordpressHTTPS: return .wordpress
        case .matomo: return .matomo
        case .none: return .application
        default: return .applicationWithDatabase
        }
    }

    var suggestedWebsiteURL: URL? {
        guard kindForDisplay != .storage && kindForDisplay != .database else { return nil }
        if let configured = [wordpressURL, directConnectorURL].compactMap(Self.validWebsiteURL).first { return configured }
        let host = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard host.range(of: #"^(?:[\p{L}\p{N}-]+\.)+[\p{L}][\p{L}\p{N}-]*$"#, options: .regularExpression) != nil else { return nil }
        return Self.validWebsiteURL("https://" + host)
    }

    var publicWebsiteURL: URL? {
        if let websiteURL { return Self.validWebsiteURL(websiteURL) }
        return suggestedWebsiteURL
    }

    static func validWebsiteURL(_ value: String?) -> URL? {
        guard let value else { return nil }
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let address = URLComponents(string: text), let scheme = address.scheme?.lowercased(),
              ["https", "http"].contains(scheme), address.host?.isEmpty == false,
              address.user == nil, address.password == nil else { return nil }
        return address.url
    }

    func canPreview(_ snapshot: Snapshot) -> Bool {
        switch kindForDisplay {
        case .wordpress, .matomo: snapshot.tag == "dateien-und-datenbank"
        case .application: snapshot.containsFiles && (databaseMode == .none || snapshot.tag == "nur-dateien")
        case .applicationWithDatabase where kind == nil: snapshot.canPreview(databaseMode: databaseMode)
        default: false
        }
    }

    var includesInBackupBatch: Bool { automaticBackupEnabled ?? (excludeFromAutomaticBackups != true) }

    var configuredBackupContent: ProfileBackupContent {
        if databaseMode == .none { return .files }
        return backupContent ?? (kindForDisplay == .database ? .database : .all)
    }

    func automaticBackupIsEnabled(legacyServiceEnabled: Bool) -> Bool {
        supportsBackups && (automaticBackupEnabled
            ?? (excludeFromAutomaticBackups != true && (nextRun != nil || legacyServiceEnabled)))
    }

    func backupInterval(defaultDays: Int) -> Int {
        min(365, max(1, automaticBackupIntervalDays ?? (nextRun == nil ? defaultDays : 7)))
    }

    func scheduledBackupDate(lastSuccess: Date?, defaultDays: Int, legacyServiceEnabled: Bool,
                             calendar: Calendar = .current) -> Date? {
        guard automaticBackupIsEnabled(legacyServiceEnabled: legacyServiceEnabled) else { return nil }
        if automaticBackupEnabled == nil, automaticBackupIntervalDays == nil, let nextRun,
           lastSuccess.map({ $0 <= (lastBackup ?? .distantPast) }) != false {
            return nextRun
        }
        guard let last = [lastBackup, lastSuccess].compactMap({ $0 }).max() else {
            return nextRun ?? .distantPast
        }
        return calendar.date(byAdding: .day, value: backupInterval(defaultDays: defaultDays), to: last)
    }
    var cloudCredentialKey: String? { fileTransport.isCloudStorage ? "\(fileTransport.rawValue)-\(id)" : nil }
    var sftpCredentialKey: String? { fileTransport == .sftp ? "sftp-\(id)" : nil }
    var supportsServerTrash: Bool { fileTransport == .ssh || fileTransport == .https }
    var automaticTrashDirectory: String? {
        guard fileTransport == .https, directConnectorURL == serverTrashResolvedEndpoint else { return nil }
        return serverTrashResolvedDirectory
    }
    var usesDirectConnector: Bool { fileTransport == .https || (fileTransport == .ftps && directConnectorEnabled == true) }
    var acceptsFileUploads: Bool {
        fileTransport == .ssh || fileTransport == .sftp || fileTransport == .ftps || fileTransport.isCloudStorage
            || (fileTransport == .https && directConnectorUploads == true)
    }
    private var currentFileAccess: FileAccessConfiguration {
        FileAccessConfiguration(host: host, user: user, port: port, implicitTLS: implicitTLS, root: root)
    }

    var databaseSSHConnection: DatabaseSSHConfiguration {
        databaseSSHAccess ?? (fileTransport.usesSSH
            ? DatabaseSSHConfiguration(host: host, user: user, port: port, sshAlias: sshAlias, root: root)
            : DatabaseSSHConfiguration())
    }

    var reusableDatabaseSSHAccess: DatabaseSSHConfiguration? {
        let access = fileTransport.usesSSH ? currentFileAccess
            : savedFileAccess?[Transport.ssh.rawValue] ?? savedFileAccess?[Transport.sftp.rawValue]
                ?? (fileTransport == .https && legacyConnectorTransport == .ssh ? currentFileAccess : nil)
        guard let access, !access.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return DatabaseSSHConfiguration(host: access.host, user: access.user, port: access.port,
                                        sshAlias: sshAlias, root: access.root)
    }

    private var legacyConnectorTransport: Transport? {
        guard savedFileAccess == nil else { return nil }
        if implicitTLS == true || port == 21 || port == 990 || root == "/" { return .ftps }
        return (sshAlias ?? "").isEmpty ? nil : .ssh
    }

    func connectorAccess(via mode: Transport) -> FileAccessConfiguration? {
        guard fileTransport == .https, mode == .ssh || mode == .ftps,
              let access = savedFileAccess?[mode.rawValue] ?? (legacyConnectorTransport == mode ? currentFileAccess : nil),
              !access.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, access.root.hasPrefix("/") else { return nil }
        if mode == .ssh && access.root == "/" { return nil }
        if mode == .ftps && access.user.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return nil }
        return access
    }
    var editAddress: [String] {
        if fileTransport == .https { return [fileTransport.rawValue, directConnectorURL ?? "", directConnectorIdentity ?? ""] }
        return [fileTransport.rawValue, host, user, sshAlias ?? "", String(port ?? 22), root] + (fileTransport == .s3 ? [s3Region ?? ""] : [])
    }

    var connectorCheckAddress: String? {
        guard let url = directConnectorURL?.trimmingCharacters(in: .whitespacesAndNewlines), !url.isEmpty else { return nil }
        return url
    }

    var checkedConnector: CheckedConnector? {
        guard let address = connectorCheckAddress,
              let check = connectorCheck, check.address == address else { return nil }
        return check
    }

    var connectorVersionLabel: String {
        guard let check = checkedConnector else { return localized("Connector ungeprüft") }
        if let version = check.status.version { return localized("Connector {0}", version) }
        return localized("Connector ohne Versionsangabe")
    }

    var connectorNeedsUpdate: Bool {
        checkedConnector?.status.needsUpdate(comparedWith: DirectConnectorStatus.bundledRelease) == true
    }

    var connectorUpdateLabel: String {
        if let version = DirectConnectorStatus.bundledRelease {
            return localized("Connector-Update verfügbar · {0}", version)
        }
        return localized("Connector-Update verfügbar")
    }

    private mutating func switchFileAccess(from previous: Transport) {
        let current = currentFileAccess
        var saved = savedFileAccess ?? [:]
        let transport = fileTransport
        if savedFileAccess == nil && previous == .https {
            // Older HTTPS profiles kept their last server settings in the shared fields.
            if let mode = legacyConnectorTransport ?? (transport == .ssh || transport == .ftps ? transport : nil) {
                saved[mode.rawValue] = current
            }
        }
        var selected = saved.removeValue(forKey: transport.rawValue)
        if selected == nil && transport.usesSSH {
            let other: Transport = transport == .sftp ? .ssh : .sftp
            selected = previous.usesSSH ? current : saved[other.rawValue]
        }
        let access = selected ?? FileAccessConfiguration()
        saved[previous.rawValue] = current
        savedFileAccess = saved
        host = access.host
        user = access.user
        port = access.port
        implicitTLS = access.implicitTLS
        root = access.root
    }

    private mutating func switchConnectorVerification(from previous: Transport) {
        var saved = savedConnectorVerification ?? [:]
        if previous == .https || previous == .ftps {
            saved[previous.rawValue] = ConnectorVerification(identity: directConnectorIdentity, enabled: directConnectorEnabled,
                                                            uploads: directConnectorUploads, edits: directConnectorEdits)
        }
        let selected = saved.removeValue(forKey: fileTransport.rawValue)
        savedConnectorVerification = saved
        directConnectorIdentity = selected?.identity
        directConnectorEnabled = selected?.enabled
        directConnectorUploads = selected?.uploads
        directConnectorEdits = selected?.edits
    }

    mutating func migrateScope() {
        guard excludedFolders == nil else { return }
        var rules = excludes.split(whereSeparator: \.isNewline).map(String.init)
        if includePlugins != nil {
            rules += [
                "/wp-content/cache/", "/wp-content/et-cache/", "/wp-content/uploads-webpc/",
                "/wp-content/upgrade/", "/wp-content/upgrade-temp-backup/", "/wp-content/debug.log",
                "/wp-content/duplicator-backups/", "/wp-content/dirschl-deploy-backups/", "/wp-content/aiowps_backups/",
                "/wp-content/uploads/dirschl-maintenance-backups/", "/.codex-staging/"
            ]
            if includePlugins == false { rules.append("/wp-content/plugins/") }
            if excludeDownloads == true { rules += ["/download/", "/downloads/", "/wp-content/uploads/dirschl-downloads/"] }
            if excludeWAV == true { rules.append("/wp-content/uploads/dirschl-music/**/*.wav") }
            if excludeAlbumZIPs == true { rules += ["*-album-wav.zip", "*-album-mp3.zip"] }
        }
        var folders: Set<String> = []
        var patterns: [String] = []
        for rule in rules.map({ $0.trimmingCharacters(in: .whitespaces) }) where !rule.isEmpty {
            let isFolder = rule.hasPrefix("/") && rule.hasSuffix("/") && rule.count > 2
            if isFolder && rule.rangeOfCharacter(from: CharacterSet(charactersIn: "*?[]\\")) == nil {
                folders.insert(String(rule.dropFirst().dropLast()))
            } else if !patterns.contains(rule) {
                patterns.append(rule)
            }
        }
        excludedFolders = folders.sorted()
        excludes = patterns.joined(separator: "\n")
        includePlugins = nil
        excludeDownloads = nil
        excludeWAV = nil
        excludeAlbumZIPs = nil
    }
}

struct Snapshot: Codable, Identifiable {
    var id: String
    var time: String
    var tag: String
    var folder: String?
    var databaseDate: String?
    var databaseIdentity: String?
    var directConnectorVersion: String?
    var containsFiles: Bool { tag != "nur-datenbank" }
    var localSaveTitle: String {
        switch tag {
        case "dateien-und-datenbank": localized("DB und Daten lokal speichern")
        case "nur-datenbank": localized("DB lokal speichern")
        default: localized("Daten lokal speichern")
        }
    }
    func canPreview(databaseMode: DatabaseMode) -> Bool {
        tag == "dateien-und-datenbank" || (containsFiles && databaseMode == .none)
    }
    var scope: String {
        switch tag {
        case "dateien-und-datenbank": "Dateien und Datenbank"
        case "nur-datenbank": "Datenbank"
        default: "Dateien"
        }
    }
    fileprivate static func parseDate(_ value: String) -> Date? {
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return iso.date(from: value) ?? ISO8601DateFormatter().date(from: value)
    }
    var creationDate: Date? { Self.parseDate(time) }
    var displayDate: String {
        creationDate.map(AppLocalization.date) ?? time
    }
    var databaseExportDate: Date? {
        guard tag == "dateien-und-datenbank" || tag == "nur-datenbank" else { return nil }
        return Self.parseDate(databaseDate ?? time)
    }
}

extension Profile {
    var forAccessTransfer: Profile {
        var copy = self
        copy.backupDestination = nil
        copy.linkedBackupFolder = nil
        copy.manualDump = ""
        copy.serverTrashDirectory = nil
        copy.serverTrashResolvedDirectory = nil
        copy.serverTrashResolvedEndpoint = nil
        copy.serverTrashSetupError = nil
        copy.backupPathHistory = nil
        copy.lastBackup = nil
        copy.lastBackupSnapshot = nil
        copy.lastSnapshotDeletion = nil
        copy.lastResult = nil
        copy.pausedBackup = nil
        copy.pendingBackupScope = nil
        copy.nextRun = nil
        copy.automaticBackupEnabled = false
        copy.excludeFromAutomaticBackups = true
        return copy
    }

    func matchesTransferTarget(_ other: Profile) -> Bool {
        editAddress == other.editAddress && implicitTLS == other.implicitTLS
    }

    func matchesTransferCredential(_ type: TransferCredential, from other: Profile) -> Bool {
        switch type {
        case .ftp: return matchesFileAccess(.ftps, from: other)
        case .sftp: return matchesFileAccess(.sftp, from: other) && sshAlias == other.sshAlias
        case .webdav: return matchesFileAccess(.webdav, from: other)
        case .s3: return matchesFileAccess(.s3, from: other) && s3Region == other.s3Region
        case .wp:
            return !(wordpressURL ?? "").isEmpty && wordpressURL == other.wordpressURL && wordpressUser == other.wordpressUser
        case .db:
            return [.explicitSSH, .directTLS].contains(databaseMode) && databaseIdentity == other.databaseIdentity
        case .direct:
            return !(directConnectorURL ?? "").isEmpty && directConnectorURL == other.directConnectorURL
                && directConnectorIdentity == other.directConnectorIdentity
        case .notes: return matchesTransferTarget(other)
        }
    }

    private func matchesFileAccess(_ mode: Transport, from other: Profile) -> Bool {
        func access(_ profile: Profile) -> FileAccessConfiguration? {
            if profile.fileTransport == mode { return profile.currentFileAccess }
            return profile.savedFileAccess?[mode.rawValue] ?? profile.connectorAccess(via: mode)
        }
        guard let connection = access(self), !connection.host.isEmpty else { return false }
        return connection == access(other)
    }

    func duplicate(named name: String) -> Profile {
        var copy = self
        copy.id = UUID()
        copy.name = name
        copy.linkedBackupFolder = nil
        copy.lastBackup = nil
        copy.lastBackupSnapshot = nil
        copy.lastSnapshotDeletion = nil
        copy.lastResult = nil
        copy.pausedBackup = nil
        copy.pendingBackupScope = nil
        copy.nextRun = nil
        copy.excludeFromAutomaticBackups = true
        copy.automaticBackupEnabled = false
        copy.directConnectorIdentity = nil
        copy.directConnectorEnabled = nil
        copy.directConnectorUploads = nil
        copy.directConnectorEdits = nil
        copy.connectorCheck = nil
        copy.serverTrashResolvedDirectory = nil
        copy.serverTrashSetupError = nil
        copy.serverTrashResolvedEndpoint = nil
        copy.backupPathHistory = nil
        copy.savedConnectorVerification = nil
        return copy
    }

    var databaseIdentity: String {
        let address: [String] = switch databaseMode {
        case .wordpressHTTPS: [wordpressURL ?? "", usesWordPressConnectorKey ? "connector-key" : (wordpressUser ?? "")]
        case .directTLS: [dbHost, String(dbPort ?? 3306), dbName, dbUser]
        case .explicitSSH: databaseSSHConnection.address + [dbHost, String(dbPort ?? 3306), dbName, dbUser]
        case .wordpress, .matomo, .secureTransfer: databaseSSHConnection.address
        case .manual: [manualDump]
        case .none: []
        }
        let data = Data(([databaseMode.rawValue] + address).joined(separator: "\0").utf8)
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    var usesWordPressConnectorKey: Bool {
        databaseMode == .wordpressHTTPS && wordpressAuthentication == .connectorKey
    }

    func lastDatabaseExport(in snapshots: [Snapshot], now: Date = .now) -> Date? {
        let identity = databaseIdentity
        return snapshots.filter { $0.databaseIdentity == nil || $0.databaseIdentity == identity }
            .compactMap(\.databaseExportDate).filter { $0 <= now }.max()
    }

    func nextBackupScope(in snapshots: [Snapshot], now: Date = .now) -> BackupScope {
        guard databaseMode != .none else { return .filesOnly }
        if let pendingBackupScope, pendingBackupScope.hasSelection { return pendingBackupScope }
        if backupContent != nil || kindForDisplay == .database { return configuredBackupContent.scope }
        guard let last = lastDatabaseExport(in: snapshots, now: now), now.timeIntervalSince(last) < 5 * 86400 else { return .all }
        return .filesOnly
    }
}

struct Settings: Codable {
    var profiles: [Profile] = []
    var destination = ""
    var workspace: WorkspaceViewSettings?
    var malwareScanEnabled: Bool?
}

enum ProfileInsertionEdge {
    case before, after
}

enum ProfilePane: String, Codable {
    case profile = "Profil", scope = "Sicherungsumfang"
    case files = "Dateien", restore = "Wiederherstellung", trash = "Papierkorb", security = "Sicherheit", notes = "Notizen"

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let name = try container.decode(String.self)
        if name == "Verbindung prüfen" {
            self = .profile
        } else if let pane = Self(rawValue: name) {
            self = pane
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unknown profile pane.")
        }
    }

    var showsSnapshots: Bool { self == .files || self == .restore || self == .security }
}

enum ProfileSidebarMode: String, Codable, CaseIterable {
    case hidden, compact, overview

    var title: String {
        switch self {
        case .hidden: localized("Ausgeblendet")
        case .compact: localized("Kompakt")
        case .overview: localized("Übersicht")
        }
    }
}

enum BrowserColumn: String, Codable {
    case name, size, date
}

struct BrowserSort: Codable, Equatable {
    var column: BrowserColumn = .name
    var ascending = true

    func ordered(_ entries: [BrowserEntry]) -> [BrowserEntry] {
        entries.sorted { left, right in
            if left.directory != right.directory { return left.directory }
            let name = left.name.localizedStandardCompare(right.name)
            let comparison: ComparisonResult
            switch column {
            case .name: comparison = orderedValue(name.rawValue, ComparisonResult.orderedSame.rawValue)
            case .size: comparison = orderedValue(left.size, right.size)
            case .date: comparison = orderedValue(left.modified, right.modified)
            }
            if comparison == .orderedSame {
                return name == .orderedSame ? left.path < right.path : name == .orderedAscending
            }
            return comparison == .orderedAscending
        }
    }

    private func orderedValue<T: Comparable>(_ left: T?, _ right: T?) -> ComparisonResult {
        switch (left, right) {
        case (nil, .some): .orderedDescending
        case (.some, nil): .orderedAscending
        case let (.some(left), .some(right)) where left != right:
            (ascending ? left < right : left > right) ? .orderedAscending : .orderedDescending
        default: .orderedSame
        }
    }
}

enum ManagerSide: String, Codable {
    case local, archive, remote
}

func renamedPath(_ path: String, from source: String, to target: String) -> String {
    if path == source { return target }
    return path.hasPrefix(source + "/") ? target + path.dropFirst(source.count) : path
}

struct BackupPathHistory: Codable {
    let snapshotID: String
    let address: [String]
    var moves: [MovedBrowserEntry]

    func archivedPath(for path: String) -> String? {
        var path = path
        for move in moves.reversed() {
            if Data(path.utf8) == Data(move.target.utf8) {
                path = move.source
            } else if path.utf8.starts(with: (move.target + "/").utf8) {
                path = move.source + String(decoding: path.utf8.dropFirst(move.target.utf8.count), as: UTF8.self)
            } else if Data(path.utf8) == Data(move.source.utf8) || path.utf8.starts(with: (move.source + "/").utf8) {
                return nil
            }
        }
        return path
    }

    func currentPath(for archived: String) -> String {
        moves.reduce(archived) { path, move in
            if path.utf8.elementsEqual(move.source.utf8) { return move.target }
            guard path.utf8.starts(with: (move.source + "/").utf8) else { return path }
            return move.target + String(decoding: path.utf8.dropFirst(move.source.utf8.count), as: UTF8.self)
        }
    }
}

struct BrowserFavorite: Codable, Hashable, Identifiable {
    let side: ManagerSide
    let path: String
    let snapshot: String?
    var system: Bool? = nil
    var file: Bool? = nil
    var id: Self { self }
}

struct ProfileWorkspace: Codable, Equatable {
    static let favoriteLimit = 10

    var pane: ProfilePane?
    var showsArchive = false
    var snapshot: String?
    var macPath = ""
    var archivePath = ""
    var serverPath = ""
    var macSort = BrowserSort()
    var archiveSort = BrowserSort()
    var serverSort = BrowserSort()
    var expandedMac: Set<String> = [""]
    var expandedArchive: Set<String> = [""]
    var expandedServer: Set<String> = [""]
    var favorites: [BrowserFavorite]?
    var syncArchiveFolder: Bool?
    var macFavoriteOrder: [String]?

    func favorites(on side: ManagerSide) -> [BrowserFavorite] {
        (favorites ?? []).filter { $0.side == side }
    }

    @discardableResult
    mutating func addFavorite(_ favorite: BrowserFavorite) -> Bool {
        let current = favorites(on: favorite.side)
        guard current.count < Self.favoriteLimit, !current.contains(favorite) else { return false }
        favorites = (favorites ?? []) + [favorite]
        return true
    }

    @discardableResult
    mutating func moveFavorite(_ source: BrowserFavorite, relativeTo target: BrowserFavorite, after: Bool) -> Bool {
        guard source != target, source.side == target.side, var reordered = favorites,
              let index = reordered.firstIndex(of: source), let destination = reordered.firstIndex(of: target) else { return false }
        reordered.remove(at: index)
        reordered.insert(source, at: destination - (index < destination ? 1 : 0) + (after ? 1 : 0))
        guard reordered != favorites else { return false }
        favorites = reordered
        return true
    }
}

struct WorkspaceViewSettings: Codable, Equatable {
    static let startupVolume = URL(fileURLWithPath: "/", isDirectory: true)
    var selectedProfile: UUID?
    var profileSidebarMode: ProfileSidebarMode?
    var profileSidebarWidth: Double?
    var profileGroupOrder: [String]?
    fileprivate var profileOverviewColumns: TableColumnCustomization<ProfileOverviewRow>?
    var sharedProfilePane: ProfilePane?
    var macRoot = Self.startupVolume.path
    var folderTree = false
    var sourceFolderTree: Bool?
    var serverFolderTree: Bool?
    var views: [String: ProfileWorkspace] = [:]
    var fileDivider: Double?
    var sourceTreeDivider: Double?
    var serverTreeDivider: Double?
    var systemFavorites: [BrowserFavorite]?

    func macFavorites(for profile: UUID) -> [BrowserFavorite] {
        let view = views[profile.uuidString] ?? ProfileWorkspace()
        let shared = systemFavorites ?? []
        let sharedPaths = Set(shared.map(\.path))
        let profileFavorites = view.favorites(on: .local).filter { !sharedPaths.contains($0.path) }
        let visible = shared + profileFavorites.prefix(max(0, ProfileWorkspace.favoriteLimit - shared.count))
        var index = Dictionary(visible.map { ($0.path, $0) }, uniquingKeysWith: { first, _ in first })
        let ordered = (view.macFavoriteOrder ?? []).compactMap { index.removeValue(forKey: $0) }
        return ordered + visible.filter { index[$0.path] != nil }
    }

    func canAddSystemFavorite(_ path: String) -> Bool {
        let shared = Set((systemFavorites ?? []).map(\.path)).union([path])
        return shared.count <= ProfileWorkspace.favoriteLimit && views.values.allSatisfy {
            shared.union($0.favorites(on: .local).map(\.path)).count <= ProfileWorkspace.favoriteLimit
        }
    }

    mutating func renameFavorites(on side: ManagerSide, profile: UUID, from source: String, to target: String) {
        func renamedFavorites(_ favorites: [BrowserFavorite]?) -> [BrowserFavorite]? {
            var seen = Set<BrowserFavorite>()
            return favorites?.map { favorite in
                guard favorite.side == side else { return favorite }
                return BrowserFavorite(side: side, path: renamedPath(favorite.path, from: source, to: target),
                                       snapshot: favorite.snapshot, system: favorite.system, file: favorite.file)
            }.filter { seen.insert($0).inserted }
        }
        func renamedOrder(_ paths: [String]?) -> [String]? {
            var seen = Set<String>()
            return paths?.map { renamedPath($0, from: source, to: target) }.filter { seen.insert($0).inserted }
        }
        if side == .local {
            systemFavorites = renamedFavorites(systemFavorites)
        }
        for id in Array(views.keys) where side == .local || id == profile.uuidString {
            if side == .local {
                let order = renamedOrder(views[id]?.macFavoriteOrder)
                views[id]?.macFavoriteOrder = order
            }
            let favorites = renamedFavorites(views[id]?.favorites)
            views[id]?.favorites = favorites
        }
    }
}

struct SavedWorkspace: Codable {
    var version = 1
    var settings: Settings

    func restored(over current: Settings) throws -> Settings {
        let savedIDs = Set(settings.profiles.map(\.id))
        guard version == 1, var view = settings.workspace, savedIDs.count == settings.profiles.count else {
            throw AppError("Die Arbeitsumgebung hat ein unbekanntes oder ungültiges Format.")
        }
        let existing = Dictionary(current.profiles.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let profiles = settings.profiles.map { profile in
            if let current = existing[profile.id] { return current }
            var imported = profile
            imported.nextRun = nil
            if imported.automaticBackupEnabled == true {
                imported.automaticBackupEnabled = false
                imported.excludeFromAutomaticBackups = true
            }
            imported.migrateScope()
            return imported
        } + current.profiles.filter { !savedIDs.contains($0.id) }
        let validIDs = Set(profiles.map(\.id))
        if view.profileSidebarWidth == nil { view.profileSidebarWidth = current.workspace?.profileSidebarWidth }
        if view.systemFavorites == nil { view.systemFavorites = current.workspace?.systemFavorites }
        view.views = (current.workspace?.views ?? [:]).merging(view.views) { existing, restored in
            var combined = restored
            if combined.favorites == nil { combined.favorites = existing.favorites }
            if combined.macFavoriteOrder == nil { combined.macFavoriteOrder = existing.macFavoriteOrder }
            return combined
        }
            .filter { key, _ in UUID(uuidString: key).map { validIDs.contains($0) } ?? false }
        view.selectedProfile = view.selectedProfile.flatMap { validIDs.contains($0) ? $0 : nil } ?? profiles.first?.id
        return Settings(profiles: profiles, destination: settings.destination, workspace: view,
                        malwareScanEnabled: current.malwareScanEnabled)
    }
}

private final class FileZillaReader: NSObject, XMLParserDelegate {
    private let fields: Set<String> = ["Name", "Host", "Port", "Protocol", "User", "RemoteDir"]
    private var site: [String: String]?
    private var activeField: String?
    private(set) var profiles: [Profile] = []

    func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?,
                qualifiedName qName: String?, attributes attributeDict: [String: String]) {
        if elementName == "Server" { site = [:] }
        if site != nil && fields.contains(elementName) { activeField = elementName }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        if let key = activeField { site?[key, default: ""] += string }
    }

    func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
        if elementName == activeField { activeField = nil }
        guard elementName == "Server", let values = site else { return }
        site = nil
        let host = values["Host", default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
        let kind = values["Protocol", default: "0"].trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty, ["0", "1", "3", "4"].contains(kind) else { return }
        let sftp = kind == "1"
        let root = values["RemoteDir", default: ""]
        let name = values["Name", default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
        let port = Int(values["Port", default: ""]).flatMap { (1...65535).contains($0) ? $0 : nil }
        profiles.append(Profile(name: name.isEmpty ? host : name, group: "Kunden", transport: sftp ? .ssh : .ftps,
                                sftpEnabled: sftp ? true : nil,
                                host: host, user: values["User", default: ""], port: port,
                                implicitTLS: kind == "3", root: root.hasPrefix("/") ? root : (sftp ? "" : "/"),
                                databaseMode: sftp ? .none : .directTLS, dbHost: sftp ? "localhost" : ""))
    }
}

struct BackupTarget: Encodable {
    let profile: Profile
    let destination: String
}

struct Request: Encodable {
    let action: String
    let profile: Profile
    let destination: String
    let repositoryPassword: String
    let ftpPassword: String
    let databasePassword: String
    let snapshot: String?
    let restoreDestination: String?
    var directory: String? = nil
    var directConnectorKey: String? = nil
    var fileAction: ManagerFileAction? = nil
    var queuedUploads: [QueuedUploadRequest]? = nil
    var connectorExportDirectory: String? = nil
    var includeEncryptedSnapshots: Bool? = nil
    var connectorSSHAccess: FileAccessConfiguration? = nil
    var connectorFTPSAccess: FileAccessConfiguration? = nil
    var backupScope: BackupScope? = nil
    var databaseIdentity: String? = nil
    var activeBackupTargets: [BackupTarget]? = nil
    var possibleBackgroundTargets: [BackupTarget]? = nil
    var previewSnapshots: [String]? = nil
    var malwareScanEnabled: Bool? = nil
    var wordpressCoreCheckEnabled: Bool? = nil
    var snapshotDeletion: SnapshotDeletion? = nil
    var cloudSecret: String? = nil
    var sftpPassword: String? = nil
    var quarantineSelection: SecurityQuarantineSelection? = nil
    var wordpressRepair: WordPressRepairSelection? = nil
    var migration: MigrationSelection? = nil
}

struct MigrationSelection: Encodable {
    let url: String
    let kind: ProfileKind
    let moveWordPress: Bool
}

struct WordPressRepairSelection: Encodable, Sendable {
    var path: String? = nil
    let kind: String
    var paths: [String]? = nil
}

struct SecurityQuarantineSelection: Encodable, Sendable {
    let path: String
    let kind: String
}

struct SecurityQuarantineEntry: Decodable, Identifiable, Sendable {
    let id: String
    let path: String
    let snapshot: String
    let kind: String
    let finding: String
    let sha256: String
    let size: Int64
    let date: String

    var details: String {
        if kind == "malware" { return finding }
        return finding == "modified" ? localized("Verändert") : localized("Zusätzliche Datei")
    }
}

struct SnapshotDeletion: Encodable {
    let ids: [String]
    let all: Bool
    let confirmed: Bool
}

private struct SnapshotHistoryScope {
    let complete: Bool
    let includesEncrypted: Bool
}

private struct SnapshotHistorySummary {
    let date: Date?
    let newestID: String?
    let ids: Set<String>
    let unencryptedCount: Int
    let complete: Bool
}

struct BackupFolder: Codable, Identifiable, Sendable {
    let name: String
    let path: String
    var id: String { path }
}

struct BrowserEntry: Decodable, Identifiable, Sendable, Equatable {
    let path: String
    let name: String
    let directory: Bool
    let size: Int64?
    let modified: Double?
    var id: String { path }
    var parentDirectory: String {
        guard let separator = path.lastIndex(of: "/") else { return "" }
        return String(path[..<separator])
    }

    func displayName(showsFileExtensions: Bool) -> String {
        guard !directory, !showsFileExtensions, !(name as NSString).pathExtension.isEmpty else { return name }
        return (name as NSString).deletingPathExtension
    }
}

private struct BrowserRename: Equatable {
    let id = UUID()
    let profileID: UUID
    let side: ManagerSide
    let localRoot: String
    let source: String
    let target: String?
}

private struct BrowserFolderOpening: Equatable {
    let id = UUID()
    let profileID: UUID
    let side: ManagerSide
    let localRoot: String
    let path: String
}

struct MovedBrowserEntry: Codable, Sendable {
    let source: String
    let target: String
}

struct LocalFileChange: Codable, Sendable {
    let source: String
    let target: String
    let identity: [String]
}

private struct LocalFileHistoryEntry {
    let trash: Bool
    var changes: [LocalFileChange]
    let date = Date()
}

struct ServerTrashPlan: Decodable, Sendable {
    let token: String
    let retained: Int
    let retainedBytes: Int64
    let permanent: Int
    let permanentBytes: Int64
    let examples: [String]
    let permanentOnly: Bool
    let full: Bool
    let retentionDays: Int?
    let permanentFallback: Bool?

    var requiresPermanentDeletion: Bool { permanentOnly || permanent > 0 }
}

struct ServerTrashRecord: Decodable, Identifiable, Sendable {
    let id: String
    let path: String
    let bytes: Int64
    let expires: Int64
    let directory: Bool
    let link: Bool

    var name: String { String(path.split(separator: "/").last ?? "") }
}

struct ServerTrashReceipt: Decodable, Sendable {
    let id: String
    let path: String
    let identity: [String]
    let expires: Int64?
}

private struct ServerTrashHistoryEntry {
    let profileID: UUID
    let address: [String]
    let directory: String
    var receipts: [ServerTrashReceipt]
    let date = Date()
}

private struct BrowserServerDeletion: Equatable {
    let id = UUID()
    let profileID: UUID
    let directory: String
    let paths: [String]
}

enum FileTransferDirection {
    case toMac, toServer
}

private enum ServerUploadStatus: Int {
    case waiting, confirming, uploading

    var title: String {
        switch self {
        case .waiting: localized("Wartet")
        case .confirming: localized("Upload wird bestätigt")
        case .uploading: localized("Upload läuft")
        }
    }

    var symbol: String {
        switch self {
        case .waiting: "clock"
        case .confirming: "checkmark.circle"
        case .uploading: "arrow.up.circle"
        }
    }
}

private struct ServerUploadAnnotation: Equatable {
    let status: ServerUploadStatus
    let virtual: Bool
}

private struct ServerUploadRows {
    var virtualEntries: [BrowserEntry] = []
    var annotations: [Data: ServerUploadAnnotation] = [:]
}

private struct TransferFile: Codable, Sendable {
    let path: String
    let name: String
    let size: Int64?
    let modified: Double?
    let directory: Bool
    var identity: String?
    var origin: String?
}

private struct FileCopyConflict: Codable, Sendable {
    let source: TransferFile
    let target: TransferFile
}

struct FileConflictDecision: Encodable, Sendable {
    private let source: TransferFile
    private let target: TransferFile
    private let name: String?
    private let merge: Bool

    fileprivate init(_ conflict: FileCopyConflict, name: String?, merge: Bool) {
        source = conflict.source
        target = conflict.target
        self.name = name
        self.merge = merge
    }

    fileprivate var fileName: String { name ?? source.name }
}

private struct EditableFileConflict: Decodable, Sendable {
    let files: FileCopyConflict
    let targetDigest: String
}

private struct FileConflictPrompt: Identifiable {
    enum Owner: Equatable { case transfer(UUID), edit(UUID, String) }
    enum Choice: String, CaseIterable {
        case skip, replace, newer, differentSize, newerOrDifferentSize, merge, rename

        var title: String {
            switch self {
            case .skip: localized("Überspringen")
            case .replace: localized("Überschreiben")
            case .newer: localized("Überschreiben, wenn die Quelle neuer ist")
            case .differentSize: localized("Überschreiben, wenn die Größe abweicht")
            case .newerOrDifferentSize: localized("Überschreiben, wenn die Quelle neuer ist oder die Größe abweicht")
            case .merge: localized("Ordner zusammenführen")
            case .rename: localized("Unter anderem Namen kopieren")
            }
        }

        func replaces(_ files: FileCopyConflict) -> Bool {
            let newer = files.source.modified.map { source in files.target.modified.map { source > $0 } ?? false } ?? false
            let different = files.source.size != nil && files.target.size != nil && files.source.size != files.target.size
            switch self {
            case .replace: return true
            case .newer: return newer
            case .differentSize: return different
            case .newerOrDifferentSize: return newer || different
            case .skip, .merge, .rename: return false
            }
        }
    }

    let id = UUID()
    let owner: Owner
    let files: FileCopyConflict
    let sourcePath: String
    let targetPath: String

    var isTransfer: Bool {
        if case .transfer = owner { return true }
        return false
    }

    var choices: [Choice] {
        guard isTransfer else { return [.skip, .replace] }
        if files.source.directory && files.target.directory { return [.skip, .merge, .rename] }
        if files.source.directory || files.target.directory { return [.skip, .rename] }
        return [.skip, .replace, .newer, .differentSize, .newerOrDifferentSize, .rename]
    }
}

private struct QueuedFileTransfer: Identifiable {
    enum State: Equatable {
        case waiting, running, awaitingDecision, completed(String), failed(String)
    }

    let id = UUID()
    let profileID: UUID
    let profileName: String
    var action: ManagerFileAction
    let snapshot: Snapshot?
    let connection: [String]
    let backupLocation: [String]?
    let estimatedBytes: Int64?
    var serverEntries: [BrowserEntry]
    var scratch: FileTransferScratch? = nil
    var sourceDrag: ManagerDrag? = nil
    var state: State = .waiting
    var awaitsServerListing = false

    var uploadStatus: ServerUploadStatus? {
        guard !serverEntries.isEmpty else { return nil }
        switch state {
        case .waiting: return .waiting
        case .running: return .uploading
        case .completed: return awaitsServerListing ? .confirming : nil
        case .awaitingDecision, .failed: return nil
        }
    }

    var name: String {
        if let decision = action.fileConflictDecision { return decision.fileName }
        let first = action.paths.first?.split(separator: "/").last.map(String.init) ?? ""
        return action.paths.count > 1 ? localized("{0} ausgewählte Einträge", action.paths.count) : first
    }

    var destination: String {
        if let root = action.localTargetRoot, action.command == "importLocal" { return root }
        if action.side == ManagerSide.remote.rawValue {
            let folder = URL(fileURLWithPath: action.localRoot, isDirectory: true).appending(path: action.targetDirectory)
            return profileName + " → " + folder.path
        }
        return profileName + " /" + action.targetDirectory
    }
}

struct QueuedUploadRequest: Encodable, Sendable {
    let id: UUID
    let snapshot: String?
    let action: ManagerFileAction
    let encrypted: Bool
}

private struct QueuedUploadResult: Decodable, Sendable {
    let message: String?
    let error: String?
    let fileConflicts: [FileCopyConflict]?
}

struct ServerTrashDownload: Encodable, Sendable {
    let receipt: String
    let path: String
    let originalPath: String
}

struct ManagerFileAction: Encodable, Sendable {
    let command: String
    let side: String
    let directory: String
    let localRoot: String
    var paths: [String] = []
    var targetDirectory = ""
    var name: String? = nil
    var localTargetRoot: String? = nil
    var historyChanges: [LocalFileChange]? = nil
    var editFile: String? = nil
    var editDigest: String? = nil
    var reportFileConflicts: Bool? = nil
    var fileConflictDecision: FileConflictDecision? = nil
    var previewLimit: Int64? = nil
    var previewSize: Int64? = nil
    var previewModified: Double? = nil
    var trashToken: String? = nil
    var trashPermanent: Bool? = nil
    var trashReceipts: [String]? = nil
    var trashIdentities: [[String]]? = nil
    var trashReceipt: String? = nil
    var trashPath: String? = nil
    var trashOriginalPath: String? = nil
    var trashDownloads: [ServerTrashDownload]? = nil
    var importSources: [String]? = nil
    var permissions: Int? = nil
    var enterFolder: Bool? = nil

    var transferDirection: FileTransferDirection? {
        if command == "importLocal" { return .toMac }
        guard command == "copy" || command == "move" else { return nil }
        switch ManagerSide(rawValue: side) {
        case .remote: return .toMac
        case .local, .archive: return .toServer
        case nil: return nil
        }
    }

    func needsFTPS(on profile: Profile) -> Bool {
        profile.fileTransport == .ftps && !usesHTTPS(on: profile)
            && (side == "remote" || command == "copy" || command == "move")
    }
    func usesHTTPS(on profile: Profile) -> Bool {
        if profile.fileTransport == .https && (command == "copy" || (side == "remote"
            && (command.hasPrefix("serverTrash") || ["mkdir", "createFile", "rename", "relocate", "delete", "editOpen", "editSave"].contains(command)))) { return true }
        return (profile.fileTransport == .https || (profile.fileTransport == .ftps && profile.directConnectorIdentity != nil))
            && side == "remote" && ["list", "folderHints", "search", "compareTree", "copy", "open", "export", "permissions"].contains(command)
    }

    func transferConnection(on profile: Profile) -> [String] {
        if usesHTTPS(on: profile) {
            return [profile.fileTransport.rawValue, profile.directConnectorURL ?? "", profile.directConnectorIdentity ?? ""]
        }
        return [profile.fileTransport.rawValue, profile.host, profile.user, profile.sshAlias ?? "",
                String(profile.port ?? 0), String(profile.implicitTLS ?? false), profile.root]
            + (profile.fileTransport == .s3 ? [profile.s3Region ?? ""] : [])
    }
    func trashAddress(on profile: Profile) -> [String] {
        transferConnection(on: profile) + [(profile.serverTrashDirectory ?? "").trimmingCharacters(in: .whitespacesAndNewlines)]
    }
    var changesLocalFiles: Bool {
        switch command {
        case "copy": side == "remote"
        case "serverTrashDownload": true
        case "move": side == "local" || side == "remote"
        case "mkdir", "createFile", "rename", "relocate", "delete", "trash", "replayLocal", "importLocal": side == "local"
        default: false
        }
    }
    var changesServerFiles: Bool {
        switch command {
        case "copy": side == "local" || side == "archive"
        case "move": side == "local" || side == "remote"
        case "mkdir", "createFile", "rename", "relocate", "delete", "editSave", "serverTrashApply", "serverTrashRestore", "serverTrashRedo": side == "remote"
        default: false
        }
    }
}

enum PreviewSource: String, Decodable, Sendable {
    case backup, server, cache, missing
}

struct MalwareScannerStatus: Decodable, Sendable {
    let installed: Bool
    let canInstall: Bool
    let ready: Bool?
    let version: String?
}

struct MalwareFinding: Decodable, Equatable, Sendable {
    let path: String
    let signature: String
}

private protocol SecurityReport: Decodable, Equatable {
    var snapshot: String { get }
    var destination: String { get }
    var linkedFolder: LinkedBackupFolder? { get }
    var date: String { get }
}

extension SecurityReport {
    var dateFormatted: String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions.insert(.withFractionalSeconds)
        return formatter.date(from: date).map(AppLocalization.date) ?? date
    }
}

struct MalwareReport: SecurityReport, Identifiable, Sendable {
    struct Gap: Decodable, Equatable, Identifiable, Sendable {
        let reason: String
        let count: Int
        let paths: [String]

        var id: String { reason }
        var title: String {
            switch reason {
            case "large": localized("Dateien über dem Größenlimit")
            case "link": localized("Symbolische Links")
            case "encrypted": localized("Verschlüsselte Archive oder Dokumente")
            case "limit": localized("Interne ClamAV-Prüfgrenze erreicht")
            case "lineBreak": localized("Dateinamen mit Zeilenumbruch")
            case "unreadable": localized("Nicht lesbar")
            case "scanError": localized("ClamAV-Lesefehler")
            default: localized("Ohne bestätigtes Prüfergebnis")
            }
        }
    }

    let state: String
    let findingCount: Int
    let findings: [MalwareFinding]
    var skipped: Int
    let checked: Int?
    let empty: Int?
    let gaps: [Gap]?
    let version: String?
    let error: String?
    let signatureUpdateError: String?
    let snapshot: String
    let destination: String
    let linkedFolder: LinkedBackupFolder?
    let date: String

    var id: String { snapshot }
    var hasFindings: Bool { findingCount > 0 }
    var passedScan: Bool {
        (state == "clean" || (state == "partial" && (checked ?? 0) > 0))
            && skipped == 0 && error == nil && signatureUpdateError == nil && !hasFindings
    }

    func applyingExceptions(_ paths: Set<Data>) -> Self {
        var report = self
        let hidden = (gaps ?? []).reduce(0) { count, gap in
            count + min(gap.count, gap.paths.filter { paths.contains(Data($0.utf8)) }.count)
        }
        report.skipped = max(0, skipped - hidden)
        return report
    }

    var summary: String {
        switch state {
        case "found": localized("ClamAV-Funde · {0}", findingCount)
        case "clean" where signatureUpdateError == nil: localized("ClamAV · Keine Funde")
        case "clean": localized("ClamAV · Keine Funde mit vorhandenen Signaturen")
        case "partial" where skipped == 0 && (checked ?? 0) > 0: localized("ClamAV · Keine Funde")
        case "partial" where (checked ?? 0) > 0: localized("ClamAV · Keine Funde, {0} nicht vollständig geprüft", skipped)
        case "partial": localized("ClamAV · Prüfung unvollständig")
        case "noFiles": localized("ClamAV · Keine Dateien zum Prüfen")
        default: localized("ClamAV · Prüfung fehlgeschlagen")
        }
    }

}

struct WordPressCoreReport: SecurityReport, Sendable {
    struct Issue: Decodable, Equatable, Sendable {
        private static let optionalRootFiles: Set<String> = ["license.txt", "readme.html", "wp-config-sample.php"]
        let path: String
        let kind: String
        var indicators: [String]? = nil

        var isOptionalMissing: Bool {
            kind == "optionalMissing" || (kind == "missing" && Self.optionalRootFiles.contains(path))
        }

        var repairKind: String { isOptionalMissing ? "missing" : kind }

        var title: String {
            if isOptionalMissing { return localized("Optionale Begleitdatei fehlt in der Sicherung") }
            return switch kind {
            case "modified": localized("Verändert")
            case "missing": localized("Fehlt in der Sicherung")
            case "additional": localized("Zusätzliche Datei")
            default: localized("Nicht lesbar")
            }
        }

        func canRepair(on profile: Profile) -> Bool {
            switch repairKind {
            case "missing", "modified":
                return profile.fileTransport == .ssh || profile.fileTransport == .sftp
                    || (profile.fileTransport == .https && profile.directConnectorUploads == true
                        && (repairKind != "modified" || profile.directConnectorEdits == true))
            case "additional":
                let protected = [".htaccess", ".user.ini", "web.config", "wp-config.php", "php.ini"]
                guard (path.hasPrefix("wp-admin/") || path.hasPrefix("wp-includes/")),
                      !protected.contains(path.split(separator: "/").last?.lowercased() ?? "") else { return false }
                return profile.fileTransport == .ssh || (profile.fileTransport == .https && profile.directConnectorUploads == true)
            default:
                return false
            }
        }

        var repairLabel: String {
            switch repairKind {
            case "missing": localized("Originaldatei ergänzen …")
            case "modified": localized("Durch Original ersetzen …")
            default: localized("Zusätzliche Datei entfernen …")
            }
        }
    }

    struct LiveRepair: Decodable, Equatable, Sendable {
        let path: String
        let kind: String
        let address: [String]
        let date: String

        var dateFormatted: String {
            (try? Date.ISO8601FormatStyle(includingFractionalSeconds: true).parse(date)).map(AppLocalization.date) ?? date
        }
    }

    var state: String
    let checked: Int
    var issueCount: Int
    let modifiedCount: Int?
    let unreadableCount: Int?
    var suspiciousCount: Int? = nil
    var optionalMissingCount: Int? = nil
    var missingCount: Int? = nil
    var liveRepairs: [LiveRepair]? = nil
    var issues: [Issue]
    let version: String?
    let locale: String?
    let error: String?
    let snapshot: String
    let destination: String
    let linkedFolder: LinkedBackupFolder?
    let date: String

    private var optionalMissing: Int {
        optionalMissingCount ?? issues.filter(\.isOptionalMissing).count
    }

    var missingIssues: [Issue] { issues.filter { $0.repairKind == "missing" } }

    var listsAllMissing: Bool { missingCount != nil || issues.count == issueCount }

    func applyingExceptions(_ paths: Set<Data>) -> Self {
        let ignored = missingIssues.filter { paths.contains(Data($0.path.utf8)) }
        guard !ignored.isEmpty else { return self }
        var report = self
        report.optionalMissingCount = max(0, optionalMissing - ignored.filter(\.isOptionalMissing).count)
        report.issueCount = max(0, issueCount - ignored.count)
        report.issues.removeAll { $0.repairKind == "missing" && paths.contains(Data($0.path.utf8)) }
        if report.state == "differences" && report.issueCount == 0 { report.state = "matches" }
        return report
    }

    private var requiredIssues: Int { max(0, issueCount - optionalMissing) }

    private var confirmedCount: Int {
        if let unreadableCount { return max(0, requiredIssues - unreadableCount) }
        return max(modifiedCount ?? 0, issues.filter { !$0.isOptionalMissing && $0.kind != "unreadable" }.count)
    }

    func liveRepair(for issue: Issue, on profile: Profile) -> LiveRepair? {
        liveRepairs?.first { $0.path == issue.path && $0.kind == issue.repairKind && $0.address == profile.editAddress }
    }

    var hasConfirmedDifferences: Bool { confirmedCount > 0 || hasSuspiciousPHP }

    var hasUnreadableFiles: Bool {
        unreadableCount.map { $0 > 0 } ?? issues.contains { $0.kind == "unreadable" }
    }

    var hasSuspiciousPHP: Bool {
        (suspiciousCount ?? 0) > 0 || issues.contains { $0.indicators?.contains("obfuscatedPHP") == true }
    }

    var needsReview: Bool {
        requiredIssues > 0 || state == "noChecksums" || state == "error"
    }

    var passedFileComparison: Bool {
        ["matches", "differences"].contains(state) && !needsReview && !hasUnreadableFiles && error == nil
    }

    var summary: String {
        switch state {
        case "matches": localized("{0} WordPress-Kerndateien stimmen überein", checked)
        case "differences" where requiredIssues == 0: localized("Optionale WordPress-Begleitdateien fehlen · {0}", optionalMissing)
        case "differences": localized("WordPress-Kerndateien · {0} Abweichungen", requiredIssues)
        case "notWordPress": localized("Kein WordPress im Stammordner der Sicherung erkannt.")
        case "noChecksums": localized("Für diese WordPress-Version und Sprache sind keine Referenzprüfsummen verfügbar.")
        case "unavailable": localized("Dieser Sicherungsstand enthält keine Website-Dateien.")
        default: localized("WordPress-Dateivergleich fehlgeschlagen.")
        }
    }
}

private struct ProfileSecurityBadge {
    enum Status {
        case malware, differences, historicalFindings, unverified, incomplete, verified

        static func current(malware: MalwareReport?, core: WordPressCoreReport?) -> Self {
            if core?.hasUnreadableFiles == true || (malware?.state == "partial" && (malware?.skipped ?? 0) > 0) {
                return .incomplete
            }
            if malware?.passedScan == true, let core, ["matches", "differences", "notWordPress", "unavailable"].contains(core.state),
               !core.needsReview {
                return .verified
            }
            return .unverified
        }

        var title: String {
            switch self {
            case .malware: localized("ClamAV meldet Funde in diesem Profil.")
            case .differences: localized("Abweichungen bei WordPress-Kerndateien gefunden.")
            case .historicalFindings: localized("Aktuelle Dateiprüfung ohne Befund. Ältere Sicherungsstände sind noch betroffen.")
            case .unverified: localized("Keine abgeschlossene Sicherheitsprüfung für den aktuellen Stand.")
            case .incomplete: localized("Einzelne Dateien konnten nicht geprüft werden.")
            case .verified: localized("Aktueller Sicherungsstand wurde erfolgreich geprüft.")
            }
        }

        var color: Color {
            switch self {
            case .malware, .differences: .red
            case .unverified: .blue
            case .historicalFindings, .incomplete: .orange
            case .verified: .green
            }
        }
    }

    let status: Status
    let snapshot: String?
    let defaultEncryption: Bool
    let affectedSnapshots: Set<String>

    init(newest: String?, malware: [MalwareReport], core: [WordPressCoreReport], scanning: Bool, defaultEncryption: Bool) {
        self.defaultEncryption = defaultEncryption
        let malwareFindings = malware.filter(\.hasFindings)
        let coreFindings = core.filter(\.hasConfirmedDifferences)
        affectedSnapshots = Set(malwareFindings.map(\.snapshot)).union(coreFindings.map(\.snapshot))
        let newestMalware = malware.first { $0.snapshot == newest }
        let newestCore = core.first { $0.snapshot == newest }
        let current = Status.current(malware: newestMalware, core: newestCore)
        let latestChecksCleared = (malwareFindings.isEmpty || newestMalware?.passedScan == true)
            && (coreFindings.isEmpty || newestCore?.passedFileComparison == true)

        if newestMalware?.hasFindings == true {
            (status, snapshot) = (.malware, newest)
        } else if newestCore?.hasConfirmedDifferences == true {
            (status, snapshot) = (.differences, newest)
        } else if !affectedSnapshots.isEmpty && latestChecksCleared {
            (status, snapshot) = (.historicalFindings, newest)
        } else if let found = malwareFindings.max(by: { $0.date < $1.date }) {
            (status, snapshot) = (.malware, found.snapshot)
        } else if let found = coreFindings.max(by: { $0.date < $1.date }) {
            (status, snapshot) = (.differences, found.snapshot)
        } else {
            (status, snapshot) = (scanning ? .unverified : current, newest)
        }
    }

    var symbol: String {
        let outline = switch status {
        case .malware, .differences, .historicalFindings: "exclamationmark.shield"
        case .unverified, .incomplete: "shield"
        case .verified: "checkmark.shield"
        }
        let encrypted = snapshot.map { !$0.hasPrefix("plain-") } ?? defaultEncryption
        return encrypted ? outline + ".fill" : outline
    }
}

private struct SecurityActivity: Decodable, Equatable {
    let pid: Int32
    let kind: String
    let phase: String
    let done: Int64?
    let total: Int64?
    let unit: String?
    let destination: String
    let linkedFolder: LinkedBackupFolder?
}

private struct ProfileArchiveOverview: Decodable, Sendable {
    enum Status: String, Decodable, Sendable { case available, offline, noDestination, unavailable }

    let status: Status
    var count: Int?
    var unencryptedCount: Int?
    var encryptedCount: Int?
    var latest: String?
    var historyComplete: Bool?
    var historyError: String?
    var needsPassword: Bool?
    var snapshotBytes: Int64?
    var bytes: Int64?
    var measuredAt: Double?
    var backingImage: Bool?
    var storageID: String?
    var detail: String?
}

private struct ProfileArchiveMeasurement: Codable, Sendable {
    let bytes: Int64
    let time: Date
    var backingImage: Bool?
    var storageID: String?
}

struct Reply: Decodable, Sendable {
    var permissions: Int? = nil
    var error: String?
    var message: String?
    var estimatedBytes: Int64?
    var database: String?
    var snapshot: String?
    var snapshots: [Snapshot]?
    var snapshotHistoryComplete: Bool?
    var removedSnapshotIDs: [String]?
    var snapshotDeletionError: String?
    var folder: String?
    var folders: [BackupFolder]?
    var entries: [BrowserEntry]?
    var subfolderPaths: [String]?
    var entryCount: Int?
    var paused: Bool?
    var directConnectorIdentity: String?
    var directConnectorUploads: Bool?
    var directConnectorEdits: Bool?
    var directConnectorStatus: DirectConnectorStatus?
    var previewFile: String?
    var previewFolder: String?
    var previewNeedsDownload: Bool?
    var previewEntry: BrowserEntry?
    var previewSource: PreviewSource?
    var previewURL: URL?
    var editFile: String?
    var editDigest: String?
    var editConflict: Bool?
    var editSaved: Bool?
    fileprivate var editableConflict: EditableFileConflict?
    var editRetry: Bool?
    fileprivate var fileConflicts: [FileCopyConflict]?
    fileprivate var uploadResults: [String: QueuedUploadResult]?
    var transferredBytes: Int64?
    var movedEntries: [MovedBrowserEntry]?
    var localChanges: [LocalFileChange]?
    var moveError: String?
    var trashPlan: ServerTrashPlan?
    var trashReceipts: [ServerTrashReceipt]?
    var trashRecords: [ServerTrashRecord]?
    var trashRemoved: [String]?
    var serverTrashResolvedDirectory: String?
    var serverTrashSetupError: String?
    var malwareStatus: MalwareScannerStatus?
    var malwareReport: MalwareReport?
    var wordpressCoreReport: WordPressCoreReport?
    var wordpressRepairErrors: [String]?
    var quarantineEntries: [SecurityQuarantineEntry]?
    fileprivate var profileArchiveOverview: ProfileArchiveOverview?

    var isEngineReply: Bool {
        error != nil || message != nil || estimatedBytes != nil || database != nil || snapshots != nil
            || folder != nil || folders != nil || entries != nil || subfolderPaths != nil || paused != nil || directConnectorIdentity != nil
            || directConnectorUploads != nil || directConnectorEdits != nil || directConnectorStatus != nil
            || previewFile != nil || previewNeedsDownload != nil
            || previewSource != nil || previewURL != nil
            || editFile != nil || editDigest != nil || editConflict != nil || editRetry != nil || uploadResults != nil || fileConflicts != nil
            || trashPlan != nil || trashRecords != nil || malwareStatus != nil || malwareReport != nil || wordpressCoreReport != nil
            || permissions != nil || quarantineEntries != nil || profileArchiveOverview != nil
    }
}

private struct BrowserEntryBatch: Decodable {
    let entryBatch: [BrowserEntry]
}

private struct FileListingProgress: Decodable, Sendable {
    let foldersScanned: Int
    let filesFound: Int
    let directory: String?

    var summary: String {
        let fileLabel = localized(filesFound == 1 ? "Datei" : "Dateien")
        return localized("{0} Ordner geprüft · {1} {2} gefunden",
                         foldersScanned.formatted(.number.locale(AppLocalization.locale)),
                         filesFound.formatted(.number.locale(AppLocalization.locale)), fileLabel)
    }
}

private struct JobProgress: Decodable, Sendable {
    let phase: String
    let done: Int64?
    let total: Int64?
    let speed: Double?
    let fileListing: FileListingProgress?
    var unit: String? = nil

    var fraction: Double? {
        guard let done, let total, total > 0, done <= total else { return nil }
        return min(1, max(0, Double(done) / Double(total)))
    }

    var transferText: String? {
        guard let done else { return nil }
        if unit == "files", let total, total > 0 {
            let style = IntegerFormatStyle<Int64>.number.locale(AppLocalization.locale)
            return localized("{0} von {1} Dateien verarbeitet", done.formatted(style), total.formatted(style))
        }
        let current = ByteCountFormatter.string(fromByteCount: done, countStyle: .file)
        let size = if let total, total > 0, done <= total {
            localized("{0} von {1}", current, ByteCountFormatter.string(fromByteCount: total, countStyle: .file))
        } else {
            current
        }
        guard let speed, speed.isFinite, speed > 0, speed < Double(Int64.max) else { return size }
        return size + " · " + ByteCountFormatter.string(fromByteCount: Int64(speed), countStyle: .file) + "/s"
    }

    var remainingSeconds: Int64? {
        guard let done, let total, let speed, done > 0, total > done, speed.isFinite, speed > 0 else { return nil }
        let seconds = (Double(total - done) / speed).rounded(.up)
        guard seconds.isFinite, seconds < Double(Int64.max) else { return nil }
        return Int64(seconds)
    }
}

private struct FileTransferSession {
    let profileID: UUID
    let startedAt = ContinuousClock.now
    var sent: Int64 = 0
    var speed: Double?
    var accountedJob: UUID?
    var changedLocalFiles = false
    var changedServerFiles = false
}

private func backupTimeText(_ seconds: Int64) -> String {
    Duration.seconds(seconds).formatted(.time(pattern: seconds >= 3600 ? .hourMinuteSecond : .minuteSecond(padMinuteToLength: 2)))
}

private struct BackupTimingView: View {
    let start: ContinuousClock.Instant
    let remainingSeconds: Int64?

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { _ in
            let elapsed = start.duration(to: .now).components.seconds
            let estimate = remainingSeconds.map { localized(" · Restzeit dieser Phase ca. {0}", backupTimeText($0)) } ?? ""
            Text(localized("Laufzeit {0}{1}", backupTimeText(elapsed), estimate))
                .font(.callout.monospacedDigit())
                .foregroundStyle(.secondary)
        }
    }
}

private struct ProgressMessage: Decodable { let progress: JobProgress }

private final class JobControl: @unchecked Sendable {
    private let lock = NSLock()
    private var runner: Process?
    private var pauseRequested = false

    var isPaused: Bool { lock.withLock { pauseRequested } }

    func attach(_ process: Process) {
        lock.withLock {
            runner = process
            if pauseRequested && process.isRunning { process.terminate() }
        }
    }

    func requestPause() {
        lock.withLock {
            pauseRequested = true
            if let runner, runner.isRunning { runner.terminate() }
        }
    }
}

struct KeychainAccessError: LocalizedError {
    let status: OSStatus

    var needsAuthorization: Bool {
        status == errSecAuthFailed || status == errSecInteractionNotAllowed
    }

    var errorDescription: String? {
        if needsAuthorization {
            return localized("Schlüsselbundzugriff fehlgeschlagen ({0}). Entsperre den Anmeldeschlüsselbund oder erlaube DIRSCHL Backup den Zugriff und versuche es erneut.", String(status))
        }
        return localized("Schlüsselbundzugriff fehlgeschlagen ({0}).", String(status))
    }
}

struct LocalKeychainItem {
    let service: String
    let account: String
    private static let access = NSLock()
    // Login keychain items keep the creator's signing team. Reserve the new namespace
    // for the official Developer ID so local builds cannot claim it again.
    private static let officialDistribution: Bool = {
        let expression = """
            identifier "com.dirschl.backup.local" and anchor apple generic and
            certificate 1[field.1.2.840.113635.100.6.2.6] exists and
            certificate leaf[field.1.2.840.113635.100.6.1.13] exists and
            certificate leaf[subject.OU] = "G4QF4ZRFSR"
            """
        var requirement: SecRequirement?
        var process: SecCode?
        guard SecRequirementCreateWithString(expression as CFString, [], &requirement) == errSecSuccess,
              let requirement, SecCodeCopySelf([], &process) == errSecSuccess, let process else { return false }
        return SecCodeCheckValidity(process, [], requirement) == errSecSuccess
    }()

    private var currentService: String { Self.officialDistribution ? "\(service).developer-id.v1" : service }

    var existsWithoutPrompt: Bool {
        Self.access.withLock {
            func exists(in service: String) -> Bool {
                var query = attributes(in: service)
                query[kSecReturnAttributes as String] = true
                var result: CFTypeRef?
                return Self.perform(allowInteraction: false) { SecItemCopyMatching(query as CFDictionary, &result) } == errSecSuccess
            }
            return exists(in: currentService) || (currentService != service && exists(in: service))
        }
    }

    func read(allowInteraction: Bool = true) throws -> Data? {
        try Self.access.withLock {
            if let data = try read(from: currentService, allowInteraction: allowInteraction) { return data }
            guard currentService != service,
                  let legacy = try read(from: service, allowInteraction: allowInteraction) else { return nil }
            // Only copy an item after macOS has allowed reading it. Keep the original
            // for older builds, and never replace a value written by another process.
            if insert(legacy, allowInteraction: false) == errSecDuplicateItem {
                return try read(from: currentService, allowInteraction: allowInteraction) ?? legacy
            }
            return legacy
        }
    }

    private func read(from service: String, allowInteraction: Bool) throws -> Data? {
        var query = attributes(in: service)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = Self.perform(allowInteraction: allowInteraction) {
            if !allowInteraction {
                let context = LAContext()
                context.interactionNotAllowed = true
                query[kSecUseAuthenticationContext as String] = context
            }
            return SecItemCopyMatching(query as CFDictionary, &result)
        }
        if status == errSecItemNotFound { return nil }
        try Self.check(status)
        guard let data = result as? Data else { throw AppError("Der Schlüsselbund-Eintrag hat ein ungültiges Format.") }
        return data
    }

    func save(_ data: Data) throws {
        try Self.access.withLock {
            func update() -> OSStatus {
                SecItemUpdate(attributes(in: currentService) as CFDictionary, [kSecValueData as String: data] as CFDictionary)
            }
            let status = update()
            guard status == errSecItemNotFound else { return try Self.check(status) }
            let added = insert(data)
            try Self.check(added == errSecDuplicateItem ? update() : added)
        }
    }

    func create(_ data: Data) throws -> Bool {
        try Self.access.withLock {
            let status = insert(data)
            if status == errSecDuplicateItem { return false }
            try Self.check(status)
            return true
        }
    }

    func remove() throws {
        try Self.access.withLock {
            if currentService != service { try remove(from: service) }
            try remove(from: currentService)
        }
    }

    private func remove(from service: String) throws {
        let status = SecItemDelete(attributes(in: service) as CFDictionary)
        if status != errSecItemNotFound { try Self.check(status) }
    }

    private func insert(_ data: Data, allowInteraction: Bool = true) -> OSStatus {
        var query = attributes(in: currentService)
        query[kSecValueData as String] = data
        return Self.perform(allowInteraction: allowInteraction) { SecItemAdd(query as CFDictionary, nil) }
    }

    private func attributes(in service: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: account]
    }

    private static func perform(allowInteraction: Bool, operation: () -> OSStatus) -> OSStatus {
        guard !allowInteraction else { return operation() }
        // The file-based keychain can ignore LAContext's UI policy.
        var interactionAllowed: DarwinBoolean = false
        let current = SecKeychainGetUserInteractionAllowed(&interactionAllowed)
        guard current == errSecSuccess else { return current }
        let disabled = SecKeychainSetUserInteractionAllowed(false)
        guard disabled == errSecSuccess else { return disabled }
        defer { _ = SecKeychainSetUserInteractionAllowed(interactionAllowed.boolValue) }
        return operation()
    }

    static func check(_ status: OSStatus) throws {
        guard status == errSecSuccess else { throw KeychainAccessError(status: status) }
    }
}

enum Credential {
    static let service = "com.dirschl.backup.local"
    static let archiveKey = "archive"
    private static let sessionValues = OSAllocatedUnfairLock(initialState: [String: String]())

    private static func item(_ name: String) -> LocalKeychainItem {
        LocalKeychainItem(service: service, account: name)
    }

    static func cachedValue(_ name: String) -> String? {
        sessionValues.withLock { $0[name] }
    }

    static func hasEntry(_ name: String) -> Bool {
        cachedValue(name) != nil || item(name).existsWithoutPrompt
    }

    static func lookup(_ name: String, allowInteraction: Bool = true) throws -> String {
        if let value = cachedValue(name) { return value }
        let value = try read(name, allowInteraction: allowInteraction)
        if !value.isEmpty { sessionValues.withLock { $0[name] = value } }
        return value
    }

    private static func read(_ name: String, allowInteraction: Bool = true) throws -> String {
        guard let bytes = try item(name).read(allowInteraction: allowInteraction) else { return "" }
        return String(data: bytes, encoding: .utf8) ?? ""
    }

    static func profileNotes(for id: UUID) throws -> String {
        try read("notes-\(id)")
    }

    static func saveProfileNotes(_ value: String, for id: UUID) throws {
        try save(value, to: "notes-\(id)")
    }

    static func transferRead(_ name: String) throws -> String { try read(name) }

    static func applyTransfer(_ writes: [(account: String, value: String, previous: String)], commit: () throws -> Void) throws {
        var completed: [(String, String)] = []
        do {
            for write in writes {
                guard try transferRead(write.account) == write.previous else {
                    throw AppError(localized("Die vorhandenen Daten haben sich geändert. Öffne die Importvorschau erneut."))
                }
                try save(write.value, to: write.account)
                completed.append((write.account, write.previous))
            }
            try commit()
        } catch {
            var recoveryFailed = false
            for (account, previous) in completed.reversed() {
                do {
                    if previous.isEmpty {
                        try delete(account)
                    } else { try save(previous, to: account) }
                } catch { recoveryFailed = true }
            }
            if recoveryFailed { throw AppError(localized("Der Import wurde abgebrochen. Einige Werte konnten nicht wiederhergestellt werden.")) }
            throw error
        }
    }

    static func save(_ value: String, to name: String) throws {
        try item(name).save(Data(value.utf8))
        sessionValues.withLock { $0[name] = value.isEmpty || name.hasPrefix("notes-") ? nil : value }
    }

    static func copyHostingCredentials(from source: UUID, to destination: UUID, commit: () throws -> Void) throws {
        let entries = try ["ftp", "db", "webdav", "s3", "sftp"].map { prefix in
            ("\(prefix)-\(destination)", try lookup("\(prefix)-\(source)"))
        }
        var copied: [String] = []
        do {
            for (key, value) in entries where !value.isEmpty {
                try save(value, to: key)
                copied.append(key)
            }
            try commit()
        } catch {
            var cleanupFailed = false
            for key in copied {
                do { try delete(key) }
                catch { cleanupFailed = true }
            }
            if cleanupFailed {
                throw AppError(localized("Die Kopie konnte nicht gespeichert werden. Ein Schlüsselbund-Eintrag der Kopie konnte nicht entfernt werden."))
            }
            throw error
        }
    }

    static func removeProfile(_ id: UUID, commit: () throws -> Void) throws {
        let keys = ["ftp", "db", "wp", "wp-device", "direct", "webdav", "s3", "sftp", "notes"].map { "\($0)-\(id)" }
        let stored = try keys.map { ($0, try item($0).read()) }
        var removed: [(String, Data)] = []
        do {
            for (key, value) in stored {
                try delete(key)
                if let value { removed.append((key, value)) }
            }
            try commit()
        } catch {
            let original = error
            var recoveryFailed = false
            for (key, value) in removed {
                do { try item(key).save(value) }
                catch { recoveryFailed = true }
            }
            if recoveryFailed {
                throw AppError("Das Profil wurde beibehalten. Mindestens ein Schlüsselbund-Eintrag konnte nicht wiederhergestellt werden.")
            }
            throw original
        }
    }

    static func directConnectorKey(for profile: UUID, create: Bool = false, allowInteraction: Bool = true) throws -> String {
        let name = "direct-\(profile)"
        let existing = try lookup(name, allowInteraction: allowInteraction)
        if !existing.isEmpty || !create { return existing }
        let count = 32
        var bytes = [UInt8](repeating: 0, count: count)
        let status = bytes.withUnsafeMutableBufferPointer {
            SecRandomCopyBytes(kSecRandomDefault, count, $0.baseAddress!)
        }
        try LocalKeychainItem.check(status)
        let value = bytes.map { String(format: "%02x", $0) }.joined()
        try save(value, to: name)
        return value
    }

    struct WordPressDevice: Codable {
        let site: URL
        let privateKey: Data

        static func siteURL(_ address: String?) -> URL? {
            guard let url = Profile.validWebsiteURL(address),
                  var components = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  components.scheme?.lowercased() == "https",
                  components.query == nil, components.fragment == nil else { return nil }
            components.host = components.host?.lowercased()
            components.scheme = "https"
            if components.port == 443 { components.port = nil }
            while components.percentEncodedPath.hasSuffix("/") { components.percentEncodedPath.removeLast() }
            return components.url
        }

        static func load(for profile: Profile, create: Bool = false, allowInteraction: Bool = true) throws -> Self {
            guard let site = siteURL(profile.wordpressURL) else {
                throw AppError(localized("Die kanonische HTTPS-Adresse der WordPress-Website angeben."))
            }
            let account = "wp-device-\(profile.id)"
            let value = try Credential.lookup(account, allowInteraction: allowInteraction)
            if let data = Data(base64Encoded: value),
               let existing = try? JSONDecoder().decode(Self.self, from: data), existing.site == site {
                return existing
            }
            guard create else {
                throw AppError(localized("Diesen Mac zuerst mit dem WordPress-Connector koppeln."))
            }
            let key = P256.Signing.PrivateKey()
            let device = Self(site: site, privateKey: key.derRepresentation)
            try Credential.save(JSONEncoder().encode(device).base64EncodedString(), to: account)
            return device
        }

        var pairingCode: String {
            get throws {
                let key = try P256.Signing.PrivateKey(derRepresentation: privateKey)
                return "DBK1 " + key.publicKey.derRepresentation.base64EncodedString()
            }
        }

        var engineCredential: String {
            get throws {
                let key = try P256.Signing.PrivateKey(derRepresentation: privateKey)
                let identifier = SHA256.hash(data: key.publicKey.derRepresentation).map { String(format: "%02x", $0) }.joined()
                return identifier + "." + privateKey.base64EncodedString()
            }
        }
    }

    private static func delete(_ name: String) throws {
        try item(name).remove()
        sessionValues.withLock { $0[name] = nil }
    }
}

struct AppError: LocalizedError {
    let text: String
    init(_ text: String) { self.text = text }
    var errorDescription: String? { text }
}

// MARK: - Local process and job state

private struct ServerUploadListingMessage: Decodable {
    let serverUploadDirectories: [String]
}

private func runEngine(_ request: Request, control: JobControl, previewReady: (Reply) -> Void = { _ in },
                       receiveEntries: (([BrowserEntry]) -> Void)? = nil,
                       refreshUploadListings: ([String]) -> Void = { _ in },
                       report: (JobProgress) -> Void) throws -> Reply {
    if control.isPaused { return Reply(message: "Sicherung pausiert.", paused: true) }
    let resource = request.action == "previewWebsite" ? "wordpress_preview" : "backup"
    guard let script = Bundle.main.url(forResource: resource, withExtension: "py") else {
        throw AppError("Das Sicherungsprogramm fehlt in der App.")
    }
    guard let pythonHome = Bundle.main.resourceURL?.appendingPathComponent("Python", isDirectory: true) else {
        throw AppError("Die Python-Laufzeit fehlt in der App. Bitte installiere DIRSCHL Backup erneut.")
    }
    let interpreter = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/python3")
    guard FileManager.default.isExecutableFile(atPath: interpreter.path),
          FileManager.default.isReadableFile(atPath: pythonHome.appendingPathComponent("lib/python3.13/os.py").path) else {
        throw AppError("Die Python-Laufzeit fehlt in der App. Bitte installiere DIRSCHL Backup erneut.")
    }
    let runner = Process()
    runner.executableURL = interpreter
    runner.arguments = ["-B", "-S", script.path]
    var environment = ProcessInfo.processInfo.environment.filter { !$0.key.hasPrefix("PYTHON") }
    environment["PYTHONHOME"] = pythonHome.path
    runner.environment = environment
    let input = Pipe(), output = Pipe()
    runner.standardInput = input
    runner.standardOutput = output
    runner.standardError = output
    let data = try JSONEncoder().encode(request)
    try runner.run()
    do { try input.fileHandleForWriting.write(contentsOf: data) }
    catch { if !control.isPaused { throw error } }
    try input.fileHandleForWriting.close()
    control.attach(runner)
    let decoder = JSONDecoder()
    var pending = Data()
    var reply: Reply?
    var browserEntries: [BrowserEntry] = []
    var receivedEntryCount = 0
    let handle = output.fileHandleForReading
    while true {
        let chunk = handle.availableData
        if chunk.isEmpty { break }
        pending.append(chunk)
        while let end = pending.firstIndex(of: 10) {
            let line = Data(pending[..<end])
            pending.removeSubrange(...end)
            if let message = try? decoder.decode(ProgressMessage.self, from: line) {
                report(message.progress)
            } else if let message = try? decoder.decode(ServerUploadListingMessage.self, from: line) {
                refreshUploadListings(message.serverUploadDirectories)
            } else if let batch = try? decoder.decode(BrowserEntryBatch.self, from: line) {
                receivedEntryCount += batch.entryBatch.count
                if let receiveEntries { receiveEntries(batch.entryBatch) }
                else { browserEntries.append(contentsOf: batch.entryBatch) }
            } else if let result = try? decoder.decode(Reply.self, from: line), result.isEngineReply {
                reply = result
                if result.previewURL != nil { previewReady(result) }
            }
        }
    }
    runner.waitUntilExit()
    if var reply {
        if let error = reply.error { throw AppError(error) }
        if let count = reply.entryCount {
            guard receivedEntryCount == count else {
                throw AppError("Die Dateiliste ist unvollständig. Bitte erneut laden.")
            }
            reply.entries = browserEntries
        }
        if reply.entryCount == nil, let entries = reply.entries { receiveEntries?(entries) }
        return reply
    }
    if control.isPaused {
        return Reply(message: "Sicherung pausiert.", paused: true)
    }
    throw AppError("Die Sicherungs-Engine wurde ohne Ergebnis beendet (Code \(runner.terminationStatus)).")
}

private func runEngineAsync(_ request: Request, control: JobControl,
                            previewReady: @escaping @Sendable (Reply) -> Void = { _ in },
                            receiveEntries: (@Sendable ([BrowserEntry]) -> Void)? = nil,
                            refreshUploadListings: @escaping @Sendable ([String]) -> Void = { _ in },
                            report: @escaping @Sendable (JobProgress) -> Void) async throws -> Reply {
    try await withCheckedThrowingContinuation { continuation in
        DispatchQueue.global(qos: .utility).async {
            continuation.resume(with: Result {
                try runEngine(request, control: control, previewReady: previewReady, receiveEntries: receiveEntries,
                              refreshUploadListings: refreshUploadListings, report: report)
            })
        }
    }
}

private struct ProfileJobKey: Hashable {
    enum Kind: Hashable {
        case backup, history, security, foreground

        init(action: String) {
            switch action {
            case "backup": self = .backup
            case "snapshots": self = .history
            case "scanSavedBackup", "compareWordPressCore", "checkBackupSecurity", "quarantineBackupFile", "repairWordPressCore": self = .security
            default: self = .foreground
            }
        }
    }

    let profileID: UUID
    let kind: Kind
}

private struct ProfileJob {
    let id = UUID()
    let control = JobControl()
    let action: String
    let archiveOwner: UUID?
    var status = ""
    var backupTarget: BackupTarget? = nil
    var transferDirection: FileTransferDirection? = nil
    var isScheduledBackup = false
    let startedAt = ContinuousClock.now
    var progress: JobProgress? {
        didSet {
            guard let progress, let done = progress.done, done > 0 else { return }
            if let fraction = progress.fraction { sidebarNumber = max(1, Int((fraction * 100).rounded(.down))) }
            else if sidebarNumber == nil { sidebarNumber = 1 }
        }
    }
    private(set) var sidebarNumber: Int?
    var pausing = false

    var isExclusive: Bool { action != "probe" && ProfileJobKey.Kind(action: action) == .foreground }
}

struct EditFileStamp: Equatable {
    let modified: Date
    let size: UInt64
    let inode: UInt64

    static func read(_ url: URL) -> Self? {
        guard let values = try? FileManager.default.attributesOfItem(atPath: url.path),
              values[.type] as? FileAttributeType == .typeRegular,
              let modified = values[.modificationDate] as? Date,
              let size = values[.size] as? NSNumber,
              let inode = values[.systemFileNumber] as? NSNumber else { return nil }
        return Self(modified: modified, size: size.uint64Value, inode: inode.uint64Value)
    }
}

struct RemoteEditSession: Identifiable {
    let id = UUID()
    let profileID: UUID
    let address: [String]
    var path: String
    let file: URL
    let editor: URL
    var digest: String
    var savedStamp: EditFileStamp
    var observedStamp: EditFileStamp?
    var readyAfter: ContinuousClock.Instant?
    var paused = false
    var conflict = false
    var saving = false
    var overwriteDigest: String?
    var savedHighlight: UUID?

    var status: String? {
        if conflict { return localized("Konflikt") }
        if paused { return localized("Bearbeitung pausiert") }
        if saving || observedStamp != nil { return localized("Änderung wird auf dem Server gespeichert …") }
        return nil
    }

    mutating func readyStamp(now: ContinuousClock.Instant, current: EditFileStamp) -> EditFileStamp? {
        guard !paused, current != savedStamp || overwriteDigest != nil else { return nil }
        if current != observedStamp {
            observedStamp = current
            readyAfter = now + .seconds(1)
            return nil
        }
        return readyAfter.map { now >= $0 } == true ? current : nil
    }
}

@MainActor
final class BackupModel: ObservableObject {
    fileprivate struct LocalPreview {
        let snapshot: String
        let control = JobControl()
        var progress: JobProgress?
        var url: URL?
        var folder: URL?
        var stopping = false
        var task: Task<Void, Never>?
    }

    nonisolated static let profilesFile = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        .appendingPathComponent("DIRSCHL Backup/Profiles.json")
    @Published var settings: Settings { didSet { if !installingSettings { persist() } } }
    @Published var selection: UUID? {
        didSet {
            if selection != workspace.selectedProfile { workspace.selectedProfile = selection }
        }
    }
    @Published var workspaceRevision = UUID()
    fileprivate let dragToken = UUID()
    @Published fileprivate var helpGuideTopic: BackupHelpTarget?
    @Published fileprivate var helpTarget: BackupHelpTarget?
    @Published private var jobs: [ProfileJobKey: ProfileJob] = [:]
    @Published fileprivate private(set) var fileTransfers: [QueuedFileTransfer] = []
    @Published fileprivate private(set) var fileTransferQueuePaused = false
    @Published fileprivate var fileConflictPrompt: FileConflictPrompt?
    private var fileConflictPrompts: [FileConflictPrompt] = []
    private var fileConflictTransferMessages: [UUID: String] = [:]
    @Published fileprivate private(set) var fileTransferSession: FileTransferSession?
    @Published fileprivate private(set) var pendingBackupStarts: Set<UUID> = []
    @Published private var batchWaitingForProgress: Set<UUID> = []
    @Published private var batchWaitingForKeychain: Set<UUID> = []
    @Published fileprivate private(set) var websitePreviews: [UUID: LocalPreview] = [:]
    @Published fileprivate private(set) var websitePreviewLoads: [UUID: Task<Void, Never>] = [:]
    @Published fileprivate var localFileRevision = UUID()
    @Published fileprivate var serverFileRevision = UUID()
    @Published fileprivate var serverTrashRevision = UUID()
    @Published fileprivate private(set) var uploadListingChanges: [UUID: [Data: UUID]] = [:]
    @Published fileprivate var completedRenames: [BrowserRename] = []
    @Published private var localUndo: [LocalFileHistoryEntry] = []
    @Published private var localRedo: [LocalFileHistoryEntry] = []
    private var serverUndo: [ServerTrashHistoryEntry] = []
    private var serverRedo: [ServerTrashHistoryEntry] = []
    private var trashMaintenanceAttempt: [UUID: Date] = [:]
    @Published fileprivate var completedServerDeletion: BrowserServerDeletion?
    @Published fileprivate var browserFolderOpening: BrowserFolderOpening?
    @Published var statuses: [UUID: String] = [:]
    @Published fileprivate var connectionChecks: [UUID: String] = [:]
    @Published fileprivate private(set) var checkingConnectors: Set<UUID> = []
    private var connectorCheckAttempts: [UUID: (address: String, date: Date)] = [:]
    @Published var estimates: [UUID: String] = [:]
    @Published var dbStatuses: [UUID: String] = [:]
    @Published var snapshots: [UUID: [Snapshot]] = [:]
    @Published fileprivate private(set) var malwareScanner: MalwareScannerStatus?
    @Published fileprivate private(set) var malwareSetupRunning = false
    @Published fileprivate private(set) var malwareSetupError: String?
    @Published private var malwareReports: [UUID: [String: MalwareReport]] = [:]
    @Published private var wordpressCoreReports: [UUID: [String: WordPressCoreReport]] = [:]
    @Published fileprivate private(set) var securityQuarantine: [UUID: [SecurityQuarantineEntry]] = [:]
    @Published private var securityActivities: [UUID: SecurityActivity] = [:]
    @Published private var sidebarBackupDates: [[String]: SnapshotHistorySummary] = [:]
    @Published private var profileArchiveOverviews: [[String]: ProfileArchiveOverview] = [:]
    @Published private var profileArchiveMeasurements: [[String]: ProfileArchiveMeasurement] = [:]
    @Published private var snapshotHistoryScopes: [UUID: SnapshotHistoryScope] = [:]
    @Published private var backgroundResults: [String: ScheduledBackupResult] = [:]
    @Published var message: String?
    @Published var error: String?
    @Published fileprivate var remoteEdits: [RemoteEditSession] = []
    private let settingsURL: URL
    private let runsInBackground: Bool
    private var retryAfter: [UUID: Date] = [:]
    private var scheduledBackupLock: Int32?
    private var installingSettings = false
    private var editWatcher: Task<Void, Never>?
    private var uploadCollection: Task<Void, Never>?
    private var pendingUploadListings: [UUID: Set<Data>] = [:]
    private var publishUploadListings: Task<Void, Never>?

    init(settingsURL: URL = BackupModel.profilesFile, runsInBackground: Bool = false) {
        self.settingsURL = settingsURL
        self.runsInBackground = runsInBackground
        if let data = try? Data(contentsOf: settingsURL), let loaded = try? JSONDecoder().decode(Settings.self, from: data) {
            settings = loaded
        } else {
            settings = Settings()
        }
        for index in settings.profiles.indices { settings.profiles[index].migrateScope() }
        if settings.workspace == nil {
            let previous = UserDefaults.standard
            settings.workspace = WorkspaceViewSettings(macRoot: previous.string(forKey: "fileBrowserMacRoot")
                                                       ?? WorkspaceViewSettings.startupVolume.path,
                                                       folderTree: previous.bool(forKey: "fileBrowserShowsFolderTree"))
        }
        let preferred = settings.workspace?.selectedProfile
        selection = settings.profiles.first { $0.id == preferred }?.id ?? settings.profiles.first?.id
        settings.workspace?.selectedProfile = selection
        if !runsInBackground {
            if let data = try? Data(contentsOf: profileArchiveMeasurementsURL),
               let measured = try? JSONDecoder().decode([[String]: ProfileArchiveMeasurement].self, from: data) {
                profileArchiveMeasurements = measured
            }
            refreshScheduledResults()
            refreshSecurityReports()
        }
        persist()
    }

    var selectedProfile: Profile? { settings.profiles.first { $0.id == selection } }
    var hasActiveJobs: Bool {
        !jobs.isEmpty || !pendingBackupStarts.isEmpty || fileTransfers.contains { $0.state == .waiting || $0.state == .running }
    }

    fileprivate func backupJob(for id: UUID) -> ProfileJob? { jobs[ProfileJobKey(profileID: id, kind: .backup)] }
    fileprivate func foregroundJob(for id: UUID) -> ProfileJob? { jobs[ProfileJobKey(profileID: id, kind: .foreground)] }
    fileprivate func job(for id: UUID) -> ProfileJob? {
        foregroundJob(for: id) ?? backupJob(for: id) ?? jobs[ProfileJobKey(profileID: id, kind: .security)]
            ?? jobs[ProfileJobKey(profileID: id, kind: .history)]
    }

    fileprivate func enqueueFileTransfer(_ action: ManagerFileAction, for profile: Profile, snapshot: Snapshot?,
                                         estimatedBytes: Int64? = nil, sourceEntries: [BrowserEntry] = [],
                                         scratch: FileTransferScratch? = nil, sourceDrag: ManagerDrag? = nil) {
        guard action.command == "copy" || action.command == "importLocal", let direction = action.transferDirection, !action.paths.isEmpty,
              direction == .toMac ? action.command == "importLocal" || profile.fileTransport != .local : profile.acceptsFileUploads else { return }
        let sources = Dictionary(sourceEntries.map { (Data($0.path.utf8), $0) }, uniquingKeysWith: { first, _ in first })
        let serverEntries: [BrowserEntry] = direction == .toServer && sourceDrag == nil ? action.paths.compactMap { path in
            guard let name = path.split(separator: "/").last.map(String.init) else { return nil }
            let source = sources[Data(path.utf8)]
            let destination = action.targetDirectory.isEmpty ? name : action.targetDirectory + "/" + name
            return BrowserEntry(path: destination, name: name, directory: source?.directory ?? false,
                                size: source?.size, modified: source?.modified)
        } : []
        fileTransfers.append(QueuedFileTransfer(profileID: profile.id, profileName: profile.name, action: action,
                                               snapshot: snapshot, connection: action.transferConnection(on: profile),
                                               backupLocation: snapshot.map { _ in sidebarStorageKey(for: profile) },
                                               estimatedBytes: estimatedBytes, serverEntries: serverEntries, scratch: scratch,
                                               sourceDrag: sourceDrag))
        startNextFileTransfer()
    }

    fileprivate func retryFileTransfer(_ id: UUID) {
        guard let index = fileTransfers.firstIndex(where: { $0.id == id }), case .failed = fileTransfers[index].state else { return }
        var transfer = fileTransfers.remove(at: index)
        transfer.state = .waiting
        fileTransfers.append(transfer)
        startNextFileTransfer()
    }

    fileprivate func removeFileTransfer(_ id: UUID) {
        fileTransfers.removeAll { $0.id == id && $0.state != .running }
        removeFileConflictPrompts(for: .transfer(id))
        fileConflictTransferMessages.removeValue(forKey: id)
        startNextFileTransfer()
    }

    private func removeFileConflictPrompts(for owner: FileConflictPrompt.Owner) {
        fileConflictPrompts.removeAll { $0.owner == owner }
        fileConflictPrompt = fileConflictPrompts.first
    }

    fileprivate func hasAdditionalFileConflicts(for prompt: FileConflictPrompt) -> Bool {
        fileConflictPrompts.contains { $0.owner == prompt.owner && $0.id != prompt.id }
    }

    private func finishFileTransfer(_ id: UUID, message: String, conflicts: [FileCopyConflict]?) {
        guard let conflicts, !conflicts.isEmpty,
              let transfer = fileTransfers.first(where: { $0.id == id }) else {
            setFileTransfer(id, to: .completed(message))
            return
        }
        setFileTransfer(id, to: .awaitingDecision)
        fileConflictTransferMessages[id] = message
        fileConflictPrompts += conflicts.map { files in
            let toMac = transfer.action.transferDirection == .toMac
            let source = if let origin = files.source.origin { origin }
                else if transfer.action.side == "local" { transfer.action.localRoot + "/" + files.source.path }
                else { transfer.profileName + " /" + files.source.path }
            let target = toMac ? (transfer.action.localTargetRoot ?? transfer.action.localRoot) + "/" + files.target.path
                : transfer.profileName + " /" + files.target.path
            return FileConflictPrompt(owner: .transfer(id), files: files, sourcePath: source, targetPath: target)
        }
        fileConflictPrompt = fileConflictPrompts.first
    }

    fileprivate func resolveFileConflict(_ prompt: FileConflictPrompt, choice: FileConflictPrompt.Choice,
                                          name: String, applyToTransfer: Bool) {
        guard fileConflictPrompts.first?.id == prompt.id else { return }
        let all = applyToTransfer && prompt.isTransfer && choice != .rename
        let selected = fileConflictPrompts.filter { $0.id == prompt.id || (all && $0.owner == prompt.owner && $0.choices.contains(choice)) }
        let resolved = Set(selected.map(\.id))
        fileConflictPrompts.removeAll { resolved.contains($0.id) }

        switch prompt.owner {
        case .edit(let id, let digest):
            if choice == .replace, let index = remoteEdits.firstIndex(where: { $0.id == id }) {
                remoteEdits[index].overwriteDigest = digest
                remoteEdits[index].observedStamp = nil
                remoteEdits[index].paused = false
                remoteEdits[index].conflict = false
            }
        case .transfer(let id):
            if let index = fileTransfers.firstIndex(where: { $0.id == id }) {
                let original = fileTransfers[index]
                let followUps = selected.compactMap { pending -> QueuedFileTransfer? in
                    guard choice == .rename || choice == .merge || choice.replaces(pending.files) else { return nil }
                    var action = original.action
                    action.fileConflictDecision = FileConflictDecision(pending.files, name: choice == .rename ? name : nil, merge: choice == .merge)
                    return QueuedFileTransfer(profileID: original.profileID, profileName: original.profileName,
                                              action: action, snapshot: original.snapshot, connection: original.connection,
                                              backupLocation: original.backupLocation, estimatedBytes: pending.files.source.size,
                                              serverEntries: [], scratch: original.scratch)
                }
                fileTransfers.insert(contentsOf: followUps, at: index)
                if !fileConflictPrompts.contains(where: { $0.owner == prompt.owner }) {
                    let message = fileConflictTransferMessages.removeValue(forKey: id) ?? localized("Fertig")
                    setFileTransfer(id, to: .completed(message))
                }
            }
        }
        fileConflictPrompt = fileConflictPrompts.first
        startNextFileTransfer()
    }

    fileprivate func setFileTransferQueuePaused(_ paused: Bool) {
        fileTransferQueuePaused = paused
        if paused {
            uploadCollection?.cancel()
            uploadCollection = nil
        }
        startNextFileTransfer()
    }

    private func setFileTransfer(_ id: UUID, to state: QueuedFileTransfer.State) {
        guard let index = fileTransfers.firstIndex(where: { $0.id == id }) else { return }
        var transfer = fileTransfers[index]
        transfer.state = state
        if case .completed = state {
            transfer.awaitsServerListing = !transfer.serverEntries.isEmpty
            transfer.scratch = nil
        }
        fileTransfers[index] = transfer
        if transfer.awaitsServerListing { queueUploadListings([transfer.action.targetDirectory], for: transfer.profileID) }
        if case .completed = state {
            let finished = fileTransfers.compactMap { transfer in
                if case .completed = transfer.state { return transfer.id }
                return nil as UUID?
            }
            let old = Set(finished.dropLast(20))
            if !old.isEmpty { fileTransfers.removeAll { old.contains($0.id) } }
        }
    }

    private func queueUploadListings(_ folders: [String], for id: UUID) {
        guard !folders.isEmpty else { return }
        pendingUploadListings[id, default: []].formUnion(folders.map { Data($0.utf8) })
        guard publishUploadListings == nil else { return }
        publishUploadListings = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .milliseconds(140))
            guard !Task.isCancelled, let self else { return }
            publishUploadListings = nil
            guard !pendingUploadListings.isEmpty else { return }
            let revision = UUID()
            var changes = uploadListingChanges
            for (id, folders) in pendingUploadListings {
                for folder in folders { changes[id, default: [:]][folder] = revision }
            }
            pendingUploadListings.removeAll()
            uploadListingChanges = changes
        }
    }

    fileprivate func serverUploadRows(for profile: Profile, folder: String, entries: [BrowserEntry]) -> ServerUploadRows {
        let uploads = fileTransfers.filter {
            $0.profileID == profile.id && $0.uploadStatus != nil && $0.connection == $0.action.transferConnection(on: profile)
        }
        guard !uploads.isEmpty else { return ServerUploadRows() }
        let existing = Set(entries.map { Data($0.path.utf8) })
        let directories = Set(entries.filter(\.directory).map { Data($0.path.utf8) })
        let prefix = folder.isEmpty ? "" : folder + "/"
        var rows = ServerUploadRows()

        func annotate(_ key: Data, with status: ServerUploadStatus, virtual: Bool) {
            if let current = rows.annotations[key], current.status.rawValue >= status.rawValue { return }
            rows.annotations[key] = ServerUploadAnnotation(status: status, virtual: virtual)
        }

        for upload in uploads {
            guard let status = upload.uploadStatus else { continue }
            let destination = upload.action.targetDirectory
            if destination.utf8.elementsEqual(folder.utf8) {
                for entry in upload.serverEntries {
                    let key = Data(entry.path.utf8)
                    guard !existing.contains(key) else { continue }
                    if rows.annotations[key] == nil { rows.virtualEntries.append(entry) }
                    annotate(key, with: status, virtual: true)
                }
            } else if status != .confirming, destination.utf8.starts(with: prefix.utf8),
                      let child = destination.dropFirst(prefix.count).split(separator: "/").first {
                let key = Data((prefix + child).utf8)
                if directories.contains(key) { annotate(key, with: status, virtual: false) }
            }
        }
        return rows
    }

    fileprivate func uploadsAwaitingListing(for profile: Profile, folder: String) -> Set<UUID> {
        Set(fileTransfers.lazy.filter {
            $0.profileID == profile.id && $0.awaitsServerListing && $0.action.targetDirectory.utf8.elementsEqual(folder.utf8)
                && $0.connection == $0.action.transferConnection(on: profile)
        }.map(\.id))
    }

    fileprivate func confirmServerUploadListing(_ ids: Set<UUID>) {
        guard !ids.isEmpty else { return }
        var transfers = fileTransfers
        for index in transfers.indices where ids.contains(transfers[index].id) {
            transfers[index].awaitsServerListing = false
        }
        fileTransfers = transfers
    }

    fileprivate var fileTransferProgress: JobProgress? {
        guard let session = fileTransferSession else { return nil }
        let job = foregroundJob(for: session.profileID)
        let current = job?.id == session.accountedJob ? nil : job?.progress
        let entries = fileTransfers.filter { $0.profileID == session.profileID && ($0.state == .waiting || $0.state == .running) }
        let queued = entries.filter { current?.total == nil || $0.state == .waiting }
        let waitingBytes = queued.compactMap(\.estimatedBytes).reduce(0,+)
        let done = session.sent + (current?.done ?? 0)
        let estimatedTotal = session.sent + (current?.total ?? 0) + waitingBytes
        return JobProgress(phase: "Übertragung läuft", done: done,
                           total: estimatedTotal > 0 ? max(done,estimatedTotal) : nil,
                           speed: current?.speed.flatMap { $0 > 0 ? $0 : nil } ?? session.speed,
                           fileListing: nil)
    }

    private func transferStillValid(_ transfer: QueuedFileTransfer, for profile: Profile) -> Bool {
        transfer.profileID == profile.id
            && transfer.connection == transfer.action.transferConnection(on: profile)
            && transfer.backupLocation == transfer.snapshot.map { _ in sidebarStorageKey(for: profile) }
            && (transfer.action.transferDirection != .toServer || profile.acceptsFileUploads)
    }

    private func uploadGroup(startingWith first: QueuedFileTransfer, for profile: Profile) -> [QueuedFileTransfer] {
        var group = [first]
        var files = first.action.paths.count
        guard var bytes = first.estimatedBytes, bytes <= 4 * 1024 * 1024 else { return group }
        for transfer in fileTransfers.lazy.filter({ $0.state == .waiting }).dropFirst() {
            guard group.count < 16, transfer.action.transferDirection == .toServer,
                  transfer.action.fileConflictDecision == nil,
                  transfer.sourceDrag == nil,
                  transferStillValid(transfer, for: profile),
                  let size = transfer.estimatedBytes, size <= 4 * 1024 * 1024 - bytes,
                  transfer.action.paths.count <= 64 - files else { break }
            group.append(transfer)
            files += transfer.action.paths.count
            bytes += size
        }
        return group
    }

    private func startNextFileTransfer(collectUploads: Bool = true) {
        guard uploadCollection == nil, !fileTransfers.contains(where: { $0.state == .running }) else { return }
        if fileTransfers.contains(where: { $0.state == .awaitingDecision }) {
            finishFileTransferSession()
            return
        }
        while !fileTransferQueuePaused, let transfer = fileTransfers.first(where: { $0.state == .waiting }) {
            guard let profile = settings.profiles.first(where: { $0.id == transfer.profileID }),
                  transferStillValid(transfer, for: profile) else {
                setFileTransfer(transfer.id, to: .failed("Dateizugang oder Sicherungsziel wurde geändert. Auftrag erneut hinzufügen."))
                continue
            }
            guard canLaunch("manageFiles", profile: profile) else { return }
            if let session = fileTransferSession, session.profileID != profile.id {
                finishFileTransferSession()
            }
            if let sourceDrag = transfer.sourceDrag {
                prepareCrossProfileTransfer(transfer, from: sourceDrag)
                return
            }
            let batch = profile.fileTransport == .https && transfer.action.transferDirection == .toServer
                && transfer.action.fileConflictDecision == nil
            if batch && collectUploads && fileTransferSession?.profileID != profile.id {
                uploadCollection = Task { @MainActor [weak self] in
                    try? await Task.sleep(for: .milliseconds(180))
                    guard !Task.isCancelled, let self else { return }
                    uploadCollection = nil
                    startNextFileTransfer(collectUploads: false)
                }
                return
            }
            if fileTransferSession?.profileID != profile.id {
                fileTransferSession = FileTransferSession(profileID: profile.id)
            }
            let group = batch ? uploadGroup(startingWith: transfer, for: profile) : [transfer]
            let ids = group.map(\.id)
            for id in ids { setFileTransfer(id, to: .running) }
            var action = transfer.action
            action.reportFileConflicts = true
            launch("manageFiles", profile: profile, snapshot: transfer.snapshot, fileAction: action,
                   transferIDs: ids,
                   queuedUploads: batch ? group.map {
                       var action = $0.action
                       action.reportFileConflicts = true
                       return QueuedUploadRequest(id: $0.id, snapshot: $0.snapshot?.id, action: action,
                                                  encrypted: $0.snapshot.map { $0.folder == nil } ?? false)
                   } : nil)
            if fileTransfers.contains(where: { $0.id == transfer.id && $0.state == .running }) { return }
        }
        finishFileTransferSession()
    }

    private func finishFileTransferSession() {
        guard let session = fileTransferSession else { return }
        fileTransferSession = nil
        pendingUploadListings.removeValue(forKey: session.profileID)
        if uploadListingChanges[session.profileID] != nil { uploadListingChanges.removeValue(forKey: session.profileID) }
        if session.changedLocalFiles { localFileRevision = UUID() }
        if session.changedServerFiles { serverFileRevision = UUID() }
    }

    private func sidebarStorageKey(for profile: Profile) -> [String] {
        [profile.id.uuidString, destination(for: profile), profile.linkedBackupFolder?.name ?? "",
         profile.linkedBackupFolder?.owner.uuidString ?? ""]
    }

    fileprivate var sidebarHistoryKey: [String] {
        settings.profiles.sorted { $0.id.uuidString < $1.id.uuidString }.flatMap { sidebarStorageKey(for: $0) }
            + [Credential.cachedValue(Credential.archiveKey) == nil ? "plain" : "all"]
    }

    private var profileArchiveMeasurementsURL: URL {
        settingsURL.deletingLastPathComponent().appendingPathComponent("Profilübersicht.json")
    }

    fileprivate var profileOverviewKey: [String] {
        settings.profiles.sorted { $0.id.uuidString < $1.id.uuidString }.flatMap { profile in
            sidebarStorageKey(for: profile) + [profile.lastBackupSnapshot ?? "", scheduledResult(for: profile)?.snapshot ?? "",
                profile.lastSnapshotDeletion.map { String($0.timeIntervalSince1970) } ?? ""]
        } + [Credential.cachedValue(Credential.archiveKey) == nil ? "plain" : "all"]
    }

    fileprivate func archiveOverview(for profile: Profile) -> ProfileArchiveOverview? {
        profileArchiveOverviews[sidebarStorageKey(for: profile)]
    }

    fileprivate func archiveMeasurement(for profile: Profile) -> ProfileArchiveMeasurement? {
        profileArchiveMeasurements[sidebarStorageKey(for: profile)]
    }

    fileprivate func archiveHistoryCounts(for profile: Profile) -> (unencrypted: Int, encrypted: Int)? {
        guard let history = sidebarBackupDates[sidebarStorageKey(for: profile)], history.complete else { return nil }
        return (history.unencryptedCount, history.ids.count - history.unencryptedCount)
    }

    fileprivate var canUnlockOverview: Bool {
        Credential.cachedValue(Credential.archiveKey) == nil
            && settings.profiles.contains { archiveOverview(for: $0)?.needsPassword == true }
    }

    fileprivate func unlockProfileOverview() {
        do {
            if try Credential.lookup(Credential.archiveKey).isEmpty {
                error = localized("Bitte ein Kennwort für die verschlüsselte Sicherung speichern.")
            }
        } catch { self.error = error.localizedDescription }
    }

    fileprivate func loadProfileOverview() async {
        let password = Credential.cachedValue(Credential.archiveKey) ?? ""
        let profiles = settings.profiles.filter(\.supportsBackups)
        let keys = Set(profiles.map { sidebarStorageKey(for: $0) })
        profileArchiveOverviews = profileArchiveOverviews.filter { keys.contains($0.key) }
        profileArchiveMeasurements = profileArchiveMeasurements.filter { keys.contains($0.key) }
        defer {
            if let data = try? JSONEncoder().encode(profileArchiveMeasurements) {
                try? data.write(to: profileArchiveMeasurementsURL, options: .atomic)
            }
        }
        // Bound filesystem work while several profiles are backing up at once.
        for offset in stride(from: 0, to: profiles.count, by: 3) {
            if Task.isCancelled { return }
            await withTaskGroup(of: ([String], ProfileArchiveOverview).self) { group in
                for profile in profiles[offset..<min(offset + 3, profiles.count)] {
                    let key = sidebarStorageKey(for: profile)
                    let request = Request(action: "profileOverview", profile: profile, destination: destination(for: profile),
                                          repositoryPassword: password, ftpPassword: "", databasePassword: "",
                                          snapshot: nil, restoreDestination: nil)
                    group.addTask { [self] in
                        do {
                            let reply = try await readBrowserReply(request)
                            return (key, reply.profileArchiveOverview ?? ProfileArchiveOverview(status: .unavailable))
                        } catch {
                            return (key, ProfileArchiveOverview(status: .unavailable, detail: error.localizedDescription))
                        }
                    }
                }
                for await (key, overview) in group {
                    guard !Task.isCancelled, settings.profiles.contains(where: { sidebarStorageKey(for: $0) == key }) else { continue }
                    profileArchiveOverviews[key] = overview
                    if let bytes = overview.bytes, let measuredAt = overview.measuredAt {
                        profileArchiveMeasurements[key] = ProfileArchiveMeasurement(bytes: bytes,
                            time: Date(timeIntervalSince1970: measuredAt), backingImage: overview.backingImage,
                            storageID: overview.storageID)
                    }
                }
            }
        }
    }

    fileprivate func latestBackupDate(for profile: Profile) -> Date? {
        let history = sidebarBackupDates[sidebarStorageKey(for: profile)]
        if let history, history.complete || profile.encryptArchive == false { return history.date }
        return [profile.lastBackup, history?.date, scheduledResult(for: profile)?.lastSuccess]
            .compactMap { $0 }.max()
    }

    private func historySummary(_ snapshots: [Snapshot], complete: Bool) -> SnapshotHistorySummary {
        SnapshotHistorySummary(date: snapshots.compactMap(\.creationDate).max(), newestID: snapshots.first?.id,
                               ids: Set(snapshots.map(\.id)),
                               unencryptedCount: Set(snapshots.filter { $0.folder != nil }.map(\.id)).count, complete: complete)
    }

    private func setSnapshotList(_ list: [Snapshot], for profile: Profile, complete: Bool, includesEncrypted: Bool) {
        snapshots[profile.id] = list
        snapshotHistoryScopes[profile.id] = SnapshotHistoryScope(complete: complete, includesEncrypted: includesEncrypted)
        sidebarBackupDates[sidebarStorageKey(for: profile)] = historySummary(list, complete: complete)
    }

    fileprivate func snapshotHistoryIsComplete(for profile: Profile) -> Bool {
        snapshotHistoryScopes[profile.id]?.complete == true
    }

    fileprivate func encryptedHistoryIsLocked(for profile: Profile) -> Bool {
        guard snapshots[profile.id] != nil, let scope = snapshotHistoryScopes[profile.id] else { return false }
        return !scope.complete && !scope.includesEncrypted
    }

    fileprivate func deleteSnapshotSelection(_ selection: [Snapshot], all: Bool, confirmed: Bool, for profile: Profile) {
        guard !selection.isEmpty,
              let current = settings.profiles.first(where: { $0.id == profile.id }),
              sidebarStorageKey(for: current) == sidebarStorageKey(for: profile),
              Set(selection.map(\.id)).isSubset(of: Set((snapshots[profile.id] ?? []).map(\.id))) else { return }
        let includesEncrypted = snapshotHistoryScopes[profile.id]?.includesEncrypted == true
        launch("deleteSnapshots", profile: current, includeEncryptedSnapshots: includesEncrypted,
               snapshotDeletion: SnapshotDeletion(ids: selection.map(\.id), all: all, confirmed: confirmed))
    }

    private func scheduledResult(for profile: Profile) -> ScheduledBackupResult? {
        guard let result = backgroundResults[profile.id.uuidString],
              result.matches(profile, destination: destination(for: profile)) else { return nil }
        return result
    }

    fileprivate func scheduledStatus(for profile: Profile) -> String? {
        guard let result = scheduledResult(for: profile),
              result.attemptedAt > (profile.lastBackup ?? .distantPast) else { return nil }
        return result.message
    }

    fileprivate func refreshScheduledResults() {
        let current = ScheduledBackupService.readResults(for: settingsURL)
        guard current != backgroundResults else { return }
        for profile in settings.profiles {
            let key = profile.id.uuidString
            if let result = current[key], result.matches(profile, destination: destination(for: profile)),
               let completed = result.lastSuccess, completed != backgroundResults[key]?.lastSuccess {
                snapshots.removeValue(forKey: profile.id)
                sidebarBackupDates.removeValue(forKey: sidebarStorageKey(for: profile))
            }
        }
        backgroundResults = current
    }

    private var securityDirectory: URL {
        settingsURL.deletingLastPathComponent().appendingPathComponent("Malware-Prüfung", isDirectory: true)
    }

    fileprivate func refreshSecurityReports() {
        let malware: [UUID: [String: MalwareReport]] = readSecurityReports("Berichte")
        let core: [UUID: [String: WordPressCoreReport]] = readSecurityReports("WordPress-Berichte")
        if malware != malwareReports { malwareReports = malware }
        if core != wordpressCoreReports { wordpressCoreReports = core }
    }

    fileprivate func refreshSecurityActivity() {
        let root = securityDirectory.appendingPathComponent("Aktiv", isDirectory: true)
        let decoder = JSONDecoder()
        var current: [UUID: SecurityActivity] = [:]
        for profile in settings.profiles {
            guard let data = try? Data(contentsOf: root.appendingPathComponent(profile.id.uuidString + ".json")),
                  let activity = try? decoder.decode(SecurityActivity.self, from: data),
                  activity.pid > 1, kill(activity.pid, 0) == 0,
                  activity.destination == destination(for: profile), activity.linkedFolder == profile.linkedBackupFolder else { continue }
            current[profile.id] = activity
        }
        if current != securityActivities {
            let completed = !Set(securityActivities.keys).subtracting(current.keys).isEmpty
            securityActivities = current
            if completed { refreshSecurityReports() }
        }
    }

    fileprivate func securityProgress(for profile: Profile) -> JobProgress? {
        if let job = jobs[ProfileJobKey(profileID: profile.id, kind: .security)] {
            return job.progress ?? JobProgress(phase: job.status, done: nil, total: nil, speed: nil, fileListing: nil)
        }
        if let progress = backupJob(for: profile.id)?.progress, progress.unit == "files" { return progress }
        if let activity = securityActivities[profile.id],
           activity.destination == destination(for: profile), activity.linkedFolder == profile.linkedBackupFolder {
            return JobProgress(phase: activity.phase, done: activity.done, total: activity.total,
                               speed: nil, fileListing: nil, unit: activity.unit)
        }
        return nil
    }

    private func readSecurityReports<Report: SecurityReport>(_ category: String) -> [UUID: [String: Report]] {
        let root = securityDirectory.appendingPathComponent(category, isDirectory: true)
        let decoder = JSONDecoder()
        var current: [UUID: [String: Report]] = [:]
        for profile in settings.profiles {
            let folder = root.appendingPathComponent(profile.id.uuidString, isDirectory: true)
            let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
            for file in files where file.pathExtension == "json" {
                guard let data = try? Data(contentsOf: file), let report = try? decoder.decode(Report.self, from: data),
                      report.snapshot == file.deletingPathExtension().lastPathComponent,
                      report.destination == destination(for: profile), report.linkedFolder == profile.linkedBackupFolder else { continue }
                current[profile.id, default: [:]][report.snapshot] = report
            }
        }
        return current
    }

    fileprivate func malwareReport(for profile: Profile, snapshot: Snapshot) -> MalwareReport? {
        guard let report = malwareReports[profile.id]?[snapshot.id], report.destination == destination(for: profile),
              report.linkedFolder == profile.linkedBackupFolder else { return nil }
        return report
    }

    private func hasKnownSnapshot(_ id: String, for profile: Profile) -> Bool {
        guard let history = sidebarBackupDates[sidebarStorageKey(for: profile)],
              history.complete || id.hasPrefix("plain-") else { return true }
        return history.ids.contains(id)
    }

    private func relevantReports<Report: SecurityReport>(_ reports: [String: Report]?, for profile: Profile) -> [Report] {
        reports?.values.filter {
            $0.destination == destination(for: profile) && $0.linkedFolder == profile.linkedBackupFolder
                && hasKnownSnapshot($0.snapshot, for: profile)
        } ?? []
    }

    fileprivate func latestMalwareReport(for profile: Profile) -> MalwareReport? {
        relevantReports(malwareReports[profile.id], for: profile).max { $0.date < $1.date }
    }

    fileprivate func wordpressCoreReport(for profile: Profile, snapshot: Snapshot?) -> WordPressCoreReport? {
        let matching = relevantReports(wordpressCoreReports[profile.id], for: profile)
        if let snapshot { return matching.first { $0.snapshot == snapshot.id } }
        return matching.max { $0.date < $1.date }
    }

    fileprivate func loadSecurityQuarantine(for profile: Profile) async {
        guard securityQuarantine[profile.id] == nil else { return }
        let request = Request(action: "listSecurityQuarantine", profile: profile, destination: "", repositoryPassword: "",
                              ftpPassword: "", databasePassword: "", snapshot: nil, restoreDestination: nil)
        do {
            let result = try await readBrowserReply(request)
            if securityQuarantine[profile.id] == nil { securityQuarantine[profile.id] = result.quarantineEntries ?? [] }
        } catch is CancellationError {
            return
        } catch { self.error = error.localizedDescription }
    }

    fileprivate func securityBadge(for profile: Profile) -> ProfileSecurityBadge {
        let history = sidebarBackupDates[sidebarStorageKey(for: profile)]
        let newest: String?
        if let history, history.complete {
            newest = history.newestID
        } else {
            let scheduled = scheduledResult(for: profile)
            let candidates = [(history?.newestID, history?.date), (profile.lastBackupSnapshot, profile.lastBackup),
                              (scheduled?.snapshot, scheduled?.lastSuccess)]
            newest = candidates.filter { $0.0 != nil && $0.1 != nil }
                .max { ($0.1 ?? .distantPast) < ($1.1 ?? .distantPast) }?.0
        }
        let malwareExceptions = Set((profile.ignoredMalwareGaps ?? []).map { Data($0.utf8) })
        let coreExceptions = Set((profile.ignoredMissingWordPressFiles ?? []).map { Data($0.utf8) })
        return ProfileSecurityBadge(newest: newest,
                                    malware: relevantReports(malwareReports[profile.id], for: profile).map { $0.applyingExceptions(malwareExceptions) },
                                    core: relevantReports(wordpressCoreReports[profile.id], for: profile).map { $0.applyingExceptions(coreExceptions) },
                                    scanning: securityProgress(for: profile) != nil,
                                    defaultEncryption: profile.usesEncryption)
    }

    fileprivate func setMalwareScanEnabled(_ enabled: Bool) {
        if enabled {
            configureMalwareScanner("malwareSetup", enable: true)
        } else {
            settings.malwareScanEnabled = false
        }
    }

    fileprivate func configureMalwareScanner(_ action: String, enable: Bool = false) {
        guard !malwareSetupRunning else { return }
        malwareSetupRunning = true
        malwareSetupError = nil
        let request = Request(action: action, profile: Profile(name: ""), destination: "",
                              repositoryPassword: "", ftpPassword: "", databasePassword: "",
                              snapshot: nil, restoreDestination: nil)
        Task {
            defer { malwareSetupRunning = false }
            do {
                let reply = try await runEngineAsync(request, control: JobControl()) { _ in }
                malwareScanner = reply.malwareStatus
                if enable, reply.malwareStatus?.ready == true {
                    settings.malwareScanEnabled = true
                } else if enable {
                    malwareSetupError = localized("Für die Malware-Prüfung werden ClamAV und Signaturen benötigt.")
                }
            } catch {
                malwareSetupError = error.localizedDescription
            }
        }
    }

    fileprivate func backupAge(for profile: Profile, at now: Date) -> Int? {
        latestBackupDate(for: profile).map { max(0, Calendar.current.dateComponents([.day], from: $0, to: now).day ?? 0) }
    }

    fileprivate func loadSidebarBackupDates() async {
        let historyKey = sidebarHistoryKey
        let password = Credential.cachedValue(Credential.archiveKey) ?? ""
        for profile in settings.profiles where !destination(for: profile).isEmpty {
            guard !Task.isCancelled, sidebarHistoryKey == historyKey else { return }
            let includeEncrypted = profile.encryptArchive != false && !password.isEmpty
            let request = Request(action: "snapshots", profile: profile, destination: destination(for: profile),
                                  repositoryPassword: includeEncrypted ? password : "", ftpPassword: "", databasePassword: "", snapshot: nil,
                                  restoreDestination: nil, includeEncryptedSnapshots: includeEncrypted)
            let control = JobControl()
            let reply = await withTaskCancellationHandler {
                try? await runEngineAsync(request, control: control) { _ in }
            } onCancel: { control.requestPause() }
            let key = sidebarStorageKey(for: profile)
            if !Task.isCancelled, sidebarHistoryKey == historyKey, snapshots[profile.id] == nil,
               backupJob(for: profile.id) == nil, foregroundJob(for: profile.id)?.action != "deleteSnapshots",
               let reply, let list = reply.snapshots {
                sidebarBackupDates[key] = historySummary(list, complete: reply.snapshotHistoryComplete == true)
            }
        }
    }

    func canStartBackup(for profile: Profile) -> Bool {
        !pendingBackupStarts.contains(profile.id) && canLaunch("backup", profile: profile)
    }

    private var batchCandidates: [Profile] {
        settings.profiles.filter { $0.includesInBackupBatch && canStartBackup(for: $0) }
    }

    fileprivate var isStartingBackupBatch: Bool { !batchWaitingForProgress.isEmpty }
    fileprivate var canStartBackupBatch: Bool { !isStartingBackupBatch && !batchCandidates.isEmpty }

    private var batchWaitingProfiles: [Profile] {
        settings.profiles.filter { $0.includesInBackupBatch && batchWaitingForKeychain.contains($0.id) }
    }

    fileprivate var backupBatchWaitingForKeychainCount: Int { batchWaitingProfiles.count }
    fileprivate var canAuthorizeBackupBatch: Bool { batchWaitingProfiles.contains(where: canStartBackup(for:)) }

    fileprivate func authorizeBackupBatch() {
        for profile in batchWaitingProfiles where canStartBackup(for: profile) {
            queueManualBackup(profile, inBatch: true, allowCredentialInteraction: true)
        }
    }

    fileprivate func hasOverdueBatchProfile(at date: Date) -> Bool {
        settings.profiles.contains { $0.includesInBackupBatch && scheduledBackupIsDue(for: $0, at: date) }
    }

    fileprivate func startBackupBatch() {
        guard !isStartingBackupBatch else { return }
        var incomplete: [String] = []
        for profile in batchCandidates {
            if let issue = backupSetupIssue(for: profile) {
                statuses[profile.id] = issue
                incomplete.append("\(profile.name) · \(issue)")
            } else {
                batchWaitingForProgress.insert(profile.id)
                queueManualBackup(profile, inBatch: true, allowCredentialInteraction: false)
            }
        }
        if !incomplete.isEmpty {
            error = "Diese Profile brauchen noch eine Einrichtung.\n\n" + incomplete.joined(separator: "\n")
        }
    }

    private func backupSetupIssue(for profile: Profile) -> String? {
        if destination(for: profile).isEmpty { return "Sicherungsziel fehlt." }
        if profile.encryptArchive == nil { return "Archivformat fehlt." }
        return nil
    }

    fileprivate func startBackupAfterSetup(_ id: UUID, folder: String, encrypted: Bool, password: String) throws {
        guard let index = settings.profiles.firstIndex(where: { $0.id == id }),
              canStartBackup(for: settings.profiles[index]) else {
            throw AppError(localized("Für dieses Profil oder sein Sicherungsarchiv läuft bereits ein Vorgang."))
        }
        guard !folder.isEmpty else { throw AppError(localized("Sicherungsziel fehlt.")) }

        let current = settings.profiles[index]
        let changesDestination = destination(for: current) != folder
        var updated = settings
        if changesDestination {
            if settings.destination.isEmpty && current.backupDestination == nil {
                guard !hasActiveJobs else {
                    throw AppError(localized("Warte, bis die laufenden Vorgänge beendet sind."))
                }
                updated.destination = folder
            } else {
                updated.profiles[index].backupDestination = folder
                updated.profiles[index].linkedBackupFolder = nil
            }
        }
        updated.profiles[index].encryptArchive = encrypted

        if encrypted, try Credential.lookup(Credential.archiveKey).isEmpty {
            guard !password.isEmpty else {
                throw AppError(localized("Bitte ein Kennwort für die verschlüsselte Sicherung speichern."))
            }
            try Credential.applyTransfer([(Credential.archiveKey, password, "")]) { try writeSettings(updated) }
        } else {
            try writeSettings(updated)
        }

        if updated.destination != settings.destination { snapshots.removeAll() }
        else if changesDestination { clearSnapshots(for: current) }
        installSettings(updated)
        queueManualBackup(updated.profiles[index])
    }

    fileprivate func queueManualBackup(_ profile: Profile, inBatch: Bool = false, allowCredentialInteraction: Bool = true) {
        guard canStartBackup(for: profile) else { return }
        let id = profile.id
        pendingBackupStarts.insert(id)
        Task {
            defer {
                pendingBackupStarts.remove(id)
                if backupJob(for: id) == nil { batchWaitingForProgress.remove(id) }
            }
            if profile.databaseMode != .none && profile.pendingBackupScope == nil && profile.backupContent == nil
                && profile.kindForDisplay != .database {
                if !allowCredentialInteraction, profile.usesEncryption, encryptedHistoryIsLocked(for: profile) {
                    _ = try? Credential.lookup(Credential.archiveKey, allowInteraction: false)
                }
                await loadSnapshotsWhenAvailable(profile, allowInteraction: allowCredentialInteraction, reportErrorInProfile: inBatch)
            }
            guard !Task.isCancelled, let current = settings.profiles.first(where: { $0.id == id }),
                  !inBatch || current.includesInBackupBatch else { return }
            if let issue = backupSetupIssue(for: current) {
                statuses[id] = issue
                if !inBatch { error = issue }
                return
            }
            guard canLaunch("backup", profile: current) else {
                if inBatch { statuses[id] = "Für dieses Profil oder sein Sicherungsarchiv läuft bereits ein Vorgang." }
                return
            }
            launch("backup", profile: current, reportErrorInProfile: inBatch, allowCredentialInteraction: allowCredentialInteraction)
        }
    }

    fileprivate func canLaunch(_ action: String, profile: Profile) -> Bool {
        if action == "backup" && !profile.supportsBackups { return false }
        guard jobs[ProfileJobKey(profileID: profile.id, kind: .init(action: action))] == nil else { return false }
        let archiveOwner = profile.linkedBackupFolder?.owner ?? profile.id
        switch action {
        case "deleteSnapshots":
            let related = Set(settings.profiles.filter {
                destination(for: $0) == destination(for: profile) && ($0.linkedBackupFolder?.owner ?? $0.id) == archiveOwner
            }.map(\.id))
            return !related.contains { pendingBackupStarts.contains($0) || securityActivities[$0] != nil || websitePreviews[$0] != nil }
                && !jobs.contains { related.contains($0.key.profileID) || $0.value.isExclusive }
                && !fileTransfers.contains {
                    related.contains($0.profileID) && $0.snapshot != nil && ($0.state == .waiting || $0.state == .running)
                }
        case "backup", "scanSavedBackup", "compareWordPressCore", "checkBackupSecurity", "quarantineBackupFile", "repairWordPressCore", "exportMigration":
            let owners = Set([profile.id, archiveOwner])
            if action != "backup", securityActivities[profile.id] != nil { return false }
            return foregroundJob(for: profile.id)?.action != "installDirectConnector" && !jobs.contains { key, job in
                job.archiveOwner.map { owners.contains(key.profileID) || owners.contains($0) } ?? false
            }
        case "snapshots", "probe":
            return action != "snapshots" || !jobs.values.contains { $0.action == "deleteSnapshots" && $0.archiveOwner == archiveOwner }
        default:
            if ["installDirectConnector", "verify"].contains(action), backupJob(for: profile.id) != nil { return false }
            return !jobs.values.contains(where: \.isExclusive)
        }
    }

    var workspace: WorkspaceViewSettings {
        get { settings.workspace ?? WorkspaceViewSettings() }
        set { if settings.workspace != newValue { settings.workspace = newValue } }
    }

    func profileView(_ id: UUID) -> ProfileWorkspace { workspace.views[id.uuidString] ?? ProfileWorkspace() }

    func setProfileView(_ value: ProfileWorkspace, for id: UUID) {
        guard settings.profiles.contains(where: { $0.id == id }), profileView(id) != value else { return }
        workspace.views[id.uuidString] = value
    }

    var keepsProfilePane: Bool {
        get { workspace.sharedProfilePane != nil }
        set {
            guard newValue != keepsProfilePane else { return }
            workspace.sharedProfilePane = newValue ? (selectedProfile.map(profilePane(for:)) ?? .profile) : nil
        }
    }

    func profilePane(for profile: Profile) -> ProfilePane {
        let pane = workspace.sharedProfilePane ?? profileView(profile.id).pane ?? (hasFileAccess(profile) ? .files : .profile)
        return pane == .trash && !profile.supportsServerTrash ? .profile : pane
    }

    func setProfilePane(_ pane: ProfilePane, for id: UUID) {
        guard settings.profiles.contains(where: { $0.id == id }) else { return }
        if keepsProfilePane {
            workspace.sharedProfilePane = pane
        } else {
            var view = profileView(id)
            view.pane = pane
            setProfileView(view, for: id)
        }
    }

    func openSnapshotFiles(_ snapshot: Snapshot, for id: UUID) {
        guard snapshot.containsFiles, snapshots[id]?.contains(where: { $0.id == snapshot.id }) == true else { return }
        var view = profileView(id)
        view.showsArchive = true
        view.snapshot = snapshot.id
        view.archivePath = ""
        view.expandedArchive = [""]
        setProfileView(view, for: id)
        setProfilePane(.files, for: id)
    }

    private func didRename(_ action: ManagerFileAction, for id: UUID) {
        guard let source = action.paths.first, let name = action.name else { return }
        let target = action.directory.isEmpty ? name : action.directory + "/" + name
        didMove([MovedBrowserEntry(source: source, target: target)], action: action, for: id)
    }

    private func didMove(_ entries: [MovedBrowserEntry], action: ManagerFileAction, for id: UUID) {
        guard !entries.isEmpty, let side = ManagerSide(rawValue: action.side) else { return }
        if side == .remote, let index = settings.profiles.firstIndex(where: { $0.id == id }),
           let snapshot = snapshots[id]?.first(where: \.containsFiles) {
            let profile = settings.profiles[index]
            var history = profile.backupPathHistory.flatMap {
                $0.snapshotID == snapshot.id && $0.address == profile.editAddress ? $0 : nil
            } ?? BackupPathHistory(snapshotID: snapshot.id, address: profile.editAddress, moves: [])
            history.moves.append(contentsOf: entries.filter { Data($0.source.utf8) != Data($0.target.utf8) })
            settings.profiles[index].backupPathHistory = history
        }
        var workspace = self.workspace
        let changes = entries.map { entry -> BrowserRename in
            var displayedTarget: String? = entry.target
            if side == .local {
                let root = URL(fileURLWithPath: action.localRoot, isDirectory: true).standardizedFileURL.resolvingSymlinksInPath()
                let targetRoot = action.localTargetRoot.map {
                    URL(fileURLWithPath: $0, isDirectory: true).standardizedFileURL.resolvingSymlinksInPath()
                } ?? root
                let target = targetRoot.appending(path: entry.target)
                workspace.renameFavorites(on: side, profile: id, from: root.appending(path: entry.source).path, to: target.path)
                let parts = target.pathComponents
                displayedTarget = parts.starts(with: root.pathComponents)
                    ? parts.dropFirst(root.pathComponents.count).joined(separator: "/") : nil
            } else if side == .remote {
                workspace.renameFavorites(on: side, profile: id, from: entry.source, to: entry.target)
                for index in remoteEdits.indices where remoteEdits[index].profileID == id {
                    let path = remoteEdits[index].path
                    let updated = renamedPath(path, from: entry.source, to: entry.target)
                    if path != updated { remoteEdits[index].path = updated }
                }
            }
            return BrowserRename(profileID: id, side: side, localRoot: action.localRoot,
                                 source: entry.source, target: displayedTarget)
        }
        self.workspace = workspace
        completedRenames = changes
    }

    private func localPathChanged(_ changes: [LocalFileChange], trash: Bool, sendingToTrash: Bool, for id: UUID) {
        let rootPath = workspace.macRoot
        let root = URL(fileURLWithPath: rootPath, isDirectory: true).standardizedFileURL.resolvingSymlinksInPath()
        func relative(_ path: String) -> String? {
            let parts = URL(fileURLWithPath: path).pathComponents
            return parts.starts(with: root.pathComponents)
                ? parts.dropFirst(root.pathComponents.count).joined(separator: "/") : nil
        }
        if !trash {
            var workspace = self.workspace
            for change in changes {
                workspace.renameFavorites(on: .local, profile: id, from: change.source, to: change.target)
            }
            self.workspace = workspace
        }
        completedRenames = changes.compactMap { change in
            guard let source = relative(change.source) else { return nil }
            return BrowserRename(profileID: id, side: .local, localRoot: rootPath,
                                 source: source, target: sendingToTrash ? nil : relative(change.target))
        }
    }

    fileprivate func replayLocalHistory(undo: Bool) {
        guard let entry = (undo ? localUndo : localRedo).last,
              let profile = selectedProfile ?? settings.profiles.first,
              canLaunch("manageFiles", profile: profile) else { return }
        let action = ManagerFileAction(command: "replayLocal", side: "local", directory: "", localRoot: workspace.macRoot,
                                       historyChanges: entry.changes)
        launch("manageFiles", profile: profile, fileAction: action, historyUndo: undo)
    }

    fileprivate func replayFileHistory(undo: Bool) {
        let now = Int64(Date().timeIntervalSince1970)
        for index in serverUndo.indices {
            serverUndo[index].receipts.removeAll { ($0.expires ?? .max) <= now }
        }
        serverUndo.removeAll { $0.receipts.isEmpty }
        let local = (undo ? localUndo : localRedo).last
        guard let profile = selectedProfile,
              let entry = (undo ? serverUndo : serverRedo).last(where: { $0.profileID == profile.id }),
              entry.date >= (local?.date ?? .distantPast) else {
            replayLocalHistory(undo: undo)
            return
        }
        let action = ManagerFileAction(command: undo ? "serverTrashRestore" : "serverTrashRedo", side: "remote",
                                       directory: entry.directory, localRoot: "", paths: entry.receipts.map(\.path),
                                       trashReceipts: undo ? entry.receipts.map(\.id) : nil,
                                       trashIdentities: undo ? nil : entry.receipts.map(\.identity))
        guard action.trashAddress(on: profile) == entry.address else {
            error = localized("Zum Rückgängigmachen den ursprünglichen Serverzugang auswählen.")
            return
        }
        launch("manageFiles", profile: profile, fileAction: action, historyUndo: undo)
    }

    private func updateServerTrashHistory(_ receipts: [ServerTrashReceipt], action: ManagerFileAction,
                                          undo: Bool?, profile: Profile) {
        let entry = ServerTrashHistoryEntry(profileID: profile.id, address: action.trashAddress(on: profile),
                                            directory: action.directory, receipts: receipts)
        if let undo {
            var from = undo ? serverUndo : serverRedo
            var to = undo ? serverRedo : serverUndo
            guard !receipts.isEmpty, let index = from.lastIndex(where: { $0.profileID == profile.id }) else { return }
            let paths = Set(receipts.map { Data($0.path.utf8) })
            from[index].receipts.removeAll { paths.contains(Data($0.path.utf8)) }
            if from[index].receipts.isEmpty { from.remove(at: index) }
            to.append(entry)
            serverUndo = Array((undo ? from : to).suffix(10))
            serverRedo = Array((undo ? to : from).suffix(10))
        } else {
            serverRedo.removeAll()
            localRedo.removeAll()
            if !receipts.isEmpty { serverUndo = Array((serverUndo + [entry]).suffix(10)) }
        }
    }

    private func removeServerTrashHistory(_ ids: [String]) {
        let removed = Set(ids)
        for index in serverUndo.indices {
            serverUndo[index].receipts.removeAll { removed.contains($0.id) }
        }
        serverUndo.removeAll { $0.receipts.isEmpty }
    }

    private func updateLocalHistory(_ changes: [LocalFileChange], action: ManagerFileAction, undo: Bool?, profileID: UUID) {
        guard !changes.isEmpty else { return }
        if let undo {
            var from = undo ? localUndo : localRedo
            var to = undo ? localRedo : localUndo
            guard var entry = from.popLast() else { return }
            let reversed = Set(changes.map { Data($0.target.utf8) })
            entry.changes.removeAll { reversed.contains(Data($0.source.utf8)) }
            if !entry.changes.isEmpty { from.append(entry) }
            to.append(LocalFileHistoryEntry(trash: entry.trash, changes: changes))
            localUndo = Array((undo ? from : to).suffix(10))
            localRedo = Array((undo ? to : from).suffix(10))
            localPathChanged(changes, trash: entry.trash, sendingToTrash: entry.trash && !undo, for: profileID)
        } else {
            let trash = action.command == "trash"
            localUndo = Array((localUndo + [LocalFileHistoryEntry(trash: trash, changes: changes)]).suffix(10))
            localRedo.removeAll()
            serverRedo.removeAll()
            if trash { localPathChanged(changes, trash: true, sendingToTrash: true, for: profileID) }
        }
    }

    func hasFileAccess(_ profile: Profile) -> Bool {
        let root = profile.root.trimmingCharacters(in: .whitespacesAndNewlines)
        if profile.usesDirectConnector {
            return profile.directConnectorIdentity != nil && !(profile.directConnectorURL ?? "").isEmpty
                && Credential.hasEntry("direct-\(profile.id)")
        }
        switch profile.fileTransport {
        case .ssh: return root.hasPrefix("/") && root != "/" && !profile.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .sftp: return root.hasPrefix("/") && !profile.host.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .ftps: return root.hasPrefix("/") && !profile.host.isEmpty && !profile.user.isEmpty
                && Credential.hasEntry("ftp-\(profile.id)")
        case .webdav, .s3: return URLComponents(string: profile.host)?.scheme == "https" && !profile.user.isEmpty
                && profile.cloudCredentialKey.map(Credential.hasEntry) == true
        case .local: return root.hasPrefix("/") && FileManager.default.fileExists(atPath: root)
        case .https: return false
        }
    }

    func addProfile() {
        let profile = Profile(name: "Neue Website")
        settings.profiles.append(profile)
        selection = profile.id
        if keepsProfilePane { setProfilePane(.profile, for: profile.id) }
    }

    func duplicateProfile(_ id: UUID) {
        guard let index = settings.profiles.firstIndex(where: { $0.id == id }) else { return }
        let profile = settings.profiles[index]
        let existingNames = Set(settings.profiles.map { $0.name.lowercased() })
        var name = localized("{0} (Kopie)", profile.name)
        var number = 2
        while existingNames.contains(name.lowercased()) {
            name = localized("{0} (Kopie {1})", profile.name, number)
            number += 1
        }
        let copy = profile.duplicate(named: name)
        var updated = settings
        updated.profiles.insert(copy, at: index + 1)
        var view = workspace
        view.selectedProfile = copy.id
        view.views[copy.id.uuidString] = ProfileWorkspace(pane: .profile)
        if keepsProfilePane { view.sharedProfilePane = .profile }
        updated.workspace = view
        do {
            try Credential.copyHostingCredentials(from: id, to: copy.id) { try writeSettings(updated) }
            installSettings(updated)
        } catch { self.error = error.localizedDescription }
    }

    func moveProfile(_ id: UUID, relativeTo targetID: UUID, edge: ProfileInsertionEdge) {
        guard id != targetID, let source = settings.profiles.firstIndex(where: { $0.id == id }),
              let target = settings.profiles.firstIndex(where: { $0.id == targetID }) else { return }
        let insertion = target + (edge == .after ? 1 : 0) - (source < target ? 1 : 0)
        let group = settings.profiles[target].group
        guard source != insertion || settings.profiles[source].group != group else { return }
        var updated = settings
        var profile = updated.profiles.remove(at: source)
        profile.group = group
        updated.profiles.insert(profile, at: insertion)
        do {
            try writeSettings(updated)
            installingSettings = true
            settings = updated
            installingSettings = false
        } catch { self.error = error.localizedDescription }
    }

    var profileGroups: [String] {
        var remaining = Set(settings.profiles.map(\.group))
        let ordered = (workspace.profileGroupOrder ?? []).filter { remaining.remove($0) != nil }
        return ordered + remaining.sorted()
    }

    func moveProfileGroup(containing id: UUID, relativeTo group: String, edge: ProfileInsertionEdge) {
        guard let sourceGroup = settings.profiles.first(where: { $0.id == id })?.group,
              sourceGroup != group else { return }
        var groups = profileGroups
        guard let source = groups.firstIndex(of: sourceGroup), let target = groups.firstIndex(of: group) else { return }
        let insertion = target + (edge == .after ? 1 : 0) - (source < target ? 1 : 0)
        guard source != insertion else { return }
        groups.remove(at: source)
        groups.insert(sourceGroup, at: insertion)

        var updated = settings
        var view = workspace
        view.profileGroupOrder = groups
        updated.workspace = view
        do {
            try writeSettings(updated)
            installSettings(updated)
        } catch { self.error = error.localizedDescription }
    }

    func confirmDelete(_ profile: Profile) {
        guard job(for: profile.id) == nil, websitePreviews[profile.id] == nil else { return }
        let target = destination(for: profile)
        let folders = Set(backupFolders(at: target, for: profile.id)
            + (profile.linkedBackupFolder.map { backupFolders(at: target, for: $0.owner) } ?? [])).sorted()
        let backupLocation = folders.isEmpty ? (target.isEmpty ? localized("am bisherigen Sicherungsziel") : localized("unter „{0}“", target))
            : folders.map { localized("in „{0}“", $0) }.joined(separator: localized(" und "))
        let dialog = NSAlert()
        dialog.alertStyle = .warning
        dialog.messageText = localized("Profil „{0}“ löschen?", profile.name)
        dialog.informativeText = localized("Die Backups {0} bleiben erhalten. Wenn du sie entfernen möchtest, musst du sie dort manuell löschen.\n\nDie von DIRSCHL Backup im Schlüsselbund gespeicherten Zugangsdaten dieses Profils gehen verloren.", backupLocation)
            + "\n\n" + localized("Die verschlüsselten Profilnotizen werden ebenfalls entfernt.")
        let remove = dialog.addButton(withTitle: localized("Profil löschen"))
        remove.hasDestructiveAction = true
        remove.keyEquivalent = ""
        dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
        guard dialog.runModal() == .alertFirstButtonReturn, job(for: profile.id) == nil,
              websitePreviews[profile.id] == nil else { return }

        var updated = settings
        updated.profiles.removeAll { $0.id == profile.id }
        updated.workspace?.views[profile.id.uuidString] = nil
        if selection == profile.id { updated.workspace?.selectedProfile = updated.profiles.first?.id }
        do {
            try Credential.removeProfile(profile.id) { try writeSettings(updated) }
            installSettings(updated)
            snapshots.removeValue(forKey: profile.id)
            remoteEdits.removeAll { $0.profileID == profile.id }
            statuses.removeValue(forKey: profile.id)
            estimates.removeValue(forKey: profile.id)
            dbStatuses.removeValue(forKey: profile.id)
            retryAfter.removeValue(forKey: profile.id)
        } catch { self.error = error.localizedDescription }
    }

    private func backupFolders(at destination: String, for id: UUID) -> [String] {
        guard !destination.isEmpty else { return [] }
        let root = URL(fileURLWithPath: destination, isDirectory: true)
        let files = FileManager.default
        let children = (try? files.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)) ?? []
        let owned = children.filter { backupFolderOwner($0) == id }
        let legacy = root.appendingPathComponent("DIRSCHL Backup").appendingPathComponent(id.uuidString.lowercased())
        return (owned + (files.fileExists(atPath: legacy.path) ? [legacy] : [])).map(\.path).sorted()
    }

    private func backupFolderOwner(_ folder: URL) -> UUID? {
        let marker = folder.appendingPathComponent(".dirschl-backup-profile.json")
        guard let values = try? folder.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey]),
              values.isDirectory == true, values.isSymbolicLink != true,
              let markerValues = try? marker.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
              markerValues.isRegularFile == true, markerValues.isSymbolicLink != true,
              let data = try? Data(contentsOf: marker),
              let ownership = try? JSONSerialization.jsonObject(with: data) as? [String: String] else { return nil }
        return ownership["id"].flatMap(UUID.init(uuidString:))
    }

    func canLinkBackupFolder(for id: UUID) -> Bool {
        backupJob(for: id) == nil && foregroundJob(for: id) == nil
    }

    func chooseLinkedBackupFolder(for profile: Profile) {
        guard canLinkBackupFolder(for: profile.id) else {
            error = "Warte, bis die laufenden Vorgänge für „\(profile.name)“ beendet sind."
            return
        }
        let dialog = NSOpenPanel()
        dialog.title = localized("Vorhandenen Sicherungsordner für {0} auswählen", profile.name)
        dialog.prompt = localized("Zuordnen")
        dialog.canChooseDirectories = true
        dialog.canChooseFiles = false
        let target = destination(for: profile)
        if !target.isEmpty { dialog.directoryURL = URL(fileURLWithPath: target, isDirectory: true) }
        guard dialog.runModal() == .OK, let folder = dialog.url else { return }
        do { try linkBackupFolder(folder, to: profile.id) }
        catch { self.error = error.localizedDescription }
    }

    func linkBackupFolder(_ folder: URL, to id: UUID) throws {
        guard let index = settings.profiles.firstIndex(where: { $0.id == id }) else {
            throw AppError("Das Profil ist nicht mehr verfügbar.")
        }
        let profile = settings.profiles[index]
        guard canLinkBackupFolder(for: id) else {
            throw AppError("Warte, bis die laufenden Vorgänge für „\(profile.name)“ beendet sind.")
        }
        guard let owner = backupFolderOwner(folder) else {
            throw AppError("Wähle einen von DIRSCHL Backup erstellten Sicherungsordner.")
        }
        guard !settings.profiles.contains(where: {
            $0.id != id && ($0.id == owner || $0.linkedBackupFolder?.owner == owner)
        }) else {
            throw AppError("Dieser Sicherungsordner gehört bereits zu einem anderen Profil.")
        }
        let folder = folder.standardizedFileURL
        var updated = settings
        updated.profiles[index].backupDestination = folder.deletingLastPathComponent().path
        updated.profiles[index].linkedBackupFolder = LinkedBackupFolder(owner: owner, name: folder.lastPathComponent)
        if updated.profiles[index].linkedBackupFolder != settings.profiles[index].linkedBackupFolder
            || updated.profiles[index].backupDestination != settings.profiles[index].backupDestination {
            updated.profiles[index].pausedBackup = false
        }
        try writeSettings(updated)
        installSettings(updated)
        snapshots.removeValue(forKey: id)
        retryAfter.removeValue(forKey: id)
        statuses[id] = "Sicherungsordner „\(folder.lastPathComponent)“ zugeordnet."
    }

    func importProfiles(fileZilla: Bool) {
        let dialog = NSOpenPanel()
        dialog.title = fileZilla ? localized("FileZilla-Site-Manager-Export auswählen") : localized("DIRSCHL Backup-Profile auswählen")
        dialog.allowedContentTypes = [fileZilla ? .xml : .json]
        guard dialog.runModal() == .OK, let url = dialog.url else { return }
        do {
            let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            guard size <= 5_000_000 else { throw AppError("Die Profildatei ist größer als 5 MB.") }
            let data = try Data(contentsOf: url)
            let incoming: [Profile]
            if fileZilla {
                let reader = FileZillaReader()
                let parser = XMLParser(data: data)
                parser.shouldResolveExternalEntities = false
                parser.externalEntityResolvingPolicy = .never
                parser.delegate = reader
                guard parser.parse() else { throw AppError("Die Datei konnte nicht als FileZilla-Export gelesen werden.") }
                incoming = reader.profiles
            } else {
                incoming = try JSONDecoder().decode([Profile].self, from: data)
            }
            var imported: [Profile] = []
            for var profile in incoming {
                let present = (settings.profiles + imported).contains {
                    if $0.id == profile.id { return true }
                    if $0.fileTransport == .https || profile.fileTransport == .https {
                        return $0.fileTransport == profile.fileTransport && $0.directConnectorURL == profile.directConnectorURL && $0.name == profile.name
                    }
                    return $0.host == profile.host && $0.root == profile.root && $0.name == profile.name
                }
                if present { continue }
                profile.migrateScope()
                profile.nextRun = nil
                if profile.automaticBackupEnabled == true {
                    profile.automaticBackupEnabled = false
                    profile.excludeFromAutomaticBackups = true
                }
                imported.append(profile)
            }
            guard let first = imported.first else { throw AppError("Keine neuen kompatiblen Profile gefunden.") }
            settings.profiles.append(contentsOf: imported)
            selection = first.id
        } catch { self.error = error.localizedDescription }
    }

    func exportProfiles() {
        let dialog = NSSavePanel()
        dialog.allowedContentTypes = [.json]
        dialog.nameFieldStringValue = "DIRSCHL-Backup-Profile.json"
        guard dialog.runModal() == .OK, let url = dialog.url else { return }
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            try encoder.encode(settings.profiles).write(to: url, options: .atomic)
        } catch { self.error = error.localizedDescription }
    }

    func applyAccessTransfer(_ plan: TransferImport, selected: Set<TransferItem>, keys vault: KeysVault) throws -> Int {
        guard !hasActiveJobs else { throw AppError(localized("Warte, bis die laufenden Vorgänge beendet sind.")) }
        let rows = plan.rows.filter { selected.contains($0.id) && $0.status != .unavailable }
        var updated = settings
        let original = settings
        let credentials = Dictionary(grouping: rows.compactMap { row -> (UUID, TransferCredential, TransferRow)? in
            guard case .credential(let id, let kind) = row.id else { return nil }
            return (id, kind, row)
        }, by: { $0.0 })
        let importedByID = Dictionary(uniqueKeysWithValues: plan.payload.profiles.map { ($0.id, $0) })
        var writes: [(account: String, value: String, previous: String)] = []
        var targetAccounts = Set<String>()
        var newProfiles: [Profile] = []
        for item in plan.payload.profiles {
            guard let targetID = plan.targets[item.id],
                  selected.contains(.profile(item.id)) || credentials[item.id] != nil else { continue }
            let current = updated.profiles.first { $0.id == targetID }
            let wasNew = plan.rows.first { $0.id == .profile(item.id) }?.status == .available
            if wasNew {
                guard current == nil else { throw AppError(localized("Die vorhandenen Daten haben sich geändert. Öffne die Importvorschau erneut.")) }
                let profile = item.profile.forAccessTransfer
                updated.profiles.append(profile)
                newProfiles.append(profile)
            } else {
                guard let current, (credentials[item.id] ?? []).allSatisfy({
                    current.matchesTransferCredential($0.1, from: item.profile)
                }) else {
                    throw AppError(localized("Die vorhandenen Daten haben sich geändert. Öffne die Importvorschau erneut."))
                }
            }
        }
        var keyWrites: [(VaultEntry, VaultEntry?)] = []
        for row in rows {
            let value: String?
            switch row.id {
            case .profile: continue
            case .key(let id):
                if var entry = plan.payload.keys.entry(id) {
                    if let original = row.originalKey { entry.id = original.id }
                    keyWrites.append((entry, row.originalKey))
                }
                continue
            case .archivePassword: value = plan.payload.archivePassword
            case .credential(let id, let kind): value = importedByID[id]?.credentials[kind]
            }
            if let value, let account = row.targetAccount, let previous = row.originalSecret {
                guard targetAccounts.insert(account).inserted else {
                    throw AppError(localized("Mehrere ausgewählte Werte gehören zum selben Zugang."))
                }
                writes.append((account, value, previous))
            }
        }
        try Credential.applyTransfer(writes) {
            if !newProfiles.isEmpty { try writeSettings(updated) }
            do {
                if !keyWrites.isEmpty { try vault.applyTransfer(keyWrites) }
            } catch {
                if !newProfiles.isEmpty {
                    do { try writeSettings(original) }
                    catch { throw AppError(localized("Der Import wurde abgebrochen. Einige Werte konnten nicht wiederhergestellt werden.")) }
                }
                throw error
            }
        }
        if !newProfiles.isEmpty { installSettings(updated) }
        if !writes.isEmpty || !newProfiles.isEmpty { workspaceRevision = UUID() }
        return newProfiles.count + writes.count + keyWrites.count
    }

    func saveWorkspace() {
        do {
            try writeSettings(settings)
            message = "Arbeitsumgebung gespeichert."
        } catch { self.error = error.localizedDescription }
    }

    func exportWorkspace() {
        let dialog = NSSavePanel()
        dialog.allowedContentTypes = [.json]
        dialog.nameFieldStringValue = "DIRSCHL-Backup-Arbeitsumgebung.json"
        guard dialog.runModal() == .OK, let url = dialog.url else { return }
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            try encoder.encode(SavedWorkspace(settings: settings)).write(to: url, options: .atomic)
        } catch { self.error = error.localizedDescription }
    }

    func importWorkspace() {
        guard !hasActiveJobs else { return }
        let dialog = NSOpenPanel()
        dialog.title = localized("Arbeitsumgebung zum Importieren auswählen")
        dialog.allowedContentTypes = [.json]
        guard dialog.runModal() == .OK, let url = dialog.url, !hasActiveJobs else { return }
        do {
            let size = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            guard size <= 10_000_000 else { throw AppError("Die Arbeitsumgebung ist größer als 10 MB.") }
            let saved = try JSONDecoder().decode(SavedWorkspace.self, from: Data(contentsOf: url))
            let updated = try saved.restored(over: settings)
            try writeSettings(updated)
            snapshots.removeAll()
            installSettings(updated)
            workspaceRevision = UUID()
            message = "Arbeitsumgebung importiert."
        } catch { self.error = error.localizedDescription }
    }

    func saveCredential(_ value: String, key: String) {
        guard !value.isEmpty else { return }
        do {
            try Credential.save(value, to: key)
            message = "Im macOS-Schlüsselbund gespeichert."
        } catch { self.error = error.localizedDescription }
    }

    func chooseFolder(title: String, directory: URL? = nil) -> String? {
        let dialog = NSOpenPanel()
        dialog.title = title
        if let directory { dialog.directoryURL = directory }
        dialog.canChooseDirectories = true
        dialog.canChooseFiles = false
        dialog.canCreateDirectories = true
        return dialog.runModal() == .OK ? dialog.url?.path : nil
    }

    func chooseSQL() -> String? {
        let dialog = NSOpenPanel()
        dialog.title = localized("SQL-Export auswählen")
        dialog.allowedContentTypes = [UTType(filenameExtension: "sql"), UTType(filenameExtension: "gz")].compactMap { $0 }
        return dialog.runModal() == .OK ? dialog.url?.path : nil
    }

    func changeDestination() {
        guard !hasActiveJobs else { return }
        if let folder = chooseFolder(title: localized("Sicherungsziel auswählen")), !hasActiveJobs {
            settings.destination = folder
            snapshots.removeAll()
        }
    }

    func destination(for profile: Profile) -> String {
        profile.backupDestination ?? settings.destination
    }

    func clearSnapshots(for profile: Profile) {
        snapshots.removeValue(forKey: profile.id)
    }

    fileprivate func openLatestWebsitePreview(for profile: Profile, reload: Bool = false) {
        guard profile.kindForDisplay.supportsLocalPreview else { return }
        let id = profile.id
        if !reload, let preview = websitePreviews[id] {
            if let url = preview.url, !preview.stopping { NSWorkspace.shared.open(url) }
            return
        }
        guard websitePreviewLoads[id] == nil else { return }
        let storageKey = sidebarStorageKey(for: profile)
        func currentProfile() -> Profile? {
            settings.profiles.first { $0.id == id && sidebarStorageKey(for: $0) == storageKey }
        }
        websitePreviewLoads[id] = Task {
            defer { websitePreviewLoads[id] = nil }
            do {
                if reload {
                    let (snapshots, includesEncrypted) = try await refreshedPreviewSnapshots(for: profile)
                    guard let current = currentProfile() else { return }
                    setSnapshotList(snapshots, for: current, complete: true, includesEncrypted: includesEncrypted)
                } else {
                    await loadSnapshotsWhenAvailable(profile, allowInteraction: true)
                }
                try Task.checkCancellation()
                guard let current = currentProfile() else { return }
                guard let snapshot = snapshots[id]?.first(where: current.canPreview) else {
                    throw AppError(localized("Für dieses Profil ist kein geeigneter Sicherungsstand für die lokale Vorschau verfügbar."))
                }
                guard canOpenWebsitePreview(snapshot, for: current) else {
                    throw AppError(localized("Dieser Sicherungsstand ist für die lokale Vorschau momentan nicht verfügbar."))
                }
                if reload, let preview = websitePreviews[id] {
                    stopRunningWebsitePreview(for: id)
                    await preview.task?.value
                }
                try Task.checkCancellation()
                if let current = currentProfile() { openWebsitePreview(snapshot, for: current) }
            } catch is CancellationError {
                return
            } catch {
                if !Task.isCancelled { self.error = error.localizedDescription }
            }
        }
    }

    private func refreshedPreviewSnapshots(for profile: Profile) async throws -> ([Snapshot], Bool) {
        guard canLaunch("snapshots", profile: profile) else { throw AppError("Es läuft bereits eine Dateiaktion.") }
        func list(password: String) async throws -> Reply {
            try await readBrowserReply(Request(action: "snapshots", profile: profile, destination: destination(for: profile),
                                               repositoryPassword: password, ftpPassword: "", databasePassword: "",
                                               snapshot: nil, restoreDestination: nil, includeEncryptedSnapshots: !password.isEmpty))
        }
        var password = Credential.cachedValue(Credential.archiveKey) ?? ""
        var reply = try await list(password: password)
        if password.isEmpty, reply.snapshotHistoryComplete == false {
            password = try Credential.lookup(Credential.archiveKey)
            guard !password.isEmpty else { throw AppError(localized("Bitte ein Kennwort für die verschlüsselte Sicherung speichern.")) }
            reply = try await list(password: password)
        }
        guard reply.snapshotHistoryComplete == true, let snapshots = reply.snapshots else {
            throw AppError(reply.message ?? localized("Ziel nicht verfügbar"))
        }
        return (snapshots, !password.isEmpty)
    }

    private func canOpenWebsitePreview(_ snapshot: Snapshot, for profile: Profile) -> Bool {
        profile.canPreview(snapshot)
            && !jobs.values.contains { $0.action == "deleteSnapshots" && $0.archiveOwner == (profile.linkedBackupFolder?.owner ?? profile.id) }
            && malwareReport(for: profile, snapshot: snapshot)?.hasFindings != true
            && wordpressCoreReport(for: profile, snapshot: snapshot)?.hasSuspiciousPHP != true
    }

    fileprivate func openWebsitePreview(_ snapshot: Snapshot, for profile: Profile) {
        guard canOpenWebsitePreview(snapshot, for: profile) else {
            error = localized("Dieser Sicherungsstand ist für die lokale Vorschau momentan nicht verfügbar.")
            return
        }
        let id = profile.id
        if let preview = websitePreviews[id] {
            if preview.snapshot == snapshot.id, !preview.stopping, let url = preview.url {
                NSWorkspace.shared.open(url)
            }
            return
        }
        do {
            let password = snapshot.folder == nil ? try Credential.lookup(Credential.archiveKey) : ""
            var previewProfile = profile
            if profile.kindForDisplay == .application { previewProfile.databaseMode = .none }
            let request = Request(action: "previewWebsite", profile: previewProfile, destination: destination(for: profile),
                                  repositoryPassword: password, ftpPassword: "", databasePassword: "",
                                  snapshot: snapshot.id, restoreDestination: nil,
                                  activeBackupTargets: jobs.values.compactMap(\.backupTarget),
                                  possibleBackgroundTargets: ScheduledBackupService.isEnabled
                                    ? settings.profiles.map { BackupTarget(profile: $0, destination: destination(for: $0)) } : nil)
            let preview = LocalPreview(snapshot: snapshot.id)
            websitePreviews[id] = preview
            websitePreviews[id]?.task = Task { [self] in
                defer { if websitePreviews[id]?.control === preview.control { websitePreviews[id] = nil } }
                do {
                    _ = try await runEngineAsync(request, control: preview.control) { [weak self] reply in
                        Task { @MainActor [weak self] in
                            guard let self, let url = reply.previewURL, url.scheme == "http", url.host == "127.0.0.1",
                                  websitePreviews[id]?.control === preview.control,
                                  websitePreviews[id]?.stopping == false else { return }
                            websitePreviews[id]?.url = url
                            websitePreviews[id]?.folder = reply.folder.map { URL(fileURLWithPath: $0) }
                            NSWorkspace.shared.open(url)
                        }
                    } report: { [weak self] progress in
                        Task { @MainActor [weak self] in
                            guard let self, websitePreviews[id]?.control === preview.control else { return }
                            websitePreviews[id]?.progress = progress
                        }
                    }
                } catch {
                    if !preview.control.isPaused { self.error = error.localizedDescription }
                }
            }
        } catch { self.error = error.localizedDescription }
    }

    fileprivate func stopWebsitePreview(for id: UUID) {
        websitePreviewLoads[id]?.cancel()
        stopRunningWebsitePreview(for: id)
    }

    private func stopRunningWebsitePreview(for id: UUID) {
        guard websitePreviews[id]?.stopping == false else { return }
        websitePreviews[id]?.stopping = true
        websitePreviews[id]?.control.requestPause()
    }

    func backupScope(for profile: Profile) -> BackupScope {
        profile.nextBackupScope(in: snapshots[profile.id] ?? [])
    }

    fileprivate func nextScheduledBackup(for profile: Profile, defaultDays: Int, backgroundEnabled: Bool) -> Date? {
        profile.scheduledBackupDate(lastSuccess: scheduledResult(for: profile)?.lastSuccess,
                                    defaultDays: defaultDays, legacyServiceEnabled: backgroundEnabled)
    }

    fileprivate func scheduledBackupIsDue(for profile: Profile, at date: Date) -> Bool {
        nextScheduledBackup(for: profile, defaultDays: ScheduledBackupService.savedInterval,
                            backgroundEnabled: ScheduledBackupService.isEnabled).map { $0 <= date } ?? false
    }

    func loadSnapshotsWhenAvailable(_ profile: Profile, allowInteraction: Bool = false, reportErrorInProfile: Bool = false) async {
        func needsHistory() -> Bool {
            snapshots[profile.id] == nil || (profile.encryptArchive != false && encryptedHistoryIsLocked(for: profile)
                && (allowInteraction || Credential.cachedValue(Credential.archiveKey) != nil))
        }
        while needsHistory() && !canLaunch("snapshots", profile: profile) {
            do { try await Task.sleep(for: .milliseconds(200)) }
            catch { return }
        }
        guard !Task.isCancelled, needsHistory(),
              settings.profiles.contains(where: { sidebarStorageKey(for: $0) == sidebarStorageKey(for: profile) }) else { return }
        let includeEncrypted = profile.encryptArchive != false && (allowInteraction
            || (try? Credential.lookup(Credential.archiveKey, allowInteraction: false))?.isEmpty == false)
        launch("snapshots", profile: profile, includeEncryptedSnapshots: includeEncrypted,
               reportErrorInProfile: reportErrorInProfile, allowCredentialInteraction: allowInteraction)
        let key = ProfileJobKey(profileID: profile.id, kind: .history)
        guard let job = jobs[key]?.id else { return }
        while jobs[key]?.id == job {
            do { try await Task.sleep(for: .milliseconds(200)) }
            catch { return }
        }
    }

    func loadDueBackups() {
        let now = Date()
        let interval = ScheduledBackupService.savedInterval
        let serviceEnabled = ScheduledBackupService.isEnabled
        func dueProfiles() -> [Profile] {
            settings.profiles.filter { profile in
                canStartBackup(for: profile) && (retryAfter[profile.id] ?? .distantPast) <= now
                && ScheduledBackupService.isDue(profile, destination: destination(for: profile), result: scheduledResult(for: profile),
                                                interval: interval, now: now, legacyServiceEnabled: serviceEnabled)
            }
        }
        let candidates = dueProfiles()
        guard !candidates.isEmpty else { return }
        do {
            if scheduledBackupLock == nil {
                guard let descriptor = try ScheduledBackupService.acquireLock(for: settingsURL) else { return }
                scheduledBackupLock = descriptor
                refreshScheduledResults()
            }
            defer { releaseScheduledBackupLockIfIdle() }
            for profile in dueProfiles() where canStartBackup(for: profile) {
                launch("backup", profile: profile, automatic: true, reportErrorInProfile: true)
            }
        } catch {
            for profile in candidates {
                retryAfter[profile.id] = now.addingTimeInterval(3600)
                statuses[profile.id] = error.localizedDescription
            }
        }
    }

    private func releaseScheduledBackupLockIfIdle() {
        guard let descriptor = scheduledBackupLock, !jobs.values.contains(where: \.isScheduledBackup) else { return }
        close(descriptor)
        scheduledBackupLock = nil
    }

    func folders(in profile: Profile, directory: String) async throws -> [BackupFolder] {
        let direct = profile.usesDirectConnector
        let password = profile.fileTransport == .ftps && !direct ? try Credential.lookup("ftp-\(profile.id)") : ""
        let connectorKey = direct ? try Credential.directConnectorKey(for: profile.id) : nil
        let request = Request(action: "folders", profile: profile, destination: "", repositoryPassword: "",
                              ftpPassword: password, databasePassword: "", snapshot: nil,
                              restoreDestination: nil, directory: directory, directConnectorKey: connectorKey,
                              cloudSecret: try profile.cloudCredentialKey.map { try Credential.lookup($0) },
                              sftpPassword: try profile.sftpCredentialKey.map { try Credential.lookup($0) })
        let reply = try await runEngineAsync(request, control: JobControl()) { _ in }
        return reply.folders ?? []
    }

    func browserEntries(in profile: Profile, snapshot: Snapshot?, directory: String, comparing: Bool = false,
                        recursiveComparison: Bool = false, allowInteraction: Bool = true) async throws -> [BrowserEntry] {
        let archive = snapshot == nil || snapshot?.folder != nil ? "" : try Credential.lookup(Credential.archiveKey, allowInteraction: allowInteraction)
        let usesConnector = snapshot == nil && (profile.fileTransport == .https
            || (profile.fileTransport == .ftps && profile.directConnectorIdentity != nil))
        let connector = usesConnector ? try Credential.directConnectorKey(for: profile.id, allowInteraction: allowInteraction) : nil
        let action = comparing ? (recursiveComparison ? "compareArchiveTree" : "compareArchiveFolder")
            : snapshot == nil ? "browseServer" : "browseArchive"
        let request = Request(action: action, profile: profile,
                              destination: destination(for: profile), repositoryPassword: archive,
                              ftpPassword: "", databasePassword: "", snapshot: snapshot?.id,
                              restoreDestination: nil, directory: directory, directConnectorKey: connector,
                              cloudSecret: snapshot == nil ? try profile.cloudCredentialKey.map {
                                  try Credential.lookup($0, allowInteraction: allowInteraction)
                              } : nil,
                              sftpPassword: action == "browseServer" ? try profile.sftpCredentialKey.map {
                                  try Credential.lookup($0, allowInteraction: allowInteraction)
                              } : nil)
        return try await readEntries(request)
    }

    func managerEntries(in profile: Profile, action: ManagerFileAction, allowInteraction: Bool = true) async throws -> [BrowserEntry] {
        try await readEntries(managerRequest(for: profile, action: action, allowInteraction: allowInteraction))
    }

    func serverTrashPlan(in profile: Profile, action: ManagerFileAction) async throws -> ServerTrashPlan {
        guard let plan = try await readBrowserReply(managerRequest(for: profile, action: action)).trashPlan else {
            throw AppError("Der Server hat den Löschvorschlag nicht bestätigt.")
        }
        return plan
    }

    fileprivate func readServerTrash(in profile: Profile, action: ManagerFileAction) async throws -> Reply {
        try await readBrowserReply(managerRequest(for: profile, action: action))
    }

    fileprivate func showServerTrash(for profile: Profile) {
        setProfilePane(.trash, for: profile.id)
        selection = profile.id
    }

    fileprivate func maintainServerTrash() {
        let now = Date()
        guard let profile = settings.profiles.first(where: {
            ($0.fileTransport == .ssh || $0.fileTransport == .https) && hasFileAccess($0)
                && ($0.automaticTrashDirectory != nil
                    || !(($0.serverTrashDirectory ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty))
                && now.timeIntervalSince(trashMaintenanceAttempt[$0.id] ?? .distantPast) >= 86400
        }) else { return }
        trashMaintenanceAttempt[profile.id] = now
        let action = ManagerFileAction(command: "serverTrashMaintenance", side: "remote", directory: "", localRoot: "")
        let connector = action.usesHTTPS(on: profile)
            ? try? Credential.directConnectorKey(for: profile.id, allowInteraction: false) : nil
        if action.usesHTTPS(on: profile) && connector == nil { return }
        let request = Request(action: "manageFiles", profile: profile, destination: "", repositoryPassword: "", ftpPassword: "",
                              databasePassword: "", snapshot: nil, restoreDestination: nil, directConnectorKey: connector, fileAction: action)
        Task { _ = try? await readBrowserReply(request) }
    }

    func folderHints(in profile: Profile, side: ManagerSide, snapshot: Snapshot?, localRoot: String,
                     directory: String, paths: [String]) async throws -> [String] {
        let action = ManagerFileAction(command: "folderHints", side: side.rawValue, directory: directory,
                                       localRoot: localRoot, paths: paths)
        let request: Request
        if side == .archive {
            guard let snapshot else { throw CancellationError() }
            let password = snapshot.folder == nil ? try Credential.lookup(Credential.archiveKey, allowInteraction: false) : ""
            request = Request(action: "manageFiles", profile: profile, destination: destination(for: profile),
                              repositoryPassword: password, ftpPassword: "", databasePassword: "", snapshot: snapshot.id,
                              restoreDestination: nil, fileAction: action)
        } else {
            request = try managerRequest(for: profile, action: action, allowInteraction: false)
        }
        return try await readBrowserReply(request).subfolderPaths ?? []
    }

    fileprivate func previewEntry(_ entry: BrowserEntry, in profile: Profile, side: ManagerSide, snapshot: Snapshot?,
                                  localRoot: String, limit: Int64?) async throws -> Reply {
        let action = ManagerFileAction(command: "open", side: side.rawValue, directory: entry.parentDirectory,
                                       localRoot: localRoot, paths: [entry.path], previewLimit: limit,
                                       previewSize: entry.size, previewModified: entry.modified)
        if side == .archive {
            guard let snapshot else { throw CancellationError() }
            let password = snapshot.folder == nil ? try Credential.lookup(Credential.archiveKey) : ""
            return try await readBrowserReply(Request(action: "manageFiles", profile: profile, destination: destination(for: profile),
                                                      repositoryPassword: password, ftpPassword: "", databasePassword: "",
                                                      snapshot: snapshot.id, restoreDestination: nil, fileAction: action))
        }
        if side == .remote {
            let destination = destination(for: profile)
            if entry.size != nil, entry.modified != nil, !destination.isEmpty {
                let encrypted = (snapshots[profile.id] ?? []).filter { $0.containsFiles && $0.folder == nil }.map(\.id)
                let password = encrypted.isEmpty ? "" : ((try? Credential.lookup(Credential.archiveKey, allowInteraction: false)) ?? "")
                let request = Request(action: "previewSavedFile", profile: profile, destination: destination,
                                      repositoryPassword: password, ftpPassword: "", databasePassword: "",
                                      snapshot: nil, restoreDestination: nil, fileAction: action,
                                      previewSnapshots: password.isEmpty ? nil : encrypted)
                if let saved = try? await readBrowserReply(request), saved.previewFile != nil { return saved }
                try Task.checkCancellation()
            }
            if let limit, entry.size.map({ $0 > limit }) ?? true {
                return Reply(previewNeedsDownload: true)
            }
            if limit != nil { try await Task.sleep(for: .milliseconds(180)) }
            var reply = try await readBrowserReply(managerRequest(for: profile, action: action))
            if reply.previewFile != nil { reply.previewSource = .server }
            return reply
        }
        return try await readBrowserReply(managerRequest(for: profile, action: action))
    }

    private func managerRequest(for profile: Profile, action: ManagerFileAction, allowInteraction: Bool = true) throws -> Request {
        let usesHTTPS = action.usesHTTPS(on: profile)
        let ftp = action.needsFTPS(on: profile) ? try Credential.lookup("ftp-\(profile.id)", allowInteraction: allowInteraction) : ""
        let connector = usesHTTPS ? try Credential.directConnectorKey(for: profile.id, allowInteraction: allowInteraction) : nil
        return Request(action: "manageFiles", profile: profile, destination: "", repositoryPassword: "",
                       ftpPassword: ftp, databasePassword: "", snapshot: nil, restoreDestination: nil,
                       directConnectorKey: connector, fileAction: action,
                       cloudSecret: action.side == "remote" || action.command == "copy" ? try profile.cloudCredentialKey.map {
                           try Credential.lookup($0, allowInteraction: allowInteraction)
                       } : nil,
                       sftpPassword: action.side == "remote" || action.transferDirection == .toServer ? try profile.sftpCredentialKey.map {
                           try Credential.lookup($0, allowInteraction: allowInteraction)
                       } : nil)
    }

    func searchEntries(in profile: Profile, side: ManagerSide, snapshot: Snapshot?, localRoot: String)
        throws -> AsyncThrowingStream<[BrowserEntry], Error> {
        let request: Request
        if side == .archive {
            guard let snapshot else { throw CancellationError() }
            let password = snapshot.folder == nil ? try Credential.lookup(Credential.archiveKey) : ""
            request = Request(action: "searchArchive", profile: profile, destination: destination(for: profile),
                              repositoryPassword: password, ftpPassword: "", databasePassword: "", snapshot: snapshot.id,
                              restoreDestination: nil)
        } else {
            let action = ManagerFileAction(command: "search", side: side.rawValue, directory: "", localRoot: localRoot)
            request = try managerRequest(for: profile, action: action)
        }
        let control = JobControl()
        return AsyncThrowingStream { stream in
            stream.onTermination = { @Sendable termination in
                if case .cancelled = termination { control.requestPause() }
            }
            Task {
                do {
                    let reply = try await runEngineAsync(request, control: control, receiveEntries: { stream.yield($0) }) { _ in }
                    if reply.paused == true { throw CancellationError() }
                    stream.finish()
                } catch {
                    stream.finish(throwing: error)
                }
            }
        }
    }

    private func readEntries(_ request: Request) async throws -> [BrowserEntry] {
        try await readBrowserReply(request).entries ?? []
    }

    private func readBrowserReply(_ request: Request) async throws -> Reply {
        let control = JobControl()
        return try await withTaskCancellationHandler {
            try Task.checkCancellation()
            let reply = try await runEngineAsync(request, control: control) { _ in }
            if Task.isCancelled { removePreviewFolder(reply.previewFolder) }
            try Task.checkCancellation()
            return reply
        } onCancel: {
            control.requestPause()
        }
    }

    fileprivate func checkConnector(for profile: Profile) {
        Task { await refreshConnectorStatus(for: profile, interactive: true) }
    }

    fileprivate func refreshConnectorOverview() async {
        let profiles = settings.profiles.filter { $0.connectorCheckAddress != nil }
        for offset in stride(from: 0, to: profiles.count, by: 3) {
            guard !Task.isCancelled else { return }
            await withTaskGroup(of: Void.self) { group in
                for profile in profiles[offset..<min(offset + 3, profiles.count)] {
                    group.addTask { await self.refreshConnectorStatus(for: profile) }
                }
            }
        }
    }

    fileprivate func refreshConnectorStatus(for profile: Profile, interactive: Bool = false) async {
        guard !Task.isCancelled, let address = profile.connectorCheckAddress,
              let current = settings.profiles.first(where: { $0.id == profile.id && $0.connectorCheckAddress == address }),
              !checkingConnectors.contains(profile.id) else { return }
        let now = Date()
        if !interactive {
            if let checked = current.checkedConnector, now.timeIntervalSince(checked.checkedAt) < 600 { return }
            if let attempt = connectorCheckAttempts[profile.id], attempt.address == address,
               now.timeIntervalSince(attempt.date) < 600 { return }
        }
        do {
            let key = try Credential.directConnectorKey(for: profile.id, allowInteraction: interactive && !runsInBackground)
            guard interactive || !key.isEmpty else { return }
            connectorCheckAttempts[profile.id] = (address, now)
            checkingConnectors.insert(profile.id)
            defer { checkingConnectors.remove(profile.id) }
            let request = Request(action: "inspectDirectConnector", profile: current, destination: "",
                                  repositoryPassword: "", ftpPassword: "", databasePassword: "",
                                  snapshot: nil, restoreDestination: nil, directConnectorKey: key)
            let reply = try await readBrowserReply(request)
            if let status = reply.directConnectorStatus { rememberConnector(status, for: profile) }
        } catch {
            guard interactive, !Task.isCancelled,
                  settings.profiles.contains(where: { $0.id == profile.id && $0.connectorCheckAddress == address })
            else { return }
            self.error = error.localizedDescription
        }
    }

    private func rememberConnector(_ status: DirectConnectorStatus, for profile: Profile) {
        guard let address = profile.connectorCheckAddress,
              let index = settings.profiles.firstIndex(where: { $0.id == profile.id && $0.connectorCheckAddress == address })
        else { return }
        settings.profiles[index].connectorCheck = CheckedConnector(address: address, status: status, checkedAt: Date())
    }

    fileprivate func dragSource(for profile: Profile, side: ManagerSide, root: String, snapshot: Snapshot?) -> BrowserTransferSource {
        let action = ManagerFileAction(command: "export", side: side.rawValue, directory: "", localRoot: root)
        let connection = side == .archive ? sidebarStorageKey(for: profile) : action.transferConnection(on: profile)
        return BrowserTransferSource(token: dragToken, profileID: profile.id, connection: connection,
                                     localRoot: root, snapshotID: snapshot?.id)
    }

    private func exportDrag(_ drag: ManagerDrag, to folder: URL) async throws {
        guard let source = drag.source, source.token == dragToken,
              let profile = settings.profiles.first(where: { $0.id == source.profileID }) else { throw CancellationError() }
        let action = ManagerFileAction(command: "export", side: drag.side.rawValue, directory: drag.directory,
                                       localRoot: folder.resolvingSymlinksInPath().path, paths: drag.paths)
        let request: Request
        if drag.side == .archive {
            guard source.connection == sidebarStorageKey(for: profile),
                  let id = source.snapshotID, let snapshot = snapshots[profile.id]?.first(where: { $0.id == id }) else {
                throw AppError(localized("Der Sicherungsstand dieses Favoriten ist derzeit nicht verfügbar."))
            }
            let password = snapshot.folder == nil ? try Credential.lookup(Credential.archiveKey) : ""
            request = Request(action: "manageFiles", profile: profile, destination: destination(for: profile),
                              repositoryPassword: password, ftpPassword: "", databasePassword: "", snapshot: id,
                              restoreDestination: nil, fileAction: action)
        } else {
            guard drag.side == .remote, source.connection == action.transferConnection(on: profile) else { throw CancellationError() }
            request = try managerRequest(for: profile, action: action)
        }
        _ = try await readBrowserReply(request)
    }

    fileprivate func fulfillDrag(_ drag: ManagerDrag, name: String, to target: URL) async throws {
        let scratch = try FileTransferScratch()
        try await exportDrag(drag, to: scratch.url)
        try FileManager.default.moveItem(at: scratch.url.appending(path: name), to: target)
    }

    fileprivate func enqueueDroppedFiles(_ urls: [URL], to profile: Profile, directory: String, scratch: FileTransferScratch? = nil) {
        let groups = Dictionary(grouping: urls, by: { $0.deletingLastPathComponent().resolvingSymlinksInPath() })
        for (root, files) in groups.sorted(by: { $0.key.path < $1.key.path }) {
            var seen = Set<Data>()
            let entries: [BrowserEntry] = files.compactMap { url in
                let name = url.lastPathComponent
                guard seen.insert(Data(name.utf8)).inserted,
                      let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isDirectoryKey, .isSymbolicLinkKey, .fileSizeKey]),
                      values.isSymbolicLink != true, values.isRegularFile == true || values.isDirectory == true else { return nil }
                return BrowserEntry(path: name, name: name, directory: values.isDirectory == true,
                                    size: values.isDirectory == true ? nil : values.fileSize.map(Int64.init), modified: nil)
            }
            let sizes = entries.compactMap(\.size)
            let action = ManagerFileAction(command: "copy", side: "local", directory: "", localRoot: root.path,
                                           paths: entries.map(\.path), targetDirectory: directory)
            enqueueFileTransfer(action, for: profile, snapshot: nil, estimatedBytes: sizes.count == entries.count ? sizes.reduce(0, +) : nil,
                                sourceEntries: entries, scratch: scratch)
        }
    }

    fileprivate func copyDrag(_ drag: ManagerDrag, to target: Profile, directory: String) {
        guard let source = drag.source, source.token == dragToken, source.profileID != target.id, target.acceptsFileUploads else { return }
        if drag.side == .local {
            let root = URL(fileURLWithPath: source.localRoot, isDirectory: true)
            enqueueDroppedFiles(drag.paths.map { root.appending(path: $0) }, to: target, directory: directory)
            return
        }
        let action = ManagerFileAction(command: "copy", side: "local", directory: "", localRoot: "",
                                       paths: drag.paths.map { ($0 as NSString).lastPathComponent }, targetDirectory: directory)
        enqueueFileTransfer(action, for: target, snapshot: nil, sourceDrag: drag)
    }

    private func prepareCrossProfileTransfer(_ transfer: QueuedFileTransfer, from drag: ManagerDrag) {
        setFileTransfer(transfer.id, to: .running)
        Task {
            defer { startNextFileTransfer() }
            do {
                let scratch = try FileTransferScratch()
                try await exportDrag(drag, to: scratch.url)
                let directory = transfer.action.targetDirectory
                let entries = try transfer.action.paths.map { name in
                    let file = scratch.url.appending(path: name)
                    let data = try file.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey])
                    let folder = data.isDirectory == true
                    return BrowserEntry(path: directory.isEmpty ? name : directory + "/" + name, name: name, directory: folder,
                                        size: folder ? nil : data.fileSize.map(Int64.init), modified: nil)
                }
                guard let index = fileTransfers.firstIndex(where: { $0.id == transfer.id }) else { return }
                fileTransfers[index].action = ManagerFileAction(command: "copy", side: "local", directory: "", localRoot: scratch.url.path,
                    paths: transfer.action.paths, targetDirectory: directory)
                fileTransfers[index].serverEntries = entries
                fileTransfers[index].scratch = scratch
                fileTransfers[index].sourceDrag = nil
                setFileTransfer(transfer.id, to: .waiting)
            } catch is CancellationError {
                setFileTransfer(transfer.id, to: .failed("Dateizugang oder Sicherungsziel wurde geändert. Auftrag erneut hinzufügen."))
            } catch { setFileTransfer(transfer.id, to: .failed(error.localizedDescription)) }
        }
    }

    func pauseBackup(_ id: UUID) {
        let key = ProfileJobKey(profileID: id, kind: .backup)
        guard let job = jobs[key], !job.pausing else { return }
        jobs[key]?.pausing = true
        job.control.requestPause()
    }

    func openServerEditor(_ entry: BrowserEntry, profile: Profile, directory: String) {
        guard canLaunch("manageFiles", profile: profile) else { return }
        if let edit = remoteEdits.first(where: { $0.profileID == profile.id && $0.path == entry.path && $0.address == profile.editAddress }) {
            reopenServerEditor(edit)
            return
        }
        if profile.fileTransport == .https && profile.directConnectorEdits != true {
            error = "Für die Serverbearbeitung die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe installieren und anschließend „Installation prüfen“ wählen."
            return
        }
        guard let app = chooseEditor(for: entry.name) else { return }
        let request = ManagerFileAction(command: "editOpen", side: "remote", directory: directory, localRoot: "", paths: [entry.path])
        launch("manageFiles", profile: profile, fileAction: request, editor: app)
    }

    fileprivate func chooseEditor(for name: String) -> URL? {
        let dialog = NSOpenPanel()
        dialog.title = localized("Editor für „{0}“ auswählen", name)
        dialog.directoryURL = URL(fileURLWithPath: "/Applications", isDirectory: true)
        dialog.allowedContentTypes = [.application]
        return dialog.runModal() == .OK ? dialog.url : nil
    }

    fileprivate func reopenServerEditor(_ edit: RemoteEditSession) {
        NSWorkspace.shared.open([edit.file], withApplicationAt: edit.editor, configuration: .init()) { [weak self] _, error in
            if let error {
                Task { @MainActor in
                    self?.suspendEdit(edit.id, message: "\(error.localizedDescription) Arbeitskopie: \(edit.file.path)")
                }
            }
        }
    }

    fileprivate func filePermissions(for entry: BrowserEntry, in profile: Profile, mode: Int? = nil) async throws -> Int {
        guard let current = settings.profiles.first(where: { $0.id == profile.id }), current.editAddress == profile.editAddress else {
            throw CancellationError()
        }
        let action = ManagerFileAction(command: "permissions", side: "remote", directory: entry.parentDirectory,
                                       localRoot: "", paths: [entry.path], permissions: mode)
        let reply = try await readBrowserReply(managerRequest(for: current, action: action))
        guard let value = reply.permissions else { throw AppError(localized("Der Server hat die Berechtigungen nicht bestätigt.")) }
        return value
    }

    private func watchServerEdits() {
        guard editWatcher == nil else { return }
        editWatcher = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(1)) }
                catch { return }
                guard let self else { return }
                if self.remoteEdits.isEmpty {
                    self.editWatcher = nil
                    return
                }
                self.pollServerEdits()
            }
        }
    }

    private func pollServerEdits() {
        let now = ContinuousClock.now
        for index in remoteEdits.indices {
            guard !remoteEdits[index].paused, let current = EditFileStamp.read(remoteEdits[index].file) else { continue }
            var edit = remoteEdits[index]
            let ready = edit.readyStamp(now: now, current: current)
            if edit.observedStamp != remoteEdits[index].observedStamp { remoteEdits[index] = edit }
            guard let stamp = ready else { continue }
            guard let profile = settings.profiles.first(where: { $0.id == edit.profileID }), profile.editAddress == edit.address else {
                suspendEdit(edit.id, message: "Der Dateizugang wurde geändert. Die Arbeitskopie liegt unter „\(edit.file.path)“.")
                continue
            }
            guard canLaunch("manageFiles", profile: profile) else { continue }
            let folder = edit.path.split(separator: "/").dropLast().joined(separator: "/")
            let request = ManagerFileAction(command: "editSave", side: "remote", directory: folder, localRoot: "", paths: [edit.path],
                                            editFile: edit.file.path, editDigest: edit.overwriteDigest ?? edit.digest)
            remoteEdits[index].saving = true
            launch("manageFiles", profile: profile, fileAction: request, editCommit: (edit.id, stamp))
            return
        }
    }

    private func suspendEdit(_ id: UUID, message: String) {
        if let index = remoteEdits.firstIndex(where: { $0.id == id }) {
            remoteEdits[index].saving = false
            remoteEdits[index].paused = true
            remoteEdits[index].overwriteDigest = nil
        }
        error = message
    }

    private func flashSavedServerEdit(_ id: UUID) {
        guard let index = remoteEdits.firstIndex(where: { $0.id == id }) else { return }
        let highlight = UUID()
        remoteEdits[index].savedHighlight = highlight
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(2))
            guard let self, let index = self.remoteEdits.firstIndex(where: { $0.id == id && $0.savedHighlight == highlight }) else { return }
            self.remoteEdits[index].savedHighlight = nil
        }
    }

    func launch(_ action: String, profile: Profile, snapshot: Snapshot? = nil, restoreFolder: String? = nil,
                directory: String? = nil, fileAction: ManagerFileAction? = nil, automatic: Bool = false,
                connectorExportDirectory: String? = nil, editor: URL? = nil, editCommit: (UUID, EditFileStamp)? = nil,
                includeEncryptedSnapshots: Bool? = nil, connectorInstallVia: Transport? = nil,
                reportErrorInProfile: Bool = false, allowCredentialInteraction: Bool = true,
                transferIDs: [UUID] = [], queuedUploads: [QueuedUploadRequest]? = nil,
                historyUndo: Bool? = nil, snapshotDeletion: SnapshotDeletion? = nil,
                quarantineSelection: SecurityQuarantineSelection? = nil, wordpressRepair: WordPressRepairSelection? = nil,
                migration: MigrationSelection? = nil, migrationCompletion: ((Result<Reply, Error>) -> Void)? = nil) {
        func failTransfers(_ detail: String) {
            for id in transferIDs { setFileTransfer(id, to: .failed(detail)) }
        }
        guard !automatic || profile.includesInBackupBatch else { return }
        guard canLaunch(action, profile: profile) else {
            failTransfers("Es läuft bereits eine Dateiaktion.")
            migrationCompletion?(.failure(AppError("Es läuft bereits eine Dateiaktion.")))
            return
        }
        if action == "backup" && profile.encryptArchive == nil {
            let detail = "Bitte unter Sicherungsumfang das Archivformat auswählen."
            statuses[profile.id] = detail
            if automatic { retryAfter[profile.id] = Date().addingTimeInterval(3600) }
            else if !reportErrorInProfile { error = detail }
            return
        }
        if action == "probe" {
            estimates.removeValue(forKey: profile.id)
            dbStatuses.removeValue(forKey: profile.id)
            connectionChecks[profile.id] = "Verbindung wird geprüft …"
            error = nil
        }
        do {
            let allowCredentialInteraction = allowCredentialInteraction && !runsInBackground && !automatic
            let selectedScope: BackupScope? = action == "backup"
                ? (automatic ? profile.configuredBackupContent.scope : backupScope(for: profile)) : nil
            let needsPassword = switch action {
            case "probe", "exportDirectConnector", "installDirectConnector", "verifyDirectConnector", "uploadMigration": false
            case "manageFiles": queuedUploads?.contains(where: \.encrypted) == true
                || (fileAction?.side == "archive" && snapshot?.folder == nil)
            case "backup": profile.usesEncryption
            case "verify": profile.encryptArchive != false
            case "snapshots", "deleteSnapshots": includeEncryptedSnapshots != false
            case "restore", "restoreEntry", "exportMigration", "scanSavedBackup", "compareWordPressCore", "checkBackupSecurity", "quarantineBackupFile", "repairWordPressCore": snapshot?.folder == nil
            default: true
            }
            let archive = needsPassword ? try Credential.lookup(Credential.archiveKey, allowInteraction: allowCredentialInteraction) : ""
            let accessesFiles = action == "probe" || selectedScope?.files == true
            let installingConnector = action == "installDirectConnector"
            let exportingConnector = action == "exportDirectConnector"
            let usesConnector = (accessesFiles && profile.usesDirectConnector) || (wordpressRepair != nil && profile.fileTransport == .https)
            let fileActionUsesHTTPS = fileAction?.usesHTTPS(on: profile) == true
            let needsFTP = (installingConnector && (profile.fileTransport == .ftps || connectorInstallVia == .ftps))
                || fileAction?.needsFTPS(on: profile) == true
                || (accessesFiles && profile.fileTransport == .ftps && !usesConnector)
            let ftp = needsFTP ? try Credential.lookup("ftp-\(profile.id)", allowInteraction: allowCredentialInteraction) : ""
            let connectorKey = installingConnector || exportingConnector || action == "verifyDirectConnector" || usesConnector || fileActionUsesHTTPS
                ? try Credential.directConnectorKey(for: profile.id, create: installingConnector || exportingConnector,
                                                    allowInteraction: allowCredentialInteraction) : nil
            let dbKey: String? = switch profile.databaseMode {
            case .explicitSSH, .directTLS: "db-\(profile.id)"
            case .wordpressHTTPS: "wp-\(profile.id)"
            default: nil
            }
            let db: String
            let databaseCredentialError: String?
            let checksDatabase = action == "probe" || selectedScope?.database == true
            let usesWordPressFileConnector = accessesFiles && profile.fileTransport == .ftps && !usesConnector
                && profile.databaseMode == .wordpressHTTPS && !profile.usesWordPressConnectorKey
            let cloudSecret = accessesFiles || fileAction?.side == "remote" || fileAction?.command == "copy"
                ? try profile.cloudCredentialKey.map { try Credential.lookup($0, allowInteraction: allowCredentialInteraction) } : nil
            let sftpPassword = accessesFiles || fileAction?.side == "remote" || fileAction?.transferDirection == .toServer || wordpressRepair != nil
                ? try profile.sftpCredentialKey.map { try Credential.lookup($0, allowInteraction: allowCredentialInteraction) } : nil
            do {
                if checksDatabase && profile.usesWordPressConnectorKey {
                    db = try Credential.WordPressDevice.load(for: profile, allowInteraction: allowCredentialInteraction)
                        .engineCredential
                } else {
                    db = checksDatabase || usesWordPressFileConnector
                        ? try dbKey.map { try Credential.lookup($0, allowInteraction: allowCredentialInteraction) } ?? "" : ""
                }
                databaseCredentialError = nil
            } catch {
                guard action == "probe" || !checksDatabase else { throw error }
                db = ""
                databaseCredentialError = action == "probe" ? "Prüfung fehlgeschlagen. \(error.localizedDescription)" : nil
            }
            let target = BackupTarget(profile: profile, destination: destination(for: profile))
            let scheduledDateAtLaunch = scheduledResult(for: profile)?.lastSuccess
            let touchesFiles = fileAction != nil || restoreFolder != nil || action == "exportMigration"
            let request = Request(action: action, profile: profile, destination: target.destination, repositoryPassword: archive,
                                  ftpPassword: ftp, databasePassword: db, snapshot: snapshot?.id,
                                  restoreDestination: restoreFolder, directory: directory, directConnectorKey: connectorKey,
                                  fileAction: fileAction, queuedUploads: queuedUploads, connectorExportDirectory: connectorExportDirectory,
                                  includeEncryptedSnapshots: includeEncryptedSnapshots,
                                  connectorSSHAccess: connectorInstallVia == .ssh ? profile.connectorAccess(via: .ssh) : nil,
                                  connectorFTPSAccess: connectorInstallVia == .ftps ? profile.connectorAccess(via: .ftps) : nil,
                                  backupScope: selectedScope, databaseIdentity: selectedScope?.database == true ? profile.databaseIdentity : nil,
                                  activeBackupTargets: touchesFiles ? jobs.values.compactMap(\.backupTarget) : nil,
                                  possibleBackgroundTargets: touchesFiles && ScheduledBackupService.isEnabled
                                    ? settings.profiles.map { BackupTarget(profile: $0, destination: destination(for: $0)) } : nil,
                                  malwareScanEnabled: action == "backup" && settings.malwareScanEnabled == true ? true : nil,
                                  wordpressCoreCheckEnabled: action == "backup" ? true : nil,
                                  snapshotDeletion: snapshotDeletion, cloudSecret: cloudSecret, sftpPassword: sftpPassword,
                                  quarantineSelection: quarantineSelection, wordpressRepair: wordpressRepair, migration: migration)
            guard canLaunch(action, profile: profile) else {
                failTransfers("Es läuft bereits eine Dateiaktion.")
                migrationCompletion?(.failure(AppError("Es läuft bereits eine Dateiaktion.")))
                return
            }
            let runningStatus = switch action {
            case "probe", "verifyDirectConnector": "Verbindung wird geprüft …"
            case "installDirectConnector": "HTTPS-Connector wird eingerichtet …"
            case "exportDirectConnector": "Connector-Datei wird exportiert …"
            case "manageFiles" where fileAction?.command == "editOpen": "Arbeitskopie wird geladen …"
            case "manageFiles" where fileAction?.command == "editSave": "Änderung wird auf dem Server gespeichert …"
            case "manageFiles" where fileAction?.command == "rename": "Name wird geändert …"
            case "manageFiles": "Dateiaktion läuft …"
            case "backup": "Sicherung läuft …"
            case "restore", "restoreEntry": "Wiederherstellung läuft …"
            case "exportMigration": localized("Wiederherstellungspaket wird vorbereitet …")
            case "uploadMigration": localized("Wiederherstellungspaket übertragen")
            case "verify": "Archiv wird geprüft …"
            case "deleteSnapshots": localized("Sicherungsstände werden gelöscht …")
            case "scanSavedBackup": localized("Sicherungsstand wird auf Malware geprüft …")
            case "compareWordPressCore": localized("WordPress-Kerndateien vergleichen")
            case "checkBackupSecurity": localized("Sicherheitsprüfung läuft …")
            case "quarantineBackupFile": localized("Datei wird lokal in Quarantäne gesichert …")
            case "repairWordPressCore": localized("WordPress-Datei wird auf dem Server geprüft …")
            default: "Sicherungsstände werden geladen …"
            }
            let key = ProfileJobKey(profileID: profile.id, kind: .init(action: action))
            let usesArchive = key.kind == .backup || key.kind == .security || action == "deleteSnapshots" || action == "exportMigration"
            let job = ProfileJob(action: action, archiveOwner: usesArchive ? profile.linkedBackupFolder?.owner ?? profile.id : nil,
                                 status: runningStatus, backupTarget: key.kind == .backup ? target : nil,
                                 transferDirection: fileAction?.transferDirection, isScheduledBackup: key.kind == .backup && automatic)
            jobs[key] = job
            if key.kind == .backup { batchWaitingForKeychain.remove(profile.id) }
            if transferIDs.isEmpty {
                if !reportErrorInProfile { error = nil }
                message = nil
            }
            Task { [self] in
                var confirmedBytes: Int64 = 0
                defer {
                    if !transferIDs.isEmpty, var session = fileTransferSession, session.profileID == profile.id {
                        let last = jobs[key]?.progress
                        let completed = max(confirmedBytes,last?.done ?? 0)
                        session.sent += completed
                        session.accountedJob = job.id
                        session.changedLocalFiles = session.changedLocalFiles || fileAction?.changesLocalFiles == true
                        session.changedServerFiles = session.changedServerFiles || fileAction?.changesServerFiles == true
                        if let speed = last?.speed, speed > 0 { session.speed = speed }
                        fileTransferSession = session
                    } else {
                        if fileAction?.changesLocalFiles == true { localFileRevision = UUID() }
                        if fileAction?.changesServerFiles == true || wordpressRepair != nil { serverFileRevision = UUID() }
                    }
                    jobs.removeValue(forKey: key)
                    if job.isScheduledBackup { releaseScheduledBackupLockIfIdle() }
                    if key.kind == .backup { batchWaitingForProgress.remove(key.profileID) }
                    if job.isExclusive { startNextFileTransfer() }
                }
                do {
                    let reply = try await runEngineAsync(request, control: job.control,
                                                         refreshUploadListings: { [weak self, jobID = job.id] folders in
                        Task { @MainActor [weak self] in
                            guard let self, !transferIDs.isEmpty, jobs[key]?.id == jobID else { return }
                            queueUploadListings(folders, for: profile.id)
                        }
                    }) { [weak self, jobID = job.id] update in
                        Task { @MainActor [weak self] in
                            guard let self, jobs[key]?.id == jobID, jobs[key]?.pausing == false else { return }
                            jobs[key]?.progress = update
                            if key.kind == .backup && batchWaitingForProgress.contains(key.profileID)
                                && jobs[key]?.sidebarNumber != nil {
                                batchWaitingForProgress.removeAll()
                            }
                        }
                    }
                    if let migrationCompletion {
                        if reply.paused == true {
                            migrationCompletion(.failure(AppError("Übertragung unterbrochen.")))
                        } else {
                            migrationCompletion(.success(reply))
                        }
                        return
                    }
                    confirmedBytes = reply.transferredBytes ?? 0
                    if reply.paused == true {
                        failTransfers("Übertragung unterbrochen.")
                        guard key.kind == .backup else {
                            statuses.removeValue(forKey: profile.id)
                            return
                        }
                        if let index = settings.profiles.firstIndex(where: { $0.id == profile.id }) {
                            settings.profiles[index].pausedBackup = true
                            settings.profiles[index].pendingBackupScope = selectedScope
                            settings.profiles[index].lastResult = reply.message
                        }
                        statuses[profile.id] = reply.message
                        return
                    }
                    if let bytes = reply.estimatedBytes {
                        estimates[profile.id] = ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
                    }
                    if let report = reply.malwareReport, !runsInBackground {
                        malwareReports[profile.id, default: [:]][report.id] = report
                    }
                    if let report = reply.wordpressCoreReport {
                        wordpressCoreReports[profile.id, default: [:]][report.snapshot] = report
                    }
                    if let entries = reply.quarantineEntries { securityQuarantine[profile.id] = entries }
                    if let database = databaseCredentialError ?? reply.database { dbStatuses[profile.id] = database }
                    if let list = reply.snapshots {
                        guard let current = settings.profiles.first(where: { $0.id == profile.id }),
                              sidebarStorageKey(for: current) == sidebarStorageKey(for: profile),
                              action == "deleteSnapshots" || (current.lastBackup == profile.lastBackup
                                  && scheduledResult(for: current)?.lastSuccess == scheduledDateAtLaunch) else { return }
                        setSnapshotList(list, for: current, complete: reply.snapshotHistoryComplete == true,
                                        includesEncrypted: includeEncryptedSnapshots != false)
                        if let ids = reply.removedSnapshotIDs, !ids.isEmpty {
                            applySnapshotDeletion(ids, remaining: list, current: current, complete: reply.snapshotHistoryComplete == true)
                        }
                        if let detail = reply.snapshotDeletionError { error = detail }
                    }
                    if let identity = reply.directConnectorIdentity,
                       let index = settings.profiles.firstIndex(where: {
                           $0.id == profile.id && $0.connectorCheckAddress == profile.connectorCheckAddress
                               && $0.editAddress == profile.editAddress && $0.implicitTLS == profile.implicitTLS
                       }) {
                        settings.profiles[index].directConnectorIdentity = identity
                        settings.profiles[index].directConnectorEnabled = true
                        settings.profiles[index].directConnectorUploads = reply.directConnectorUploads
                        settings.profiles[index].directConnectorEdits = reply.directConnectorEdits
                        settings.profiles[index].serverTrashResolvedDirectory = reply.serverTrashResolvedDirectory
                        settings.profiles[index].serverTrashSetupError = reply.serverTrashSetupError
                        settings.profiles[index].serverTrashResolvedEndpoint = profile.directConnectorURL
                    }
                    if let status = reply.directConnectorStatus { rememberConnector(status, for: profile) }
                    if let editor, let file = reply.editFile, let digest = reply.editDigest, let path = fileAction?.paths.first {
                        let url = URL(fileURLWithPath: file)
                        guard let stamp = EditFileStamp.read(url) else { throw AppError("Die Arbeitskopie konnte nicht geöffnet werden.") }
                        let edit = RemoteEditSession(profileID: profile.id, address: profile.editAddress, path: path,
                                                     file: url, editor: editor, digest: digest, savedStamp: stamp)
                        remoteEdits.append(edit)
                        watchServerEdits()
                        reopenServerEditor(edit)
                    }
                    if let (id, stamp) = editCommit, let index = remoteEdits.firstIndex(where: { $0.id == id }) {
                        remoteEdits[index].saving = false
                        if reply.editConflict == true {
                            remoteEdits[index].conflict = true
                            if let conflict = reply.editableConflict {
                                remoteEdits[index].paused = true
                                remoteEdits[index].overwriteDigest = nil
                                let prompt = FileConflictPrompt(owner: .edit(id, conflict.targetDigest), files: conflict.files,
                                                                sourcePath: remoteEdits[index].file.path,
                                                                targetPath: profile.name + " /" + conflict.files.target.path)
                                fileConflictPrompts.append(prompt)
                                fileConflictPrompt = fileConflictPrompts.first
                            } else {
                                suspendEdit(id, message: (reply.message ?? "Die Serverdatei wurde geändert.") + " „\(remoteEdits[index].file.path)“")
                            }
                        } else if reply.editRetry == true {
                            remoteEdits[index].observedStamp = nil
                        } else if let digest = reply.editDigest {
                            remoteEdits[index].digest = digest
                            remoteEdits[index].savedStamp = stamp
                            remoteEdits[index].observedStamp = nil
                            remoteEdits[index].overwriteDigest = nil
                            if reply.editSaved == true { flashSavedServerEdit(id) }
                        } else {
                            throw AppError("Der Server hat die Änderung nicht bestätigt.")
                        }
                    }
                    if let folder = reply.folder { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: folder)]) }
                    if let fileAction, fileAction.command == "mkdir", fileAction.enterFolder == true,
                       let side = ManagerSide(rawValue: fileAction.side), let name = fileAction.name {
                        let path = fileAction.directory.isEmpty ? name : fileAction.directory + "/" + name
                        browserFolderOpening = BrowserFolderOpening(profileID: profile.id, side: side, localRoot: fileAction.localRoot, path: path)
                    }
                    if let fileAction, fileAction.command == "rename" { didRename(fileAction, for: profile.id) }
                    if let fileAction, let moved = reply.movedEntries {
                        didMove(moved, action: fileAction, for: profile.id)
                    }
                    if let fileAction, let changes = reply.localChanges {
                        updateLocalHistory(changes, action: fileAction, undo: historyUndo, profileID: profile.id)
                    }
                    if let fileAction, let receipts = reply.trashReceipts {
                        if fileAction.command == "serverTrashRestore", historyUndo == nil {
                            removeServerTrashHistory(receipts.map(\.id))
                        } else {
                            updateServerTrashHistory(receipts, action: fileAction, undo: historyUndo, profile: profile)
                        }
                        serverTrashRevision = UUID()
                    }
                    if let removed = reply.trashRemoved {
                        removeServerTrashHistory(removed)
                        serverTrashRevision = UUID()
                    }
                    if let detail = reply.moveError { error = detail }
                    if let failures = reply.wordpressRepairErrors, !failures.isEmpty { error = failures.joined(separator: "\n") }
                    if let fileAction, fileAction.side == "remote",
                       ["delete", "serverTrashApply", "serverTrashRedo"].contains(fileAction.command) {
                        let paths = reply.moveError == nil ? fileAction.paths : reply.trashReceipts?.map(\.path) ?? []
                        completedServerDeletion = BrowserServerDeletion(profileID: profile.id, directory: fileAction.directory, paths: paths)
                    }
                    let resultMessage = if let report = reply.malwareReport {
                        [reply.message.map(AppLocalization.message), report.summary].compactMap { $0 }.joined(separator: " · ")
                    } else if let ids = reply.removedSnapshotIDs, !ids.isEmpty {
                        localized("Sicherungsstände gelöscht · {0}", ids.count)
                    } else {
                        reply.snapshotDeletionError ?? (wordpressRepair == nil ? reply.wordpressCoreReport?.summary : nil) ?? reply.message
                    }
                    if editCommit == nil, action != "snapshots" || reply.message != nil {
                        statuses[profile.id] = resultMessage ?? (action == "probe" ? "Dateizugang geprüft." : "Sicherungsstände geladen.")
                        if action == "probe" { connectionChecks[profile.id] = statuses[profile.id] }
                    }
                    for id in transferIDs {
                        if queuedUploads != nil {
                            let result = reply.uploadResults?[id.uuidString]
                            if let message = result?.error {
                                setFileTransfer(id, to: .failed(message))
                                statuses[profile.id] = message
                            } else if let message = result?.message {
                                finishFileTransfer(id, message: message, conflicts: result?.fileConflicts)
                                statuses[profile.id] = message
                            } else {
                                setFileTransfer(id, to: .failed("Der Connector hat den Datei-Upload nicht vollständig bestätigt."))
                            }
                        } else {
                            finishFileTransfer(id, message: reply.message ?? "Fertig", conflicts: reply.fileConflicts)
                        }
                    }
                    if action == "backup", let index = settings.profiles.firstIndex(where: { $0.id == profile.id }) {
                        snapshots.removeValue(forKey: profile.id)
                        settings.profiles[index].pausedBackup = false
                        settings.profiles[index].pendingBackupScope = nil
                        settings.profiles[index].lastBackup = Date()
                        settings.profiles[index].lastBackupSnapshot = reply.snapshot
                        sidebarBackupDates.removeValue(forKey: sidebarStorageKey(for: profile))
                        settings.profiles[index].lastResult = reply.message
                        if settings.profiles[index].nextRun != nil, settings.profiles[index].automaticBackupEnabled == nil,
                           settings.profiles[index].automaticBackupIntervalDays == nil {
                            settings.profiles[index].nextRun = Calendar.current.date(byAdding: .day, value: 7, to: Date())
                        }
                    }
                } catch {
                    if let migrationCompletion {
                        migrationCompletion(.failure(error))
                        return
                    }
                    if !transferIDs.isEmpty {
                        failTransfers(error.localizedDescription)
                        statuses[profile.id] = error.localizedDescription
                        return
                    }
                    if action == "probe" {
                        recordProbeFailure(error.localizedDescription, for: profile.id)
                        return
                    }
                    statuses[profile.id] = action == "backup" ? "Sicherung fehlgeschlagen." : "Vorgang fehlgeschlagen."
                    if fileAction?.command == "rename" {
                        statuses[profile.id] = error.localizedDescription
                        return
                    }
                    if action == "backup", let index = settings.profiles.firstIndex(where: { $0.id == profile.id }) {
                        settings.profiles[index].lastResult = "Sicherung fehlgeschlagen. \(error.localizedDescription)"
                        statuses[profile.id] = settings.profiles[index].lastResult
                    }
                    if let (id, _) = editCommit, let edit = remoteEdits.first(where: { $0.id == id }) {
                        suspendEdit(id, message: "\(error.localizedDescription) Arbeitskopie: \(edit.file.path)")
                    } else if automatic { retryAfter[profile.id] = Date().addingTimeInterval(3600) }
                    else if !reportErrorInProfile { self.error = error.localizedDescription }
                }
            }
        } catch {
            if let migrationCompletion {
                migrationCompletion(.failure(error))
            } else if !transferIDs.isEmpty {
                failTransfers(error.localizedDescription)
                statuses[profile.id] = error.localizedDescription
            } else if action == "probe" {
                recordProbeFailure(error.localizedDescription, for: profile.id)
            } else if fileAction?.command == "rename" {
                statuses[profile.id] = error.localizedDescription
            } else if let (id, _) = editCommit, let edit = remoteEdits.first(where: { $0.id == id }) {
                suspendEdit(id, message: "\(error.localizedDescription) Arbeitskopie: \(edit.file.path)")
            } else if automatic {
                retryAfter[profile.id] = Date().addingTimeInterval(3600)
                if (error as? KeychainAccessError)?.needsAuthorization == true {
                    statuses[profile.id] = localized("Automatische Sicherung wartet auf den Schlüsselbund. Entsperre ihn oder starte die Sicherung manuell, um den Zugriff freizugeben.")
                } else {
                    statuses[profile.id] = localized("Sicherung fehlgeschlagen. {0}", error.localizedDescription)
                }
            } else if action == "backup", !allowCredentialInteraction,
                      (error as? KeychainAccessError)?.needsAuthorization == true {
                batchWaitingForKeychain.insert(profile.id)
                statuses[profile.id] = localized("Sicherung wartet auf die Freigabe im Schlüsselbund.")
            } else if reportErrorInProfile {
                statuses[profile.id] = error.localizedDescription
            } else {
                self.error = error.localizedDescription
            }
        }
    }

    private func recordProbeFailure(_ detail: String, for id: UUID) {
        let status = "Dateizugang konnte nicht geprüft werden. \(detail)"
        connectionChecks[id] = status
        statuses[id] = status
    }

    private func applySnapshotDeletion(_ ids: [String], remaining: [Snapshot], current: Profile, complete: Bool) {
        let owner = current.linkedBackupFolder?.owner ?? current.id
        let destination = destination(for: current)
        let now = Date()
        let removed = Set(ids)
        let summary = historySummary(remaining, complete: complete)
        settings.profiles = settings.profiles.map { profile in
            guard self.destination(for: profile) == destination, (profile.linkedBackupFolder?.owner ?? profile.id) == owner else {
                return profile
            }
            if profile.id != current.id {
                snapshots.removeValue(forKey: profile.id)
                snapshotHistoryScopes.removeValue(forKey: profile.id)
            }
            sidebarBackupDates[sidebarStorageKey(for: profile)] = summary
            if let reports = malwareReports[profile.id] {
                malwareReports[profile.id] = reports.filter { !removed.contains($0.key) }
            }
            if let reports = wordpressCoreReports[profile.id] {
                wordpressCoreReports[profile.id] = reports.filter { !removed.contains($0.key) }
            }
            var updated = profile
            if complete || profile.encryptArchive == false {
                updated.lastBackup = summary.date
                updated.lastBackupSnapshot = summary.newestID
                updated.lastResult = nil
                updated.lastSnapshotDeletion = now
            }
            return updated
        }
    }

    private func installSettings(_ replacement: Settings) {
        installingSettings = true
        settings = replacement
        selection = replacement.workspace?.selectedProfile
        installingSettings = false
    }

    private func writeSettings(_ value: Settings) throws {
        try FileManager.default.createDirectory(at: settingsURL.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(value).write(to: settingsURL, options: .atomic)
    }

    private func persist() {
        guard !runsInBackground else { return }
        do { try writeSettings(settings) }
        catch { self.error = error.localizedDescription }
    }
}

private struct ScheduledBackupResult: Codable, Equatable {
    let destination: String
    let linkedFolder: LinkedBackupFolder?
    let attemptedAt: Date
    let lastSuccess: Date?
    let message: String
    var snapshot: String? = nil

    func matches(_ profile: Profile, destination: String) -> Bool {
        self.destination == destination && linkedFolder == profile.linkedBackupFolder
            && attemptedAt >= (profile.lastSnapshotDeletion ?? .distantPast)
    }
}

@MainActor
private enum ScheduledBackupService {
    static let enabledKey = "backgroundBackupEnabled"
    static let intervalKey = "backgroundBackupIntervalDays"
    static let defaultInterval = 7
    static let intervalRange = 1...365
    static let argument = "--scheduled-backups"
    static var agent: SMAppService { .agent(plistName: "com.dirschl.backup.schedule.plist") }
    static var isEnabled: Bool { UserDefaults.standard.bool(forKey: enabledKey) }
    static var savedInterval: Int {
        let value = UserDefaults.standard.integer(forKey: intervalKey)
        return intervalRange.contains(value) ? value : defaultInterval
    }

    private static func resultsFile(for profilesFile: URL) -> URL {
        profilesFile.deletingLastPathComponent().appendingPathComponent("ScheduledBackups.json")
    }

    static func readResults(for profilesFile: URL) -> [String: ScheduledBackupResult] {
        guard let data = try? Data(contentsOf: resultsFile(for: profilesFile)) else { return [:] }
        return (try? JSONDecoder().decode([String: ScheduledBackupResult].self, from: data)) ?? [:]
    }

    static func isDue(_ profile: Profile, destination: String, result: ScheduledBackupResult?,
                      interval: Int, now: Date, legacyServiceEnabled: Bool = true) -> Bool {
        guard profile.pausedBackup != true, profile.encryptArchive != nil, !destination.isEmpty else { return false }
        let previous = result.flatMap { $0.matches(profile, destination: destination) ? $0 : nil }
        if let attempt = previous?.attemptedAt, now.timeIntervalSince(attempt) < 3600 { return false }
        let next = profile.scheduledBackupDate(lastSuccess: previous?.lastSuccess, defaultDays: interval,
                                                legacyServiceEnabled: legacyServiceEnabled)
        return next.map { $0 <= now } ?? false
    }

    // Both runners use this lock because registration does not guarantee launchd has started the service.
    static func acquireLock(for profilesFile: URL) throws -> Int32? {
        let lockFile = profilesFile.deletingLastPathComponent().appendingPathComponent("ScheduledBackups.lock")
        let descriptor = open(lockFile.path, O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0o600)
        let message = "Der Sicherungsdienst konnte seine Sperrdatei nicht öffnen."
        guard descriptor >= 0 else { throw AppError(message) }
        if flock(descriptor, LOCK_EX | LOCK_NB) == 0 { return descriptor }
        let busy = errno == EWOULDBLOCK
        close(descriptor)
        if busy { return nil }
        throw AppError(message)
    }

    static func run(profilesFile: URL, interval: Int, enabled: () -> Bool) async throws {
        guard enabled(), intervalRange.contains(interval), FileManager.default.fileExists(atPath: profilesFile.path),
              let descriptor = try acquireLock(for: profilesFile) else { return }
        defer { close(descriptor) }

        let model = BackupModel(settingsURL: profilesFile, runsInBackground: true)
        var results = readResults(for: profilesFile)
        var waiting = model.settings.profiles
        var pending: [(profile: Profile, destination: String, attemptedAt: Date)] = []
        var writeError: Error?
        while !waiting.isEmpty || !pending.isEmpty {
            let candidates = waiting
            waiting.removeAll()
            for profile in candidates {
                guard enabled(), !Task.isCancelled else { break }
                let destination = model.destination(for: profile)
                let attemptedAt = Date()
                guard isDue(profile, destination: destination, result: results[profile.id.uuidString],
                            interval: interval, now: attemptedAt) else { continue }
                guard model.canStartBackup(for: profile) else {
                    waiting.append(profile)
                    continue
                }
                model.launch("backup", profile: profile, automatic: true, reportErrorInProfile: true)
                pending.append((profile, destination, attemptedAt))
            }

            let finished = pending.filter { model.backupJob(for: $0.profile.id) == nil }
            pending.removeAll { model.backupJob(for: $0.profile.id) == nil }
            for (profile, destination, attemptedAt) in finished {
                let id = profile.id
                let current = model.settings.profiles.first { $0.id == id }
                let lastSuccess = current?.lastBackup
                let saved = lastSuccess.map { $0 >= attemptedAt } == true
                let previous = results[id.uuidString].flatMap { $0.matches(profile, destination: destination) ? $0 : nil }
                results[id.uuidString] = ScheduledBackupResult(destination: destination, linkedFolder: profile.linkedBackupFolder,
                                                               attemptedAt: attemptedAt, lastSuccess: saved ? lastSuccess : previous?.lastSuccess,
                                                               message: model.statuses[id] ?? (saved ? "Sicherung erstellt." : "Sicherung fehlgeschlagen."),
                                                               snapshot: saved ? current?.lastBackupSnapshot : previous?.snapshot)
            }
            if !finished.isEmpty {
                do {
                    try JSONEncoder().encode(results).write(to: resultsFile(for: profilesFile), options: .atomic)
                    writeError = nil
                } catch { writeError = error }
            }
            if !pending.isEmpty { try await Task.sleep(for: .milliseconds(200)) }
        }
        if let writeError { throw writeError }
    }
}

// MARK: - Interface

@main
struct DirschlBackupEntry {
    @MainActor static func main() {
        if CommandLine.arguments.dropFirst().first == "--trash-local-files" {
            runLocalTrash()
            return
        }
        guard CommandLine.arguments.dropFirst().first == ScheduledBackupService.argument else {
            DirschlBackupApp.main()
            return
        }
        Task {
            do {
                try await ScheduledBackupService.run(profilesFile: BackupModel.profilesFile, interval: ScheduledBackupService.savedInterval) {
                    ScheduledBackupService.isEnabled
                }
            } catch {
                NSLog("%@", error.localizedDescription)
                exit(EXIT_FAILURE)
            }
            exit(EXIT_SUCCESS)
        }
        dispatchMain()
    }

    private static func runLocalTrash() {
        var moved: [[String: String]] = []
        var detail: String?
        do {
            let paths = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
            for path in paths {
                var resultingURL: NSURL?
                try FileManager.default.trashItem(at: URL(fileURLWithPath: path), resultingItemURL: &resultingURL)
                guard let target = resultingURL?.path else {
                    throw AppError("Der Papierkorb hat den Ablageort nicht bestätigt.")
                }
                moved.append(["source":path, "target":target])
            }
        } catch { detail = error.localizedDescription }
        var reply: [String: Any] = ["moved":moved]
        if let detail { reply["error"] = detail }
        if let data = try? JSONSerialization.data(withJSONObject: reply) {
            FileHandle.standardOutput.write(data)
        }
    }
}

private enum BackupAppearance: String, CaseIterable {
    case system, light, dark

    var title: String {
        switch self {
        case .system: localized("System")
        case .light: localized("Hell")
        case .dark: localized("Dunkel")
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }

    var nativeAppearance: NSAppearance? {
        switch self {
        case .system: nil
        case .light: NSAppearance(named: .aqua)
        case .dark: NSAppearance(named: .darkAqua)
        }
    }
}

struct DirschlBackupApp: App {
    @StateObject private var model = BackupModel()
    @StateObject private var keys = KeysVault()
#if DIRSCHL_BACKUP_UPDATER
    @StateObject private var updates = AppUpdates()
#endif
    @AppStorage(FileBrowserSettings.appearanceKey) private var appearance = BackupAppearance.system
    @AppStorage(AppLanguage.preferenceKey) private var language = AppLanguage.system
    @Environment(\.openWindow) private var openWindow

    var body: some Scene {
        WindowGroup("DIRSCHL Backup") {
            BackupWindow(model: model, keys: keys)
                .id(language.resolved())
                .environment(\.locale, Locale(identifier: language.resolved().rawValue))
                .environment(\.layoutDirection, language.resolved() == .ar ? .rightToLeft : .leftToRight)
                .frame(minWidth: 850, minHeight: 610)
                .preferredColorScheme(appearance.colorScheme)
                .onChange(of: appearance, initial: true) { _, value in NSApp.appearance = value.nativeAppearance }
                .task { checkAutomaticBackups() }
#if DIRSCHL_BACKUP_UPDATER
                .task { updates.start(for: model) }
#endif
                .onReceive(Timer.publish(every: 60, on: .main, in: .common).autoconnect()) { _ in checkAutomaticBackups() }
                .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in checkAutomaticBackups() }
        }
        .defaultSize(width: 1060, height: 760)
        .commands {
            CommandGroup(replacing: .appInfo) {
                Button(localized("Über DIRSCHL Backup")) { openWindow(id: "about") }
            }
#if DIRSCHL_BACKUP_UPDATER
            AppUpdateCommands(updates: updates)
#endif
            CommandGroup(replacing: .undoRedo) {
                Button(localized("Rückgängig")) { replayHistory(undo: true) }
                    .keyboardShortcut("z", modifiers: .command)
                Button(localized("Wiederholen")) { replayHistory(undo: false) }
                    .keyboardShortcut("z", modifiers: [.command, .shift])
            }
            CommandGroup(replacing: .help) {
                Button(localized("DIRSCHL Backup Hilfe")) { model.helpGuideTopic = .profiles }
                    .keyboardShortcut("?", modifiers: .command)
            }
            CommandMenu(localized("Arbeitsumgebung")) {
                Button(localized("Arbeitsumgebung speichern"), action: model.saveWorkspace)
                    .keyboardShortcut("s")
                Button(localized("Arbeitsumgebung exportieren …"), action: model.exportWorkspace)
                Button(localized("Arbeitsumgebung importieren …"), action: model.importWorkspace)
                    .disabled(model.hasActiveJobs)
            }
        }
        Window(localized("Über DIRSCHL Backup"), id: "about") {
            BackupAboutView()
                .environment(\.locale, Locale(identifier: language.resolved().rawValue))
                .environment(\.layoutDirection, language.resolved() == .ar ? .rightToLeft : .leftToRight)
                .preferredColorScheme(appearance.colorScheme)
        }
        .defaultPosition(.center)
        .windowResizability(.contentSize)

        SwiftUI.Settings {
            FileBrowserSettings(model: model, keys: keys, helpTarget: model.helpTarget)
                .environment(\.locale, Locale(identifier: language.resolved().rawValue))
                .environment(\.layoutDirection, language.resolved() == .ar ? .rightToLeft : .leftToRight)
                .preferredColorScheme(appearance.colorScheme)
                .onChange(of: appearance, initial: true) { _, value in NSApp.appearance = value.nativeAppearance }
        }
    }

    private func replayHistory(undo: Bool) {
        if let editor = NSApp.keyWindow?.firstResponder as? NSTextView, editor.isEditable {
            if undo { editor.undoManager?.undo() }
            else { editor.undoManager?.redo() }
        } else {
            model.replayFileHistory(undo: undo)
        }
    }

    private func checkAutomaticBackups() {
        model.refreshScheduledResults()
        model.refreshSecurityReports()
        model.maintainServerTrash()
        model.loadDueBackups()
    }
}

private struct BackupAboutView: View {
    private let bundle = Bundle.main
    private let productURL = URL(string: "https://www.dirschl.com/app/dirschl-backup/")!
    private let imprintURL = URL(string: "https://www.dirschl.com/impressum/")!
    private let privacyURL = URL(string: "https://www.dirschl.com/datenschutz/")!
    private let emailURL = URL(string: "mailto:info@dirschl.com")!

    var body: some View {
        VStack(spacing: 16) {
            VStack(spacing: 6) {
                Image(nsImage: NSApp.applicationIconImage)
                    .resizable().frame(width: 72, height: 72).accessibilityHidden(true)
                Text("DIRSCHL Backup").font(.title2.bold())
                if let version = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
                   let build = bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String {
                    Text(localized("Version {0} ({1})", version, build)).foregroundStyle(.secondary)
                }
                Link(localized("DIRSCHL Backup im Web"), destination: productURL).padding(.top, 4)
                Text(localized("Entwickelt von {0}", "Johann Dirschl")).font(.callout)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("DIRSCHL.com GmbH").font(.headline)
                Text("Waldberg 84")
                Text("84571 Reischach")
                Text(localized("Deutschland"))
                Text(localized("Vertreten durch {0}", "Johann Dirschl")).padding(.top, 3)
                Text("Amtsgericht Traunstein · HRB 18130")
                Text(localized("USt-IdNr. {0}", "DE258218256"))
                HStack(spacing: 12) {
                    Link("info@dirschl.com", destination: emailURL)
                    Text("+49 8670 8674004").environment(\.layoutDirection, .leftToRight)
                }
                .padding(.top, 3)
            }
            .textSelection(.enabled)
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))

            HStack(spacing: 16) {
                Link(localized("Impressum"), destination: imprintURL)
                Link(localized("Datenschutz"), destination: privacyURL)
                if let licenses = bundle.url(forResource: "Licenses", withExtension: nil) {
                    Button(localized("Open-Source-Lizenzen")) {
                        NSWorkspace.shared.open(licenses)
                    }
                    .buttonStyle(.link)
                }
            }
            if let copyright = bundle.object(forInfoDictionaryKey: "NSHumanReadableCopyright") as? String {
                Text(copyright).font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(24)
        .frame(width: 470)
    }
}

private struct FileBrowserSettings: View {
    static let confirmDeletionKey = "fileBrowserConfirmDeletion"
    static let appearanceKey = "backupAppearance"
    static let showExtensionsKey = "fileBrowserShowExtensions"
    @ObservedObject var model: BackupModel
    @ObservedObject var keys: KeysVault
    var helpTarget: BackupHelpTarget?
    @AppStorage(AppLanguage.preferenceKey) private var language = AppLanguage.system
    @AppStorage(FileBrowserSettings.confirmDeletionKey) private var confirmDeletion = true
    @AppStorage(FileBrowserSettings.appearanceKey) private var appearance = BackupAppearance.system
    @AppStorage(FileBrowserSettings.showExtensionsKey) private var showExtensions = true
    @AppStorage(ProfileListSearch.preferenceKey) private var searchThreshold = ProfileListSearch.defaultThreshold
    @AppStorage(ScheduledBackupService.enabledKey) private var serviceEnabled = false
    @AppStorage(ScheduledBackupService.intervalKey) private var serviceInterval = ScheduledBackupService.defaultInterval
    @State private var serviceStatus = ScheduledBackupService.agent.status
    @State private var serviceError: String?

    var body: some View {
        Form {
            AccessTransferSettings(model: model, keys: keys, helpTarget: helpTarget)
            Section(localized("Sprache")) {
                Picker(localized("App-Sprache"), selection: $language) {
                    ForEach(AppLanguage.allCases, id: \.self) { Text($0.title).tag($0) }
                }
            }
            Section(localized("Darstellung")) {
                Picker(localized("Erscheinungsbild"), selection: $appearance) {
                    ForEach(BackupAppearance.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                Toggle(localized("Aktuelle Ansicht für alle Profile beibehalten"), isOn: $model.keepsProfilePane)
                    .toggleStyle(.checkbox)
                let searchCount = Binding(get: { max(1, searchThreshold) }, set: { searchThreshold = max(1, $0) })
                let searchLabel = localized("Suchfeld ab dieser Eintragszahl")
                HStack {
                    Text(searchLabel)
                    Spacer(minLength: 12)
                    HStack(spacing: 5) {
                        TextField("", value: searchCount, format: .number.grouping(.never))
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .frame(width: 56)
                            .accessibilityLabel(searchLabel)
                        Stepper(searchLabel, value: searchCount, in: 1...Int.max)
                            .labelsHidden()
                    }
                    .fixedSize()
                }
                .help(localized("Gilt für die Profilübersicht sowie für Profile und Keys in der Kompaktansicht."))
            }
            Section(localized("Dateien und Ordner")) {
                Toggle(localized("Dateiendungen immer anzeigen"), isOn: $showExtensions)
                Toggle(localized("Dauerhaftes Löschen von Dateien und Ordnern bestätigen"), isOn: $confirmDeletion)
            }
            Section(localized("Automatische Sicherung")) {
                Toggle(localized("Sicherungsdienst im Hintergrund"), isOn: Binding(get: { serviceEnabled }, set: setServiceEnabled))
                Stepper(localized("Standardintervall · {0} Tage", serviceInterval),
                        value: $serviceInterval, in: ScheduledBackupService.intervalRange)
                Text(localized("Das Standardintervall gilt für Profile ohne eigenes Intervall. Der Dienst arbeitet bei angemeldetem macOS-Benutzer auch bei geschlossener App."))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                if serviceEnabled && serviceStatus != .enabled {
                    Button(localized("Hintergrunddienst in den macOS-Einstellungen prüfen")) {
                        SMAppService.openSystemSettingsLoginItems()
                    }
                }
                if let serviceError { Text(serviceError).foregroundStyle(.red) }
            }
            .guideHighlight(.schedule, active: helpTarget)
            Section(localized("Malware-Prüfung")) {
                Toggle(localized("Neue Sicherungen mit ClamAV prüfen"), isOn: Binding(
                    get: { model.settings.malwareScanEnabled == true }, set: model.setMalwareScanEnabled))
                    .disabled(model.malwareSetupRunning || (model.malwareScanner?.installed != true && model.settings.malwareScanEnabled != true))
                Text(localized("Prüft lokal gespeicherte Website-Dateien und SQL-Exporte. Funde werden im Sicherungsstand angezeigt."))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                if model.malwareSetupRunning {
                    ProgressView().controlSize(.small)
                } else if let scanner = model.malwareScanner {
                    if scanner.installed {
                        LabeledContent(localized("Signaturen")) {
                            Text(scanner.ready == true ? scanner.version ?? "" : localized("Signaturen fehlen"))
                                .font(.callout)
                                .textSelection(.enabled)
                        }
                        Button(localized("Signaturen aktualisieren")) { model.configureMalwareScanner("malwareSetup") }
                    } else {
                        Text(localized("ClamAV ist auf diesem Mac nicht installiert.")).foregroundStyle(.secondary)
                        if scanner.canInstall {
                            Button(localized("ClamAV installieren")) { model.configureMalwareScanner("malwareInstall", enable: true) }
                        } else {
                            Text(localized("Für die Installation in der App wird Homebrew benötigt."))
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                if let error = model.malwareSetupError { Text(error).font(.callout).foregroundStyle(.red).textSelection(.enabled) }
            }
        }
        .formStyle(.grouped)
        .frame(width: 520, height: 620)
        .padding(20)
        .task { model.configureMalwareScanner("malwareStatus") }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            serviceStatus = ScheduledBackupService.agent.status
        }
    }

    private func setServiceEnabled(_ enabled: Bool) {
        let agent = ScheduledBackupService.agent
        serviceEnabled = enabled
        serviceError = nil
        do {
            if enabled && agent.status != .enabled && agent.status != .requiresApproval { try agent.register() }
            if !enabled && (agent.status == .enabled || agent.status == .requiresApproval) { try agent.unregister() }
        } catch {
            if !enabled || (agent.status != .requiresApproval && agent.status != .enabled) {
                serviceEnabled = false
                serviceError = error.localizedDescription
            }
        }
        serviceStatus = agent.status
    }
}

@MainActor
final class SidebarSortGesture {
    let rows = NSHashTable<SidebarRowTitle.Control>.weakObjects()
    private weak var target: SidebarRowTitle.Control?
    private var edge: ProfileInsertionEdge = .before

    func update(from source: SidebarRowTitle.Control, event: NSEvent) {
        _ = source.enclosingScrollView?.autoscroll(with: event)
        let next = rows.allObjects.first { row in
            row !== source && row.window === source.window && !row.isHiddenOrHasHiddenAncestor
                && row.row?.sortGroup == source.row?.sortGroup
                && row.visibleRect.contains(row.convert(event.locationInWindow, from: nil))
        }
        if target !== next { target?.showInsertion(nil) }
        target = next
        if let next {
            let point = next.convert(event.locationInWindow, from: nil)
            edge = (point.y < next.bounds.midY) == next.isFlipped ? .before : .after
            next.showInsertion(edge)
        }
    }

    func finish(from source: UUID) {
        let row = target?.row
        target?.showInsertion(nil)
        target = nil
        let edge = self.edge
        if let row { DispatchQueue.main.async { row.move(source, edge) } }
    }

    func cancel() {
        target?.showInsertion(nil)
        target = nil
    }
}

struct SidebarRowTitle: NSViewRepresentable {
    fileprivate struct FileDrop {
        let token: UUID
        let target: String
        let copy: ([ManagerDrag]) -> Void
    }

    let id: UUID
    let sorting: SidebarSortGesture
    let title: String
    let sortGroup: String?
    let isGroupHeader: Bool
    fileprivate var fileDrop: FileDrop?
    let select: () -> Void
    let move: (UUID, ProfileInsertionEdge) -> Void

    init(id: UUID, sorting: SidebarSortGesture, title: String, sortGroup: String? = nil, isGroupHeader: Bool = false,
         select: @escaping () -> Void,
         move: @escaping (UUID, ProfileInsertionEdge) -> Void) {
        self.id = id
        self.sorting = sorting
        self.title = title
        self.sortGroup = sortGroup
        self.isGroupHeader = isGroupHeader
        self.select = select
        self.move = move
    }

    fileprivate init(id: UUID, sorting: SidebarSortGesture, title: String, fileDrop: FileDrop?,
                     select: @escaping () -> Void, move: @escaping (UUID, ProfileInsertionEdge) -> Void) {
        self.init(id: id, sorting: sorting, title: title, select: select, move: move)
        self.fileDrop = fileDrop
    }

    func makeNSView(context: Context) -> Control {
        let button = Control()
        button.isBordered = false
        button.focusRingType = .none
        button.alignment = .left
        button.font = isGroupHeader ? .systemFont(ofSize: NSFont.smallSystemFontSize, weight: .semibold)
                                    : .systemFont(ofSize: NSFont.systemFontSize)
        if isGroupHeader { button.contentTintColor = .secondaryLabelColor }
        button.lineBreakMode = .byTruncatingMiddle
        button.target = button
        button.action = #selector(Control.selectRow)
        return button
    }

    func updateNSView(_ button: Control, context: Context) {
        if (button.row?.fileDrop != nil) != (fileDrop != nil) {
            if fileDrop != nil { button.registerForDraggedTypes([ManagerDrag.pasteboardType]) }
            else { button.unregisterDraggedTypes() }
        }
        button.row = self
        sorting.rows.add(button)
        button.updateTitle()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Control, context: Context) -> CGSize? {
        CGSize(width: proposal.width ?? nsView.intrinsicContentSize.width, height: 24)
    }

    final class Control: NSButton {
        private enum Target { case before, after, files }
        private var dropTarget: Target? { didSet { updateTitle(); needsDisplay = true } }
        private var dragStart: NSPoint?
        private var isSorting = false
        var row: SidebarRowTitle?

        @objc func selectRow() { row?.select() }

        func updateTitle() {
            guard let row else { return }
            title = dropTarget == .files ? row.fileDrop.map { row.title + " → " + $0.target } ?? row.title : row.title
        }

        override func draw(_ dirtyRect: NSRect) {
            if dropTarget == .files {
                NSColor.controlAccentColor.withAlphaComponent(0.18).setFill()
                NSBezierPath(roundedRect: bounds, xRadius: 4, yRadius: 4).fill()
            }
            super.draw(dirtyRect)
            if dropTarget == .before || dropTarget == .after {
                let top = isFlipped ? bounds.minY : bounds.maxY - 2
                let bottom = isFlipped ? bounds.maxY - 2 : bounds.minY
                NSColor.controlAccentColor.setFill()
                NSBezierPath(rect: NSRect(x: bounds.minX, y: dropTarget == .before ? top : bottom,
                                         width: bounds.width, height: 2)).fill()
            }
        }

        override func mouseDown(with event: NSEvent) {
            dragStart = event.locationInWindow
            isSorting = false
            window?.makeFirstResponder(self)
        }

        override func mouseUp(with event: NSEvent) {
            defer { dragStart = nil }
            if isSorting, let row {
                isSorting = false
                row.sorting.update(from: self, event: event)
                row.sorting.finish(from: row.id)
                return
            }
            if dragStart != nil, bounds.contains(convert(event.locationInWindow, from: nil)) { selectRow() }
        }

        override func mouseDragged(with event: NSEvent) {
            guard let start = dragStart, let row else { return }
            let point = event.locationInWindow
            guard isSorting || hypot(point.x - start.x, point.y - start.y) >= 4 else { return }
            isSorting = true
            row.sorting.update(from: self, event: event)
        }

        override func cancelOperation(_ sender: Any?) {
            dragStart = nil
            isSorting = false
            row?.sorting.cancel()
        }

        func showInsertion(_ edge: ProfileInsertionEdge?) {
            dropTarget = edge.map { $0 == .before ? .before : .after }
        }

        override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { draggingUpdated(sender) }

        override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
            if let row, let drop = row.fileDrop,
               let source = ManagerDrag.combined(ManagerDrag.read(from: sender.draggingPasteboard))?.source,
               source.profileID != row.id, source.token == drop.token {
                dropTarget = .files
                return .copy
            }
            dropTarget = nil
            return []
        }

        override func draggingExited(_ sender: NSDraggingInfo?) { dropTarget = nil }

        override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool { !draggingUpdated(sender).isEmpty }

        override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
            dropTarget = nil
            guard let row, let drop = row.fileDrop else { return false }
            let files = ManagerDrag.read(from: sender.draggingPasteboard)
            guard let source = ManagerDrag.combined(files)?.source,
                  source.profileID != row.id, source.token == drop.token else { return false }
            DispatchQueue.main.async { drop.copy(files) }
            return true
        }
    }
}

private struct WebsiteActionLabel: View {
    let action: SnapshotAction
    let side: CGFloat
    var active = false

    var body: some View {
        Label(action.title, systemImage: action.symbol)
            .labelStyle(.iconOnly)
            .font(.system(size: 26))
            .symbolRenderingMode(.monochrome)
            .foregroundStyle(active ? Color.blue : .primary)
            .frame(width: side, height: side)
            .contentShape(Rectangle())
    }
}

private struct LocalWebsiteAction: View {
    @ObservedObject var model: BackupModel
    let profile: Profile
    var snapshot: Snapshot? = nil
    let side: CGFloat

    var body: some View {
        let preview = model.websitePreviews[profile.id]
        let loading = model.websitePreviewLoads[profile.id] != nil
        let ownsPreview = snapshot.map { $0.id == preview?.snapshot } ?? true
        let ready = preview?.url != nil && preview?.stopping == false && ownsPreview
        let waiting = ownsPreview && (preview.map { $0.url == nil || $0.stopping } ?? loading)
        ZStack {
            Button {
                if let snapshot { model.openWebsitePreview(snapshot, for: profile) }
                else { model.openLatestWebsitePreview(for: profile) }
            } label: {
                WebsiteActionLabel(action: .local, side: side, active: ready)
                    .opacity(waiting ? 0 : 1)
            }
            .buttonStyle(.borderless)
            .disabled(waiting || (preview != nil && !ownsPreview) || (preview == nil && model.destination(for: profile).isEmpty))
            .help(snapshot == nil ? localized("Neuesten geeigneten Sicherungsstand lokal im Browser öffnen.")
                                 : localized("Diesen Stand als lokale Arbeitskopie im Browser öffnen."))
            if waiting {
                ProgressView().controlSize(.small).allowsHitTesting(false)
                    .accessibilityLabel(localized("Lokale Vorschau wird vorbereitet …"))
            }
        }
        .contentShape(Rectangle())
        .contextMenu {
            if preview != nil || loading {
                Button(localized("Beenden"), systemImage: "stop.circle") { model.stopWebsitePreview(for: profile.id) }
            }
            Button(localized("Aktuellste Sicherung laden"), systemImage: "arrow.clockwise") {
                model.openLatestWebsitePreview(for: profile, reload: true)
            }
            .disabled(loading || model.destination(for: profile).isEmpty)
        }
    }
}

fileprivate struct ProfileOverviewRow: Identifiable {
    let profile: Profile
    let archive: ProfileArchiveOverview?
    let measurement: ProfileArchiveMeasurement?
    let count: Int?
    let latest: Date?
    let next: Date?
    var unencryptedCount: Int? = nil
    var encryptedCount: Int? = nil

    var id: UUID { profile.id }
    var name: String { profile.name }
    var connection: String { profile.fileTransport.label }
    var exclusions: Int {
        (profile.excludedFolders?.count ?? 0) + (profile.excludedFiles?.count ?? 0)
            + profile.excludes.split(whereSeparator: \.isNewline)
            .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }.count
    }
    var scope: String {
        guard profile.supportsBackups else { return localized("Nur Dateizugang") }
        switch profile.configuredBackupContent {
        case .database: return ProfileBackupContent.database.title
        case .files: return exclusions > 0 ? localized("Dateien") : localized("Alle Ordner")
        case .all: return exclusions > 0 ? localized("Dateien + DB") : localized("Alle Ordner + DB")
        }
    }
    var countForSort: Int { count ?? -1 }
    static func countText(_ count: Int?) -> String {
        guard let count, count > 0 else { return "—" }
        return count.formatted(.number.locale(AppLocalization.locale))
    }
    var dateForSort: Date { latest ?? .distantPast }
    var nextForSort: Date { next ?? .distantFuture }
    var spaceForSort: Int64 { measurement?.bytes ?? -1 }
}

private struct ProfileBackupStorageTotal {
    let bytes: Int64?
    let unmeasuredProfiles: Int
    let includesLastMeasurements: Bool

    init(rows: [ProfileOverviewRow]) {
        var storage: [String: (measurement: ProfileArchiveMeasurement, current: Bool)] = [:]
        var unmeasured = 0
        for row in rows where row.profile.supportsBackups && row.archive?.status != .noDestination {
            guard let measurement = row.measurement, measurement.bytes >= 0,
                  let id = measurement.storageID else {
                unmeasured += 1
                continue
            }
            let current = row.archive?.status == .available
            if let existing = storage[id],
               existing.measurement.time > measurement.time
               || (existing.measurement.time == measurement.time && existing.current && !current) {
                continue
            }
            storage[id] = (measurement, current)
        }
        let total = storage.values.reduce(Int64.zero) { total, entry in
            let (sum, overflow) = total.addingReportingOverflow(entry.measurement.bytes)
            return overflow ? .max : sum
        }
        bytes = storage.isEmpty && unmeasured > 0 ? nil : total
        unmeasuredProfiles = unmeasured
        includesLastMeasurements = storage.values.contains { !$0.current }
    }
}

struct ProfileListSearch {
    static let preferenceKey = "profileListSearchThreshold"
    static let defaultThreshold = 20
    private let filter: BrowserNameFilter

    init(_ text: String) { filter = BrowserNameFilter(text) }

    var isActive: Bool { filter.isActive }

    func showsField(count: Int, threshold: Int) -> Bool {
        isActive || count >= max(1, threshold)
    }

    func matches(_ profile: Profile) -> Bool {
        matches(name: profile.name, group: localized(profile.group))
            || filter.matches(profile.host)
            || (profile.publicWebsiteURL?.host).map(filter.matches) == true
    }

    func matches(_ key: VaultEntry) -> Bool {
        matches(name: key.name, group: key.group.isEmpty ? localized("Ohne Gruppe") : key.group)
    }

    private func matches(name: String, group: String) -> Bool {
        filter.matches(name) || filter.matches(group)
    }
}

private struct ProfileListSearchField: View {
    let title: String
    @Binding var text: String

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
            TextField(title, text: $text)
                .textFieldStyle(.plain)
                .onExitCommand { text = "" }
            if !text.isEmpty {
                Button { text = "" } label: {
                    Label(localized("Suche leeren"), systemImage: "xmark.circle.fill")
                        .labelStyle(.iconOnly)
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help(localized("Suche leeren"))
            }
        }
        .padding(.horizontal, 7)
        .frame(height: 25)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 5))
        .overlay {
            RoundedRectangle(cornerRadius: 5).strokeBorder(.quaternary).allowsHitTesting(false)
        }
    }
}

private struct ProfileOverviewView: View {
    @ObservedObject var model: BackupModel
    @Binding var sort: [KeyPathComparator<ProfileOverviewRow>]
    var open: (ProfilePane, Profile) -> Void
    @Environment(\.colorScheme) private var colorScheme
    @AppStorage(ProfileListSearch.preferenceKey) private var searchThreshold = ProfileListSearch.defaultThreshold
    @AppStorage(ScheduledBackupService.enabledKey) private var backgroundServiceEnabled = false
    @AppStorage(ScheduledBackupService.intervalKey) private var defaultBackupInterval = ScheduledBackupService.defaultInterval
    @State private var refreshID = UUID()
    @State private var refreshing = false
    @State private var now = Date()
    @State private var searchText = ""

    private var rows: [ProfileOverviewRow] {
        model.settings.profiles.map { profile in
            let archive = model.archiveOverview(for: profile)
            let cachedCounts = profile.supportsBackups && archive == nil ? model.archiveHistoryCounts(for: profile) : nil
            let count = archive?.count ?? cachedCounts.map { $0.unencrypted + $0.encrypted }
            let knownDate = model.latestBackupDate(for: profile)
            let listed = archive?.latest.flatMap(Snapshot.parseDate)
            let latest = archive?.historyComplete == true ? listed : [listed, knownDate].compactMap { $0 }.max()
            let next = model.nextScheduledBackup(for: profile, defaultDays: defaultBackupInterval,
                                                backgroundEnabled: backgroundServiceEnabled)
            return ProfileOverviewRow(profile: profile, archive: archive, measurement: model.archiveMeasurement(for: profile),
                                      count: count, latest: latest, next: next,
                                      unencryptedCount: archive?.unencryptedCount ?? cachedCounts?.unencrypted,
                                      encryptedCount: archive?.encryptedCount ?? cachedCounts?.encrypted)
        }.sorted(using: sort)
    }

    var body: some View {
        let overviewRows = rows
        let search = ProfileListSearch(searchText)
        let visibleRows = overviewRows.filter { search.matches($0.profile) }
        let revision = model.workspaceRevision
        let columns = Binding(
            get: { model.workspace.profileOverviewColumns ?? TableColumnCustomization() },
            set: { updated in
                guard model.workspaceRevision == revision else { return }
                model.workspace.profileOverviewColumns = updated
            }
        )
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(localized("Profilübersicht")).font(.title2.weight(.semibold))
                    if search.showsField(count: overviewRows.count, threshold: searchThreshold) {
                        ProfileListSearchField(title: localized("Profile suchen"), text: $searchText)
                            .frame(width: 220)
                    }
                }
                Spacer()
                storageTotal(ProfileBackupStorageTotal(rows: overviewRows))
                if model.canUnlockOverview {
                    Button(localized("Verschlüsselte Stände laden"), systemImage: "lock.open") {
                        model.unlockProfileOverview()
                        if !model.canUnlockOverview { refreshID = UUID() }
                    }
                }
                if refreshing {
                    ProgressView().controlSize(.small).accessibilityLabel(localized("Sicherungsdaten werden geladen"))
                }
                Button(localized("Sicherungsdaten aktualisieren"), systemImage: "arrow.clockwise") { refreshID = UUID() }
                    .labelStyle(.iconOnly)
                    .help(localized("Sicherungsdaten aktualisieren"))
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 16)
            Divider()
            Table(visibleRows, sortOrder: $sort, columnCustomization: columns) {
                TableColumn(localized("Profil"), value: \.name) { row in
                    Button { open(.files, row.profile) } label: {
                        HStack(spacing: 6) {
                            ProfileKindIcon(kind: row.profile.kindForDisplay, size: 28)
                                .foregroundStyle(.secondary)
                                .help(row.profile.kindForDisplay.title)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(row.name)
                                    .fontWeight(.medium)
                                    .foregroundStyle(colorScheme == .dark ? Color.white : Color.primary)
                                    .lineLimit(1)
                                Text(localized(row.profile.group)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                            Spacer(minLength: 0)
                            if model.backupJob(for: row.id) != nil || model.pendingBackupStarts.contains(row.id) {
                                ProgressView().controlSize(.small).accessibilityLabel(localized("Sicherung läuft"))
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.borderless)
                    .help(localized("Dateien öffnen"))
                }.width(min: 138, ideal: 152)
                    .customizationID("profile").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Verbindung"), value: \.connection) { row in
                    overviewCell(.profile, for: row.profile) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(row.connection)
                            if row.profile.connectorCheckAddress != nil {
                                HStack(spacing: 4) {
                                    if row.profile.connectorNeedsUpdate { Image(systemName: "arrow.up.circle.fill") }
                                    if model.checkingConnectors.contains(row.id) && row.profile.checkedConnector == nil {
                                        Text(localized("Verbindung wird geprüft …")).lineLimit(1)
                                    } else if let check = row.profile.checkedConnector, check.status.version == nil {
                                        Text(localized("Ohne Versionsangabe")).lineLimit(1)
                                    } else {
                                        Text(row.profile.connectorVersionLabel).lineLimit(1)
                                    }
                                }
                                .font(.caption)
                                .foregroundStyle(row.profile.connectorNeedsUpdate ? Color.orange : .secondary)
                            }
                        }
                    }
                    .contextMenu {
                        if row.profile.connectorCheckAddress != nil {
                            Button(localized("Connector-Version am Server prüfen")) { model.checkConnector(for: row.profile) }
                            .disabled(model.checkingConnectors.contains(row.id))
                        }
                    }
                }
                    .width(min: 114, ideal: 154)
                    .customizationID("connection").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Sicherungsumfang"), value: \.scope) { row in
                    if row.profile.supportsBackups {
                        overviewCell(.scope, for: row.profile) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(row.scope).lineLimit(1)
                                if row.exclusions > 0 {
                                    Text(localized("Ausschlüsse · {0}", row.exclusions)).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                    } else {
                        Text(row.scope).foregroundStyle(.secondary)
                    }
                }.width(min: 115, ideal: 119)
                    .customizationID("scope").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Sicherungsstände"), value: \.countForSort) { row in
                    overviewCell(.scope, for: row.profile) {
                        HStack(spacing: 8) {
                            snapshotCount(row.unencryptedCount, systemImage: "lock.open", title: localized("Unverschlüsselte Stände"))
                            snapshotCount(row.encryptedCount, systemImage: row.archive?.needsPassword == true ? "lock.fill" : "lock",
                                          title: localized("Verschlüsselte Stände"),
                                          detail: row.archive?.historyError.map(AppLocalization.message)
                                            ?? (row.archive?.needsPassword == true ? localized("Verschlüsselte Stände laden") : nil))
                        }
                    }
                }.width(min: 108, ideal: 114)
                    .customizationID("snapshotCount").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Letzte Sicherung"), value: \.dateForSort) { row in
                    overviewCell(.scope, for: row.profile) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(row.latest.map(AppLocalization.date) ?? "—").lineLimit(1)
                            if let bytes = row.archive?.snapshotBytes {
                                Text(localized("{0} im Sicherungsstand", ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)))
                                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                    }
                }.width(min: 118, ideal: 128)
                    .customizationID("lastBackup").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Nächste Sicherung"), value: \.nextForSort) { row in
                    overviewCell(.scope, for: row.profile) {
                        if let next = row.next {
                            let overdue = next <= now
                            VStack(alignment: .leading, spacing: 2) {
                                Text(next == .distantPast ? localized("Fällig") : AppLocalization.date(next)).lineLimit(1)
                                if overdue && next != .distantPast {
                                    Text(localized("Überfällig")).font(.caption).lineLimit(1)
                                }
                            }
                            .foregroundStyle(overdue ? Color(nsColor: .systemRed) : .primary)
                        } else {
                            Text("—").foregroundStyle(.secondary)
                        }
                    }
                }.width(min: 118, ideal: 128)
                    .customizationID("nextBackup").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Speicherplatz"), value: \.spaceForSort) { row in
                    overviewCell(.restore, for: row.profile) { storage(row) }
                }.width(min: 141, ideal: 147)
                    .customizationID("storage").disabledCustomizationBehavior(.visibility)
                TableColumn(localized("Website")) { row in
                    websiteActions(row.profile)
                }.width(min: 88, ideal: 92)
                    .customizationID("website").disabledCustomizationBehavior(.visibility)
            }
            .environment(\.defaultMinListRowHeight, 42)
            .overlay {
                if model.settings.profiles.isEmpty {
                    ContentUnavailableView(localized("Keine Profile"), systemImage: "externaldrive")
                } else if visibleRows.isEmpty {
                    Text(localized("Keine Treffer.")).foregroundStyle(.secondary).allowsHitTesting(false)
                }
            }
        }
        .task(id: model.profileOverviewKey + [refreshID.uuidString]) {
            refreshing = true
            await model.loadProfileOverview()
            if !Task.isCancelled { refreshing = false }
        }
        .task(id: refreshID) { await model.refreshConnectorOverview() }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didMountNotification)) { refreshVolume($0) }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didUnmountNotification)) { refreshVolume($0) }
        .onReceive(Timer.publish(every: 60, on: .main, in: .common).autoconnect()) { now = $0 }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in now = .now }
    }

    private func overviewCell<Content: View>(_ pane: ProfilePane, for profile: Profile,
                                             @ViewBuilder label: () -> Content) -> some View {
        Button {
            open(pane, profile)
        } label: {
            label().frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .help(localized(pane.rawValue))
    }

    private func snapshotCount(_ count: Int?, systemImage: String, title: String, detail: String? = nil) -> some View {
        let text = ProfileOverviewRow.countText(count)
        return HStack(spacing: 4) {
            Image(systemName: systemImage).accessibilityHidden(true)
            Text(text).monospacedDigit()
        }
        .frame(minWidth: 42, alignment: .leading)
        .foregroundStyle(count == nil && detail == nil ? .secondary : .primary)
        .accessibilityLabel(title)
        .accessibilityValue(text)
        .help(detail ?? title)
    }

    private func websiteActions(_ profile: Profile) -> some View {
        HStack(spacing: 4) {
            if profile.kindForDisplay.supportsLocalPreview || model.websitePreviews[profile.id] != nil {
                LocalWebsiteAction(model: model, profile: profile, side: 38)
            }
            if let url = profile.publicWebsiteURL {
                Link(destination: url) {
                    WebsiteActionLabel(action: .online, side: 38)
                }
                .help(localized("Online öffnen · {0}", url.absoluteString))
            }
        }
        .buttonStyle(.borderless)
    }

    private func storageTotal(_ total: ProfileBackupStorageTotal) -> some View {
        VStack(alignment: .trailing, spacing: 2) {
            Text(localized("Speicherbedarf aller Backups")).font(.caption).foregroundStyle(.secondary)
            Text(total.bytes.map { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) } ?? "—")
                .font(.body.weight(.semibold)).monospacedDigit()
            if total.unmeasuredProfiles > 0 {
                Text(localized("Profile ohne Messwert · {0}", total.unmeasuredProfiles))
                    .font(.caption2).foregroundStyle(.secondary)
            }
            if total.includesLastMeasurements {
                Text(localized("Mit zuletzt gemessenen Werten")).font(.caption2).foregroundStyle(.secondary)
            }
        }
        .help(localized("Gemeinsam genutzte Sicherungsordner und Abbilder zählen einmal. Gemeinsam genutzte APFS-Blöcke können mehrfach zählen."))
    }

    private func refreshVolume(_ notification: Notification) {
        guard let volume = notification.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
        let mount = volume.standardizedFileURL.path
        if model.settings.profiles.contains(where: {
            let target = model.destination(for: $0)
            return target == mount || target.hasPrefix(mount + "/")
        }) {
            refreshID = UUID()
        }
    }

    private func storage(_ row: ProfileOverviewRow) -> some View {
        let issue = switch row.archive?.status {
        case .offline: localized("Ziel nicht verbunden")
        case .noDestination: localized("Kein Sicherungsziel")
        case .unavailable: localized("Ziel nicht verfügbar")
        default: ""
        }
        return VStack(alignment: .leading, spacing: 2) {
            if !issue.isEmpty {
                Text(issue).lineLimit(1).foregroundStyle(.secondary)
            }
            if let measurement = row.measurement {
                let size = ByteCountFormatter.string(fromByteCount: measurement.bytes, countStyle: .file)
                if issue.isEmpty {
                    Text(size).monospacedDigit()
                    Text(measurement.backingImage == true ? localized("Abbild gesamt") : AppLocalization.date(measurement.time))
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                } else {
                    Text(localized(measurement.backingImage == true ? "Abbild zuletzt · {0}" : "Zuletzt gemessen · {0}", size))
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            } else if issue.isEmpty {
                Text("—").foregroundStyle(.secondary)
            }
        }
        .help(row.archive?.detail.map(AppLocalization.message) ?? row.measurement.map { measurement in
            let date = AppLocalization.date(measurement.time)
            if measurement.backingImage == true {
                return localized("Gesamtes Abbild, gemessen am {0}. Darin können weitere Daten und bereits freigegebene Blöcke liegen.", date)
            }
            return localized("Gemessen am {0}. Gemeinsam genutzte APFS-Blöcke können mehrfach zählen.", date)
        } ?? localized("Speicherplatz"))
    }
}

private struct BackupWindow: View {
    @ObservedObject var model: BackupModel
    @ObservedObject var keys: KeysVault
    @Environment(\.openSettings) private var openSettings
    @Environment(\.displayScale) private var displayScale
    @AppStorage(ProfileListSearch.preferenceKey) private var searchThreshold = ProfileListSearch.defaultThreshold
    @State private var destinationRequest: DestinationRequest?
    @State private var securitySnapshotIDs: [UUID: String] = [:]
    @State private var securityNoticeID = UUID()
    @State private var profileSort = SidebarSortGesture()
    @State private var profileGroupSort = SidebarSortGesture()
    @State private var sidebarSection = SidebarSection.profiles
    @State private var keySelection = KeysSelection()
    @State private var profileSearchText = ""
    @State private var keySearchText = ""
    @State private var overviewSort = [KeyPathComparator(\ProfileOverviewRow.name, comparator: .localizedStandard)]

    private static let minimumSidebarWidth: Double = 205
    private static let defaultSidebarWidth: Double = 290
    private static let maximumSidebarWidth: Double = 420

    private enum SidebarSection: Hashable { case profiles, keys }

    private struct DestinationRequest: Identifiable {
        let id = UUID()
        var profileID: UUID?
    }

    private var sidebarMode: Binding<ProfileSidebarMode> {
        Binding(get: { model.workspace.profileSidebarMode ?? .compact }, set: { mode in
            if (model.workspace.profileSidebarMode ?? .compact) != mode { model.workspace.profileSidebarMode = mode }
        })
    }

    private var sidebarVisibility: Binding<NavigationSplitViewVisibility> {
        Binding(get: { sidebarMode.wrappedValue == .compact ? .all : .detailOnly }, set: { visibility in
            guard sidebarMode.wrappedValue != .overview else { return }
            sidebarMode.wrappedValue = visibility == .detailOnly ? .hidden : .compact
        })
    }

    private var sidebarWidth: Binding<Double?> {
        Binding(get: {
            let width = model.workspace.profileSidebarWidth ?? Self.defaultSidebarWidth
            return min(Self.maximumSidebarWidth, max(Self.minimumSidebarWidth, width))
        }, set: { width in
            guard sidebarMode.wrappedValue == .compact else { return }
            model.workspace.profileSidebarWidth = width
        })
    }

    private func profilesList(search: ProfileListSearch) -> some View {
        let groups = Dictionary(grouping: model.settings.profiles.filter(search.matches), by: \.group)
        return List(selection: $model.selection) {
            ForEach(model.profileGroups.filter { groups[$0] != nil }, id: \.self) { group in
                let profiles = groups[group] ?? []
                Section {
                    ForEach(profiles) { profile in
                        HStack(spacing: 0) {
                            let badge = model.securityBadge(for: profile)
                            Button {
                                securitySnapshotIDs[profile.id] = badge.snapshot
                                open(.security, for: profile)
                                securityNoticeID = UUID()
                            } label: {
                                Image(systemName: badge.symbol)
                                    .foregroundStyle(badge.status.color)
                                    .frame(width: 19, height: 20)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.borderless)
                            .accessibilityLabel(localized("Sicherheit"))
                            .accessibilityValue(badge.status.title)
                            .help(badge.status.title)
                            .padding(.trailing, 5)
                            SidebarRowTitle(id: profile.id, sorting: profileSort, title: profile.name,
                                fileDrop: profile.acceptsFileUploads ? SidebarRowTitle.FileDrop(
                                    token: model.dragToken, target: "/" + model.profileView(profile.id).serverPath,
                                    copy: { receiveProfileDrop($0, on: profile) }) : nil,
                                select: { model.selection = profile.id },
                                move: { source, edge in model.moveProfile(source, relativeTo: profile.id, edge: edge) })
                                .frame(maxWidth: .infinity, alignment: .leading)
                            sidebarNumber(for: profile)
                        }
                        .tag(profile.id)
                        .contextMenu {
                            Button(localized("Profil")) { open(.profile, for: profile) }
                            Button(localized("Notizen")) { open(.notes, for: profile) }
                            Button(localized("Dateien")) { open(.files, for: profile) }
                            Button(localized("Sicherheit")) { open(.security, for: profile) }
                            Button(localized("Wiederherstellen")) { open(.restore, for: profile) }
                            if profile.supportsServerTrash {
                                Button(localized("Papierkorb anzeigen")) { open(.trash, for: profile) }
                            }
                            Button(localized("Verbindung prüfen")) {
                                open(.profile, for: profile)
                                model.helpTarget = .check
                                model.launch("probe", profile: profile)
                            }
                            .disabled(!model.canLaunch("probe", profile: profile))
                            if let job = model.backupJob(for: profile.id) {
                                Button(job.pausing ? localized("Wird pausiert …") : localized("Pausieren")) { model.pauseBackup(profile.id) }
                                    .disabled(job.pausing)
                            } else {
                                Button(profile.pausedBackup == true ? localized("Fortsetzen") : localized("Jetzt sichern")) {
                                    model.selection = profile.id
                                    startBackup(profile)
                                }
                                .disabled(!model.canStartBackup(for: profile))
                            }
                            Divider()
                            Button(localized("Profil duplizieren")) { model.duplicateProfile(profile.id) }
                            Button(localized("Profil löschen …"), role: .destructive) { model.confirmDelete(profile) }
                                .disabled(model.job(for: profile.id) != nil || model.websitePreviews[profile.id] != nil)
                        }
                    }
                } header: {
                    if let first = profiles.first {
                        SidebarRowTitle(id: first.id, sorting: profileGroupSort, title: localized(group),
                            isGroupHeader: true, select: {},
                            move: { source, edge in model.moveProfileGroup(containing: source, relativeTo: group, edge: edge) })
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
        }
        .overlay {
            if search.isActive && groups.isEmpty {
                Text(localized("Keine Treffer.")).foregroundStyle(.secondary).allowsHitTesting(false)
            }
        }
    }

    private func sidebarAddLabel(_ title: String) -> some View {
        HStack(spacing: 4) {
            Image(systemName: "plus").imageScale(.small).accessibilityHidden(true)
            Text(title)
        }
    }

    var body: some View {
        NavigationSplitView(columnVisibility: sidebarVisibility) {
            let showingKeys = sidebarSection == .keys
            let searchText = showingKeys ? $keySearchText : $profileSearchText
            let search = ProfileListSearch(searchText.wrappedValue)
            let entryCount = showingKeys ? keys.archive?.entries.count ?? 0 : model.settings.profiles.count
            VStack(spacing: 0) {
                if search.showsField(count: entryCount, threshold: searchThreshold) {
                    ProfileListSearchField(title: showingKeys ? localized("Keys suchen") : localized("Profile suchen"), text: searchText)
                        .padding(.horizontal, 12)
                        .padding(.top, 8)
                }
                Picker(localized("Seitenleiste"), selection: $sidebarSection) {
                    Text(localized("Profile")).tag(SidebarSection.profiles)
                    Text(localized("Keys")).tag(SidebarSection.keys)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .guideHighlight(.keys, active: model.helpTarget)
                if showingKeys {
                    KeysSidebar(vault: keys, selection: $keySelection, search: search)
                } else {
                    profilesList(search: search).guideHighlight(.groups, active: model.helpTarget)
                }
            }
            .navigationTitle(sidebarSection == .keys ? localized("Keys") : localized("Websites"))
            .background {
                WorkspaceSplitPosition(position: sidebarWidth, measurement: .points)
                    .id(model.workspaceRevision)
            }
            .navigationSplitViewColumnWidth(min: Self.minimumSidebarWidth,
                                            ideal: sidebarWidth.wrappedValue ?? Self.defaultSidebarWidth,
                                            max: Self.maximumSidebarWidth)
            .toolbar(removing: .sidebarToggle)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                VStack(spacing: 0) {
                    Divider()
                    if sidebarSection == .profiles {
                        TimelineView(.everyMinute) { time in
                            batchBackupButton(overdue: model.hasOverdueBatchProfile(at: time.date))
                        }
                        .guideHighlight(.batch, active: model.helpTarget)
                        .disabled(!model.canStartBackupBatch)
                        .help(localized("Alle für automatische Sicherungen freigegebenen Profile sofort sichern. Das gilt auch für aktuelle Sicherungen."))
                        .accessibilityValue(model.isStartingBackupBatch ? localized("Sicherungen starten") : "")
                        .padding(.horizontal, 12)
                        .padding(.top, 8 + 2 / displayScale)
                        if model.backupBatchWaitingForKeychainCount > 0 {
                            Button(localized("Zugangsdaten freigeben · {0}", model.backupBatchWaitingForKeychainCount),
                                   systemImage: "lock", action: model.authorizeBackupBatch)
                                .buttonStyle(.borderless)
                                .disabled(!model.canAuthorizeBackupBatch)
                                .help(localized("Startet die ausstehenden Profile nach der Freigabe im macOS-Schlüsselbund."))
                                .padding(.horizontal, 12)
                                .padding(.top, 4)
                        }
                    }
                    HStack(spacing: 7) {
                        Menu {
                            Button(localized("Neues Profil")) {
                                sidebarSection = .profiles
                                profileSearchText = ""
                                model.addProfile()
                            }
                            Button(localized("FileZilla-Profile importieren …")) {
                                sidebarSection = .profiles
                                model.importProfiles(fileZilla: true)
                            }
                            Button(localized("DIRSCHL-Profile importieren …")) {
                                sidebarSection = .profiles
                                model.importProfiles(fileZilla: false)
                            }
                            Button(localized("Profile exportieren …"), action: model.exportProfiles)
                            Divider()
                            Button(localized("Ausgewähltes Profil löschen …"), role: .destructive) {
                                if let profile = model.selectedProfile { model.confirmDelete(profile) }
                            }
                            .disabled(sidebarSection != .profiles || (model.selectedProfile.map { model.job(for: $0.id) != nil } ?? true))
                        } label: { sidebarAddLabel(localized("Profil")) }
                        .menuIndicator(.hidden)
                        .fixedSize()
                        .guideHighlight(.profiles, active: model.helpTarget)
                        Button {
                            sidebarSection = .keys
                            if keys.archive == nil { keys.load() }
                            if let archive = keys.archive {
                                keySearchText = ""
                                keySelection.startNew(in: keySelection.selected.flatMap(archive.entry)?.group ?? "")
                            }
                        } label: { sidebarAddLabel(localized("Key")) }
                        .fixedSize()
                        .help(localized("Neuer Key"))
                        Spacer(minLength: 0)
                        if sidebarSection == .profiles {
                            Button { destinationRequest = DestinationRequest() } label: {
                                ViewThatFits(in: .horizontal) {
                                    Label(localized("Ziel"), systemImage: "externaldrive").fixedSize()
                                    Image(systemName: "externaldrive")
                                }
                            }
                            .accessibilityLabel(localized("Ziel"))
                            .help(localized("Ziel"))
                            .guideHighlight(.destination, active: model.helpTarget)
                        }
                    }
                    .buttonStyle(.borderless)
                    .padding(.horizontal, 10)
                    .padding(.top, 9)
                    .padding(.bottom, 22)
                }
                .background(.bar)
            }
        } detail: {
            if sidebarMode.wrappedValue == .overview {
                ProfileOverviewView(model: model, sort: $overviewSort) { pane, profile in
                    open(pane, for: profile)
                    sidebarMode.wrappedValue = .compact
                }
                .id(model.workspaceRevision)
            } else if sidebarMode.wrappedValue == .compact && sidebarSection == .keys {
                KeysDetail(vault: keys, selection: $keySelection)
            } else if let profile = model.selectedProfile {
                ProfileDetail(profile: profileBinding(profile), model: model, pane: paneBinding(for: profile),
                              securitySnapshotID: Binding(get: { securitySnapshotIDs[profile.id] },
                                                          set: { securitySnapshotIDs[profile.id] = $0 }),
                              securityNoticeID: securityNoticeID,
                              startBackup: { startBackup(profile) })
                    .id([profile.id, model.workspaceRevision])
            } else {
                ContentUnavailableView(localized("Website auswählen"), systemImage: "globe", description: Text(localized("Lege ein Profil für eine Website an.")))
            }
        }
        .onChange(of: sidebarMode.wrappedValue) { _, mode in
            if mode != .compact { sidebarSection = .profiles }
        }
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker(localized("Profilansicht"), selection: sidebarMode) {
                    ForEach(ProfileSidebarMode.allCases, id: \.self) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .fixedSize()
                .help(localized("Profilansicht"))
            }
            ToolbarItem(placement: .primaryAction) {
                Button { model.helpGuideTopic = .profiles } label: {
                    Label(localized("DIRSCHL Backup Hilfe"), systemImage: "questionmark.circle").labelStyle(.iconOnly)
                }
                .help(localized("DIRSCHL Backup Hilfe"))
            }
        }
        .task(id: model.sidebarHistoryKey) { await model.loadSidebarBackupDates() }
        .onReceive(Timer.publish(every: 1, on: .main, in: .common).autoconnect()) { _ in
            model.refreshSecurityActivity()
        }
        .task(id: model.helpTarget) {
            guard let target = model.helpTarget else { return }
            try? await Task.sleep(for: .seconds(16))
            if !Task.isCancelled, model.helpTarget == target { model.helpTarget = nil }
        }
        .sheet(item: $model.helpGuideTopic) { topic in
            BackupHelpView(initialTarget: topic, showTarget: showGuideTarget)
        }
        .sheet(item: $destinationRequest) { request in
            if let profileID = request.profileID {
                if let profile = model.settings.profiles.first(where: { $0.id == profileID }) {
                    DestinationView(model: model, backupProfile: profile)
                }
            } else {
                DestinationView(model: model, backupProfile: nil)
            }
        }
        .sheet(item: $model.fileConflictPrompt) { prompt in
            FileConflictView(prompt: prompt, hasAdditional: model.hasAdditionalFileConflicts(for: prompt)) { choice, name, apply in
                model.resolveFileConflict(prompt, choice: choice, name: name, applyToTransfer: apply)
            }
            .id(prompt.id)
            .interactiveDismissDisabled()
        }
        .alert("DIRSCHL Backup", isPresented: Binding(get: { model.error != nil }, set: { if !$0 { model.error = nil } })) {
            Button("OK") { model.error = nil }
        } message: { Text(AppLocalization.message(model.error ?? "")) }
    }

    private func showGuideTarget(_ target: BackupHelpTarget) {
        sidebarSection = .profiles
        switch target {
        case .profiles, .destination, .batch, .groups:
            sidebarMode.wrappedValue = .compact
            model.helpTarget = target
        case .keys:
            sidebarMode.wrappedValue = .compact
            sidebarSection = .keys
            model.helpTarget = target
        case .transfer:
            model.helpTarget = target
            openSettings()
        default:
            if target == .schedule && model.selectedProfile?.supportsBackups != true {
                model.helpTarget = target
                openSettings()
                return
            }
            guard let profile = model.selectedProfile else {
                model.helpTarget = .profiles
                return
            }
            let pane: ProfilePane
            switch target {
            case .connection, .database, .check: pane = .profile
            case .scope, .schedule: pane = .scope
            case .restore: pane = .restore
            case .security: pane = .security
            case .trash: pane = profile.supportsServerTrash ? .trash : .profile
            default: pane = .files
            }
            if sidebarMode.wrappedValue == .overview { sidebarMode.wrappedValue = .compact }
            open(pane, for: profile)
            model.helpTarget = target
        }
    }

    @ViewBuilder private func batchBackupButton(overdue: Bool) -> some View {
        let button = Button(action: model.startBackupBatch) {
            HStack(spacing: 6) {
                if model.isStartingBackupBatch {
                    ProgressView().controlSize(.small).accessibilityHidden(true)
                } else {
                    Image(systemName: "arrow.down.to.line").accessibilityHidden(true)
                }
                Text(localized("Alle sichern"))
            }
            .frame(maxWidth: .infinity, minHeight: 25)
        }
        if overdue {
            button.buttonStyle(.borderedProminent).tint(Color(nsColor: .systemRed))
        } else {
            button.buttonStyle(.bordered)
        }
    }

    @ViewBuilder private func sidebarNumber(for profile: Profile) -> some View {
        let scan = model.securityProgress(for: profile)
        let backup = model.backupJob(for: profile.id)
        let number = scan == nil ? backup?.sidebarNumber : scan?.fraction.map { Int(($0 * 100).rounded(.down)) }
        if let number {
            Text(String(number))
                .font(.callout.weight(.medium).monospacedDigit())
                .foregroundStyle(.white)
                .padding(.horizontal, 6)
                .background(Color(nsColor: .systemBlue), in: Capsule())
                .frame(minWidth: 32, alignment: .trailing)
                .accessibilityLabel(scan.map { AppLocalization.message($0.phase) }
                    ?? (backup?.pausing == true ? localized("Sicherung wird pausiert") : localized("Sicherung läuft")))
                .accessibilityValue((scan ?? backup?.progress)?.fraction == nil
                    ? AppLocalization.message(backup?.progress?.phase ?? "Startet") : localized("{0} Prozent", number))
        } else if let scan {
            let phase = AppLocalization.message(scan.phase)
            ProgressView().controlSize(.small).frame(minWidth: 32, alignment: .trailing)
                .help(phase).accessibilityLabel(phase)
        } else if model.pendingBackupStarts.contains(profile.id) || backup != nil {
            ProgressView()
                .controlSize(.small)
                .frame(minWidth: 32, alignment: .trailing)
                .accessibilityLabel(model.backupJob(for: profile.id)?.pausing == true ? localized("Sicherung wird pausiert") : localized("Sicherung startet"))
        } else {
            TimelineView(.everyMinute) { time in
                let age = model.backupAge(for: profile, at: time.date)
                let due = model.scheduledBackupIsDue(for: profile, at: time.date)
                if age != nil || due {
                    let value = age.map(String.init) ?? "—"
                    Text(value)
                        .font(.callout.weight(.medium).monospacedDigit())
                        .foregroundStyle(due ? Color(nsColor: .systemRed)
                                         : profile.includesInBackupBatch ? Color(nsColor: .systemBlue) : Color.primary)
                        .padding(.horizontal, 6)
                        .background {
                            if model.selection == profile.id {
                                Capsule().fill(Color(nsColor: .controlBackgroundColor))
                            }
                        }
                        .frame(minWidth: 32, alignment: .trailing)
                        .help(due ? localized("Fällig") : localized("Alter der Sicherung in Tagen"))
                        .accessibilityLabel(due ? localized("Überfällig") + " · " + localized("Alter der Sicherung in Tagen")
                                            : localized("Alter der Sicherung in Tagen"))
                        .accessibilityValue(value)
                }
            }
        }
    }

    private func open(_ pane: ProfilePane, for profile: Profile) {
        sidebarSection = .profiles
        paneBinding(for: profile).wrappedValue = pane
        model.selection = profile.id
    }

    private func receiveProfileDrop(_ items: [ManagerDrag], on target: Profile) {
        guard let drag = ManagerDrag.combined(items), drag.source?.token == model.dragToken,
              drag.source?.profileID != target.id, let current = model.settings.profiles.first(where: { $0.id == target.id }),
              current.acceptsFileUploads, current.editAddress == target.editAddress else { return }
        let view = model.profileView(current.id)
        var paths = [view.serverPath]
        for favorite in view.favorites(on: .remote) where !paths.contains(favorite.path) { paths.append(favorite.path) }
        let choices = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 340, height: 28))
        choices.addItems(withTitles: paths.map { "/" + $0 })
        let dialog = NSAlert()
        dialog.messageText = localized("Auf den Server kopieren")
        dialog.informativeText = current.name + " · " + localized("{0} ausgewählte Einträge", drag.paths.count)
        dialog.accessoryView = choices
        dialog.addButton(withTitle: localized("Kopieren"))
        dialog.addButton(withTitle: localized("Abbrechen"))
        guard dialog.runModal() == .alertFirstButtonReturn, paths.indices.contains(choices.indexOfSelectedItem) else { return }
        model.copyDrag(drag, to: current, directory: paths[choices.indexOfSelectedItem])
    }

    private func paneBinding(for profile: Profile) -> Binding<ProfilePane> {
        Binding {
            model.profilePane(for: profile)
        } set: { pane in
            model.setProfilePane(pane, for: profile.id)
        }
    }

    private func startBackup(_ profile: Profile) {
        guard model.canStartBackup(for: profile) else { return }
        if model.destination(for: profile).isEmpty || profile.encryptArchive == nil {
            destinationRequest = DestinationRequest(profileID: profile.id)
        } else {
            model.queueManualBackup(profile)
        }
    }

    private func profileBinding(_ profile: Profile) -> Binding<Profile> {
        Binding {
            model.settings.profiles.first { $0.id == profile.id } ?? profile
        } set: { updated in
            if let index = model.settings.profiles.firstIndex(where: { $0.id == profile.id }) {
                model.settings.profiles[index] = updated
            }
        }
    }
}

private struct ProfilePanePicker: NSViewRepresentable {
    @Binding var selection: ProfilePane
    let options: [ProfilePane]

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSSegmentedControl {
        let control = NSSegmentedControl()
        control.trackingMode = .selectOne
        control.segmentDistribution = .fit
        control.setAccessibilityLabel(localized("Ansicht"))
        control.target = context.coordinator
        control.action = #selector(Coordinator.selectPane(_:))
        control.segmentCount = options.count
        for (index, option) in options.enumerated() {
            control.setLabel(localized(option == .restore ? "Wiederherstellen" : option.rawValue), forSegment: index)
        }
        return control
    }

    func updateNSView(_ control: NSSegmentedControl, context: Context) {
        context.coordinator.select = { index in
            if options.indices.contains(index) { selection = options[index] }
        }
        control.selectedSegment = options.firstIndex(of: selection) ?? -1
    }

    final class Coordinator: NSObject {
        var select: ((Int) -> Void)?

        @objc func selectPane(_ sender: NSSegmentedControl) {
            select?(sender.selectedSegment)
        }
    }
}

private struct ProfileKindIcon: View {
    let kind: ProfileKind
    let size: CGFloat

    var body: some View {
        Image(kind.imageName, bundle: .main)
            .renderingMode(.template)
            .resizable()
            .scaledToFit()
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

private struct ProfileNotesView: View {
    let profileID: UUID
    let reportError: (String) -> Void
    @State private var text = ""
    @State private var original = ""
    @State private var loaded = false
    @State private var failed = false

    var body: some View {
        GroupBox(localized("Notizen")) {
            VStack(alignment: .leading, spacing: 10) {
                Text(localized("Diese Notizen werden verschlüsselt im macOS-Schlüsselbund gespeichert."))
                    .font(.callout).foregroundStyle(.secondary)
                if failed {
                    Button(localized("Erneut versuchen"), action: load)
                }
                ProfileNotesEditor(text: $text, editable: loaded)
                    .frame(minHeight: 180, idealHeight: 245)
                    .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                HStack {
                    Spacer()
                    Button(localized("Speichern"), action: store)
                        .disabled(!loaded || text == original)
                }
            }
            .padding(10)
        }
        .task { load() }
    }

    private func load() {
        guard !loaded else { return }
        do {
            text = try Credential.profileNotes(for: profileID)
            original = text
            loaded = true
            failed = false
        } catch {
            failed = true
            reportError(error.localizedDescription)
        }
    }

    private func store() {
        guard loaded, text != original else { return }
        do {
            try Credential.saveProfileNotes(text, for: profileID)
            original = text
        } catch { reportError(error.localizedDescription) }
    }
}

struct ProfileNotesEditor: NSViewRepresentable {
    @Binding var text: String
    let editable: Bool

    func makeCoordinator() -> Coordinator { Coordinator(text: $text) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        guard let editor = scroll.documentView as? NSTextView else { return scroll }
        editor.setAccessibilityLabel(localized("Notizen"))
        editor.isRichText = false
        editor.importsGraphics = false
        editor.allowsUndo = true
        editor.isAutomaticSpellingCorrectionEnabled = false
        editor.isContinuousSpellCheckingEnabled = false
        editor.isAutomaticTextCompletionEnabled = false
        editor.isAutomaticTextReplacementEnabled = false
        editor.isAutomaticQuoteSubstitutionEnabled = false
        editor.isAutomaticDashSubstitutionEnabled = false
        editor.smartInsertDeleteEnabled = false
        if #available(macOS 15, *) { editor.writingToolsBehavior = .none }
        editor.textContainerInset = NSSize(width: 8, height: 7)
        editor.font = .monospacedSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        editor.delegate = context.coordinator
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let editor = scroll.documentView as? NSTextView else { return }
        context.coordinator.text = $text
        editor.isEditable = editable
        if editor.string != text { editor.string = text }
    }

    final class Coordinator: NSObject, NSTextViewDelegate {
        var text: Binding<String>
        init(text: Binding<String>) { self.text = text }

        func textDidChange(_ notification: Notification) {
            guard let editor = notification.object as? NSTextView else { return }
            text.wrappedValue = editor.string
        }
    }
}

private struct BackupScopePicker: NSViewRepresentable {
    @Binding var scope: BackupScope
    var isEnabled: Bool

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSSegmentedControl {
        let control = NSSegmentedControl(labels: [localized("DB"), localized("Daten")], trackingMode: .selectAny,
                                         target: context.coordinator, action: #selector(Coordinator.selectScope(_:)))
        control.segmentDistribution = .fit
        control.setAccessibilityLabel(localized("Sicherungsumfang"))
        control.setToolTip(localized("Datenbank sichern"), forSegment: 0)
        control.setToolTip(localized("Website-Dateien sichern"), forSegment: 1)
        return control
    }

    func updateNSView(_ control: NSSegmentedControl, context: Context) {
        control.isEnabled = isEnabled
        control.setSelected(scope.database, forSegment: 0)
        control.setSelected(scope.files, forSegment: 1)
        context.coordinator.select = { control in
            let selected = BackupScope(database: control.isSelected(forSegment: 0), files: control.isSelected(forSegment: 1))
            if selected.hasSelection {
                scope = selected
            } else {
                control.setSelected(scope.database, forSegment: 0)
                control.setSelected(scope.files, forSegment: 1)
            }
        }
    }

    final class Coordinator: NSObject {
        var select: ((NSSegmentedControl) -> Void)?

        @objc func selectScope(_ control: NSSegmentedControl) { select?(control) }
    }
}

private struct ProfileDetail: View {
    @Binding var profile: Profile
    @ObservedObject var model: BackupModel
    @Binding var pane: ProfilePane
    @Binding var securitySnapshotID: String?
    let securityNoticeID: UUID
    let startBackup: () -> Void
    @AppStorage(ScheduledBackupService.enabledKey) private var backgroundServiceEnabled = false
    @AppStorage(ScheduledBackupService.intervalKey) private var defaultBackupInterval = ScheduledBackupService.defaultInterval
    @State private var ftpPassword = ""
    @State private var sftpPassword = ""
    @State private var cloudPassword = ""
    @State private var databasePassword = ""
    @State private var wordpressPassword = ""
    @State private var websiteURLDraft: String?
    @State private var selectedMalwareReport: MalwareReport?
    @State private var migrationSnapshot: Snapshot?
    @State private var snapshotDeletionPrompt: SnapshotDeletionPrompt?
    @State private var wordpressRepairPrompt: WordPressRepairPrompt?
    @Environment(\.openSettings) private var openSettings

    private struct SnapshotDeletionPrompt {
        let snapshots: [Snapshot]
        let all: Bool
    }

    private enum SecurityFileRule: CaseIterable {
        case backupExclusion, malwareGap, missingCore

        var storage: WritableKeyPath<Profile, [String]?> {
            switch self {
            case .backupExclusion: \.excludedFiles
            case .malwareGap: \.ignoredMalwareGaps
            case .missingCore: \.ignoredMissingWordPressFiles
            }
        }

        func title(enabled: Bool) -> String {
            switch self {
            case .backupExclusion:
                localized(enabled ? "Wieder in die Sicherung aufnehmen" : "Künftig aus der Sicherung ausschließen")
            case .malwareGap:
                localized(enabled ? "Wieder als mögliches Problem melden" : "Nicht mehr als mögliches Problem melden")
            case .missingCore:
                localized(enabled ? "Fehlende Dateien wieder melden" : "Fehlende Dateien bei Prüfung ignorieren")
            }
        }

        func path(for gap: String) -> String? {
            guard self == .backupExclusion else { return gap == "site" ? nil : gap }
            guard gap.hasPrefix("site/") else { return nil }
            let path = String(gap.dropFirst(5))
            guard !path.contains(where: { "\0\r\n\\".contains($0) }),
                  path.split(separator: "/", omittingEmptySubsequences: false).allSatisfy({
                      !$0.isEmpty && $0 != "." && $0 != ".." && !$0.hasPrefix("DIRSCHL-Unicode-")
                  }) else { return nil }
            return path
        }
    }

    private func ruleButton(_ rule: SecurityFileRule, paths: [String]) -> some View {
        let current = profile[keyPath: rule.storage] ?? []
        let keys = Set(current.map { Data($0.utf8) })
        let selected = Set(paths.map { Data($0.utf8) })
        let enabled = !selected.isEmpty && selected.isSubset(of: keys)
        return Button(rule.title(enabled: enabled)) {
            var seen = keys
            profile[keyPath: rule.storage] = enabled
                ? current.filter { !selected.contains(Data($0.utf8)) }
                : current + paths.filter { seen.insert(Data($0.utf8)).inserted }
            if rule == .backupExclusion { model.estimates.removeValue(forKey: profile.id) }
        }
        .disabled(selected.isEmpty)
    }

    private struct WordPressRepairPrompt {
        let profileID: UUID
        let address: [String]
        let issues: [WordPressCoreReport.Issue]
        let snapshot: Snapshot

        var issue: WordPressCoreReport.Issue { issues[0] }
        var isBatch: Bool { issues.count > 1 }

        var explanation: String {
            if isBatch { return localized("Ergänzt {0} fehlende Dateien aus der offiziellen WordPress-Version.", issues.count) }
            return switch issue.repairKind {
            case "missing": localized("Ergänzt die fehlende Datei aus der offiziellen WordPress-Version.")
            case "modified": localized("Ersetzt die Datei durch das offizielle WordPress-Original und speichert eine Kopie der bisherigen Datei in der lokalen Quarantäne.")
            default: localized("Entfernt die zusätzliche Datei und speichert eine Kopie in der lokalen Quarantäne.")
            }
        }
    }

    private var running: Bool { model.job(for: profile.id) != nil }
    private var explicitDatabase: Bool { profile.databaseMode == .explicitSSH || profile.databaseMode == .directTLS }
    private var mainPane: Binding<ProfilePane> {
        Binding(get: { pane == .files ? .files : .profile }, set: { pane = $0 })
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if pane == .files {
                BackupFileBrowser(profile: profile, model: model).id(profile.id)
                    .environment(\.layoutDirection, .leftToRight)
                    .guideHighlight(.files, active: model.helpTarget)
                .guideHighlight(.compare, active: model.helpTarget)
                    .padding(.horizontal, 22)
                    .padding(.bottom, 12)
            } else {
                ProfilePanePicker(selection: $pane, options: profile.supportsServerTrash
                                  ? [.profile, .notes, .scope, .security, .restore, .trash]
                                  : [.profile, .notes, .scope, .security, .restore])
                    .fixedSize()
                    .padding(.top, 16)
                if pane == .restore, let preview = model.websitePreviews[profile.id] {
                    websitePreviewBanner(preview)
                        .padding(.horizontal, 27)
                        .padding(.top, 12)
                        .frame(maxWidth: 880)
                }
                ScrollViewReader { reader in
                    ScrollView {
                        VStack(alignment: .leading, spacing: 18) {
                            switch pane {
                            case .notes: ProfileNotesView(profileID: profile.id, reportError: { model.error = $0 }).id(profile.id)
                            case .scope: scope.guideHighlight(.scope, active: model.helpTarget).id(BackupHelpTarget.scope)
                            case .restore: history.guideHighlight(.restore, active: model.helpTarget).id(BackupHelpTarget.restore)
                            case .trash: ServerTrashView(profile: $profile, model: model).id(profile.id)
                                    .guideHighlight(.trash, active: model.helpTarget).id(BackupHelpTarget.trash)
                            case .security: security.guideHighlight(.security, active: model.helpTarget).id(BackupHelpTarget.security)
                            default: connection
                            }
                        }
                        .padding(.horizontal, 27)
                        .padding(.top, 16)
                        .padding(.bottom, 25)
                        .frame(maxWidth: 880)
                        .frame(maxWidth: .infinity)
                    }
                    .task(id: model.helpTarget) {
                        guard let target = model.helpTarget else { return }
                        await Task.yield()
                        withAnimation(.easeInOut(duration: 0.25)) { reader.scrollTo(target, anchor: .top) }
                    }
                    .onChange(of: securityNoticeID) {
                        if pane == .security { reader.scrollTo(BackupHelpTarget.security, anchor: .top) }
                    }
                }
            }
        }
        .navigationTitle("DIRSCHL Backup")
        .sheet(item: $selectedMalwareReport, content: malwareReportSheet)
        .sheet(item: $migrationSnapshot) { snapshot in
            MigrationExportView(model: model, profile: profile, snapshot: snapshot)
        }
        .alert(snapshotDeletionPrompt?.all == true ? localized("Alle ausgewählten Sicherungsstände löschen?")
                                                  : localized("Neuesten Sicherungsstand löschen?"),
               isPresented: Binding(get: { snapshotDeletionPrompt != nil }, set: { if !$0 { snapshotDeletionPrompt = nil } }),
               presenting: snapshotDeletionPrompt) { prompt in
            Button(localized("Abbrechen"), role: .cancel) {}
            Button(localized("Endgültig löschen"), role: .destructive) {
                model.deleteSnapshotSelection(prompt.snapshots, all: prompt.all, confirmed: true, for: profile)
            }
        } message: { prompt in
            if prompt.all {
                Text(localized("{0} Sicherungsstände von „{1}“ werden endgültig gelöscht.", prompt.snapshots.count, profile.name))
            } else {
                Text(localized("Der Stand vom {0} für „{1}“ wird endgültig gelöscht.", prompt.snapshots.first?.displayDate ?? "", profile.name))
            }
        }
        .alert(localized(wordpressRepairPrompt?.isBatch == true ? "Fehlende Dateien auf den Server hochladen?" : "WordPress-Datei auf dem Server reparieren?"),
               isPresented: Binding(get: { wordpressRepairPrompt != nil }, set: { if !$0 { wordpressRepairPrompt = nil } }),
               presenting: wordpressRepairPrompt) { prompt in
            Button(localized("Abbrechen"), role: .cancel) {}
            Button(localized("Reparieren"), role: prompt.issue.repairKind == "missing" ? nil : .destructive) {
                guard profile.id == prompt.profileID, profile.editAddress == prompt.address else { return }
                let selection = prompt.isBatch
                    ? WordPressRepairSelection(kind: "missing", paths: prompt.issues.map(\.path))
                    : WordPressRepairSelection(path: prompt.issue.path, kind: prompt.issue.repairKind)
                model.launch("repairWordPressCore", profile: profile, snapshot: prompt.snapshot,
                             wordpressRepair: selection)
            }
        } message: { prompt in
            Text([profile.name, prompt.isBatch ? nil : prompt.issue.path, prompt.explanation].compactMap { $0 }.joined(separator: "\n"))
        }
        .onAppear {
            if !model.keepsProfilePane && model.profileView(profile.id).pane == nil {
                model.setProfilePane(pane, for: profile.id)
            }
        }
        .task(id: [pane.rawValue, profile.databaseMode.rawValue, model.destination(for: profile), profile.linkedBackupFolder?.name ?? "",
                   profile.linkedBackupFolder?.owner.uuidString ?? "", String(model.latestBackupDate(for: profile)?.timeIntervalSince1970 ?? 0)]) {
            if pane != .notes, (pane.showsSnapshots || profile.databaseMode != .none), !model.destination(for: profile).isEmpty {
                await model.loadSnapshotsWhenAvailable(profile)
            }
        }
        .task(id: [pane.rawValue, profile.id.uuidString]) {
            if pane == .security {
                model.configureMalwareScanner("malwareStatus")
                await model.loadSecurityQuarantine(for: profile)
            } else if pane == .profile {
                await model.refreshConnectorStatus(for: profile)
            }
        }
        .onChange(of: profile.fileTransport) { cloudPassword = ""; sftpPassword = "" }
        .onChange(of: profile.id) { websiteURLDraft = nil }
    }

    private var header: some View {
        let session = model.fileTransferSession.flatMap { $0.profileID == profile.id ? $0 : nil }
        let job = model.job(for: profile.id)
        let progress = session != nil ? model.fileTransferProgress
            : (job?.pausing == true ? nil : model.securityProgress(for: profile) ?? job?.progress)
        return VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                profileHeading.frame(maxWidth: .infinity, alignment: .leading)
                ProfilePanePicker(selection: mainPane, options: [.profile, .files]).fixedSize()
                if profile.supportsBackups && profile.databaseMode != .none {
                    BackupScopePicker(scope: Binding(get: { model.backupScope(for: profile) },
                                                     set: { profile.pendingBackupScope = $0 }),
                                      isEnabled: model.backupJob(for: profile.id) == nil && profile.pausedBackup != true)
                        .fixedSize()
                }
                if profile.supportsBackups {
                    backupButton.fixedSize().guideHighlight(.backup, active: model.helpTarget)
                }
            }
            headerStatus
            if let progress {
                progressDisplay(progress, transfer: session != nil)
            }
            if let session {
                BackupTimingView(start: session.startedAt, remainingSeconds: progress?.remainingSeconds)
            } else if let job = model.backupJob(for: profile.id), !job.pausing {
                BackupTimingView(start: job.startedAt, remainingSeconds: job.progress?.remainingSeconds)
            }
        }
        .padding(.horizontal, 27)
        .padding(.vertical, 19)
        .background(.bar)
    }

    private func progressDisplay(_ progress: JobProgress, transfer: Bool = false) -> some View {
        let phase = AppLocalization.message(progress.phase)
        return VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text(phase).font(.callout.weight(.medium))
                Spacer()
                if let detail = progress.fileListing?.summary ?? progress.transferText {
                    Text(detail).font(.callout.monospacedDigit()).foregroundStyle(.secondary)
                }
                if let fraction = progress.fraction {
                    Text(fraction.formatted(.percent.precision(.fractionLength(0)).locale(AppLocalization.locale)))
                        .font(.callout.monospacedDigit())
                }
            }
            if let directory = progress.fileListing?.directory {
                Text(localized("Aktueller Ordner {0}", directory))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .help(directory)
            }
            if transfer {
                ProgressView(value: progress.fraction ?? 0).accessibilityLabel(localized("Übertragung läuft"))
            } else if let fraction = progress.fraction {
                ProgressView(value: fraction).accessibilityLabel(phase)
            } else {
                ProgressView().accessibilityLabel(phase)
            }
        }
    }

    private var profileHeading: some View {
        HStack(spacing: 12) {
            ProfileKindIcon(kind: profile.kindForDisplay, size: 28)
                .foregroundStyle(Color.accentColor)
                .frame(width: 48, height: 48)
                .background(Color.accentColor.opacity(0.13), in: RoundedRectangle(cornerRadius: 12))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(profile.name).font(.title2.weight(.semibold)).help(profile.name)
                let description = profile.supportsBackups ? profile.fileTransport.label + " · " + profile.databaseMode.label : profile.fileTransport.label
                Text(description).foregroundStyle(.secondary).help(description)
            }
            .lineLimit(1)
        }
    }

    private var headerStatus: some View {
        HStack(spacing: 8) {
            let transferring = model.fileTransferSession?.profileID == profile.id
            if let job = model.job(for: profile.id), job.progress == nil, !transferring, model.securityProgress(for: profile) == nil {
                ProgressView().controlSize(.small).accessibilityLabel(localized("Vorgang läuft"))
            }
            let lastBackup = model.latestBackupDate(for: profile)
            let status = transferring ? "Übertragung läuft"
                : model.job(for: profile.id)?.status ?? model.statuses[profile.id] ?? model.scheduledStatus(for: profile) ?? profile.lastResult
                    ?? (lastBackup == nil ? localized("Noch keine Sicherung erstellt.") : localized("Sicherungsstand verfügbar."))
            let displayStatus = AppLocalization.message(status)
            Text(displayStatus).help(displayStatus)
            if let estimate = model.estimates[profile.id] {
                Text(localized("· Dateiumfang {0}", estimate))
            }
            if profile.databaseMode != .none, !model.backupScope(for: profile).database,
               let date = profile.lastDatabaseExport(in: model.snapshots[profile.id] ?? []) {
                Text(localized("· DB vom {0}", AppLocalization.date(date)))
            }
            Spacer(minLength: 0)
            if let lastBackup {
                Text(localized("Letzte Sicherung {0}", AppLocalization.date(lastBackup)))
            }
        }
        .foregroundStyle(.secondary)
        .font(.callout)
    }

    @ViewBuilder private var backupButton: some View {
        if let job = model.backupJob(for: profile.id) {
            Button(job.pausing ? localized("Wird pausiert …") : localized("Pausieren")) { model.pauseBackup(profile.id) }
                .disabled(job.pausing)
        } else {
            TimelineView(.everyMinute) { time in
                let due = profile.pausedBackup != true && model.scheduledBackupIsDue(for: profile, at: time.date)
                Button(profile.pausedBackup == true ? localized("Fortsetzen") : localized("Jetzt sichern"), action: startBackup)
                    .buttonStyle(.borderedProminent)
                    .tint(due ? Color(nsColor: .systemRed) : nil)
                    .disabled(!model.canStartBackup(for: profile))
            }
        }
    }

    private var connectionCheck: some View {
        GroupBox(localized("Verbindung")) {
            VStack(alignment: .leading, spacing: 10) {
                let result = model.connectionChecks[profile.id]
                Label(AppLocalization.message(result ?? "Noch keine Verbindungsprüfung durchgeführt."),
                      systemImage: "externaldrive.connected.to.line.below")
                    .textSelection(.enabled)
                if let status = model.dbStatuses[profile.id] {
                    Label(localized("Datenbank · {0}", AppLocalization.message(status)), systemImage: "cylinder")
                }
                if result != nil, let estimate = model.estimates[profile.id] {
                    Text(localized("Dateiumfang {0}", estimate))
                }
                Button(localized("Verbindung prüfen")) { model.launch("probe", profile: profile) }
                    .disabled(!model.canLaunch("probe", profile: profile))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
        }
    }

    private var connection: some View {
        VStack(alignment: .leading, spacing: 17) {
            GroupBox(localized("Dateizugang")) {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 11) {
                    field(localized("Profilname"), $profile.name, localized("Website"))
                    field(localized("Gruppe"), $profile.group, localized("DIRSCHL oder Kunden"))
                    GridRow {
                        Text(localized("Verbindung")).foregroundStyle(.secondary)
                        Picker(localized("Verbindung"), selection: $profile.fileTransport) {
                            ForEach(Transport.allCases, id: \.self) { Text($0.label).tag($0) }
                        }.labelsHidden()
                    }
                    if profile.fileTransport.usesSSH || profile.fileTransport == .ftps {
                        field(localized("Server"), $profile.host, localized("Hostname oder SSH-Alias"))
                        field(localized("Benutzer"), $profile.user, profile.fileTransport.usesSSH ? localized("Leer lassen für SSH-Alias") : localized("Benutzername"))
                        if profile.fileTransport.usesSSH {
                            field(localized("SSH-Alias"), Binding(
                                get: { profile.sshAlias ?? "" },
                                set: { profile.sshAlias = $0.isEmpty ? nil : $0 }
                            ), localized("Optional für die SSH-Schlüsselzuordnung"))
                        }
                        GridRow {
                            Text(localized("Port")).foregroundStyle(.secondary)
                            TextField(profile.fileTransport.usesSSH ? localized("SSH-Standard oder Alias") : (profile.implicitTLS == true ? "990" : "21"), value: $profile.port, format: .number.grouping(.never))
                        }
                    }
                    if let key = profile.cloudCredentialKey {
                        if profile.fileTransport == .s3 {
                            field(localized("S3-Bucket-Adresse"), $profile.host, "https://bucket.fsn1.your-objectstorage.com")
                            field(localized("S3-Region"), Binding(get: { profile.s3Region ?? "" }, set: { profile.s3Region = $0 }), "fsn1")
                            field("Access Key ID", $profile.user, "")
                            field(localized("S3-Präfix"), $profile.root, "/")
                            secret("Secret Access Key", value: $cloudPassword, key: key)
                        } else {
                            field(localized("WebDAV-Adresse"), $profile.host, "https://u12345.your-storagebox.de")
                            field(localized("Benutzer"), $profile.user, localized("Benutzername"))
                            field(localized("Startordner"), $profile.root, "/")
                            secret(localized("WebDAV-Kennwort"), value: $cloudPassword, key: key)
                        }
                    } else if profile.fileTransport != .https {
                        field(profile.fileTransport == .local ? localized("Quellordner") : localized("Website-Pfad"), $profile.root, "/path/to/website")
                    }
                    if profile.fileTransport == .ftps {
                        GridRow {
                            Text("TLS").foregroundStyle(.secondary)
                            Toggle(localized("Implizites TLS"), isOn: Binding(get: { profile.implicitTLS ?? false }, set: { profile.implicitTLS = $0 }))
                        }
                        secret(localized("FTPS-Kennwort"), value: $ftpPassword, key: "ftp-\(profile.id)")
                    }
                    if let key = profile.sftpCredentialKey {
                        secret(localized("SFTP-Kennwort"), value: $sftpPassword, key: key)
                    }
                }
                .padding(10)
                .textFieldStyle(.roundedBorder)
            }
            .guideHighlight(.connection, active: model.helpTarget)
            .id(BackupHelpTarget.connection)
            .disabled(running)
            if profile.fileTransport == .https || profile.fileTransport == .ftps {
                GroupBox(localized("Direkter HTTPS-Connector")) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(profile.fileTransport == .https
                             ? localized("Über einen gespeicherten SSH- oder FTPS-Zugang übertragen oder die exportierte PHP-Datei im Dateimanager des Hosters ablegen.")
                             : localized("Die HTTPS-Adresse muss zum oben eingetragenen FTPS-Website-Pfad gehören."))
                            .font(.callout)
                            .foregroundStyle(.secondary)
                        TextField(localized("HTTPS-Adresse des Website-Ordners"), text: Binding(
                            get: { profile.directConnectorURL ?? "" },
                            set: { profile.directConnectorURL = $0 }
                        ), prompt: Text("https://example.com/"))
                        .textFieldStyle(.roundedBorder)
                        if profile.connectorCheckAddress != nil { connectorVersionStatus }
                        if profile.fileTransport == .https {
                            Toggle(localized("Uploads über den Connector freigeben"), isOn: Binding(
                                get: { profile.directConnectorWriteRequested ?? false },
                                set: { profile.directConnectorWriteRequested = $0 }
                            ))
                            .disabled(running)
                        }
                        VStack(alignment: .leading, spacing: 9) {
                            if profile.fileTransport == .https {
                                Menu(localized("Connector übertragen")) {
                                    Button(localized("Per SSH übertragen")) {
                                        model.launch("installDirectConnector", profile: profile, connectorInstallVia: .ssh)
                                    }
                                    .disabled(profile.connectorAccess(via: .ssh) == nil)
                                    Button(localized("Per FTPS übertragen")) {
                                        model.launch("installDirectConnector", profile: profile, connectorInstallVia: .ftps)
                                    }
                                    .disabled(profile.connectorAccess(via: .ftps) == nil)
                                }
                                HStack(spacing: 12) {
                                    Button(localized("Connector-Datei exportieren …")) {
                                        if let directory = model.chooseFolder(title: localized("Exportordner für die Connector-Datei auswählen")) {
                                            model.launch("exportDirectConnector", profile: profile, connectorExportDirectory: directory)
                                        }
                                    }
                                    Button(localized("Installation prüfen")) { model.launch("verifyDirectConnector", profile: profile) }
                                }
                            } else {
                                HStack(spacing: 16) {
                                    Button(profile.directConnectorIdentity == nil ? localized("Connector einrichten") : localized("Connector erneut prüfen")) {
                                        model.launch("installDirectConnector", profile: profile)
                                    }
                                    if profile.directConnectorIdentity != nil {
                                        Toggle(localized("Für Dateisicherungen verwenden"), isOn: Binding(
                                            get: { profile.directConnectorEnabled ?? false },
                                            set: { profile.directConnectorEnabled = $0 }
                                        ))
                                    }
                                }
                            }
                        }
                        .disabled(running || (profile.directConnectorURL ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    .padding(10)
                }
                .disabled(running)
            } else if profile.connectorCheckAddress != nil {
                GroupBox(localized("Direkter HTTPS-Connector")) {
                    connectorVersionStatus.padding(10)
                }
            }
            if profile.supportsBackups { databaseConnection.disabled(running) }
            connectionCheck.guideHighlight(.check, active: model.helpTarget).id(BackupHelpTarget.check)
            profileClassification
        }
    }

    private var connectorVersionStatus: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text(profile.connectorVersionLabel)
                    .font(.callout.weight(.medium))
                    .foregroundStyle(profile.connectorNeedsUpdate ? Color.orange : .primary)
                Spacer()
                if model.checkingConnectors.contains(profile.id) {
                    ProgressView().controlSize(.small)
                }
                Button(localized("Connector-Version am Server prüfen")) { model.checkConnector(for: profile) }
                    .disabled(model.checkingConnectors.contains(profile.id))
            }
            if let check = profile.checkedConnector {
                if profile.connectorNeedsUpdate {
                    Label(profile.connectorUpdateLabel, systemImage: "arrow.up.circle.fill")
                        .font(.callout).foregroundStyle(.orange)
                }
                Text(localized("Zuletzt geprüft am {0}", AppLocalization.date(check.checkedAt)))
                    .font(.caption).foregroundStyle(.secondary)
                if check.status.uploads && !check.status.coreRemoval {
                    Text(localized("Geprüftes Entfernen von WordPress-Dateien erfordert einen aktuellen Connector."))
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var profileClassification: some View {
        GroupBox(localized("Profiltyp")) {
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 11) {
                GridRow {
                    Text(localized("Art des Profils")).foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        ProfileKindIcon(kind: profile.kindForDisplay, size: 17)
                        Picker(localized("Art des Profils"), selection: Binding(
                            get: { profile.kindForDisplay },
                            set: { profile.kind = $0 }
                        )) {
                            ForEach(ProfileKind.allCases, id: \.self) { Text($0.title).tag($0) }
                        }.labelsHidden()
                    }
                }
                field(localized("Website-URL"), Binding(
                    get: { websiteURLDraft ?? profile.websiteURL ?? "" },
                    set: { value in
                        let address = value.trimmingCharacters(in: .whitespacesAndNewlines)
                        if address.isEmpty || Profile.validWebsiteURL(address) != nil {
                            websiteURLDraft = nil
                            profile.websiteURL = address.isEmpty ? nil : address
                        } else {
                            websiteURLDraft = value
                        }
                    }
                ), profile.suggestedWebsiteURL?.absoluteString ?? "https://example.com/")
                if websiteURLDraft != nil || (profile.websiteURL != nil && profile.publicWebsiteURL == nil) {
                    GridRow {
                        Color.clear.frame(width: 0, height: 0)
                        Text(localized("Bitte eine gültige HTTP- oder HTTPS-Adresse eingeben."))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            .padding(10)
            .textFieldStyle(.roundedBorder)
        }
    }

    private var databaseConnection: some View {
        GroupBox(localized("Datenbank")) {
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 11) {
                GridRow {
                    Text(localized("Export")).foregroundStyle(.secondary)
                    Picker(localized("Export"), selection: $profile.databaseMode) {
                        ForEach(DatabaseMode.allCases, id: \.self) {
                            Text($0.label).tag($0)
                        }
                    }.labelsHidden()
                }
                if profile.databaseMode.requiresShell {
                    databaseSSHFields
                }
                if explicitDatabase {
                    field(localized("Server"), $profile.dbHost, localized("Datenbankserver"))
                    GridRow {
                        Text(localized("Port")).foregroundStyle(.secondary)
                        TextField("3306", value: $profile.dbPort, format: .number.grouping(.never))
                    }
                    field(localized("Datenbank"), $profile.dbName, localized("Datenbankname"))
                    field(localized("Benutzer"), $profile.dbUser, localized("Datenbankbenutzer"))
                    secret(localized("DB-Kennwort"), value: $databasePassword, key: "db-\(profile.id)")
                }
                if profile.databaseMode == .wordpressHTTPS {
                    field(localized("Website"), Binding(get: { profile.wordpressURL ?? "" }, set: { profile.wordpressURL = $0 }), "https://example.com")
                    GridRow {
                        Text(localized("Anmeldung")).foregroundStyle(.secondary)
                        Picker(localized("Anmeldung"), selection: Binding(
                            get: { profile.wordpressAuthentication ?? .applicationPassword },
                            set: { profile.wordpressAuthentication = $0 }
                        )) {
                            ForEach(WordPressAuthentication.allCases, id: \.self) { Text($0.label).tag($0) }
                        }
                        .labelsHidden()
                    }
                    if profile.usesWordPressConnectorKey {
                        GridRow {
                            Text(localized("Diesen Mac koppeln")).foregroundStyle(.secondary)
                            VStack(alignment: .leading, spacing: 6) {
                                Button(localized("Öffentlichen Schlüssel kopieren")) {
                                    do {
                                        let code = try Credential.WordPressDevice.load(for: profile, create: true).pairingCode
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(code, forType: .string)
                                    } catch {
                                        model.error = error.localizedDescription
                                    }
                                }
                                Text(localized("Den öffentlichen Schlüssel in WordPress unter Einstellungen → DIRSCHL Backup eintragen. Danach die Verbindung prüfen."))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    } else {
                        field(localized("WordPress-Benutzer"), Binding(get: { profile.wordpressUser ?? "" }, set: { profile.wordpressUser = $0 }), localized("Benutzer mit Rolle DIRSCHL Backup"))
                        secret(localized("Anwendungskennwort"), value: $wordpressPassword, key: "wp-\(profile.id)")
                    }
                }
                if profile.databaseMode == .manual {
                    GridRow {
                        Text(localized("SQL-Datei")).foregroundStyle(.secondary)
                        HStack {
                            Text(profile.manualDump.isEmpty ? localized("Keine Datei ausgewählt") : profile.manualDump).lineLimit(1).truncationMode(.middle)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            Button(localized("Auswählen …")) { if let path = model.chooseSQL() { profile.manualDump = path } }
                        }
                    }
                }
            }
            .padding(10)
            .textFieldStyle(.roundedBorder)
        }
        .guideHighlight(.database, active: model.helpTarget)
        .id(BackupHelpTarget.database)
    }

    @ViewBuilder private var databaseSSHFields: some View {
        let access = Binding(get: { profile.databaseSSHConnection }, set: { profile.databaseSSHAccess = $0 })
        GridRow {
            Text(localized("SSH-Zugang für die Datenbank")).foregroundStyle(.secondary)
            if profile.fileTransport.usesSSH {
                Toggle(localized("SSH-Dateizugang mitverwenden"), isOn: Binding(
                    get: { profile.databaseSSHAccess == nil },
                    set: { reuse in profile.databaseSSHAccess = reuse ? nil : profile.databaseSSHConnection }
                ))
            } else if let saved = profile.reusableDatabaseSSHAccess {
                Button(localized("Gespeicherten SSH-Zugang übernehmen")) { profile.databaseSSHAccess = saved }
                    .disabled(saved == profile.databaseSSHAccess)
            }
        }
        if !profile.fileTransport.usesSSH || profile.databaseSSHAccess != nil {
            field(localized("Server"), access.host, localized("Hostname oder SSH-Alias"))
            field(localized("Benutzer"), access.user, localized("Leer lassen für SSH-Alias"))
            field(localized("SSH-Alias"), Binding(
                get: { access.wrappedValue.sshAlias ?? "" },
                set: { access.wrappedValue.sshAlias = $0.isEmpty ? nil : $0 }
            ), localized("Optional für die SSH-Schlüsselzuordnung"))
            GridRow {
                Text(localized("Port")).foregroundStyle(.secondary)
                TextField(localized("SSH-Standard oder Alias"), value: access.port, format: .number.grouping(.never))
            }
            if profile.databaseMode != .explicitSSH {
                field(localized("Website-Pfad"), access.root, "/path/to/website")
            }
        }
    }

    private var scope: some View {
        VStack(alignment: .leading, spacing: 17) {
            FolderScopeView(profile: $profile, model: model)
            GroupBox(localized("Sicherungsziel dieses Profils")) {
                VStack(alignment: .leading, spacing: 9) {
                    let folder = model.destination(for: profile)
                    let linkedPath = profile.linkedBackupFolder.map {
                        URL(fileURLWithPath: folder, isDirectory: true).appending(path: $0.name).path
                    }
                    Text(linkedPath ?? (folder.isEmpty ? localized("Kein Standardziel ausgewählt") : folder))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    HStack {
                        Button(localized("Eigenen Ordner auswählen …")) {
                            if let folder = model.chooseFolder(title: localized("Sicherungsziel für {0}", profile.name)) {
                                profile.backupDestination = folder
                                profile.linkedBackupFolder = nil
                                model.clearSnapshots(for: profile)
                            }
                        }
                        if profile.backupDestination != nil {
                            Button(localized("Standardziel verwenden")) {
                                profile.backupDestination = nil
                                profile.linkedBackupFolder = nil
                                model.clearSnapshots(for: profile)
                            }
                        }
                    }
                    Button(localized("Vorhandenen Sicherungsordner zuordnen …")) {
                        model.chooseLinkedBackupFolder(for: profile)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
            }
            GroupBox(localized("Archivformat")) {
                VStack(alignment: .leading, spacing: 9) {
                    ArchiveFormatControl(encryption: $profile.encryptArchive)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
            }
            if profile.supportsBackups {
                backupSchedule.guideHighlight(.schedule, active: model.helpTarget).id(BackupHelpTarget.schedule)
            }
        }
        .disabled(!model.canLinkBackupFolder(for: profile.id))
    }

    private var backupSchedule: some View {
        let enabled = profile.automaticBackupIsEnabled(legacyServiceEnabled: backgroundServiceEnabled)
        let next = model.nextScheduledBackup(for: profile, defaultDays: defaultBackupInterval, backgroundEnabled: backgroundServiceEnabled)
        return GroupBox(localized("Zeitplan")) {
            VStack(alignment: .leading, spacing: 11) {
                Toggle(localized("Automatische Sicherung"), isOn: Binding(get: { enabled }, set: { value in
                    profile.automaticBackupIntervalDays = profile.backupInterval(defaultDays: defaultBackupInterval)
                    profile.automaticBackupEnabled = value
                    profile.excludeFromAutomaticBackups = !value
                    profile.nextRun = value
                        ? Calendar.current.date(byAdding: .day, value: profile.backupInterval(defaultDays: defaultBackupInterval), to: Date())
                        : nil
                }))
                .help(localized("Gilt für geplante Sicherungen und „Alle sichern“."))
                Picker(localized("Sicherungsumfang"), selection: Binding<ProfileBackupContent?>(get: {
                    profile.databaseMode == .none ? .files : profile.backupContent
                }, set: { content in
                    profile.backupContent = content
                    profile.pendingBackupScope = nil
                })) {
                    if profile.databaseMode != .none && profile.backupContent == nil {
                        Text(localized("Bisherige Voreinstellung")).tag(nil as ProfileBackupContent?)
                    }
                    ForEach(profile.databaseMode == .none ? [.files] : ProfileBackupContent.allCases, id: \.self) {
                        Text($0.title).tag(Optional($0))
                    }
                }
                .disabled(profile.databaseMode == .none || profile.pausedBackup == true)
                .help(localized("Legt den geplanten Sicherungsumfang und die Vorauswahl für „Jetzt sichern“ fest."))
                LabeledContent(localized("Sicherungsintervall in Tagen")) {
                    let interval = Binding(get: { profile.backupInterval(defaultDays: defaultBackupInterval) }, set: { days in
                        guard ScheduledBackupService.intervalRange.contains(days) else { return }
                        profile.automaticBackupIntervalDays = days
                        if enabled {
                            profile.automaticBackupEnabled = true
                            profile.nextRun = Calendar.current.date(byAdding: .day, value: days, to: Date())
                        }
                    })
                    HStack(spacing: 3) {
                        TextField(localized("Sicherungsintervall in Tagen"), value: interval, format: .number.grouping(.never))
                            .textFieldStyle(.roundedBorder).frame(width: 52)
                        Stepper(localized("Sicherungsintervall in Tagen"), value: interval, in: ScheduledBackupService.intervalRange)
                            .labelsHidden()
                    }
                }
                LabeledContent(localized("Letzte Sicherung"), value: model.latestBackupDate(for: profile).map(AppLocalization.date) ?? "—")
                LabeledContent(localized("Nächste Sicherung"), value: next.map {
                    $0 == .distantPast ? localized("Fällig") : AppLocalization.date($0)
                } ?? "—")
                if enabled && !backgroundServiceEnabled {
                    Text(localized("Fällige Läufe werden bei geöffneter App oder beim nächsten Öffnen nachgeholt."))
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
        }
    }

    private func historyActionLabel(_ title: String, systemImage: String) -> some View {
        Label(title, systemImage: systemImage)
            .labelStyle(.iconOnly)
            .font(.system(size: 26))
            .symbolRenderingMode(.monochrome)
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
    }

    private func websitePreviewBanner(_ preview: BackupModel.LocalPreview) -> some View {
        HStack(spacing: 10) {
            if preview.url == nil || preview.stopping {
                ProgressView().controlSize(.small)
            }
            Text(preview.stopping ? localized("Lokale Vorschau wird beendet …")
                 : preview.url != nil ? localized("Lokale Vorschau läuft")
                 : AppLocalization.message(preview.progress?.phase ?? "Lokale Vorschau wird vorbereitet …"))
            Spacer()
            if let url = preview.url, !preview.stopping {
                Link(localized("Im Browser öffnen"), destination: url)
            }
            if let folder = preview.folder, !preview.stopping {
                Button(localized("Arbeitskopie im Finder zeigen")) {
                    NSWorkspace.shared.activateFileViewerSelecting([folder])
                }
            }
            Button(localized("Vorschau beenden")) { model.stopWebsitePreview(for: profile.id) }
                .disabled(preview.stopping && model.websitePreviewLoads[profile.id] == nil)
        }
        .padding(11)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 8))
    }

    private var history: some View {
        let affectedSnapshots = model.securityBadge(for: profile).affectedSnapshots
        let snapshots = model.snapshots[profile.id] ?? []
        let canDelete = model.canLaunch("deleteSnapshots", profile: profile)
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(localized("Sicherungsstände")).font(.headline)
                Spacer()
                Button {
                    model.helpGuideTopic = .restore
                } label: {
                    historyActionLabel(localized("Hilfe zur Wiederherstellung"), systemImage: "questionmark.circle")
                }
                .buttonStyle(.borderless)
                .help(localized("Hilfe zur Wiederherstellung"))
            }
            Text(localized("Öffne gesicherte Dateien zur Übertragung oder speichere einen Sicherungsstand in einem neuen Ordner auf dem Mac."))
                .font(.callout)
                .foregroundStyle(.secondary)
            HStack {
                if profile.encryptArchive != false {
                    Button(localized("Sicherungsstände laden")) { model.launch("snapshots", profile: profile) }
                } else {
                    Menu(localized("Sicherungsstände laden")) {
                        Button(localized("Sicherungsordner laden")) {
                            model.launch("snapshots", profile: profile, includeEncryptedSnapshots: false)
                        }
                        Button(localized("Auch verschlüsselte Stände laden")) { model.launch("snapshots", profile: profile) }
                    }
                }
                Button(profile.encryptArchive != false ? localized("Verschlüsseltes Archiv prüfen") : localized("Sicherungsordner prüfen")) {
                    model.launch("verify", profile: profile)
                }
                .disabled(running || !model.canLaunch("verify", profile: profile))
                Spacer()
                if !snapshots.isEmpty {
                    Button(model.snapshotHistoryIsComplete(for: profile)
                           ? localized("Alle Sicherungsstände löschen …") : localized("Alle angezeigten Stände löschen …"),
                           systemImage: "trash") {
                        snapshotDeletionPrompt = SnapshotDeletionPrompt(snapshots: snapshots, all: true)
                    }
                    .disabled(!canDelete)
                }
            }
            .disabled(!model.canLaunch("snapshots", profile: profile) || model.destination(for: profile).isEmpty)
            if snapshots.isEmpty {
                ContentUnavailableView(localized("Keine Sicherungsstände angezeigt"), systemImage: "clock.arrow.circlepath",
                                       description: Text(localized("Sicherungsziel auswählen und vorhandene Stände laden.")))
            }
            ForEach(snapshots) { snapshot in
                let report = model.malwareReport(for: profile, snapshot: snapshot)
                let details = VStack(alignment: .leading, spacing: 4) {
                    Text(snapshot.displayDate).font(.headline)
                    Text(localized(snapshot.scope) + (snapshot.folder == nil ? localized(" · Verschlüsselt") : localized(" · Unverschlüsselt")))
                        .foregroundStyle(.secondary)
                    if affectedSnapshots.contains(snapshot.id) {
                        Label(localized("Sicherheitsbefund"), systemImage: "exclamationmark.shield")
                            .font(.caption).foregroundStyle(.red)
                    }
                    if let version = snapshot.directConnectorVersion {
                        Text(localized("Connector bei der Sicherung · {0}", version))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    if let report { malwareReportButton(report) }
                }
                let actions = HStack {
                    Button {
                        model.launch("checkBackupSecurity", profile: profile, snapshot: snapshot)
                    } label: {
                        historyActionLabel(SnapshotAction.security.title, systemImage: SnapshotAction.security.symbol)
                    }
                    .help(SnapshotAction.security.title)
                    .disabled(!model.canLaunch("checkBackupSecurity", profile: profile))
                    if model.websitePreviews[profile.id]?.snapshot == snapshot.id
                        || (report?.hasFindings != true && model.wordpressCoreReport(for: profile, snapshot: snapshot)?.hasSuspiciousPHP != true
                            && profile.canPreview(snapshot)) {
                        LocalWebsiteAction(model: model, profile: profile, snapshot: snapshot, side: 44)
                    }
                    if let url = profile.publicWebsiteURL {
                        Link(destination: url) {
                            WebsiteActionLabel(action: .online, side: 44)
                        }
                        .foregroundStyle(.primary)
                        .help(localized("Online öffnen · {0}", url.absoluteString))
                    }
                    if snapshot.containsFiles {
                        Button {
                            model.openSnapshotFiles(snapshot, for: profile.id)
                        } label: {
                            historyActionLabel(SnapshotAction.transfer.title, systemImage: SnapshotAction.transfer.symbol)
                        }
                        .help(SnapshotAction.transfer.title)
                    }
                    Button {
                        if let folder = model.chooseFolder(title: snapshot.localSaveTitle) {
                            model.launch("restore", profile: profile, snapshot: snapshot, restoreFolder: folder)
                        }
                    } label: {
                        historyActionLabel(snapshot.localSaveTitle, systemImage: SnapshotAction.save.symbol)
                    }
                    .help(snapshot.localSaveTitle)
                    .disabled(!model.canLaunch("restore", profile: profile))
                    Button {
                        migrationSnapshot = snapshot
                    } label: {
                        Label(localized("Server-Wiederherstellung vorbereiten …"), systemImage: "shippingbox")
                            .font(.callout)
                            .lineLimit(2)
                    }
                    .buttonStyle(.bordered)
                    .help(localized("Server-Wiederherstellung vorbereiten …"))
                    .disabled(!model.canLaunch("exportMigration", profile: profile) || affectedSnapshots.contains(snapshot.id))
                    Button {
                        if let latest = snapshots.first, snapshot.id == latest.id || snapshot.creationDate == latest.creationDate {
                            snapshotDeletionPrompt = SnapshotDeletionPrompt(snapshots: [snapshot], all: false)
                        } else {
                            model.deleteSnapshotSelection([snapshot], all: false, confirmed: false, for: profile)
                        }
                    } label: {
                        historyActionLabel(SnapshotAction.delete.title, systemImage: SnapshotAction.delete.symbol)
                    }
                    .help(SnapshotAction.delete.title)
                    .disabled(!canDelete)
                }
                .buttonStyle(.borderless)
                ViewThatFits(in: .horizontal) {
                    HStack {
                        details
                        Spacer(minLength: 12)
                        actions
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        details
                        actions.frame(maxWidth: .infinity, alignment: .trailing)
                    }
                }
                .padding(11)
                .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 8))
            }
        }
    }

    private var security: some View {
        let snapshots = model.snapshots[profile.id] ?? []
        let snapshot = snapshots.first(where: { $0.id == securitySnapshotID }) ?? snapshots.first
        let badge = model.securityBadge(for: profile)
        let progress = model.securityProgress(for: profile)
        let malware = snapshot.flatMap { model.malwareReport(for: profile, snapshot: $0) }
        let core = model.wordpressCoreReport(for: profile, snapshot: snapshot)
        return VStack(alignment: .leading, spacing: 18) {
            if !badge.affectedSnapshots.isEmpty { securityFindings(badge, snapshots: snapshots) }
            HStack {
                if let snapshot {
                    Picker(localized("Sicherungsstand"), selection: Binding(
                        get: { snapshot.id }, set: { securitySnapshotID = $0 })) {
                        ForEach(snapshots) { item in
                            Text(item.displayDate + " · " + localized(item.scope)).tag(item.id)
                        }
                    }
                    .frame(maxWidth: 395)
                }
                Menu(localized("Sicherungsstände laden")) {
                    Button(localized("Sicherungsordner laden")) {
                        model.launch("snapshots", profile: profile, includeEncryptedSnapshots: false)
                    }
                    Button(localized("Auch verschlüsselte Stände laden")) {
                        model.launch("snapshots", profile: profile, includeEncryptedSnapshots: true)
                    }
                }
                .fixedSize()
                .disabled(model.destination(for: profile).isEmpty || !model.canLaunch("snapshots", profile: profile))
            }
            if let progress {
                progressDisplay(progress)
                .padding(11)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.accentColor.opacity(0.1), in: RoundedRectangle(cornerRadius: 8))
                .accessibilityElement(children: .combine)
            }
            if snapshot == nil {
                Text(localized("Keine Sicherungsstände angezeigt")).foregroundStyle(.secondary)
            }
            Button(localized("Sicherheitsprüfung starten"), systemImage: "shield.lefthalf.filled") {
                if let snapshot { model.launch("checkBackupSecurity", profile: profile, snapshot: snapshot) }
            }
            .disabled(snapshot == nil || progress != nil || !model.canLaunch("checkBackupSecurity", profile: profile))
            Text(localized("Prüft den Sicherungsstand mit ClamAV und vergleicht WordPress-Kerndateien mit der offiziellen Version."))
                .font(.callout).foregroundStyle(.secondary)
            GroupBox {
                VStack(alignment: .leading, spacing: 9) {
                    if let latest = model.latestMalwareReport(for: profile) {
                        Text(localized("Letzter Malware-Scan · {0}", latest.dateFormatted)).foregroundStyle(.secondary)
                        if latest.id != snapshot?.id {
                            malwareReportButton(latest)
                        }
                    }
                    if let malware { malwareReportButton(malware) }
                    else if snapshot != nil { Text(localized("Dieser Sicherungsstand wurde noch nicht auf Malware geprüft.")) }
                    if model.malwareScanner?.installed == true {
                        Button(localized("Jetzt auf Malware prüfen"), systemImage: "shield") {
                            if let snapshot { model.launch("scanSavedBackup", profile: profile, snapshot: snapshot) }
                        }
                        .disabled(snapshot == nil || progress != nil || !model.canLaunch("scanSavedBackup", profile: profile))
                        Text(model.settings.malwareScanEnabled == true
                             ? localized("Automatische Prüfung bei neuen Sicherungen aktiv.")
                             : localized("Automatische Prüfung bei neuen Sicherungen aus."))
                            .font(.callout).foregroundStyle(.secondary)
                    } else if model.malwareSetupRunning {
                        ProgressView().controlSize(.small)
                    } else {
                        Button(localized("ClamAV-Einstellungen öffnen")) { openSettings() }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(8)
            } label: {
                Label(localized("Malware-Prüfung"), systemImage: "shield")
            }
            GroupBox {
                VStack(alignment: .leading, spacing: 9) {
                    Text(localized("Vergleicht die gesicherten WordPress-Kerndateien mit den offiziellen Prüfsummen. Eine Reparatur wirkt auf den Server. Der Prüfbefund gehört weiterhin zum Sicherungsstand."))
                        .font(.callout).foregroundStyle(.secondary)
                    Text(localized("Bei neuen Sicherungen automatisch aktiv."))
                        .font(.callout).foregroundStyle(.secondary)
                    if let core {
                        let effective = core.applyingExceptions(Set((profile.ignoredMissingWordPressFiles ?? []).map { Data($0.utf8) }))
                        Text(effective.summary)
                            .foregroundStyle(effective.hasConfirmedDifferences ? Color.red : (effective.hasUnreadableFiles ? .orange : .primary))
                        if effective.issueCount < core.issueCount {
                            Text(localized("Ignorierte fehlende Dateien · {0}", core.issueCount - effective.issueCount))
                                .font(.callout).foregroundStyle(.secondary)
                        }
                        let release = [core.version, core.locale].compactMap { $0 }.joined(separator: " · ")
                        Text(release.isEmpty ? core.dateFormatted : release + " · " + core.dateFormatted)
                            .font(.callout).foregroundStyle(.secondary)
                        if let error = core.error { Text(error).font(.callout).textSelection(.enabled) }
                        wordpressMissingActions(core, effective: effective, snapshot: snapshot, busy: progress != nil)
                        if !core.issues.isEmpty {
                            DisclosureGroup(localized("Abweichungen anzeigen")) {
                                LazyVStack(alignment: .leading, spacing: 8) {
                                    if core.issues.count < core.issueCount {
                                        Text(localized("Zeigt {0} von {1} Abweichungen", core.issues.count, core.issueCount))
                                            .foregroundStyle(.secondary)
                                    }
                                    ForEach(Array(core.issues.enumerated()), id: \.offset) { _, issue in
                                        VStack(alignment: .leading, spacing: 3) {
                                            Text(issue.path).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                                            Text(issue.title).font(.callout).foregroundStyle(.secondary)
                                            if issue.indicators?.contains("obfuscatedPHP") == true {
                                                Label(localized("Hinweis auf verschleierten PHP-Code"), systemImage: "exclamationmark.shield")
                                                    .font(.callout).foregroundStyle(.red)
                                            }
                                            if let snapshot, ["modified", "additional"].contains(issue.kind) {
                                                quarantineButton(path: issue.path, kind: "core", snapshot: snapshot)
                                            }
                                            if let receipt = core.liveRepair(for: issue, on: profile) {
                                                Label(localized("Am Server geprüft · {0}", receipt.dateFormatted), systemImage: "checkmark.circle")
                                                    .font(.callout).foregroundStyle(.secondary)
                                            }
                                            if let snapshot, issue.canRepair(on: profile) {
                                                Button(issue.repairLabel) {
                                                    wordpressRepairPrompt = WordPressRepairPrompt(profileID: profile.id, address: profile.editAddress,
                                                                                                 issues: [issue], snapshot: snapshot)
                                                }
                                                .disabled(progress != nil || !model.canLaunch("repairWordPressCore", profile: profile))
                                                .font(.callout)
                                            }
                                            if issue.repairKind == "missing" {
                                                ruleButton(.missingCore, paths: [issue.path]).font(.callout)
                                            }
                                        }
                                    }
                                }
                                .padding(.vertical, 7)
                            }
                            .id(core.snapshot)
                        }
                    }
                    Button(localized("WordPress-Kerndateien vergleichen"), systemImage: "checkmark.seal") {
                        if let snapshot { model.launch("compareWordPressCore", profile: profile, snapshot: snapshot) }
                    }
                    .disabled(snapshot?.containsFiles != true || progress != nil || !model.canLaunch("compareWordPressCore", profile: profile))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(8)
            } label: {
                Label(localized("WordPress-Dateivergleich"), systemImage: "checkmark.seal")
            }
            if SecurityFileRule.allCases.contains(where: { !(profile[keyPath: $0.storage] ?? []).isEmpty }) {
                DisclosureGroup(localized("Gespeicherte Ausnahmen")) {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        securityRules(.backupExclusion)
                        securityRules(.malwareGap)
                        securityRules(.missingCore)
                    }
                    .padding(.vertical, 7)
                }
            }
            quarantineSection
        }
    }

    private func securityRules(_ rule: SecurityFileRule) -> some View {
        ForEach(Array((profile[keyPath: rule.storage] ?? []).enumerated()), id: \.offset) { _, path in
            VStack(alignment: .leading, spacing: 2) {
                Text(path).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                ruleButton(rule, paths: [path]).font(.callout)
            }
        }
    }

    @ViewBuilder
    private func wordpressMissingActions(_ core: WordPressCoreReport, effective: WordPressCoreReport,
                                         snapshot: Snapshot?, busy: Bool) -> some View {
        if !core.missingIssues.isEmpty {
            let pending = effective.missingIssues.filter { core.liveRepair(for: $0, on: profile) == nil }
            ViewThatFits(in: .horizontal) {
                HStack { wordpressMissingButtons(core, pending: pending, snapshot: snapshot, busy: busy) }
                VStack(alignment: .leading) { wordpressMissingButtons(core, pending: pending, snapshot: snapshot, busy: busy) }
            }
            if !core.listsAllMissing {
                Text(localized("Ein neuer Vergleich lädt die vollständige Liste fehlender Dateien."))
                    .font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    private func wordpressMissingButtons(_ core: WordPressCoreReport, pending: [WordPressCoreReport.Issue],
                                         snapshot: Snapshot?, busy: Bool) -> some View {
        Button(localized("Alle fehlenden Dateien hochladen")) {
            guard let snapshot, !pending.isEmpty else { return }
            wordpressRepairPrompt = WordPressRepairPrompt(profileID: profile.id, address: profile.editAddress,
                                                         issues: pending, snapshot: snapshot)
        }
        .disabled(snapshot == nil || pending.isEmpty || !core.listsAllMissing || busy
                  || pending.contains { !$0.canRepair(on: profile) } || !model.canLaunch("repairWordPressCore", profile: profile))
        ruleButton(.missingCore, paths: core.missingIssues.map(\.path))
            .disabled(!core.listsAllMissing)
    }

    private func securityFindings(_ badge: ProfileSecurityBadge, snapshots: [Snapshot]) -> some View {
        let affected = snapshots.filter { badge.affectedSnapshots.contains($0.id) }
        let unloadedEncrypted = badge.affectedSnapshots.subtracting(snapshots.map(\.id)).contains { !$0.hasPrefix("plain-") }
        return GroupBox {
            VStack(alignment: .leading, spacing: 9) {
                if badge.status == .historicalFindings {
                    Text(badge.status.title).font(.callout)
                }
                Text(localized("Um die Befunde aus dem Archiv zu entfernen, lösche die betroffenen Sicherungsstände unter Wiederherstellung."))
                    .font(.callout).foregroundStyle(.secondary)
                ForEach(affected) { snapshot in
                    Button {
                        securitySnapshotID = snapshot.id
                    } label: {
                        Label(snapshot.displayDate + " · " + localized(snapshot.scope), systemImage: "doc.text.magnifyingglass")
                    }
                    .buttonStyle(.link)
                    .help(localized("Sicherheitsbefund"))
                }
                HStack {
                    Button(localized("Wiederherstellung öffnen")) { pane = .restore }
                    if unloadedEncrypted {
                        Button(localized("Auch verschlüsselte Stände laden")) {
                            model.launch("snapshots", profile: profile, includeEncryptedSnapshots: true)
                        }
                        .disabled(!model.canLaunch("snapshots", profile: profile) || model.destination(for: profile).isEmpty)
                    }
                }
            }
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
        } label: {
            Label(localized("Betroffene Sicherungsstände · {0}", badge.affectedSnapshots.count), systemImage: badge.symbol)
                .foregroundStyle(badge.status.color)
        }
    }

    private func quarantineButton(path: String, kind: String, snapshot: Snapshot) -> some View {
        let relative = kind == "malware" && path.hasPrefix("site/") ? String(path.dropFirst(5)) : path
        let saved = model.securityQuarantine[profile.id]?.contains { $0.snapshot == snapshot.id && $0.path == relative } == true
        return Button(localized(saved ? "In Quarantäne gesichert" : "Kopie in lokale Quarantäne sichern")) {
            model.launch("quarantineBackupFile", profile: profile, snapshot: snapshot,
                         quarantineSelection: SecurityQuarantineSelection(path: path, kind: kind))
        }
        .disabled(saved || !model.canLaunch("quarantineBackupFile", profile: profile))
        .font(.callout)
    }

    private var quarantineSection: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 9) {
                Text(localized("Quarantänekopien liegen lokal außerhalb der Sicherungsordner. Sie haben die Endung .bin, keine Ausführungsrechte und eine SHA-256-Prüfsumme."))
                    .font(.callout).foregroundStyle(.secondary)
                if let entries = model.securityQuarantine[profile.id] {
                    if entries.isEmpty { Text(localized("Keine Dateien in Quarantäne.")).foregroundStyle(.secondary) }
                    ForEach(entries) { entry in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(entry.path).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                            Text(entry.details + " · " + ByteCountFormatter.string(fromByteCount: entry.size, countStyle: .file))
                                .font(.callout).foregroundStyle(.secondary)
                            Text(entry.sha256).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                        }
                    }
                } else { ProgressView().controlSize(.small) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(8)
        } label: {
            Label(localized("Quarantäne"), systemImage: "lock.shield")
        }
    }

    private func malwareReportButton(_ report: MalwareReport) -> some View {
        let effective = report.applyingExceptions(Set((profile.ignoredMalwareGaps ?? []).map { Data($0.utf8) }))
        return HStack(spacing: 4) {
            if effective.skipped > 0 {
                let clean = !report.hasFindings && report.state == "partial" && (report.checked ?? 0) > 0
                Label(clean ? localized("ClamAV · Keine Funde") + "," : effective.summary,
                      systemImage: report.hasFindings ? "exclamationmark.shield.fill" : "shield")
                    .foregroundStyle(report.hasFindings ? Color.red : .primary)
                Button { selectedMalwareReport = report } label: {
                    Text(localized("{0} nicht vollständig geprüft", effective.skipped))
                        .underline()
                        .foregroundStyle(.orange)
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(.isLink)
            } else {
                Button { selectedMalwareReport = report } label: {
                    Label(effective.summary, systemImage: report.hasFindings ? "exclamationmark.shield.fill" : "shield")
                }
                .buttonStyle(.borderless)
                .foregroundStyle(report.hasFindings ? Color.red : Color.accentColor)
            }
        }
    }

    private func malwareReportSheet(_ report: MalwareReport) -> some View {
        let gaps = report.gaps ?? []
        let gapPaths = gaps.flatMap(\.paths)
        let allPathsKnown = gapPaths.count == report.skipped
        let acknowledged = report.skipped - report.applyingExceptions(Set((profile.ignoredMalwareGaps ?? []).map { Data($0.utf8) })).skipped
        return VStack(alignment: .leading, spacing: 12) {
            Label(report.summary, systemImage: report.hasFindings ? "exclamationmark.shield.fill" : "shield")
                .font(.headline)
                .foregroundStyle(report.hasFindings ? Color.red : Color.primary)
            Text(report.dateFormatted).foregroundStyle(.secondary)
            if let version = report.version { Text(version).font(.callout).foregroundStyle(.secondary) }
            if let checked = report.checked { Text(localized("Dateien vollständig geprüft · {0}", checked)) }
            if let empty = report.empty, empty > 0 {
                Text(localized("Leere Dateien · {0}", empty)).foregroundStyle(.secondary)
            }
            if report.skipped > 0 {
                Text(localized("Nicht vollständig geprüft · {0}", report.skipped)).fontWeight(.medium)
                if acknowledged > 0 {
                    Text(localized("Ausgeblendete Prüflücken · {0}", acknowledged)).foregroundStyle(.secondary)
                }
                if report.gaps == nil {
                    Text(localized("Ein neuer Scan zeigt die Gründe und Dateipfade."))
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
            if let error = report.signatureUpdateError {
                Text(localized("Signaturen konnten nicht aktualisiert werden."))
                Text(error).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
            }
            if let error = report.error { Text(error).textSelection(.enabled) }
            if report.hasFindings || !gaps.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if report.findingCount > report.findings.count {
                            Text(localized("Zeigt {0} von {1} Funden", report.findings.count, report.findingCount))
                                .font(.callout)
                        }
                        ForEach(Array(report.findings.enumerated()), id: \.offset) { _, finding in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(finding.path).textSelection(.enabled)
                                Text(finding.signature).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                                if finding.path.hasPrefix("site/"), let snapshot = model.snapshots[profile.id]?.first(where: { $0.id == report.snapshot }) {
                                    quarantineButton(path: finding.path, kind: "malware", snapshot: snapshot)
                                }
                            }
                        }
                        ForEach(gaps) { gap in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(gap.title + " · " + gap.count.formatted()).fontWeight(.medium)
                                ForEach(Array(gap.paths.enumerated()), id: \.offset) { _, path in
                                    HStack {
                                        Text(path).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                                        Spacer()
                                        Menu(localized("Aktionen")) {
                                            ruleButton(.backupExclusion, paths: [path].compactMap(SecurityFileRule.backupExclusion.path))
                                            ruleButton(.malwareGap, paths: [path].compactMap(SecurityFileRule.malwareGap.path))
                                        }
                                        .fixedSize()
                                    }
                                }
                                if !gap.paths.isEmpty && gap.count > gap.paths.count {
                                    Text(localized("Weitere Einträge · {0}", gap.count - gap.paths.count))
                                        .font(.callout).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(minHeight: 110, maxHeight: 310)
            }
            if !gapPaths.isEmpty {
                Text(localized("Ausgeschlossene Dateien fehlen in künftigen Sicherungen. Ausgeblendete Prüflücken bleiben im Bericht sichtbar."))
                    .font(.callout).foregroundStyle(.secondary)
                if !allPathsKnown {
                    Text(localized("Sammelaktionen benötigen einen Dateipfad für jeden Eintrag."))
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
            HStack {
                Spacer()
                if !gapPaths.isEmpty {
                    ViewThatFits(in: .horizontal) {
                        HStack {
                            malwareGapActions(gapPaths)
                        }
                        Menu(localized("Für alle Dateien")) {
                            malwareGapActions(gapPaths)
                        }
                    }
                    .disabled(!allPathsKnown)
                }
                Button(localized("Schließen")) { selectedMalwareReport = nil }
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(20)
        .frame(minWidth: 660, maxWidth: 660, minHeight: report.hasFindings || !gaps.isEmpty ? 300 : 180)
    }

    @ViewBuilder
    private func malwareGapActions(_ paths: [String]) -> some View {
        ruleButton(.backupExclusion, paths: paths.compactMap(SecurityFileRule.backupExclusion.path))
        ruleButton(.malwareGap, paths: paths.compactMap(SecurityFileRule.malwareGap.path))
    }

    private func field(_ label: String, _ value: Binding<String>, _ placeholder: String) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            TextField(label, text: value, prompt: Text(placeholder)).labelsHidden()
        }
    }

    private func secret(_ label: String, value: Binding<String>, key: String) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            HStack {
                SecureField(label, text: value, prompt: Text(localized("Im Schlüsselbund speichern"))).labelsHidden()
                Button(localized("Speichern")) { model.saveCredential(value.wrappedValue, key: key); value.wrappedValue = "" }
                    .disabled(value.wrappedValue.isEmpty)
            }
        }
    }
}

private final class FileTransferScratch {
    let url: URL

    init() throws {
        url = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
            .appending(path: "dirschl-transfer-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: false,
                                                attributes: [.posixPermissions: 0o700])
    }

    deinit { try? FileManager.default.removeItem(at: url) }
}

private struct BrowserTransferSource: Codable, Equatable {
    let token: UUID
    let profileID: UUID
    let connection: [String]
    let localRoot: String
    let snapshotID: String?
}

private struct ManagerDrag: Codable {
    let session: UUID
    let side: ManagerSide
    let directory: String
    let paths: [String]
    var source: BrowserTransferSource? = nil
    static let pasteboardType = NSPasteboard.PasteboardType("com.dirschl.backup.file-selection")
    static let contentType = UTType(exportedAs: pasteboardType.rawValue)

    func pasteboardItem(fileURL: URL? = nil) -> NSPasteboardItem? {
        guard let data = try? JSONEncoder().encode(self) else { return nil }
        let item = NSPasteboardItem()
        item.setData(data, forType: Self.pasteboardType)
        if let fileURL { item.setString(fileURL.absoluteString, forType: .fileURL) }
        return item
    }

    static func read(from pasteboard: NSPasteboard) -> [ManagerDrag] {
        (pasteboard.pasteboardItems ?? []).compactMap { item in
            guard let data = item.data(forType: pasteboardType) else { return nil }
            return try? JSONDecoder().decode(ManagerDrag.self, from: data)
        }
    }

    static func combined(_ items: [ManagerDrag], in session: UUID? = nil) -> ManagerDrag? {
        guard let first = items.first, session == nil || first.session == session,
              items.allSatisfy({ $0.session == first.session && $0.side == first.side && $0.directory == first.directory
                  && $0.source == first.source })
        else { return nil }
        var known = Set<Data>()
        let paths = items.flatMap(\.paths).filter { known.insert(Data($0.utf8)).inserted }
        guard !paths.isEmpty else { return nil }
        return ManagerDrag(session: first.session, side: first.side, directory: first.directory, paths: paths, source: first.source)
    }

    static func fileURLs(from pasteboard: NSPasteboard) -> [URL] {
        (pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL]) ?? []
    }

    static var externalTypes: [NSPasteboard.PasteboardType] {
        [.fileURL] + NSFilePromiseReceiver.readableDraggedTypes.map { NSPasteboard.PasteboardType($0) }
    }

    static func canReceiveExternalFiles(from pasteboard: NSPasteboard) -> Bool {
        !fileURLs(from: pasteboard).isEmpty || pasteboard.canReadObject(forClasses: [NSFilePromiseReceiver.self], options: nil)
    }

    @MainActor static func receiveExternalFiles(from pasteboard: NSPasteboard,
        copy: @escaping @MainActor ([URL], FileTransferScratch?) -> Bool, failed: @escaping @MainActor (Error) -> Void) -> Bool {
        let urls = fileURLs(from: pasteboard)
        if !urls.isEmpty { return copy(urls, nil) }
        guard let promises = pasteboard.readObjects(forClasses: [NSFilePromiseReceiver.self], options: nil) as? [NSFilePromiseReceiver],
              !promises.isEmpty else { return false }
        do {
            let scratch = try FileTransferScratch()
            for promise in promises {
                promise.receivePromisedFiles(atDestination: scratch.url, options: [:], operationQueue: .main) { url, error in
                    Task { @MainActor in
                        if let error { failed(error) }
                        else { _ = copy([url], scratch) }
                    }
                }
            }
            return true
        } catch { failed(error); return false }
    }
}

private final class BrowserFilePromise: NSFilePromiseProvider, NSFilePromiseProviderDelegate {
    private let name: String
    private let selection: Data
    private let write: @MainActor (URL) async throws -> Void

    init?(entry: BrowserEntry, drag: ManagerDrag, write: @escaping @MainActor (URL) async throws -> Void) {
        guard let data = try? JSONEncoder().encode(drag) else { return nil }
        self.name = entry.name
        self.selection = data
        self.write = write
        let candidate = UTType(filenameExtension: (entry.name as NSString).pathExtension)
        let type = entry.directory ? UTType.folder : candidate.flatMap { $0.conforms(to: .data) ? $0 : nil } ?? .data
        super.init()
        fileType = type.identifier
        delegate = self
    }

    required init?(coder: NSCoder) { nil }

    override func writableTypes(for pasteboard: NSPasteboard) -> [NSPasteboard.PasteboardType] {
        super.writableTypes(for: pasteboard) + [ManagerDrag.pasteboardType]
    }

    override func pasteboardPropertyList(forType type: NSPasteboard.PasteboardType) -> Any? {
        type == ManagerDrag.pasteboardType ? selection : super.pasteboardPropertyList(forType: type)
    }

    func filePromiseProvider(_ filePromiseProvider: NSFilePromiseProvider, fileNameForType fileType: String) -> String { name }

    nonisolated func filePromiseProvider(_ filePromiseProvider: NSFilePromiseProvider, writePromiseTo url: URL,
                                         completionHandler: @escaping (Error?) -> Void) {
        Task { @MainActor in
            do { try await write(url); completionHandler(nil) }
            catch { completionHandler(error) }
        }
    }
}

private struct BrowserNameFilter {
    private let query: String
    private let locale: Locale

    init(_ text: String) {
        query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        locale = AppLocalization.locale
    }

    var isActive: Bool { !query.isEmpty }

    func matches(_ name: String) -> Bool {
        !isActive || name.range(of: query, options: [.caseInsensitive, .diacriticInsensitive], locale: locale) != nil
    }
}

private enum BrowserSearchMode {
    case filter, search
}

private struct BrowserSearchIndex {
    let scope: [String]
    private(set) var entries: [BrowserEntry] = []
    private(set) var foldersWithSubfolders: Set<String> = []
    var cached: [BrowserEntry] = []
    var results: [BrowserEntry] = []
    var complete = false
    var error: String?
    let id = UUID()

    mutating func append(_ batch: [BrowserEntry]) {
        entries.append(contentsOf: batch)
        for entry in batch where entry.directory {
            foldersWithSubfolders.insert(entry.parentDirectory)
        }
    }

    mutating func updateResults(filter: BrowserNameFilter, sort: BrowserSort) {
        var matches = entries.filter { filter.matches($0.name) }
        if !cached.isEmpty {
            let paths = Set(matches.map { Data($0.path.utf8) })
            matches += cached.filter { filter.matches($0.name) && !paths.contains(Data($0.path.utf8)) }
        }
        results = sort.ordered(matches)
    }
}

private struct ManagerPaneState {
    var path = ""
    var sort = BrowserSort() {
        didSet {
            if oldValue != sort {
                entries = sort.ordered(entries)
                applyFilter()
                updateSearchResults()
            }
        }
    }
    private(set) var entries: [BrowserEntry] = []
    var searchText = "" {
        didSet {
            if oldValue != searchText {
                searchSelection = nil
                markedSearchFile = nil
                applyFilter()
                updateSearchResults()
            }
        }
    }
    var searchMode = BrowserSearchMode.filter {
        didSet {
            if oldValue != searchMode {
                selection = []
                searchSelection = nil
                markedSearchFile = nil
                applyFilter()
                updateSearchResults()
            }
        }
    }
    var searchIndex: BrowserSearchIndex?
    var searchSelection: String?
    private(set) var markedSearchFile: BrowserEntry?
    private(set) var visibleEntries: [BrowserEntry] = []
    var selection: Set<String> = []
    var loading = true
    var error: String?
    var scope: [String] = []
    var generation = UUID()
    private(set) var listedPath: Data?
    private(set) var contentRevision = UUID()
    var listings: [String: [BrowserEntry]] = [:]
    var folderHints: [String: Set<String>] = [:]
    var checkedHints: [String: Set<String>] = [:]
    var loadingHints: Set<String> = []
    var requests: [String: Task<[BrowserEntry], Error>] = [:]
    var expanded: Set<String> = [""]
    var treeErrors: [String: String] = [:]

    var filter: BrowserNameFilter { BrowserNameFilter(searchMode == .filter ? searchText : "") }
    var showsSearch: Bool { searchMode == .search && BrowserNameFilter(searchText).isActive }
    var selectedSearchEntry: BrowserEntry? {
        guard showsSearch, let searchSelection else { return nil }
        return searchIndex?.results.first { $0.path == searchSelection }
    }
    var selected: [BrowserEntry] {
        showsSearch || selection.isEmpty ? [] : visibleEntries.filter { selection.contains($0.path) }
    }
    var parentPath: String? {
        guard !path.isEmpty else { return nil }
        return path.split(separator: "/").dropLast().joined(separator: "/")
    }

    func hasSubfolders(_ folder: String) -> Bool {
        if let listing = listings[folder] { return listing.contains(where: \.directory) }
        if let searchIndex, searchIndex.scope == scope, searchIndex.complete {
            return searchIndex.foldersWithSubfolders.contains(folder)
        }
        let parent = folder.lastIndex(of: "/").map { String(folder[..<$0]) } ?? ""
        return folderHints[parent]?.contains(folder) == true
    }

    mutating func beginLoading(cached: [BrowserEntry]) {
        listedPath = nil
        showEntries(cached)
        selection = []
        error = nil
        loading = true
    }

    mutating func showEntries(_ entries: [BrowserEntry]) {
        self.entries = sort.ordered(entries)
        contentRevision = UUID()
        applyFilter()
    }

    mutating func finishLoading() {
        loading = false
        listedPath = error == nil ? Data(path.utf8) : nil
        if let file = markedSearchFile?.path, error == nil,
           visibleEntries.contains(where: { $0.path == file }) { selection = [file] }
    }

    mutating func navigateToFavorite(_ folder: String, keeping entry: BrowserEntry? = nil) {
        let previous = entry ?? selectedSearchEntry ?? markedSearchFile
        let sameFolder = path == folder
        searchMode = .filter
        path = folder
        if !sameFolder { selection = [] }
        markedSearchFile = previous.flatMap { $0.directory ? nil : $0 }
        reveal(folder)
        if let file = markedSearchFile, folder.isEmpty || file.path.hasPrefix(folder + "/") {
            reveal(file.parentDirectory)
        }
        if sameFolder && !loading, let file = markedSearchFile,
           visibleEntries.contains(where: { $0.path == file.path }) {
            selection = [file.path]
        }
    }

    mutating func selectRows(_ paths: Set<String>) {
        if let file = markedSearchFile, !paths.contains(file.path) { markedSearchFile = nil }
        selection = paths
    }

    private mutating func applyFilter() {
        let filter = self.filter
        visibleEntries = filter.isActive ? entries.filter { filter.matches($0.name) } : entries
        if !selection.isEmpty {
            selection = Set(selected.map(\.path))
        }
    }

    mutating func updateSearchResults() {
        guard showsSearch else { return }
        searchIndex?.updateResults(filter: BrowserNameFilter(searchText), sort: sort)
    }

    mutating func resetListings(for scope: [String], keepExpansion: Bool = false) {
        for request in requests.values { request.cancel() }
        requests.removeAll()
        listings.removeAll()
        folderHints.removeAll()
        checkedHints.removeAll()
        loadingHints.removeAll()
        treeErrors.removeAll()
        markedSearchFile = nil
        generation = UUID()
        listedPath = nil
        self.scope = scope
        if !keepExpansion { expanded = [""] }
    }

    mutating func reveal(_ folder: String) {
        var current = ""
        expanded.insert(current)
        for part in folder.split(separator: "/") {
            current += (current.isEmpty ? "" : "/") + part
            expanded.insert(current)
        }
    }

    mutating func followRename(_ rename: BrowserRename) {
        if let target = rename.target {
            path = renamedPath(path, from: rename.source, to: target)
            expanded = Set(expanded.map { renamedPath($0, from: rename.source, to: target) })
            selection = Set(selection.map { renamedPath($0, from: rename.source, to: target) })
        } else {
            func movedOutside(_ path: String) -> Bool { path == rename.source || path.hasPrefix(rename.source + "/") }
            if movedOutside(path) { path = rename.source.split(separator: "/").dropLast().joined(separator: "/") }
            expanded = expanded.filter { !movedOutside($0) }
            selection = selection.filter { !movedOutside($0) }
        }
    }
}

private struct MigrationExportView: View {
    private enum Step: Int {
        case target = 1, installer, restore

        var title: String {
            switch self {
            case .target: localized("Ziel vorbereiten")
            case .installer: localized("Installer hochladen")
            case .restore: localized("Im Browser wiederherstellen")
            }
        }
    }

    @ObservedObject var model: BackupModel
    let profile: Profile
    let snapshot: Snapshot
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @State private var rewriteWordPress = true
    @State private var step = Step.target
    @State private var packageFolder: URL?
    @State private var busy = false
    @State private var failure: String?

    private struct PackageKey: Decodable {
        let key: String
    }

    private var canMoveWordPress: Bool {
        profile.kindForDisplay == .wordpress && snapshot.tag == "dateien-und-datenbank"
    }

    private var target: URL? {
        let value = address.trimmingCharacters(in: .whitespacesAndNewlines)
        let input = value.contains("://") ? value : "https://" + value
        guard let url = URL(string: input),
              url.scheme == "https", let host = url.host, host.contains("."),
              url.port == nil, url.user == nil, url.password == nil, url.path.isEmpty || url.path == "/",
              url.query == nil, url.fragment == nil else { return nil }
        return url
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(localized("Server-Wiederherstellung vorbereiten")).font(.title2.bold())
            Text([profile.name, snapshot.displayDate, localized(snapshot.scope)].joined(separator: " · "))
                .foregroundStyle(.secondary)
            Divider()
            Text(localized("Schritt {0} von 3", step.rawValue) + " · " + step.title).font(.headline)
            instructions.disabled(busy)
            if busy { progressStatus }
            if let failure {
                Label(AppLocalization.message(failure), systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.red)
            }
            footer
        }
        .padding(22)
        .frame(width: 530)
        .interactiveDismissDisabled(busy)
    }

    @ViewBuilder private var progressStatus: some View {
        let update = model.foregroundJob(for: profile.id)?.progress
        let phase = update.map { AppLocalization.message($0.phase) } ?? localized("Wiederherstellungspaket wird vorbereitet …")
        if let fraction = update?.fraction {
            ProgressView(phase, value: fraction)
        } else {
            ProgressView(phase)
        }
    }

    private var footer: some View {
        HStack {
            if busy {
                Button(localized("Unterbrechen")) {
                    model.foregroundJob(for: profile.id)?.control.requestPause()
                }
            } else {
                Button(localized("Schließen"), role: .cancel) { dismiss() }
                if step != .target {
                    Button(localized("Zurück")) {
                        failure = nil
                        step = step == .restore ? .installer : .target
                    }
                }
            }
            Spacer()
            nextButton.keyboardShortcut(.defaultAction).disabled(busy)
        }
    }

    @ViewBuilder private var nextButton: some View {
        switch step {
        case .target:
            Button(localized("Paket vorbereiten")) { run("exportMigration", next: .installer) }
                .disabled(target == nil)
        case .installer:
            Button(localized("Paket übertragen")) { run("uploadMigration", next: .restore) }
        case .restore:
            Button(localized("Schlüssel kopieren und Installer öffnen")) { openInstaller() }
        }
    }

    @ViewBuilder private var instructions: some View {
        switch step {
        case .target:
            Text(localized("Beim Hoster brauchst du ein leeres Webverzeichnis mit HTTPS. Für einen Stand mit Datenbank brauchst du zusätzlich eine leere MySQL- oder MariaDB-Datenbank."))
            VStack(alignment: .leading, spacing: 6) {
                Text(localized("HTTPS-Zieldomain")).font(.subheadline)
                TextField(localized("HTTPS-Zieldomain"), text: $address, prompt: Text("https://test.example.com"))
                    .textFieldStyle(.roundedBorder)
            }
            if canMoveWordPress {
                Toggle(localized("WordPress-Adressen für die Zieldomain ändern"), isOn: $rewriteWordPress)
            }
            Text(localized("DIRSCHL Backup bereitet den gewählten Stand automatisch im privaten Arbeitsordner auf dem Mac vor."))
                .foregroundStyle(.secondary)
        case .installer:
            Text(localized("Lade dirschl-migration.php mit dem Dateimanager deines Hosters in das Web-Stammverzeichnis der Zieldomain. Danach überträgt DIRSCHL Backup die Sicherung direkt dorthin."))
            if let target {
                Text(target.host ?? "").font(.subheadline.monospaced()).textSelection(.enabled)
            }
            Button(localized("Installer im Finder zeigen"), systemImage: "folder") {
                guard let packageFolder else { return }
                let installer = packageFolder.appendingPathComponent("dirschl-migration.php")
                NSWorkspace.shared.activateFileViewerSelecting([installer])
            }
        case .restore:
            Text(localized("Das Paket liegt geprüft auf dem Server. Öffne den Installer und füge den kopierten Einmalschlüssel ein."))
            if snapshot.tag == "nur-datenbank" || snapshot.tag == "dateien-und-datenbank" {
                Text(localized("Trage Name, Benutzer und Kennwort der leeren Zieldatenbank aus dem Hosting-Menü ein."))
            }
            Text(localized("Prüfe die Wiederherstellung im Browser und starte sie anschließend."))
                .foregroundStyle(.secondary)
        }
    }

    private func run(_ action: String, next: Step) {
        guard let target else { return }
        failure = nil
        busy = true
        let selection = MigrationSelection(url: target.absoluteString, kind: profile.kindForDisplay,
                                           moveWordPress: canMoveWordPress && rewriteWordPress)
        model.launch(action, profile: profile, snapshot: snapshot, migration: selection) { result in
            busy = false
            switch result {
            case .success(let reply):
                if let folder = reply.folder {
                    packageFolder = URL(fileURLWithPath: folder, isDirectory: true)
                }
                step = next
            case .failure(let error):
                failure = error.localizedDescription
            }
        }
    }

    private func openInstaller() {
        guard let target, let packageFolder else { return }
        do {
            let data = try Data(contentsOf: packageFolder.appendingPathComponent("Paket.json"))
            let package = try JSONDecoder().decode(PackageKey.self, from: data)
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(package.key, forType: .string)
            NSWorkspace.shared.open(target.appendingPathComponent("dirschl-migration.php"))
        } catch {
            failure = localized("Der Einmalschlüssel konnte nicht geöffnet werden.")
        }
    }
}

private struct ServerTrashView: View {
    @Binding var profile: Profile
    @ObservedObject var model: BackupModel
    @State private var records: [ServerTrashRecord] = []
    @State private var selectedIDs: Set<String> = []
    @State private var browsedID: String?
    @State private var directory = "data"
    @State private var entries: [BrowserEntry] = []
    @State private var selectedPaths: Set<String> = []
    @State private var refresh = UUID()
    @State private var reading = false
    @State private var readingContents = false
    @State private var loadError: String?
    @State private var contentsError: String?
    @State private var configure = false
    @State private var pathDraft = ""
    @StateObject private var filePreview = FileBrowserPreview()

    private var profilePath: String {
        (profile.serverTrashDirectory ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }
    private var resolvedPath: String? {
        if profilePath.isEmpty { return profile.automaticTrashDirectory }
        return String(profilePath.reversed().drop(while: { $0 == "/" }).reversed()) + "/.dirschl-backup-trash"
    }
    private var browsed: ServerTrashRecord? { records.first { $0.id == browsedID } }
    private var busy: Bool { reading || !model.canLaunch("manageFiles", profile: profile) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            DisclosureGroup(localized("Papierkorb-Einstellungen"), isExpanded: $configure) {
                settings.padding(.top, 8)
            }
            if resolvedPath != nil {
                list
                if let browsed { contents(of: browsed) }
            } else if profile.fileTransport == .https {
                if profile.serverTrashResolvedEndpoint == profile.directConnectorURL, let error = profile.serverTrashSetupError {
                    Text(AppLocalization.message(error)).foregroundStyle(.secondary)
                } else {
                    Text(localized("Der Connector richtet den Papierkorb bei der Installationsprüfung ein."))
                        .foregroundStyle(.secondary)
                }
                Button(localized("Installation prüfen")) { model.launch("verifyDirectConnector", profile: profile) }
                    .disabled(busy || (profile.directConnectorURL ?? "").isEmpty)
            } else {
                Text(localized("Für dieses Profil ist kein Serverpapierkorb eingerichtet."))
                    .foregroundStyle(.secondary)
            }
        }
        .onAppear {
            configure = resolvedPath == nil
            pathDraft = profilePath
        }
        .onDisappear { filePreview.clear() }
        .task(id: [resolvedPath ?? "", refresh.uuidString, model.serverTrashRevision.uuidString] + profile.editAddress) {
            await loadRecords()
        }
        .task(id: [browsedID ?? "", directory, refresh.uuidString, model.serverTrashRevision.uuidString] + profile.editAddress) {
            if let browsed { await loadContents(of: browsed) }
        }
    }

    private var settings: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                TextField(localized("Absoluter Pfad"), text: $pathDraft,
                          prompt: Text(profile.fileTransport == .https ? localized("Automatisch") : "")).onSubmit(savePath)
                Button(localized("Pfad übernehmen"), action: savePath).disabled(pathDraft == profilePath)
            }
            if let resolvedPath {
                Text(resolvedPath).font(.caption.monospaced()).textSelection(.enabled)
            }
            if profile.fileTransport == .https {
                Text(localized("Leer lassen für den automatisch geschützten Ordner. Alternativ einen bestehenden privaten Ordner außerhalb der Website auf demselben Dateisystem angeben."))
            } else {
                Text(localized("Bestehenden privaten Ordner außerhalb aller Webverzeichnisse auf demselben Dateisystem angeben."))
            }
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                numberField("Gesamtgröße (MB)", value: \.serverTrashCapacityMB, defaultValue: 1000)
                numberField("Maximale Dateigröße (MB)", value: \.serverTrashFileLimitMB, defaultValue: 100)
                numberField("Speicherdauer (Tage)", value: \.serverTrashRetentionDays, defaultValue: 7)
            }
            Text(localized("Eine neue Speicherdauer gilt für neu gelöschte Einträge."))
            if profile.fileTransport == .https {
                Text(localized("Bei geändertem Pfad den HTTPS-Connector mit Upload-Freigabe erneut übertragen."))
            }
            Text(localized("Beim Pfadwechsel bleiben vorhandene Papierkorbeinträge am bisherigen Ort."))
        }
        .font(.callout)
        .textFieldStyle(.roundedBorder)
    }

    private func savePath() {
        profile.serverTrashDirectory = pathDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        pathDraft = profilePath
        selectedIDs.removeAll()
        browsedID = nil
        records = []
    }

    private func numberField(_ title: String, value: WritableKeyPath<Profile, Int64?>, defaultValue: Int64) -> some View {
        GridRow {
            Text(localized(title))
            TextField(localized(title), value: Binding(get: { profile[keyPath: value] ?? defaultValue },
                                                      set: { profile[keyPath: value] = max(1, $0) }),
                      format: .number.grouping(.never))
                .labelsHidden()
                .frame(width: 108)
        }
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                let used = records.reduce(Int64(0)) { total, record in
                    total.addingReportingOverflow(record.bytes).overflow ? .max : total + record.bytes
                }
                let capacity = max(1, min(profile.serverTrashCapacityMB ?? 1000, 9_000_000_000_000)) * 1_000_000
                Text(localized("{0} von {1}", fileSize(used), fileSize(capacity)))
                    .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
                if reading { ProgressView().controlSize(.small) }
                Spacer()
                Button {
                    refresh = UUID()
                } label: {
                    Label(localized("Ordnerinhalt aktualisieren"), systemImage: "arrow.clockwise").labelStyle(.iconOnly)
                }
                .disabled(reading)
            }
            if let loadError { Text(loadError).foregroundStyle(.red).font(.callout) }
            Table(records, selection: $selectedIDs) {
                TableColumn(localized("Ursprünglicher Pfad")) { item in
                    Label(item.path, systemImage: item.directory ? "folder" : item.link ? "link" : "doc")
                        .lineLimit(1).truncationMode(.middle).help(item.path)
                }
                TableColumn(localized("Größe")) { item in Text(fileSize(item.bytes)) }
                    .width(min: 85, ideal: 100)
                TableColumn(localized("Läuft ab")) { item in
                    Text(Date(timeIntervalSince1970: Double(item.expires)), format: .dateTime.day().month().year().hour().minute())
                }
                .width(min: 120, ideal: 145)
            }
            .contextMenu(forSelectionType: String.self) { ids in
                recordActions(records.filter { ids.contains($0.id) }, inMenu: true)
            } primaryAction: { ids in
                if ids.count == 1, let record = records.first(where: { ids.contains($0.id) }) {
                    if record.directory { open(record) }
                    else if !record.link { preview(record) }
                }
            }
            .frame(height: 220)
            .overlay {
                if records.isEmpty && !reading && loadError == nil {
                    Text(localized("Der Serverpapierkorb ist leer.")).foregroundStyle(.secondary).allowsHitTesting(false)
                }
            }
            HStack { recordActions(records.filter { selectedIDs.contains($0.id) }, inMenu: false) }
        }
    }

    @ViewBuilder private func recordActions(_ selection: [ServerTrashRecord], inMenu: Bool) -> some View {
        if !selection.isEmpty {
            if selection.count == 1, let record = selection.first {
                if record.directory {
                    Button(localized("Ordner öffnen")) { open(record) }
                } else if inMenu && !record.link {
                    Button(localized("Dateivorschau laden")) { preview(record) }
                }
            }
            if !inMenu { Spacer() }
            Button(localized("Wiederherstellen")) { restore(selection) }.disabled(busy)
            Button(localized("Herunterladen …")) {
                download(selection.map { ServerTrashDownload(receipt: $0.id, path: "data", originalPath: $0.path) })
            }
            .disabled(busy || selection.contains(where: \.link))
            Button(localized("Dauerhaft löschen …"), role: .destructive) { purge(selection) }.disabled(busy)
        }
    }

    private func contents(of record: ServerTrashRecord) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button {
                    enterDirectory(String(directory[..<(directory.lastIndex(of: "/") ?? directory.endIndex)]))
                } label: {
                    Label(localized("Übergeordneter Ordner"), systemImage: "arrow.up").labelStyle(.iconOnly)
                }
                .disabled(directory == "data")
                Text(record.name + directory.dropFirst("data".count))
                    .font(.caption.monospaced()).lineLimit(1).truncationMode(.middle)
                if readingContents { ProgressView().controlSize(.small) }
                Spacer()
                Button(localized("Schließen")) { browsedID = nil }
            }
            if let contentsError { Text(contentsError).foregroundStyle(.red).font(.callout) }
            Table(entries, selection: $selectedPaths) {
                TableColumn(localized("Name")) { item in
                    Label(item.name, systemImage: item.directory ? "folder" : "doc")
                }
                TableColumn(localized("Größe")) { item in Text(item.size.map(fileSize) ?? "–") }
                    .width(min: 85, ideal: 100)
            }
            .contextMenu(forSelectionType: String.self) { ids in
                let selection = entries.filter { ids.contains($0.path) }
                if selection.count == 1, let item = selection.first {
                    if item.directory {
                        Button(localized("Ordner öffnen")) { enter(item) }
                    } else {
                        Button(localized("Dateivorschau laden")) { preview(record, entry: item) }
                    }
                }
                contentDownload(record, selection: selection)
            } primaryAction: { ids in
                if ids.count == 1, let item = entries.first(where: { ids.contains($0.path) }) {
                    if item.directory { enter(item) }
                    else { preview(record, entry: item) }
                }
            }
            .frame(height: 175)
            contentDownload(record, selection: entries.filter { selectedPaths.contains($0.path) })
        }
    }

    @ViewBuilder private func contentDownload(_ record: ServerTrashRecord, selection: [BrowserEntry]) -> some View {
        if !selection.isEmpty {
            Button(localized("Herunterladen …")) {
                download(selection.map { ServerTrashDownload(receipt: record.id, path: $0.path, originalPath: record.path) })
            }
            .disabled(busy || readingContents)
        }
    }

    private func fileSize(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }

    private func loadRecords() async {
        loadError = nil
        guard resolvedPath != nil else {
            reading = false
            return
        }
        reading = true
        defer { if !Task.isCancelled { reading = false } }
        do {
            let action = ManagerFileAction(command: "serverTrashList", side: "remote", directory: "", localRoot: "")
            let reply = try await model.readServerTrash(in: profile, action: action)
            records = (reply.trashRecords ?? []).sorted { $0.expires > $1.expires }
            selectedIDs.formIntersection(records.map(\.id))
            if browsed == nil { browsedID = nil }
        } catch {
            if !Task.isCancelled {
                records = []
                selectedIDs.removeAll()
                browsedID = nil
                loadError = AppLocalization.message(error.localizedDescription)
            }
        }
    }

    private func loadContents(of record: ServerTrashRecord) async {
        contentsError = nil
        readingContents = true
        defer { if !Task.isCancelled { readingContents = false } }
        do {
            let action = ManagerFileAction(command: "serverTrashContents", side: "remote", directory: "", localRoot: "",
                                           trashReceipt: record.id, trashPath: directory)
            entries = try await model.readServerTrash(in: profile, action: action).entries ?? []
            selectedPaths.formIntersection(entries.map(\.path))
        } catch {
            if !Task.isCancelled {
                entries = []
                selectedPaths.removeAll()
                contentsError = AppLocalization.message(error.localizedDescription)
            }
        }
    }

    private func open(_ record: ServerTrashRecord) {
        if browsedID != record.id || directory != "data" { enterDirectory("data") }
        browsedID = record.id
    }

    private func enter(_ item: BrowserEntry) {
        enterDirectory(item.path)
    }

    private func enterDirectory(_ path: String) {
        directory = path
        entries = []
        selectedPaths.removeAll()
    }

    private func restore(_ selection: [ServerTrashRecord]) {
        let action = ManagerFileAction(command: "serverTrashRestore", side: "remote", directory: "", localRoot: "",
                                       trashReceipts: selection.map(\.id))
        model.launch("manageFiles", profile: profile, fileAction: action)
    }

    private func purge(_ selection: [ServerTrashRecord]) {
        let dialog = NSAlert()
        dialog.alertStyle = .warning
        dialog.messageText = localized("Auswahl dauerhaft löschen?")
        dialog.informativeText = selection.count == 1 ? selection[0].path
            : localized("{0} ausgewählte Einträge einschließlich ihrer Unterordner werden gelöscht.", selection.count)
        let remove = dialog.addButton(withTitle: localized("Dauerhaft löschen"))
        remove.hasDestructiveAction = true
        remove.keyEquivalent = ""
        dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
        guard dialog.runModal() == .alertFirstButtonReturn else { return }
        let action = ManagerFileAction(command: "serverTrashPurge", side: "remote", directory: "", localRoot: "",
                                       trashReceipts: selection.map(\.id))
        model.launch("manageFiles", profile: profile, fileAction: action)
    }

    private func download(_ selection: [ServerTrashDownload]) {
        guard let folder = model.chooseFolder(title: localized("Download-Ordner auswählen")) else { return }
        let action = ManagerFileAction(command: "serverTrashDownload", side: "remote", directory: "", localRoot: folder,
                                       trashDownloads: selection)
        model.launch("manageFiles", profile: profile, fileAction: action)
    }

    private func preview(_ record: ServerTrashRecord, entry: BrowserEntry? = nil) {
        let file = entry ?? BrowserEntry(path: "data", name: record.name, directory: false, size: record.bytes, modified: nil)
        filePreview.show(BrowserPreviewSelection(entries: [file], start: 0, highlight: { _ in }),
                         remoteScope: profile.editAddress + [record.id]) { [model, profile] file, limit in
            if let limit, (file.size ?? .max) > limit { return Reply(previewNeedsDownload: true) }
            let action = ManagerFileAction(command: "serverTrashPreview", side: "remote", directory: "", localRoot: "",
                                           trashReceipt: record.id, trashPath: file.path, trashOriginalPath: record.path)
            return try await model.readServerTrash(in: profile, action: action)
        }
    }
}

private struct ManagerFolderTree: View {
    let title: String
    let state: ManagerPaneState
    let select: (String) -> Void
    let toggle: (String) -> Void
    let favoriteActions: (String) -> [ManagerMenuItem]
    let createActions: (String) -> [ManagerMenuItem]
    let locationActions: (String) -> [ManagerMenuItem]
    let favoritePaths: Set<String>
    let canRename: Bool
    let rename: (BrowserEntry, String) -> Void
    let deleteAction: (BrowserEntry) -> ManagerMenuItem?
    let moveAction: (BrowserEntry) -> ManagerMenuItem?
    let drag: (BrowserEntry) -> ManagerDrag
    let dropOperation: ([ManagerDrag], String) -> NSDragOperation
    let receiveDrop: ([ManagerDrag], String) -> Bool
    @State private var editedEntry: BrowserEntry?
    @State private var draftName = ""
    @FocusState private var renameFocused: Bool

    private struct Row: Identifiable {
        let path: String
        let name: String
        let depth: Int
        let entry: BrowserEntry?
        var id: String { path }
    }

    private var markedFolder: String? {
        guard let folder = state.markedSearchFile?.parentDirectory,
              state.path.isEmpty || folder == state.path || folder.hasPrefix(state.path + "/") else { return nil }
        return folder
    }

    private func rows(in path: String, name: String, filter: BrowserNameFilter, marked: String?,
                      entry: BrowserEntry? = nil, depth: Int = 0) -> [Row] {
        let row = Row(path: path, name: name, depth: depth, entry: entry)
        var children: [Row] = []
        if state.expanded.contains(path), let entries = state.listings[path] {
            for child in entries where child.directory {
                children += rows(in: child.path, name: child.name, filter: filter, marked: marked, entry: child, depth: depth + 1)
            }
        }
        let onCurrentPath = path.isEmpty || state.path == path || state.path.hasPrefix(path + "/")
        let onMarkedPath = marked == path || marked?.hasPrefix(path + "/") == true
        return filter.matches(name) || onCurrentPath || onMarkedPath || !children.isEmpty ? [row] + children : []
    }

    var body: some View {
        let visibleRows = rows(in: "", name: title, filter: state.filter, marked: markedFolder)
        let preferredPath = markedFolder.flatMap { path in visibleRows.contains(where: { $0.path == path }) ? path : nil } ?? state.path
        let selectedPath = visibleRows.contains(where: { $0.path == preferredPath }) ? preferredPath : nil
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 1) {
                    ForEach(visibleRows) { row in
                        folderRow(row)
                    }
                }
                .padding(4)
            }
            .onChange(of: selectedPath, initial: true) { _, path in
                if let path { reader.scrollTo(path, anchor: .center) }
            }
        }
        .background(.background, in: RoundedRectangle(cornerRadius: 5))
        .overlay {
            RoundedRectangle(cornerRadius: 5).strokeBorder(Color(nsColor: .separatorColor)).allowsHitTesting(false)
        }
        .onChange(of: canRename) { _, available in
            if !available { editedEntry = nil }
        }
        .onChange(of: renameFocused) { wasFocused, focused in
            if wasFocused && !focused { editedEntry = nil }
        }
        .accessibilityLabel(localized("Ordnerbaum {0}", title))
    }

    private func folderRow(_ row: Row) -> some View {
        let expanded = state.expanded.contains(row.path)
        let selected = state.path == row.path || markedFolder == row.path
        let favorite = favoritePaths.contains(row.path)
        let icon = favorite ? "folder.fill" : "folder"
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 3) {
                if state.hasSubfolders(row.path) {
                    Button { toggle(row.path) } label: {
                        Image(systemName: expanded ? "chevron.down" : "chevron.right")
                            .font(.system(size: 9, weight: .semibold))
                            .frame(width: 20, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(localized(expanded ? "{0} einklappen" : "{0} aufklappen", row.name))
                } else {
                    Color.clear.frame(width: 20, height: 22).accessibilityHidden(true)
                }

                if editedEntry?.path == row.path, let entry = row.entry {
                    Image(systemName: icon)
                        .foregroundStyle(favorite ? Color.blue : Color.primary)
                    TextField(localized("Name"), text: $draftName)
                        .focused($renameFocused)
                        .onAppear { renameFocused = true }
                        .onExitCommand { editedEntry = nil }
                        .onSubmit {
                            let name = draftName
                            editedEntry = nil
                            if canRename, !name.isEmpty, !name.utf8.elementsEqual(entry.name.utf8) { rename(entry, name) }
                        }
                } else {
                    FolderTreeButton(title: row.name, icon: icon, favorite: favorite, open: { select(row.path) },
                                     drag: row.entry.map(drag), actions: menuItems(for: row),
                                     dropOperation: { dropOperation($0, row.path) },
                                     receiveDrop: { receiveDrop($0, row.path) })
                    .frame(maxWidth: .infinity, minHeight: 22, alignment: .leading)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                }
                if expanded && state.requests[row.path] != nil && state.listings[row.path] == nil {
                    ProgressView().controlSize(.mini)
                        .accessibilityLabel(localized("Unterordner laden"))
                }
            }
            .padding(.leading, CGFloat(row.depth) * 13)
            .padding(.trailing, 4)
            .background(selected ? Color.accentColor.opacity(0.17) : .clear, in: RoundedRectangle(cornerRadius: 4))
            if expanded, let error = state.treeErrors[row.path] {
                Text(AppLocalization.message(error))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.leading, CGFloat(row.depth + 1) * 13 + 13)
            }
        }
    }

    private func menuItems(for row: Row) -> [ManagerMenuItem] {
        var actions = locationActions(row.path)
        if let entry = row.entry, canRename {
            actions.append(.init(title: localized("Umbenennen")) {
                draftName = entry.name
                editedEntry = entry
            })
        }
        if let entry = row.entry, let action = moveAction(entry) { actions.append(action) }
        actions += favoriteActions(row.path)
        actions += createActions(row.path)
        if let entry = row.entry, let action = deleteAction(entry) { actions.append(action) }
        return actions
    }
}

private struct FolderTreeButton: NSViewRepresentable {
    let title: String
    let icon: String
    let favorite: Bool
    let open: () -> Void
    let drag: ManagerDrag?
    let actions: [ManagerMenuItem]
    let dropOperation: ([ManagerDrag]) -> NSDragOperation
    let receiveDrop: ([ManagerDrag]) -> Bool

    func makeNSView(context: Context) -> Control {
        let button = Control()
        button.isBordered = false
        button.alignment = .left
        button.lineBreakMode = .byTruncatingMiddle
        button.imagePosition = .imageLeading
        button.target = button
        button.action = #selector(Control.activate)
        button.registerForDraggedTypes([ManagerDrag.pasteboardType])
        return button
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Control, context: Context) -> CGSize? {
        CGSize(width: proposal.width ?? nsView.intrinsicContentSize.width, height: 22)
    }

    func updateNSView(_ button: Control, context: Context) {
        button.title = title
        button.toolTip = title
        button.image = NSImage(systemSymbolName: icon, accessibilityDescription: nil)
        button.contentTintColor = favorite ? .systemBlue : .labelColor
        button.open = open
        button.drag = drag
        button.actions = actions
        button.dropOperation = dropOperation
        button.receiveDrop = receiveDrop
    }

    final class Control: NSButton, NSDraggingSource {
        var open: (() -> Void)?
        var drag: ManagerDrag?
        var actions: [ManagerMenuItem] = []
        var dropOperation: (([ManagerDrag]) -> NSDragOperation)?
        var receiveDrop: (([ManagerDrag]) -> Bool)?
        private var targeted = false { didSet { if targeted != oldValue { needsDisplay = true } } }
        private var displayedActions: [ManagerMenuItem] = []

        @objc func activate() { open?() }

        override var acceptsFirstResponder: Bool { true }

        override func keyDown(with event: NSEvent) {
            if [51, 117].contains(event.keyCode), !event.isARepeat,
               event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty,
               let deletion = actions.first(where: \.destructive) {
                deletion.perform()
                return
            }
            super.keyDown(with: event)
        }

        override func draw(_ dirtyRect: NSRect) {
            if targeted {
                NSColor.controlAccentColor.withAlphaComponent(0.26).setFill()
                NSBezierPath(roundedRect: bounds, xRadius: 4, yRadius: 4).fill()
            }
            super.draw(dirtyRect)
        }

        override func mouseDown(with event: NSEvent) {
            guard let window, let drag, let item = drag.pasteboardItem() else {
                super.mouseDown(with: event)
                return
            }
            let start = event.locationInWindow
            highlight(true)
            defer { highlight(false) }
            while let next = window.nextEvent(matching: [.leftMouseDragged, .leftMouseUp],
                                              until: .distantFuture, inMode: .eventTracking, dequeue: true) {
                let point = next.locationInWindow
                if next.type == .leftMouseUp {
                    if bounds.contains(convert(point, from: nil)) {
                        window.makeFirstResponder(self)
                        activate()
                    }
                    return
                }
                guard hypot(point.x - start.x, point.y - start.y) >= 4 else { continue }
                let dragging = NSDraggingItem(pasteboardWriter: item)
                dragging.setDraggingFrame(bounds, contents: NSImage(data: dataWithPDF(inside: bounds)))
                beginDraggingSession(with: [dragging], event: next, source: self)
                return
            }
        }

        func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
            context == .withinApplication ? [.copy, .move] : []
        }

        override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { draggingUpdated(sender) }

        override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
            let allowed = (dropOperation?(ManagerDrag.read(from: sender.draggingPasteboard)) ?? [])
                .intersection(sender.draggingSourceOperationMask)
            targeted = !allowed.isEmpty
            return allowed
        }

        override func draggingExited(_ sender: NSDraggingInfo?) { targeted = false }

        override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
            let allowed = draggingUpdated(sender)
            targeted = false
            return !allowed.isEmpty && (receiveDrop?(ManagerDrag.read(from: sender.draggingPasteboard)) ?? false)
        }

        override func menu(for event: NSEvent) -> NSMenu? {
            displayedActions = actions
            guard !displayedActions.isEmpty else { return nil }
            let menu = NSMenu()
            for (index, action) in displayedActions.enumerated() {
                let item = menu.addItem(withTitle: action.title, action: #selector(performAction(_:)), keyEquivalent: "")
                item.target = self
                item.tag = index
            }
            return menu
        }

        @objc private func performAction(_ item: NSMenuItem) {
            if displayedActions.indices.contains(item.tag) { displayedActions[item.tag].perform() }
        }
    }
}

private struct ManagerPrompt {
    let command: String
    let side: ManagerSide
    let entries: [BrowserEntry]
    var directory: String? = nil
    var enterFolder = false
    var title: String {
        switch command {
        case "relocate": localized("Verschieben nach")
        case "createFile": localized("Datei anlegen …")
        default: enterFolder ? localized("Ordner anlegen und betreten …") : localized("Neuer Ordner")
        }
    }
}

private struct ManagerRenameRequest {
    let id = UUID()
    let side: ManagerSide
    let path: String
}

private struct ManagerMenuItem {
    let title: String
    var destructive = false
    let perform: () -> Void
}

private struct WorkspaceSplitPosition: NSViewRepresentable {
    enum Measurement { case fraction, points }
    @Binding var position: Double?
    var measurement: Measurement = .fraction
    var onSplitChange: ((NSSplitView) -> Void)? = nil

    func makeNSView(context: Context) -> Observer { Observer() }

    func updateNSView(_ view: Observer, context: Context) {
        view.binding = $position
        view.measurement = measurement
        view.onSplitChange = onSplitChange
        view.connect()
    }

    final class Observer: NSView {
        var binding: Binding<Double?>?
        var measurement: Measurement = .fraction
        var onSplitChange: ((NSSplitView) -> Void)?
        private weak var split: NSSplitView?
        private var token: NSObjectProtocol?
        private var placed = false
        private var lastExtent: CGFloat?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            connect()
        }

        deinit {
            if let token { NotificationCenter.default.removeObserver(token) }
        }

        func connect() {
            if let split {
                restore(in: split)
                onSplitChange?(split)
                return
            }
            guard window != nil else { return }
            var ancestor = superview
            while let view = ancestor, !(view is NSSplitView) { ancestor = view.superview }
            guard let found = ancestor as? NSSplitView else { return }
            split = found
            lastExtent = found.isVertical ? found.bounds.width : found.bounds.height
            token = NotificationCenter.default.addObserver(forName: NSSplitView.didResizeSubviewsNotification,
                                                            object: found, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.splitDidResize() }
            }
            restore(in: found)
            onSplitChange?(found)
        }

        private func restore(in split: NSSplitView) {
            guard !placed, split.arrangedSubviews.count > 1, let first = split.arrangedSubviews.first,
                  !split.isSubviewCollapsed(first), let position = binding?.wrappedValue else { return }
            let extent = split.isVertical ? split.bounds.width : split.bounds.height
            guard position.isFinite, extent > 0,
                  split.maxPossiblePositionOfDivider(at: 0) > split.minPossiblePositionOfDivider(at: 0) else { return }
            placed = true
            let coordinate = measurement == .points ? position : extent * position
            DispatchQueue.main.async { [weak split] in
                guard let split, split.arrangedSubviews.count > 1 else { return }
                let min = split.minPossiblePositionOfDivider(at: 0)
                let max = split.maxPossiblePositionOfDivider(at: 0)
                split.setPosition(Swift.min(max, Swift.max(min, coordinate)), ofDividerAt: 0)
            }
        }

        private func splitDidResize() {
            guard let split, let first = split.arrangedSubviews.first else { return }
            restore(in: split)
            onSplitChange?(split)
            let extent = split.isVertical ? split.bounds.width : split.bounds.height
            let extentChanged = lastExtent.map { abs($0 - extent) > 0.5 } ?? true
            lastExtent = extent
            guard let event = NSApp.currentEvent, [.leftMouseDragged, .leftMouseUp, .keyDown].contains(event.type) else { return }
            if measurement == .points && (extentChanged || split.isSubviewCollapsed(first)) { return }
            let size = split.isVertical ? first.frame.width : first.frame.height
            guard extent > 0, size > 0, size < extent else { return }
            placed = true
            let position = measurement == .points ? size : size / extent
            let tolerance = measurement == .points ? 0.5 : 0.002
            DispatchQueue.main.async { [weak self] in
                guard let binding = self?.binding, abs((binding.wrappedValue ?? 0) - position) > tolerance else { return }
                binding.wrappedValue = position
            }
        }
    }
}

@MainActor
private final class FileBrowserTreeDividers: ObservableObject {
    static let minimumTreeHeight: CGFloat = 74
    static let minimumListHeight: CGFloat = 110

    private weak var source: NSSplitView?
    private weak var server: NSSplitView?
    var refreshGrip: (() -> Void)?

    func observe(_ split: NSSplitView, on side: ManagerSide) {
        if side == .remote { server = split } else { source = split }
        refreshGrip?()
    }

    private func splitPosition(_ split: NSSplitView?, in window: NSWindow?) -> (top: CGFloat, height: CGFloat, position: CGFloat)? {
        guard let split, let window, split.window === window,
              split.arrangedSubviews.count == 2, let first = split.arrangedSubviews.first else { return nil }
        let edge = NSPoint(x: split.bounds.minX, y: split.isFlipped ? split.bounds.minY : split.bounds.maxY)
        return (split.convert(edge, to: nil).y, split.bounds.height, first.frame.height)
    }

    func sourceDivider(in window: NSWindow?) -> CGFloat? {
        guard let source = splitPosition(source, in: window), splitPosition(server, in: window) != nil else { return nil }
        return source.top - source.position
    }

    func move(to windowY: CGFloat, in window: NSWindow?) {
        guard let source, let server, let left = splitPosition(source, in: window),
              let right = splitPosition(server, in: window) else { return }
        let minimum = max(
            left.top - min(source.maxPossiblePositionOfDivider(at: 0), left.height - Self.minimumListHeight - source.dividerThickness),
            right.top - min(server.maxPossiblePositionOfDivider(at: 0), right.height - Self.minimumListHeight - server.dividerThickness)
        )
        let maximum = min(left.top - max(source.minPossiblePositionOfDivider(at: 0), Self.minimumTreeHeight),
                          right.top - max(server.minPossiblePositionOfDivider(at: 0), Self.minimumTreeHeight))
        guard minimum <= maximum else { return }
        let line = min(maximum, max(minimum, windowY))
        source.setPosition(left.top - line, ofDividerAt: 0)
        server.setPosition(right.top - line, ofDividerAt: 0)
    }

    func fractions(in window: NSWindow?) -> (source: Double, server: Double)? {
        guard let left = splitPosition(source, in: window), let right = splitPosition(server, in: window),
              left.height > 0, right.height > 0 else { return nil }
        return (Double(left.position / left.height), Double(right.position / right.height))
    }
}

private struct SharedFolderTreeDivider: NSViewRepresentable {
    let splits: FileBrowserTreeDividers
    let save: (Double, Double) -> Void

    func makeNSView(context: Context) -> Grip { Grip() }

    func updateNSView(_ view: Grip, context: Context) {
        view.splits = splits
        view.save = save
        splits.refreshGrip = { [weak view] in view?.refresh() }
        view.refresh()
    }

    final class Grip: NSView {
        var splits: FileBrowserTreeDividers?
        var save: ((Double, Double) -> Void)?
        private var dragOffset: CGFloat?
        private var gripRect: NSRect = .zero

        override init(frame: NSRect) {
            super.init(frame: frame)
            let title = localized("Ordnertrenner gemeinsam verschieben")
            toolTip = title
            setAccessibilityElement(true)
            setAccessibilityRole(.button)
            setAccessibilityLabel(title)
        }

        required init?(coder: NSCoder) { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            refresh()
        }

        override func layout() {
            super.layout()
            refresh()
        }

        func refresh() {
            let rect = splits?.sourceDivider(in: window).map {
                NSRect(x: 0, y: convert(NSPoint(x: 0, y: $0), from: nil).y - 9, width: bounds.width, height: 18)
            } ?? .zero
            guard gripRect != rect else { return }
            gripRect = rect
            window?.invalidateCursorRects(for: self)
            needsDisplay = true
        }

        override func draw(_ dirtyRect: NSRect) {
            guard !gripRect.isEmpty else { return }
            let pill = NSBezierPath(roundedRect: gripRect.insetBy(dx: 2, dy: 3), xRadius: 4, yRadius: 4)
            NSColor.controlBackgroundColor.setFill()
            pill.fill()
            NSColor.separatorColor.setStroke()
            pill.lineWidth = 1
            pill.stroke()
            NSColor.secondaryLabelColor.setFill()
            for dx in [-4.0, 0, 4] {
                NSBezierPath(ovalIn: NSRect(x: gripRect.midX + dx - 1, y: gripRect.midY - 1,
                                             width: 2, height: 2)).fill()
            }
        }

        override func hitTest(_ point: NSPoint) -> NSView? {
            guard let superview, gripRect.contains(convert(point, from: superview)) else { return nil }
            return self
        }

        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func resetCursorRects() {
            super.resetCursorRects()
            if !gripRect.isEmpty { addCursorRect(gripRect, cursor: .resizeUpDown) }
        }

        override func accessibilityFrame() -> NSRect {
            window?.convertToScreen(convert(gripRect, to: nil)) ?? .zero
        }

        override func accessibilityPerformPress() -> Bool {
            guard let line = splits?.sourceDivider(in: window) else { return false }
            splits?.move(to: line, in: window)
            savePositions()
            return true
        }

        override func mouseDown(with event: NSEvent) {
            guard let line = splits?.sourceDivider(in: window) else { return }
            splits?.move(to: line, in: window)
            dragOffset = (splits?.sourceDivider(in: window) ?? line) - event.locationInWindow.y
        }

        override func mouseDragged(with event: NSEvent) {
            guard let dragOffset else { return }
            splits?.move(to: event.locationInWindow.y + dragOffset, in: window)
        }

        override func mouseUp(with event: NSEvent) {
            guard dragOffset != nil else { return }
            dragOffset = nil
            savePositions()
        }

        private func savePositions() {
            if let fractions = splits?.fractions(in: window) { save?(fractions.source, fractions.server) }
        }
    }
}

private func removePreviewFolder(_ path: String?) {
    guard let path else { return }
    let folder = URL(fileURLWithPath: path, isDirectory: true).resolvingSymlinksInPath()
    let temporary = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
    guard folder.deletingLastPathComponent().path == temporary.path,
          folder.lastPathComponent.hasPrefix("dirschl-vorschau-") else { return }
    try? FileManager.default.removeItem(at: folder)
}

private struct BrowserPreviewSelection {
    let entries: [BrowserEntry]
    let start: Int
    let highlight: (BrowserEntry) -> Void
    var restore: (() -> Void)? = nil
}

private final class FilePreviewWindow: NSPanel {
    var navigate: ((Int) -> Void)?

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty {
            switch event.keyCode {
            case 123, 126: navigate?(-1); return
            case 124, 125: navigate?(1); return
            case 49, 53:
                if !event.isARepeat { performClose(nil) }
                return
            default: break
            }
        }
        super.sendEvent(event)
    }
}

@MainActor
private final class FileBrowserPreview: NSObject, ObservableObject, NSWindowDelegate {
    private enum Content {
        case loading, download, ready(URL, PreviewSource?), failed(String)
    }

    private struct CachedFile {
        let entry: BrowserEntry
        let url: URL
        let folder: String

        func matches(_ current: BrowserEntry) -> Bool {
            entry.path.utf8.elementsEqual(current.path.utf8) && entry.size == current.size && entry.modified == current.modified
        }
    }

    private typealias Loader = (BrowserEntry, Int64?) async throws -> Reply
    private static let automaticRemoteLimit: Int64 = 32 * 1024 * 1024
    private static let cacheBytes: Int64 = 128 * 1024 * 1024
    @Published private var index = 0
    @Published private var content = Content.loading
    private var selected: BrowserPreviewSelection?
    private var load: Loader?
    private var remote = false
    private var panel: FilePreviewWindow?
    private var request: Task<Void, Never>?
    private var generation = UUID()
    private var previewFolder: String?
    private var cacheScope: [String]?
    private var cache: [CachedFile] = []

    func show(_ selection: BrowserPreviewSelection, remoteScope: [String]?, loader: @escaping (BrowserEntry, Int64?) async throws -> Reply) {
        close()
        if let remoteScope, cacheScope != remoteScope {
            clearCache()
            cacheScope = remoteScope
        }
        selected = selection
        index = selection.start
        load = loader
        remote = remoteScope != nil
        let panel = FilePreviewWindow(contentRect: NSRect(x: 0, y: 0, width: 720, height: 550),
                                      styleMask: [.titled, .closable, .resizable, .utilityWindow], backing: .buffered, defer: false)
        panel.delegate = self
        panel.isReleasedWhenClosed = false
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = true
        panel.contentMinSize = NSSize(width: 340, height: 240)
        panel.navigate = { [weak self] step in self?.move(by: step) }
        panel.contentView = NSHostingView(rootView: PreviewContents(preview: self))
        self.panel = panel
        loadCurrent()
        panel.center()
        panel.makeKeyAndOrderFront(nil)
    }

    func close() { panel?.close() }

    func clear() {
        close()
        clearCache()
    }

    private func clearCache() {
        for item in cache { removePreviewFolder(item.folder) }
        cache.removeAll()
    }

    func windowWillClose(_ notification: Notification) {
        request?.cancel()
        request = nil
        generation = UUID()
        removePreviewFolder(previewFolder)
        previewFolder = nil
        selected?.restore?()
        selected = nil
        load = nil
        panel?.contentView = nil
        panel = nil
    }

    private func move(by step: Int) {
        guard let selected, selected.entries.count > 1 else { return }
        index = (index + step + selected.entries.count) % selected.entries.count
        loadCurrent()
    }

    private func loadCurrent(explicitDownload: Bool = false) {
        guard let selected, selected.entries.indices.contains(index), let load else { return }
        let file = selected.entries[index]
        selected.highlight(file)
        panel?.title = file.name
        request?.cancel()
        request = nil
        generation = UUID()
        let id = generation
        let limit = remote && !explicitDownload ? Self.automaticRemoteLimit : nil
        content = .loading
        removePreviewFolder(previewFolder)
        previewFolder = nil
        if remote, let hit = cache.lastIndex(where: { $0.matches(file) }) {
            let item = cache.remove(at: hit)
            cache.append(item)
            content = .ready(item.url, .cache)
            return
        }
        request = Task {
            do {
                let reply = try await load(file, limit)
                guard generation == id, !Task.isCancelled else {
                    removePreviewFolder(reply.previewFolder)
                    return
                }
                if reply.previewNeedsDownload == true {
                    content = .download
                } else if let file = reply.previewFile {
                    let url = URL(fileURLWithPath: file)
                    if let folder = reply.previewFolder, remote {
                        remember(reply.previewEntry ?? selected.entries[index], url: url, folder: folder)
                    } else {
                        previewFolder = reply.previewFolder
                    }
                    content = .ready(url, reply.previewSource)
                } else {
                    content = .failed(localized("Die Datei ist nicht mehr verfügbar."))
                }
            } catch {
                guard generation == id, !Task.isCancelled else { return }
                content = .failed(AppLocalization.message(error.localizedDescription))
            }
        }
    }

    private func remember(_ entry: BrowserEntry, url: URL, folder: String) {
        guard let size = entry.size, entry.modified != nil, size <= Self.cacheBytes else {
            previewFolder = folder
            return
        }
        cache.append(CachedFile(entry: entry, url: url, folder: folder))
        var bytes = cache.reduce(0) { $0 + ($1.entry.size ?? 0) }
        while bytes > Self.cacheBytes || cache.count > 12 {
            let evicted = cache.removeFirst()
            bytes -= evicted.entry.size ?? 0
            removePreviewFolder(evicted.folder)
        }
    }

    private struct PreviewContents: View {
        @ObservedObject var preview: FileBrowserPreview

        var body: some View {
            VStack(spacing: 0) {
                switch preview.content {
                case .loading:
                    ProgressView(localized("Vorschau wird geladen …")).frame(maxWidth: .infinity, maxHeight: .infinity)
                case .download:
                    VStack(spacing: 12) {
                        if let size = preview.selected?.entries[preview.index].size {
                            Text(ByteCountFormatter.string(fromByteCount: size, countStyle: .file)).foregroundStyle(.secondary)
                        }
                        Button(localized("Dateivorschau laden")) { preview.loadCurrent(explicitDownload: true) }
                            .buttonStyle(.borderedProminent)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                case .ready(let url, _):
                    QuickLookFileView(url: url).id(url)
                case .failed(let reason):
                    Text(reason).foregroundStyle(.secondary).multilineTextAlignment(.center).padding(20)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                let count = preview.selected?.entries.count ?? 0
                let source = preview.sourceLabel
                if count > 1 || source != nil {
                    Divider()
                    HStack(spacing: 12) {
                        if let source {
                            Text(source).font(.caption).foregroundStyle(.secondary)
                            Spacer(minLength: 0)
                        }
                        if count > 1 {
                            Button { preview.move(by: -1) } label: {
                                Label(localized("Vorherige Datei"), systemImage: "chevron.up").labelStyle(.iconOnly)
                            }
                            Text("\(preview.index + 1) / \(count)").monospacedDigit().foregroundStyle(.secondary)
                            Button { preview.move(by: 1) } label: {
                                Label(localized("Nächste Datei"), systemImage: "chevron.down").labelStyle(.iconOnly)
                            }
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    private var sourceLabel: String? {
        guard case .ready(_, let source) = content else { return nil }
        return switch source {
        case .backup: localized("Vorschau aus Sicherung")
        case .server: localized("Vorschau vom Server")
        case .cache: localized("Vorschau aus dem Cache")
        default: nil
        }
    }
}

private struct QuickLookFileView: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> NSView {
        guard let view = QLPreviewView(frame: .zero, style: .normal) else { return NSView() }
        view.autostarts = true
        view.shouldCloseWithWindow = false
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {
        (view as? QLPreviewView)?.previewItem = url as NSURL
    }

    static func dismantleNSView(_ view: NSView, coordinator: ()) {
        (view as? QLPreviewView)?.close()
    }
}

private final class ManagerNSTableView: NSTableView {
    var menuForRow: ((Int) -> NSMenu?)?
    var trackNameClick: ((NSEvent) -> (() -> Void)?)?
    var previewSelection: (() -> Bool)?
    var deleteSelection: (() -> Bool)?
    var startedDrag = false

    override func mouseDown(with event: NSEvent) {
        startedDrag = false
        let afterClick = trackNameClick?(event)
        super.mouseDown(with: event)
        if !startedDrag { afterClick?() }
    }

    override func keyDown(with event: NSEvent) {
        if !event.isARepeat, event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty {
            if event.keyCode == 49, previewSelection?() == true { return }
            if [51, 117].contains(event.keyCode), deleteSelection?() == true { return }
        }
        super.keyDown(with: event)
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        menuForRow?(row(at: convert(event.locationInWindow, from: nil)))
    }
}

private final class ManagerDropScrollView: NSScrollView {
    var dropOperation: ((NSDraggingInfo) -> NSDragOperation)?
    var performDrop: ((NSDraggingInfo) -> Bool)?
    var menuForBackground: (() -> NSMenu?)?

    override func menu(for event: NSEvent) -> NSMenu? { menuForBackground?() }

    override func layout() {
        super.layout()
        fitDocumentHeight()
    }

    func fitDocumentHeight() {
        guard let table = documentView as? NSTableView else { return }
        let lastRowBottom = table.numberOfRows > 0 ? table.rect(ofRow: table.numberOfRows - 1).maxY : 0
        let height = max(contentView.bounds.height, ceil(lastRowBottom + table.rowHeight / 2))
        if table.frame.height != height {
            table.setFrameSize(NSSize(width: table.frame.width, height: height))
        }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        dropOperation?(sender) ?? []
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        dropOperation?(sender) ?? []
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        performDrop?(sender) ?? false
    }
}

private final class ManagerSavedFileRow: NSTableRowView {
    var recentlySaved = false {
        didSet { if oldValue != recentlySaved { needsDisplay = true } }
    }

    override func drawBackground(in dirtyRect: NSRect) {
        super.drawBackground(in: dirtyRect)
        if recentlySaved {
            NSColor.systemGreen.withAlphaComponent(0.20).setFill()
            NSBezierPath(rect: dirtyRect).fill()
        }
    }

    override func drawSelection(in dirtyRect: NSRect) {
        guard recentlySaved else {
            super.drawSelection(in: dirtyRect)
            return
        }
        NSColor.systemGreen.withAlphaComponent(0.35).setFill()
        NSBezierPath(roundedRect: bounds.insetBy(dx: 2, dy: 1), xRadius: 4, yRadius: 4).fill()
    }
}

private final class ManagerFileCell: NSTableCellView {
    let label = NSTextField(labelWithString: "")
    let pathLabel = NSTextField(labelWithString: "")
    let uploadLabel = NSTextField(labelWithString: "")
    let icon = NSImageView()
    let differenceBadge = NSImageView()

    init(identifier: NSUserInterfaceItemIdentifier, showsIcon: Bool, showsPath: Bool) {
        super.init(frame: .zero)
        self.identifier = identifier
        textField = label
        label.lineBreakMode = .byTruncatingMiddle
        label.maximumNumberOfLines = 1

        let content = NSStackView()
        content.orientation = .horizontal
        content.alignment = .centerY
        content.spacing = 6
        if showsIcon {
            let symbol = NSView()
            content.addArrangedSubview(symbol)
            symbol.addSubview(icon)
            symbol.addSubview(differenceBadge)
            icon.imageScaling = .scaleProportionallyDown
            differenceBadge.imageScaling = .scaleProportionallyDown
            icon.translatesAutoresizingMaskIntoConstraints = false
            differenceBadge.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                symbol.widthAnchor.constraint(equalToConstant: 25),
                symbol.heightAnchor.constraint(equalToConstant: 21),
                icon.leadingAnchor.constraint(equalTo: symbol.leadingAnchor),
                icon.centerYAnchor.constraint(equalTo: symbol.centerYAnchor),
                icon.widthAnchor.constraint(equalToConstant: 16),
                icon.heightAnchor.constraint(equalToConstant: 16),
                differenceBadge.trailingAnchor.constraint(equalTo: symbol.trailingAnchor),
                differenceBadge.bottomAnchor.constraint(equalTo: symbol.bottomAnchor),
                differenceBadge.widthAnchor.constraint(equalToConstant: 14),
                differenceBadge.heightAnchor.constraint(equalToConstant: 14),
            ])
        } else {
            label.font = .monospacedDigitSystemFont(ofSize: 11, weight: .regular)
            label.textColor = .secondaryLabelColor
            label.alignment = .right
        }
        if showsPath {
            pathLabel.font = .systemFont(ofSize: 10)
            pathLabel.textColor = .secondaryLabelColor
            pathLabel.lineBreakMode = .byTruncatingMiddle
            pathLabel.maximumNumberOfLines = 1
            let labels = NSStackView(views: [label, pathLabel])
            labels.orientation = .vertical
            labels.alignment = .leading
            labels.spacing = 0
            content.addArrangedSubview(labels)
        } else {
            content.addArrangedSubview(label)
        }
        if showsIcon && !showsPath {
            uploadLabel.font = .systemFont(ofSize: 10, weight: .medium)
            uploadLabel.lineBreakMode = .byTruncatingTail
            uploadLabel.maximumNumberOfLines = 1
            uploadLabel.isHidden = true
            content.addArrangedSubview(uploadLabel)
        }
        addSubview(content)
        content.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 3),
            content.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -3),
            content.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { nil }
}

private enum BackupFileDifference: Sendable {
    case modified, missing, changedInSync, serverOnly, archiveOnly

    var title: String {
        switch self {
        case .modified: localized("Weicht von der letzten Dateisicherung ab")
        case .missing: localized("Fehlt in der letzten Dateisicherung")
        case .changedInSync: localized("Weicht vom gewählten Sicherungsstand ab")
        case .serverOnly: localized("Nur auf dem Server")
        case .archiveOnly: localized("Nur im Sicherungsstand")
        }
    }

    var symbol: String {
        switch self {
        case .modified, .changedInSync: "exclamationmark.circle.fill"
        case .missing, .serverOnly: "plus.circle.fill"
        case .archiveOnly: "minus.circle.fill"
        }
    }

    static func differs(_ live: BrowserEntry, from saved: BrowserEntry) -> Bool {
        if live.directory != saved.directory { return true }
        if live.directory { return false }
        if live.size != saved.size { return true }
        guard let current = live.modified, let previous = saved.modified else { return false }
        return current == current.rounded(.down) ? previous.rounded(.down) != current : abs(previous - current) > 0.000001
    }
}

private struct SyncedFolderDifferences: Sendable {
    private(set) var archive: [Data: BackupFileDifference] = [:]
    private(set) var server: [Data: BackupFileDifference] = [:]
    let count: Int

    init(archive entries: [BrowserEntry], server live: [BrowserEntry], directory: String,
         latest: Bool = false, moves: BackupPathHistory? = nil) {
        let prefix = Data((directory.isEmpty ? "" : directory + "/").utf8)
        func index(_ entries: [BrowserEntry], remap: Bool) -> [Data: BrowserEntry] {
            var result: [Data: BrowserEntry] = [:]
            for entry in entries {
                let path = remap ? moves?.currentPath(for: entry.path) ?? entry.path : entry.path
                let bytes = Data(path.utf8)
                guard bytes.count > prefix.count, bytes.starts(with: prefix) else { continue }
                result[Data(bytes.dropFirst(prefix.count))] = entry
            }
            return result
        }
        let saved = index(entries, remap: true)
        let current = index(live, remap: false)
        var changed = Set<Data>()
        func mark(_ path: Data) {
            // A change deep in a subtree is represented by its folder in the open listing.
            changed.insert(Data(path.prefix { $0 != 47 }))
        }
        for (path, entry) in current {
            if let previous = saved[path] {
                if BackupFileDifference.differs(entry, from: previous) { mark(path) }
            } else {
                mark(path)
            }
        }
        for path in saved.keys where current[path] == nil { mark(path) }
        let modified: BackupFileDifference = latest ? .modified : .changedInSync
        for path in changed {
            let previous = saved[path]
            let entry = current[path]
            if let previous { archive[Data(previous.path.utf8)] = entry == nil ? .archiveOnly : modified }
            if let entry { server[Data(entry.path.utf8)] = previous == nil ? (latest ? .missing : .serverOnly) : modified }
        }
        count = server.count + changed.filter { saved[$0] != nil && current[$0] == nil }.count
    }
}

private struct ManagerNativeTable: NSViewRepresentable {
    let entries: [BrowserEntry]
    @Binding var selection: Set<String>
    @Binding var sort: BrowserSort
    let allowsDrop: Bool
    let payload: ([String]) -> ManagerDrag?
    let dropOperation: ([ManagerDrag], BrowserEntry?) -> NSDragOperation
    let performDrop: ([ManagerDrag], BrowserEntry?) -> Bool
    let open: (BrowserEntry) -> Void
    let favoritePaths: Set<String>
    let actions: ([BrowserEntry]) -> [ManagerMenuItem]
    let canRename: Bool
    let renameRequest: ManagerRenameRequest?
    let consumeRenameRequest: (UUID) -> Void
    let rename: (BrowserEntry, String) -> Void
    var canRenameFolders = true
    var showsFileExtensions = true
    var showsParentFolder = false
    var allowsMultipleSelection = true
    var preview: ((BrowserPreviewSelection) -> Void)? = nil
    var deleteSelection: (([BrowserEntry]) -> Void)? = nil
    var backupDifferences: [Data: BackupFileDifference] = [:]
    var uploadAnnotations: [Data: ServerUploadAnnotation] = [:]
    var editAnnotations: [String: String] = [:]
    var recentlySaved: Set<Data> = []
    var fileDrag: ((BrowserEntry, ManagerDrag) -> NSPasteboardWriting?)? = nil
    var externalDrop: (([URL], BrowserEntry?, FileTransferScratch?) -> Bool)? = nil
    var externalDropError: ((Error) -> Void)? = nil

    private var acceptedDragTypes: [NSPasteboard.PasteboardType] {
        [ManagerDrag.pasteboardType] + (externalDrop == nil ? [] : ManagerDrag.externalTypes)
    }

    func uploadAnnotation(for entry: BrowserEntry) -> ServerUploadAnnotation? {
        uploadAnnotations.isEmpty ? nil : uploadAnnotations[Data(entry.path.utf8)]
    }

    func isVirtual(_ entry: BrowserEntry) -> Bool { uploadAnnotation(for: entry)?.virtual == true }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = ManagerDropScrollView()
        let table = ManagerNSTableView()
        scroll.borderType = .bezelBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = table
        table.autoresizingMask = [.width]
        table.style = .plain
        table.rowHeight = showsParentFolder ? 36 : 24
        table.usesAlternatingRowBackgroundColors = true
        table.allowsMultipleSelection = allowsMultipleSelection
        table.allowsColumnReordering = false
        table.columnAutoresizingStyle = .firstColumnOnlyAutoresizingStyle
        table.setDraggingSourceOperationMask([.copy, .move], forLocal: true)
        table.setDraggingSourceOperationMask(fileDrag == nil ? [] : .copy, forLocal: false)
        for (key, title, width) in [("name", localized("Name"), 180.0), ("size", localized("Größe"), 65.0), ("date", localized("Geändert"), 73.0)] {
            let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(key))
            column.title = title
            column.sortDescriptorPrototype = NSSortDescriptor(key: key, ascending: true)
            column.width = width
            column.minWidth = key == "name" ? 75 : 55
            table.addTableColumn(column)
        }
        let coordinator = context.coordinator
        table.delegate = coordinator
        table.dataSource = coordinator
        table.target = coordinator
        table.doubleAction = #selector(Coordinator.openClicked(_:))
        table.previewSelection = { [weak coordinator, weak table] in
            guard let coordinator, let table else { return false }
            return coordinator.showPreview(in: table)
        }
        table.deleteSelection = { [weak coordinator, weak table] in
            guard let coordinator, let table else { return false }
            return coordinator.deleteSelected(in: table)
        }
        table.menuForRow = { [weak coordinator, weak table] row in
            guard let coordinator, let table else { return nil }
            return coordinator.menu(in: table, row: row)
        }
        table.trackNameClick = { [weak coordinator, weak table] event in
            guard let coordinator, let table else { return nil }
            return coordinator.trackNameClick(event, in: table)
        }
        scroll.dropOperation = { [weak coordinator] info in coordinator?.operation(info, entry: nil) ?? [] }
        scroll.performDrop = { [weak coordinator] info in coordinator?.accept(info, entry: nil) ?? false }
        scroll.menuForBackground = { [weak coordinator] in coordinator?.menu(for: []) }
        if allowsDrop {
            scroll.registerForDraggedTypes(acceptedDragTypes)
            table.registerForDraggedTypes(acceptedDragTypes)
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let table = scroll.documentView as? NSTableView else { return }
        let coordinator = context.coordinator
        let old = coordinator.parent
        let changed = coordinator.parent.entries != entries || coordinator.parent.favoritePaths != favoritePaths
            || coordinator.parent.showsFileExtensions != showsFileExtensions || coordinator.parent.showsParentFolder != showsParentFolder
            || coordinator.parent.backupDifferences != backupDifferences
        let dropChanged = coordinator.parent.allowsDrop != allowsDrop || coordinator.parent.acceptedDragTypes != acceptedDragTypes
        coordinator.parent = self
        coordinator.updatingSelection = true
        defer { coordinator.updatingSelection = false }
        let sortDescriptors = [NSSortDescriptor(key: sort.column.rawValue, ascending: sort.ascending)]
        if table.sortDescriptors != sortDescriptors { table.sortDescriptors = sortDescriptors }
        if dropChanged {
            if allowsDrop {
                scroll.registerForDraggedTypes(acceptedDragTypes)
                table.registerForDraggedTypes(acceptedDragTypes)
            } else {
                scroll.unregisterDraggedTypes()
                table.unregisterDraggedTypes()
            }
        }
        if changed || table.numberOfRows != entries.count {
            coordinator.cancelRename(in: table)
            table.reloadData()
        } else if old.uploadAnnotations != uploadAnnotations || old.editAnnotations != editAnnotations {
            let rows = IndexSet(entries.indices.filter { old.uploadAnnotation(for: entries[$0]) != uploadAnnotation(for: entries[$0])
                || old.editAnnotations[entries[$0].path] != editAnnotations[entries[$0].path] })
            if !rows.isEmpty { table.reloadData(forRowIndexes: rows, columnIndexes: IndexSet(integer: 0)) }
        }
        if old.recentlySaved != recentlySaved {
            let changedPaths = old.recentlySaved.symmetricDifference(recentlySaved)
            for row in entries.indices {
                let path = Data(entries[row].path.utf8)
                guard changedPaths.contains(path) else { continue }
                (table.rowView(atRow: row, makeIfNecessary: false) as? ManagerSavedFileRow)?.recentlySaved = recentlySaved.contains(path)
            }
        }
        (scroll as? ManagerDropScrollView)?.fitDocumentHeight()
        let rows = IndexSet(entries.indices.filter { !isVirtual(entries[$0]) && selection.contains(entries[$0].path) })
        if table.selectedRowIndexes != rows {
            table.selectRowIndexes(rows, byExtendingSelection: false)
            if !showsParentFolder, rows.count == 1, let row = rows.first {
                table.scrollRowToVisible(row)
            }
        }
        coordinator.requestRename(in: table)
    }

    final class Coordinator: NSObject, NSTableViewDataSource, NSTableViewDelegate, NSTextFieldDelegate {
        var parent: ManagerNativeTable
        var updatingSelection = false
        private var menuItems: [ManagerMenuItem] = []
        private var lastRenameRequest: UUID?
        private var lastClick: (path: String, time: TimeInterval)?
        private var pendingRename: Task<Void, Never>?
        private var editing: (entry: BrowserEntry, field: NSTextField)?

        init(_ parent: ManagerNativeTable) { self.parent = parent }

        func numberOfRows(in tableView: NSTableView) -> Int { parent.entries.count }

        func tableView(_ tableView: NSTableView, rowViewForRow row: Int) -> NSTableRowView? {
            guard parent.entries.indices.contains(row) else { return nil }
            let identifier = NSUserInterfaceItemIdentifier("ManagerSavedFileRow")
            let view = tableView.makeView(withIdentifier: identifier, owner: self) as? ManagerSavedFileRow ?? ManagerSavedFileRow()
            view.identifier = identifier
            view.recentlySaved = parent.recentlySaved.contains(Data(parent.entries[row].path.utf8))
            return view
        }

        func tableView(_ tableView: NSTableView, viewFor column: NSTableColumn?, row: Int) -> NSView? {
            guard let identifier = column?.identifier, parent.entries.indices.contains(row) else { return nil }
            let entry = parent.entries[row]
            let nameColumn = identifier.rawValue == "name"
            let cell = tableView.makeView(withIdentifier: identifier, owner: self) as? ManagerFileCell
                ?? ManagerFileCell(identifier: identifier, showsIcon: nameColumn, showsPath: nameColumn && parent.showsParentFolder)
            switch identifier.rawValue {
            case "name":
                cell.label.stringValue = entry.displayName(showsFileExtensions: parent.showsFileExtensions)
                if parent.showsParentFolder { cell.pathLabel.stringValue = "/" + entry.parentDirectory }
                let upload = parent.uploadAnnotation(for: entry)
                let editStatus = parent.editAnnotations[entry.path]
                let difference = upload?.virtual == true || parent.backupDifferences.isEmpty ? nil : parent.backupDifferences[Data(entry.path.utf8)]
                cell.toolTip = difference.map { entry.name + "\n" + $0.title } ?? (parent.showsParentFolder ? "/" + entry.path : entry.name)
                let favorite = parent.favoritePaths.contains(entry.path)
                let symbol = entry.directory ? "folder" : "doc"
                let filled = favorite && difference == nil
                cell.icon.image = NSImage(systemSymbolName: filled ? symbol + ".fill" : symbol,
                                          accessibilityDescription: difference?.title ?? (favorite ? localized("Favorit") : nil))
                cell.icon.contentTintColor = difference != nil ? .labelColor : favorite ? .systemBlue : .secondaryLabelColor
                cell.differenceBadge.image = difference.flatMap { NSImage(systemSymbolName: $0.symbol, accessibilityDescription: nil) }?
                    .withSymbolConfiguration(.init(pointSize: 14, weight: .semibold).applying(.init(paletteColors: [.white, .systemOrange])))
                cell.differenceBadge.isHidden = difference == nil
                cell.label.textColor = upload?.virtual == true ? .secondaryLabelColor : .labelColor
                cell.uploadLabel.isHidden = upload == nil && editStatus == nil
                if let upload {
                    let status = upload.status
                    let color: NSColor = status == .uploading ? .systemBlue : .secondaryLabelColor
                    cell.uploadLabel.stringValue = status.title
                    cell.uploadLabel.textColor = color
                    cell.toolTip = [cell.toolTip ?? entry.name, status.title].joined(separator: "\n")
                    if upload.virtual {
                        cell.icon.image = NSImage(systemSymbolName: entry.directory ? "folder.badge.plus" : status.symbol,
                                                  accessibilityDescription: status.title)
                        cell.icon.contentTintColor = color
                    }
                } else if let editStatus {
                    cell.uploadLabel.stringValue = editStatus
                    cell.uploadLabel.textColor = .secondaryLabelColor
                    cell.toolTip = [cell.toolTip ?? entry.name, editStatus].joined(separator: "\n")
                }
            case "size":
                cell.label.stringValue = entry.size.map { ByteCountFormatter.string(fromByteCount:$0,countStyle:.file) } ?? "–"
            default:
                cell.label.stringValue = entry.modified.map { Date(timeIntervalSince1970:$0).formatted(.dateTime.day().month().locale(AppLocalization.locale)) } ?? "–"
            }
            return cell
        }

        func tableViewSelectionDidChange(_ notification: Notification) {
            guard !updatingSelection, let table = notification.object as? NSTableView else { return }
            parent.selection = Set(selected(in: table).map(\.path))
        }

        func tableView(_ tableView: NSTableView, sortDescriptorsDidChange oldDescriptors: [NSSortDescriptor]) {
            guard !updatingSelection, let descriptor = tableView.sortDescriptors.first,
                  let key = descriptor.key, let column = BrowserColumn(rawValue: key) else { return }
            parent.sort = BrowserSort(column: column, ascending: descriptor.ascending)
        }

        private func realEntry(at row: Int) -> BrowserEntry? {
            guard parent.entries.indices.contains(row), !parent.isVirtual(parent.entries[row]) else { return nil }
            return parent.entries[row]
        }

        func tableView(_ tableView: NSTableView, selectionIndexesForProposedSelection proposed: IndexSet) -> IndexSet {
            IndexSet(proposed.filter { realEntry(at: $0) != nil })
        }

        private func selected(in table: NSTableView) -> [BrowserEntry] {
            table.selectedRowIndexes.compactMap { realEntry(at: $0) }
        }

        func deleteSelected(in table: NSTableView) -> Bool {
            guard editing == nil, let delete = parent.deleteSelection else { return false }
            let entries = selected(in: table)
            guard !entries.isEmpty else { return false }
            pendingRename?.cancel()
            lastClick = nil
            delete(entries)
            return true
        }

        @objc func openClicked(_ sender: NSTableView) {
            guard let entry = realEntry(at: sender.clickedRow) else { return }
            if !showPreview(in: sender, clickedRow: sender.clickedRow) {
                parent.open(entry)
            }
        }

        func showPreview(in table: NSTableView, clickedRow: Int? = nil) -> Bool {
            guard let preview = parent.preview else { return false }
            let original = selected(in: table)
            let restricted = clickedRow == nil && original.count > 1
            let files = (restricted ? original : parent.entries).filter { !$0.directory && !parent.isVirtual($0) }
            let first = clickedRow.flatMap { realEntry(at: $0) } ?? original.first { !$0.directory }
            guard let first, !first.directory, let start = files.firstIndex(of: first) else { return false }
            let paths = Set(original.map(\.path))
            let restore: (() -> Void)? = restricted ? { [weak self, weak table] in
                if let self, let table { selectPreviewRows(paths, in: table) }
            } : nil
            preview(BrowserPreviewSelection(entries: files, start: start, highlight: { [weak self, weak table] entry in
                if let self, let table { selectPreviewRows([entry.path], in: table) }
            }, restore: restore))
            return true
        }

        private func selectPreviewRows(_ paths: Set<String>, in table: NSTableView) {
            let rows = IndexSet(parent.entries.indices.filter { paths.contains(parent.entries[$0].path) })
            guard let first = rows.first else { return }
            table.selectRowIndexes(rows, byExtendingSelection: false)
            table.scrollRowToVisible(first)
        }

        func trackNameClick(_ event: NSEvent, in table: NSTableView) -> (() -> Void)? {
            pendingRename?.cancel()
            let previous = lastClick
            lastClick = nil
            let point = table.convert(event.locationInWindow, from: nil)
            let row = table.row(at: point)
            let modifiers: NSEvent.ModifierFlags = [.shift, .control, .option, .command]
            guard parent.canRename, editing == nil, event.clickCount == 1,
                  event.modifierFlags.intersection(modifiers).isEmpty,
                  let entry = realEntry(at: row), parent.canRenameFolders || !entry.directory else { return nil }
            let path = entry.path
            let interval = NSEvent.doubleClickInterval
            let startsRename = previous?.path == path && event.timestamp - (previous?.time ?? 0) >= interval
                && table.selectedRowIndexes == IndexSet(integer: row) && table.column(at: point) == 0
                && (table.view(atColumn: 0, row: row, makeIfNecessary: false) as? ManagerFileCell)
                    .map { $0.label.bounds.contains($0.label.convert(point, from: table)) } == true
            return { [weak self, weak table] in
                guard let self, let table else { return }
                self.lastClick = (path, event.timestamp)
                guard startsRename else { return }
                self.pendingRename = Task { @MainActor [weak self, weak table] in
                    try? await Task.sleep(for: .seconds(interval))
                    guard !Task.isCancelled, let self, let table, self.selected(in: table).map(\.path) == [path] else { return }
                    self.startRename(path, in: table)
                }
            }
        }

        func requestRename(in table: NSTableView) {
            guard let request = parent.renameRequest, lastRenameRequest != request.id else { return }
            lastRenameRequest = request.id
            pendingRename?.cancel()
            lastClick = nil
            DispatchQueue.main.async { [weak self, weak table] in
                guard let self, let table, self.parent.renameRequest?.id == request.id else { return }
                self.startRename(request.path, in: table)
                self.parent.consumeRenameRequest(request.id)
            }
        }

        private func startRename(_ path: String, in table: NSTableView) {
            guard parent.canRename, editing == nil, let window = table.window,
                  let row = parent.entries.firstIndex(where: { $0.path == path && !parent.isVirtual($0) }) else { return }
            let entry = parent.entries[row]
            guard parent.canRenameFolders || !entry.directory else { return }
            table.scrollRowToVisible(row)
            guard let cell = table.view(atColumn: 0, row: row, makeIfNecessary: true) as? ManagerFileCell else { return }
            let field = cell.label
            editing = (entry, field)
            field.stringValue = entry.name
            field.delegate = self
            field.isBordered = true
            field.isSelectable = true
            field.isEditable = true
            guard window.makeFirstResponder(field), let editor = field.currentEditor() else {
                cancelRename(in: table)
                return
            }
            let name = entry.name as NSString
            let base = entry.directory ? entry.name : name.deletingPathExtension
            editor.selectedRange = NSRange(location: 0, length: base.utf16.count)
        }

        func cancelRename(in table: NSTableView) {
            pendingRename?.cancel()
            lastClick = nil
            guard let field = editing?.field else { return }
            finishRename(committing: false)
            if field.currentEditor() != nil { table.window?.makeFirstResponder(table) }
        }

        private func finishRename(committing: Bool) {
            guard let (entry, field) = editing else { return }
            let name = field.currentEditor()?.string ?? field.stringValue
            editing = nil
            field.delegate = nil
            field.isEditable = false
            field.isSelectable = false
            field.isBordered = false
            field.stringValue = entry.displayName(showsFileExtensions: parent.showsFileExtensions)
            if committing, parent.canRename, parent.canRenameFolders || !entry.directory,
               !name.isEmpty, !name.utf8.elementsEqual(entry.name.utf8) {
                parent.rename(entry, name)
            }
        }

        func controlTextDidEndEditing(_ notification: Notification) {
            guard notification.object as? NSTextField === editing?.field else { return }
            finishRename(committing: true)
        }

        func control(_ control: NSControl, textView: NSTextView, doCommandBy command: Selector) -> Bool {
            guard command == #selector(NSResponder.cancelOperation(_:)), let field = editing?.field,
                  let table = field.enclosingScrollView?.documentView as? NSTableView else { return false }
            cancelRename(in: table)
            return true
        }

        func menu(in table: NSTableView, row: Int) -> NSMenu? {
            pendingRename?.cancel()
            lastClick = nil
            guard parent.entries.indices.contains(row) else { return menu(for: []) }
            guard realEntry(at: row) != nil else { return nil }
            if !table.selectedRowIndexes.contains(row) {
                table.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
            }
            return menu(for: selected(in: table))
        }

        func menu(for entries: [BrowserEntry]) -> NSMenu? {
            menuItems = parent.actions(entries)
            guard !menuItems.isEmpty else { return nil }
            let menu = NSMenu()
            for (index, action) in menuItems.enumerated() {
                let item = NSMenuItem(title:action.title,action:#selector(performMenuItem(_:)),keyEquivalent:"")
                item.target = self
                item.tag = index
                menu.addItem(item)
            }
            return menu
        }

        @objc func performMenuItem(_ item: NSMenuItem) {
            if menuItems.indices.contains(item.tag) { menuItems[item.tag].perform() }
        }

        func tableView(_ tableView: NSTableView, draggingSession session: NSDraggingSession,
                       willBeginAt screenPoint: NSPoint, forRowIndexes rowIndexes: IndexSet) {
            (tableView as? ManagerNSTableView)?.startedDrag = true
        }

        func tableView(_ tableView: NSTableView, pasteboardWriterForRow row: Int) -> NSPasteboardWriting? {
            guard let entry = realEntry(at: row), let drag = parent.payload([entry.path]) else { return nil }
            return parent.fileDrag?(entry, drag) ?? drag.pasteboardItem()
        }

        private func folder(at row: Int, operation: NSTableView.DropOperation) -> BrowserEntry? {
            guard operation == .on, let entry = realEntry(at: row), entry.directory else { return nil }
            return entry
        }

        func operation(_ info: NSDraggingInfo, entry: BrowserEntry?) -> NSDragOperation {
            let items = ManagerDrag.read(from: info.draggingPasteboard)
            if items.isEmpty, parent.externalDrop != nil, ManagerDrag.canReceiveExternalFiles(from: info.draggingPasteboard) {
                return .copy
            }
            return parent.dropOperation(items, entry)
        }

        @MainActor func accept(_ info: NSDraggingInfo, entry: BrowserEntry?) -> Bool {
            let items = ManagerDrag.read(from: info.draggingPasteboard)
            if items.isEmpty, let externalDrop = parent.externalDrop {
                return ManagerDrag.receiveExternalFiles(from: info.draggingPasteboard, copy: { externalDrop($0, entry, $1) },
                                                        failed: parent.externalDropError ?? { _ in })
            }
            return parent.performDrop(items, entry)
        }

        func tableView(_ tableView: NSTableView, validateDrop info: NSDraggingInfo, proposedRow row: Int,
                       proposedDropOperation proposed: NSTableView.DropOperation) -> NSDragOperation {
            if proposed == .on, parent.entries.indices.contains(row), realEntry(at: row) == nil { return [] }
            let entry = folder(at: row, operation: proposed)
            let supported = operation(info, entry: entry)
            if !supported.isEmpty && entry == nil {
                tableView.setDropRow(-1, dropOperation: .on)
            }
            return supported
        }

        func tableView(_ tableView: NSTableView, acceptDrop info: NSDraggingInfo, row: Int,
                       dropOperation operation: NSTableView.DropOperation) -> Bool {
            if operation == .on, parent.entries.indices.contains(row), realEntry(at: row) == nil { return false }
            return accept(info, entry: folder(at: row, operation: operation))
        }
    }
}

private struct FavoriteRow: Layout {
    private static let spacing: CGFloat = 5
    var compact = false
    var rowHeight: CGFloat { compact ? 48 : 60 }

    static func usesTwoRows(count: Int, width: CGFloat) -> Bool {
        count > 5 || (count > 1 && width < CGFloat(count) * 55 + CGFloat(count - 1) * spacing)
    }

    func frames(count: Int, in width: CGFloat) -> [CGRect] {
        guard count > 0 else { return [] }
        if Self.usesTwoRows(count: count, width: width) {
            let top = count / 2
            let rowHeight: CGFloat = 48
            return rowFrames(count: top, width: width, y: 0, height: rowHeight)
                + rowFrames(count: count - top, width: width, y: rowHeight + Self.spacing, height: rowHeight)
        }
        return rowFrames(count: count, width: width, y: 0, height: rowHeight)
    }

    private func rowFrames(count: Int, width: CGFloat, y: CGFloat, height: CGFloat) -> [CGRect] {
        let spacing = min(Self.spacing, width / CGFloat(count))
        let itemWidth = (width - spacing * CGFloat(count - 1)) / CGFloat(count)
        return (0..<count).map { index in
            CGRect(x: CGFloat(index) * (itemWidth + spacing), y: y, width: itemWidth, height: height)
        }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard !subviews.isEmpty else { return .zero }
        let width = proposal.width ?? (CGFloat(subviews.count) * (subviews.map { $0.sizeThatFits(.unspecified).width }.max() ?? 0)
                                       + CGFloat(subviews.count - 1) * Self.spacing)
        return CGSize(width: width, height: frames(count: subviews.count, in: width).last?.maxY ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (subview, frame) in zip(subviews, frames(count: subviews.count, in: bounds.width)) {
            subview.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY), anchor: .topLeading,
                          proposal: .init(width: frame.width, height: frame.height))
        }
    }
}

private struct FavoriteDrag: Codable {
    static let pasteboardType = NSPasteboard.PasteboardType("com.dirschl.backup.favorite")
    let session: UUID
    let favorite: BrowserFavorite

    static func read(from pasteboard: NSPasteboard) -> Self? {
        guard let data = pasteboard.data(forType: pasteboardType) else { return nil }
        return try? JSONDecoder().decode(Self.self, from: data)
    }
}

private struct FavoriteDropButton: NSViewRepresentable {
    let title: String
    let details: String
    let open: () -> Void
    let remove: () -> Void
    let operation: ([ManagerDrag]) -> NSDragOperation
    let drop: ([ManagerDrag]) -> Bool
    let drag: FavoriteDrag
    let canReorder: (FavoriteDrag) -> Bool
    let reorder: (FavoriteDrag, Bool) -> Bool
    var externalDrop: (([URL], FileTransferScratch?) -> Bool)? = nil
    var externalDropError: ((Error) -> Void)? = nil

    func makeNSView(context: Context) -> Control {
        let button = Control()
        button.cell = LabelCell(textCell: "")
        button.isBordered = false
        button.font = .systemFont(ofSize: NSFont.smallSystemFontSize, weight: .medium)
        button.lineBreakMode = .byTruncatingTail
        button.image = NSImage(systemSymbolName: "folder.fill", accessibilityDescription: nil)
        button.imagePosition = .imageAbove
        button.contentTintColor = .systemBlue
        button.target = button
        button.action = #selector(Control.openFavorite)
        button.registerForDraggedTypes([ManagerDrag.pasteboardType, FavoriteDrag.pasteboardType]
                                       + (externalDrop == nil ? [] : ManagerDrag.externalTypes))
        return button
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Control, context: Context) -> CGSize? {
        CGSize(width: proposal.width ?? max(56, nsView.intrinsicContentSize.width + 20),
               height: proposal.height ?? FavoriteRow().rowHeight)
    }

    func updateNSView(_ button: Control, context: Context) {
        button.title = title
        let system = drag.favorite.system == true
        let symbol = drag.favorite.file == true ? "doc.fill" : "folder.fill"
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        button.toolTip = system ? localized("System-Favorit") + "\n" + details : details
        button.setAccessibilityLabel(system ? localized("System-Favorit") + " · " + title : title)
        button.open = open
        button.remove = remove
        button.operation = operation
        button.drop = drop
        button.drag = drag
        button.canReorder = canReorder
        button.reorder = reorder
        button.externalDrop = externalDrop
        button.externalDropError = externalDropError
    }

    private final class LabelCell: NSButtonCell {
        override func drawInterior(withFrame frame: NSRect, in controlView: NSView) {
            let system = (controlView as? Control)?.drag?.favorite.system == true
            let color = system ? NSColor.labelColor : .systemBlue
            let attributes: [NSAttributedString.Key: Any] = [
                .font: font ?? NSFont.systemFont(ofSize: NSFont.smallSystemFontSize),
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): color.cgColor
            ]
            let fullLine = CTLineCreateWithAttributedString(NSAttributedString(string: title, attributes: attributes))
            var ascent: CGFloat = 0
            var descent: CGFloat = 0
            let fullWidth = CTLineGetTypographicBounds(fullLine, &ascent, &descent, nil)
            let nameHeight = ceil(ascent + descent)
            let available = max(0, frame.width - 4)
            let iconSide = min(14, available)
            let spacing: CGFloat = 4
            let contentMinY = frame.midY - (iconSide + spacing + nameHeight) / 2
            let iconY = controlView.isFlipped ? contentMinY : contentMinY + nameHeight + spacing
            let nameY = controlView.isFlipped ? contentMinY + iconSide + spacing : contentMinY
            if let symbol = image?.withSymbolConfiguration(.init(paletteColors: [color])) {
                let icon = NSRect(x: frame.midX - iconSide / 2, y: iconY,
                                  width: iconSide, height: iconSide)
                symbol.draw(in: icon, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
            }

            let displayedLine: CTLine?
            if fullWidth <= available {
                displayedLine = fullLine
            } else {
                let ellipsis = CTLineCreateWithAttributedString(NSAttributedString(string: "…", attributes: attributes))
                displayedLine = CTLineCreateTruncatedLine(fullLine, available, .end, ellipsis)
            }
            guard let displayedLine, let context = NSGraphicsContext.current?.cgContext else { return }
            let width = CTLineGetTypographicBounds(displayedLine, nil, nil, nil)
            context.saveGState()
            context.textMatrix = .identity
            context.translateBy(x: frame.midX - width / 2,
                                y: nameY + (controlView.isFlipped ? ascent : descent))
            if controlView.isFlipped { context.scaleBy(x: 1, y: -1) }
            context.textPosition = .zero
            CTLineDraw(displayedLine, context)
            context.restoreGState()
        }
    }

    final class Control: NSButton, NSDraggingSource {
        private enum DropTarget { case files, before, after }
        private var dropTarget: DropTarget? { didSet { if oldValue != dropTarget { needsDisplay = true } } }
        var open: (() -> Void)?
        var remove: (() -> Void)?
        var operation: (([ManagerDrag]) -> NSDragOperation)?
        var drop: (([ManagerDrag]) -> Bool)?
        var drag: FavoriteDrag?
        var canReorder: ((FavoriteDrag) -> Bool)?
        var reorder: ((FavoriteDrag, Bool) -> Bool)?
        var externalDrop: (([URL], FileTransferScratch?) -> Bool)?
        var externalDropError: ((Error) -> Void)?

        @objc func openFavorite() { open?() }
        @objc func removeFavorite() { remove?() }

        override func draw(_ dirtyRect: NSRect) {
            let system = drag?.favorite.system == true
            let card = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 1), xRadius: 7, yRadius: 7)
            let color = system && dropTarget != .files ? NSColor.systemGray : .systemBlue
            color.withAlphaComponent(dropTarget == .files ? 0.26 : isEnabled ? 0.12 : 0.06).setFill()
            card.fill()
            super.draw(dirtyRect)
            if dropTarget == .before || dropTarget == .after {
                let x = dropTarget == .after ? bounds.maxX - 3 : bounds.minX + 1
                NSColor.systemBlue.setFill()
                NSBezierPath(roundedRect: NSRect(x: x, y: bounds.minY + 4, width: 2, height: bounds.height - 8),
                             xRadius: 1, yRadius: 1).fill()
            }
        }

        override func mouseDown(with event: NSEvent) {
            guard isEnabled, let window, let drag, let data = try? JSONEncoder().encode(drag) else {
                super.mouseDown(with: event)
                return
            }
            let start = event.locationInWindow
            highlight(true)
            defer { highlight(false) }
            while let next = window.nextEvent(matching: [.leftMouseDragged, .leftMouseUp], until: .distantFuture,
                                              inMode: .eventTracking, dequeue: true) {
                let location = next.locationInWindow
                if next.type == .leftMouseUp {
                    if bounds.contains(convert(location, from: nil)) { sendAction(action, to: target) }
                    return
                }
                guard hypot(location.x - start.x, location.y - start.y) >= 4 else { continue }
                let item = NSPasteboardItem()
                item.setData(data, forType: FavoriteDrag.pasteboardType)
                let draggingItem = NSDraggingItem(pasteboardWriter: item)
                draggingItem.setDraggingFrame(bounds, contents: NSImage(data: dataWithPDF(inside: bounds)))
                beginDraggingSession(with: [draggingItem], event: next, source: self)
                return
            }
        }

        func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
            context == .withinApplication ? .move : []
        }

        override func menu(for event: NSEvent) -> NSMenu? {
            guard isEnabled else { return nil }
            let menu = NSMenu()
            let title = drag?.favorite.system == true ? localized("System-Favorit entfernen") : localized("Als Favorit entfernen")
            let item = menu.addItem(withTitle: title, action: #selector(removeFavorite), keyEquivalent: "")
            item.target = self
            return menu
        }

        override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { draggingUpdated(sender) }

        override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
            guard isEnabled else { dropTarget = nil; return [] }
            if let dragged = FavoriteDrag.read(from: sender.draggingPasteboard) {
                let allowed = canReorder?(dragged) == true && sender.draggingSourceOperationMask.contains(.move)
                dropTarget = allowed ? (isTrailingHalf(of: sender) ? .after : .before) : nil
                return allowed ? .move : []
            }
            let items = ManagerDrag.read(from: sender.draggingPasteboard)
            let acceptsExternal = items.isEmpty && externalDrop != nil && ManagerDrag.canReceiveExternalFiles(from: sender.draggingPasteboard)
            let allowed = (acceptsExternal ? .copy : (operation?(items) ?? []))
                .intersection(sender.draggingSourceOperationMask)
            dropTarget = allowed.isEmpty ? nil : .files
            return allowed
        }

        override func draggingExited(_ sender: NSDraggingInfo?) { dropTarget = nil }

        override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
            dropTarget = nil
            guard isEnabled else { return false }
            if let dragged = FavoriteDrag.read(from: sender.draggingPasteboard) {
                guard canReorder?(dragged) == true, sender.draggingSourceOperationMask.contains(.move) else { return false }
                return reorder?(dragged, isTrailingHalf(of: sender)) ?? false
            }
            let items = ManagerDrag.read(from: sender.draggingPasteboard)
            if items.isEmpty, let externalDrop {
                return ManagerDrag.receiveExternalFiles(from: sender.draggingPasteboard, copy: externalDrop,
                                                        failed: externalDropError ?? { _ in })
            }
            return drop?(items) ?? false
        }

        private func isTrailingHalf(of sender: NSDraggingInfo) -> Bool {
            convert(sender.draggingLocation, from: nil).x >= bounds.midX
        }
    }
}

private struct ServerPermissionSelection: Identifiable {
    let id = UUID()
    let entry: BrowserEntry
    let mode: Int
}

private struct ServerPermissionsSheet: View {
    let selection: ServerPermissionSelection
    let save: (Int) async throws -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var octal: String
    @State private var saving = false
    @State private var error: String?

    init(selection: ServerPermissionSelection, save: @escaping (Int) async throws -> Void) {
        self.selection = selection
        self.save = save
        _octal = State(initialValue: String(format: "%04o", selection.mode))
    }

    private var mode: Int? {
        guard !octal.isEmpty, octal.count <= 4, octal.allSatisfy({ ("0"..."7").contains($0) }),
              let value = Int(octal, radix: 8), value <= 0o777 else { return nil }
        return value
    }

    private func permission(_ title: String, bit: Int) -> some View {
        Toggle(title, isOn: Binding(get: { (mode ?? 0) & bit != 0 }, set: { enabled in
            let current = mode ?? 0
            octal = String(format: "%04o", enabled ? current | bit : current & ~bit)
        }))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(localized("Berechtigungen …")).font(.headline)
            Text(selection.entry.name).lineLimit(1).truncationMode(.middle)
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 9) {
                ForEach([6, 3, 0], id: \.self) { shift in
                    GridRow {
                        Text(shift == 6 ? localized("Besitzer") : shift == 3 ? localized("Gruppe") : localized("Andere"))
                        permission(localized("Lesen"), bit: 4 << shift)
                        permission(localized("Schreiben"), bit: 2 << shift)
                        permission(localized("Ausführen"), bit: 1 << shift)
                    }
                }
            }
            TextField(localized("Oktalwert"), text: $octal).frame(maxWidth: 105)
            if let error { Text(AppLocalization.message(error)).foregroundStyle(.red) }
            HStack {
                Spacer()
                Button(localized("Abbrechen")) { dismiss() }.keyboardShortcut(.cancelAction).disabled(saving)
                Button(localized("Speichern")) {
                    guard let mode else { return }
                    saving = true
                    error = nil
                    Task {
                        defer { saving = false }
                        do { try await save(mode); dismiss() }
                        catch { self.error = error.localizedDescription }
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(mode == nil || mode == selection.mode || saving)
            }
        }
        .padding(22)
        .interactiveDismissDisabled(saving)
    }
}

private struct BackupFileBrowser: View {
    let profile: Profile
    @State private var selectedPermissions: ServerPermissionSelection?
    @ObservedObject var model: BackupModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage(FileBrowserSettings.confirmDeletionKey) private var confirmDeletion = true
    @AppStorage(FileBrowserSettings.showExtensionsKey) private var showsFileExtensions = true
    @State private var session = UUID()
    @State private var showsFileTransfers = false
    @State private var left: ManagerSide
    @State private var snapshotID: String?
    @State private var syncArchiveFolder: Bool
    @State private var mac: ManagerPaneState
    @State private var archive: ManagerPaneState
    @State private var server: ManagerPaneState
    @State private var prompt: ManagerPrompt?
    @State private var renameRequest: ManagerRenameRequest?
    @State private var showingPrompt = false
    @State private var text = ""
    @State private var serverRefresh = 0
    @State private var pendingArchiveFavorite: BrowserFavorite?
    @State private var leftPaneWidth: CGFloat = 0
    @State private var rightPaneWidth: CGFloat = 0
    @StateObject private var treeDividers = FileBrowserTreeDividers()
    @StateObject private var filePreview = FileBrowserPreview()
    @State private var comparisonRequest: UUID?
    @State private var backupDifferences: SyncedFolderDifferences?
    @State private var syncedDifferences: (key: [UUID], value: SyncedFolderDifferences, pending: Bool, error: String?)?
    @State private var planningServerDeletion = false
    @FocusState private var searchFocus: ManagerSide?
    private let workspaceRevision: UUID

    init(profile: Profile, model: BackupModel) {
        self.profile = profile
        self.model = model
        workspaceRevision = model.workspaceRevision
        let view = model.profileView(profile.id)
        _left = State(initialValue: view.showsArchive ? .archive : .local)
        _snapshotID = State(initialValue: view.snapshot)
        _syncArchiveFolder = State(initialValue: view.syncArchiveFolder == true)
        _mac = State(initialValue: ManagerPaneState(path: view.macPath, sort: view.macSort, expanded: view.expandedMac))
        _archive = State(initialValue: ManagerPaneState(path: view.archivePath, sort: view.archiveSort, expanded: view.expandedArchive))
        _server = State(initialValue: ManagerPaneState(path: view.serverPath, sort: view.serverSort, expanded: view.expandedServer))
    }

    private var localRoot: String {
        get { model.workspace.macRoot }
        nonmutating set {
            var workspace = model.workspace
            guard workspace.macRoot != newValue else { return }
            workspace.macRoot = newValue
            for id in Array(workspace.views.keys) {
                workspace.views[id]?.macPath = ""
                workspace.views[id]?.expandedMac = [""]
            }
            model.workspace = workspace
        }
    }
    private func visibleFavorites(on side: ManagerSide) -> [BrowserFavorite] {
        side == .local ? model.workspace.macFavorites(for: profile.id) : model.profileView(profile.id).favorites(on: side)
    }

    private func hasFavoriteBar(_ side: ManagerSide) -> Bool {
        searchEntry(for: side) != nil || !visibleFavorites(on: side).isEmpty
    }

    private var favoriteLayout: FavoriteRow {
        func needsTwoRows(_ side: ManagerSide, paneWidth: CGFloat) -> Bool {
            guard searchEntry(for: side) == nil else { return false }
            return FavoriteRow.usesTwoRows(count: visibleFavorites(on: side).count,
                                           width: paneWidth > 0 ? max(0, paneWidth - 20) : .infinity)
        }
        return FavoriteRow(compact: needsTwoRows(left, paneWidth: leftPaneWidth)
                            || (serverAvailable && needsTwoRows(.remote, paneWidth: rightPaneWidth)))
    }

    private var currentView: ProfileWorkspace {
        ProfileWorkspace(pane: model.profileView(profile.id).pane, showsArchive: left == .archive, snapshot: snapshotID,
                         macPath: mac.path, archivePath: archive.path, serverPath: server.path,
                         macSort: mac.sort, archiveSort: archive.sort, serverSort: server.sort,
                         expandedMac: mac.expanded, expandedArchive: archive.expanded, expandedServer: server.expanded,
                         favorites: model.profileView(profile.id).favorites, syncArchiveFolder: syncArchiveFolder ? true : nil,
                         macFavoriteOrder: model.profileView(profile.id).macFavoriteOrder)
    }

    private var snapshots: [Snapshot] { (model.snapshots[profile.id] ?? []).filter(\.containsFiles) }
    private var snapshot: Snapshot? { snapshots.first { $0.id == snapshotID } }
    private var archiveSyncTarget: Data? {
        guard syncArchiveFolder, left == .archive, serverAvailable, snapshot != nil else { return nil }
        return Data(archive.path.utf8)
    }
    private var syncedComparisonKey: [UUID]? {
        guard let path = archiveSyncTarget, server.path.utf8.elementsEqual(path),
              archive.listedPath == path, server.listedPath == path,
              archive.scope == listingScope(.archive), server.scope == listingScope(.remote) else { return nil }
        return [archive.contentRevision, server.contentRevision]
    }
    private var currentSyncedDifferences: (key: [UUID], value: SyncedFolderDifferences, pending: Bool, error: String?)? {
        guard let syncedDifferences, syncedDifferences.key == syncedComparisonKey else { return nil }
        return syncedDifferences
    }
    private var comparisonScope: [String] {
        listingScope(.remote) + [server.path, server.contentRevision.uuidString, snapshots.first?.id ?? "", model.destination(for: profile)]
    }
    private var serverAvailable: Bool { profile.fileTransport != .local }
    private var serverWritable: Bool { profile.fileTransport == .ftps || profile.fileTransport == .sftp }
    private var serverAcceptsCopies: Bool { profile.acceptsFileUploads }
    private var editSessions: [RemoteEditSession] { model.remoteEdits.filter { $0.profileID == profile.id } }
    private var running: Bool { !model.canLaunch("manageFiles", profile: profile) }
    private var macParentRoot: String? {
        let current = URL(fileURLWithPath: localRoot, isDirectory: true).standardizedFileURL
        guard current.path != "/" else { return nil }
        return current.deletingLastPathComponent().path
    }

    private var macRootName: String {
        guard localRoot == WorkspaceViewSettings.startupVolume.path else {
            return URL(fileURLWithPath: localRoot, isDirectory: true).lastPathComponent
        }
        let volume = try? WorkspaceViewSettings.startupVolume.resourceValues(forKeys: [.volumeLocalizedNameKey])
        return volume?.volumeLocalizedName ?? "Mac"
    }

    var body: some View {
        HSplitView {
            leftPane.frame(minWidth: 210, maxWidth: .infinity, maxHeight: .infinity)
                .background { WorkspaceSplitPosition(position: workspacePosition(\.fileDivider)) }
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { leftPaneWidth = $0 }
            rightPane.frame(minWidth: 210, maxWidth: .infinity, maxHeight: .infinity)
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { rightPaneWidth = $0 }
        }
        .overlay {
            if serverAvailable {
                GeometryReader { proxy in
                    let width = proxy.size.width
                    let leftEdge = leftPaneWidth > 0 ? min(leftPaneWidth, width) : width / 2
                    let rightEdge = rightPaneWidth > 0 ? max(leftEdge, width - rightPaneWidth) : leftEdge
                    let center = (leftEdge + rightEdge) / 2
                    let footerOffset = hasFavoriteBar(left) || hasFavoriteBar(.remote) ? 10 + favoriteLayout.rowHeight / 2 : 14
                    if treeIsVisible(left), treeIsVisible(.remote) {
                        SharedFolderTreeDivider(splits: treeDividers) { source, server in
                            guard workspaceRevision == model.workspaceRevision else { return }
                            var workspace = model.workspace
                            workspace.sourceTreeDivider = source
                            workspace.serverTreeDivider = server
                            model.workspace = workspace
                        }
                        .frame(width: 20, height: proxy.size.height)
                        .position(x: center, y: proxy.size.height / 2)
                    }
                    transferArrows.position(x: center, y: proxy.size.height - footerOffset)
                }
            }
        }
        .onChange(of: snapshots.map(\.id), initial: true) { _, ids in
            guard model.snapshots[profile.id] != nil else { return }
            if !ids.contains(snapshotID ?? "") {
                snapshotID = snapshots.first(where: { $0.folder == nil })?.id ?? ids.first
            }
        }
        .onChange(of: currentView) { _, view in
            if workspaceRevision == model.workspaceRevision { model.setProfileView(view, for: profile.id) }
        }
        .sheet(item: $selectedPermissions) { selection in
            ServerPermissionsSheet(selection: selection) { mode in
                _ = try await model.filePermissions(for: selection.entry, in: profile, mode: mode)
            }
        }
        .onChange(of: comparisonScope) {
            comparisonRequest = nil
            backupDifferences = nil
        }
        .task(id: comparisonRequest) {
            if let request = comparisonRequest { await compareServerFolder(request) }
        }
        .onChange(of: archiveSyncTarget, initial: true) { _, target in
            guard let target else { return }
            comparisonRequest = nil
            backupDifferences = nil
            if server.showsSearch {
                server.searchText = ""
                server.searchMode = .filter
            }
            if !server.path.utf8.elementsEqual(target) {
                server.path = String(decoding: target, as: UTF8.self)
            } else if server.error != nil {
                serverRefresh += 1
            }
        }
        .onChange(of: Data(server.path.utf8)) { _, path in
            if let target = archiveSyncTarget, path != target, server.path.utf8.elementsEqual(path) {
                syncArchiveFolder = false
            }
        }
        .task(id: syncedComparisonKey) {
            guard let key = syncedComparisonKey, let snapshot else {
                syncedDifferences = nil
                return
            }
            let directory = server.path
            let immediate = SyncedFolderDifferences(archive: archive.entries, server: server.entries, directory: directory)
            let hasSubfolders = archive.entries.contains(where: \.directory) || server.entries.contains(where: \.directory)
            syncedDifferences = (key, immediate, hasSubfolders, nil)
            guard hasSubfolders else { return }
            do {
                let differences = try await compareFolderTree(directory, snapshot: snapshot, latest: false)
                guard !Task.isCancelled, syncedComparisonKey == key else { return }
                syncedDifferences = (key, differences, false, nil)
            } catch {
                guard !Task.isCancelled, syncedComparisonKey == key else { return }
                syncedDifferences = (key, immediate, false, error.localizedDescription)
            }
        }
        .onChange(of: left) { _, selected in
            if selected == .archive && server.error != nil && model.hasFileAccess(profile) { serverRefresh += 1 }
        }
        .onChange(of: snapshotID) { _, selected in
            archive.path = pendingArchiveFavorite?.snapshot == selected ? (pendingArchiveFavorite?.path ?? "") : ""
            pendingArchiveFavorite = nil
            archive.expanded = [""]
            if selected != nil && server.error != nil && model.hasFileAccess(profile) { serverRefresh += 1 }
        }
        .onChange(of: localRoot) { _, _ in
            mac.path = ""
            mac.expanded = [""]
        }
        .onChange(of: model.completedRenames) { _, renames in
            for rename in renames {
                if rename.side == .local && rename.localRoot == localRoot {
                    mac.followRename(rename)
                } else if rename.side == .remote && rename.profileID == profile.id {
                    server.followRename(rename)
                }
            }
        }
        .onChange(of: model.completedServerDeletion) { _, deletion in
            guard let deletion, deletion.profileID == profile.id else { return }
            if deletion.paths.contains(where: { server.path == $0 || server.path.hasPrefix($0 + "/") }) {
                server.path = deletion.directory
            }
        }
        .onChange(of: model.browserFolderOpening) { _, opening in
            guard let opening, opening.profileID == profile.id else { return }
            if opening.side == .local && opening.localRoot == localRoot {
                left = .local
                mac.navigateToFavorite(opening.path)
            } else if opening.side == .remote {
                syncArchiveFolder = false
                server.navigateToFavorite(opening.path)
            }
        }
        .onAppear {
            var directory: ObjCBool = false
            if localRoot.isEmpty || !FileManager.default.fileExists(atPath: localRoot, isDirectory: &directory) || !directory.boolValue {
                localRoot = WorkspaceViewSettings.startupVolume.path
            }
        }
        .onDisappear {
            filePreview.clear()
            mac.resetListings(for: [], keepExpansion: true)
            archive.resetListings(for: [], keepExpansion: true)
            server.resetListings(for: [], keepExpansion: true)
        }
        .task(id: listingScope(.local) + [mac.path]) {
            await loadPane(.local, state: $mac)
        }
        .task(id: listingScope(.archive) + [archive.path, left.rawValue, snapshot?.id ?? ""]) {
            if left == .archive && snapshot != nil { await loadPane(.archive, state: $archive) }
        }
        .task(id: listingScope(.remote) + [server.path]) {
            if serverAvailable {
                await loadPane(.remote, state: $server)
                await observeServerUploads()
            }
        }
        .alert(prompt?.title ?? "", isPresented: $showingPrompt, presenting: prompt) { item in
            TextField(item.command == "relocate" ? localized("Zielordner") : localized("Name"), text: $text)
            Button("OK") { confirm(item) }
                .disabled(text.isEmpty)
            Button(localized("Abbrechen"), role: .cancel) {}
        } message: { item in
            if item.command == "relocate" {
                Text(localized("Ordnerpfad relativ zur geöffneten Quelle. / steht für das Stammverzeichnis."))
            }
        }
    }

    private var transferArrows: some View {
        let uploadTitle = left == .archive ? localized("Aus Sicherung auf den Server kopieren") : localized("Auf den Server kopieren")
        return HStack(spacing: 0) {
            if left == .local {
                transferArrow(.toMac, title: localized("Auf den Mac kopieren"),
                              enabled: !server.selected.isEmpty && !localRoot.isEmpty) {
                    crossTransfer(.remote, move: false)
                }
            } else {
                Color.clear.frame(width: 10, height: 0).accessibilityHidden(true)
            }

            transferArrow(.toServer, title: uploadTitle,
                          help: serverAcceptsCopies ? uploadTitle : localized("Dieser Zugang bietet hier nur Downloads"),
                          enabled: serverAcceptsCopies && !(left == .archive ? archive.selected : mac.selected).isEmpty) {
                if left == .archive {
                    execute("copy", from: .archive, paths: archive.selected.map(\.path), target: server.path)
                } else {
                    crossTransfer(.local, move: false)
                }
            }
        }
        .fixedSize()
    }

    private func transferArrow(_ direction: FileTransferDirection, title: String, help: String? = nil,
                               enabled: Bool, action: @escaping () -> Void) -> some View {
        let active = model.foregroundJob(for: profile.id)?.transferDirection == direction
        let icon = Image(systemName: direction == .toMac ? "arrowtriangle.left.fill" : "arrowtriangle.right.fill")
            .font(.system(size: 8, weight: .semibold))
        return Button(action: action) {
            Group {
                if active && !reduceMotion {
                    TimelineView(.periodic(from: .now, by: 0.3)) { time in
                        let lit = Int(time.date.timeIntervalSinceReferenceDate / 0.3).isMultiple(of: 2)
                        icon.foregroundStyle(Color(nsColor: .systemBlue).opacity(lit ? 1 : 0.3))
                    }
                } else {
                    icon.foregroundStyle(Color(nsColor: active ? .systemBlue : enabled ? .secondaryLabelColor : .tertiaryLabelColor))
                }
            }
            .frame(width: 10, height: 28)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .help(help ?? title)
        .accessibilityLabel(title)
        .accessibilityValue(active ? localized("Übertragung läuft") : "")
    }

    private var leftPane: some View {
        VStack(alignment: .leading, spacing: 8) {
            paneHeader(left, state: left == .archive ? $archive : $mac) {
                Picker(localized("Linke Dateiquelle"), selection: $left) {
                    Text("Mac").tag(ManagerSide.local)
                    Text(localized("Sicherung")).tag(ManagerSide.archive)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            } trailing: {
                if left == .local {
                    Button {
                        if let folder = model.chooseFolder(title: localized("Ordner im Dateimanager öffnen"),
                                                           directory: URL(fileURLWithPath: localRoot, isDirectory: true)) {
                            localRoot = folder
                            mac.path = ""
                        }
                    } label: {
                        Label(localized("Mac-Ordner auswählen"), systemImage: "folder")
                    }
                    .labelStyle(.iconOnly)
                    .help(localized("Mac-Ordner auswählen"))
                    .contextMenu {
                        Button(localized("Startvolume öffnen")) {
                            localRoot = WorkspaceViewSettings.startupVolume.path
                            mac.path = ""
                        }
                        Button(localized("Benutzerordner öffnen")) {
                            localRoot = FileManager.default.homeDirectoryForCurrentUser.path
                            mac.path = ""
                        }
                    }
                }
            }
            if left == .archive {
                if model.encryptedHistoryIsLocked(for: profile) {
                    Button(localized("Verschlüsselte Stände laden"), systemImage: "lock.open") {
                        model.launch("snapshots", profile: profile, includeEncryptedSnapshots: true)
                    }
                    .disabled(!model.canLaunch("snapshots", profile: profile) || model.destination(for: profile).isEmpty)
                }
                if snapshots.isEmpty {
                    ContentUnavailableView(localized("Kein Sicherungsstand geladen"), systemImage: "archivebox")
                } else {
                    HStack(spacing: 8) {
                        Picker(localized("Sicherungsstand"), selection: $snapshotID) {
                            ForEach(snapshots) { item in
                                Text(item.displayDate + " · " + localized(item.folder == nil ? "Verschlüsselt" : "Ordner"))
                                    .tag(Optional(item.id))
                            }
                        }
                        .labelsHidden()
                        Spacer(minLength: 0)
                        if serverAvailable {
                            Toggle(localized("Sync"), isOn: $syncArchiveFolder)
                                .toggleStyle(.switch)
                                .controlSize(.small)
                                .fixedSize()
                                .help(localized("Öffnet den Ordner der Sicherung auch am Server und zeigt Abweichungen an."))
                        }
                    }
                    browserPane(.archive, state: $archive, root: localized("Sicherungsstand"), treeTitle: localized("Sicherungsstand"))
                }
            } else if localRoot.isEmpty {
                ProgressView(localized("Mac-Ordner öffnen …"))
            } else {
                browserPane(.local, state: $mac, root: localRoot, treeTitle: macRootName)
            }
            if hasFavoriteBar(left) { favoriteBar(left) }
        }
        .padding(10)
    }

    private var rightPane: some View {
        VStack(alignment: .leading, spacing: 8) {
            if serverAvailable {
                paneHeader(.remote, state: $server) {
                    Label(profile.name, systemImage: "externaldrive.connected.to.line.below")
                        .font(.headline)
                        .lineLimit(1)
                } trailing: {
                    if !editSessions.isEmpty { serverEditMenu }
                    fileTransferQueueButton
                }
                browserPane(.remote, state: $server, root: localized("Server"), treeTitle: profile.name)
                if hasFavoriteBar(.remote) { favoriteBar(.remote) }
            } else {
                HStack {
                    Label(profile.name, systemImage: "externaldrive.connected.to.line.below")
                        .font(.headline)
                        .lineLimit(1)
                    Spacer()
                    fileTransferQueueButton
                }
                ContentUnavailableView(localized("Serveransicht hier nicht verfügbar"),systemImage:"externaldrive")
            }
        }
        .padding(10)
    }

    private var fileTransferQueueButton: some View {
        let open = model.fileTransfers.filter { $0.state == .waiting || $0.state == .running }.count
        return Button {
            showsFileTransfers.toggle()
        } label: {
            HStack(spacing: 5) {
                Image(systemName: model.fileTransferQueuePaused ? "pause.fill" : "tray.full")
                Text(localized("Warteschlange"))
                if open > 0 {
                    Text(open, format: .number)
                        .monospacedDigit()
                        .fontWeight(.semibold)
                        .foregroundStyle(Color.accentColor)
                }
            }
        }
        .fixedSize()
        .help(localized("Transfer-Warteschlange"))
        .accessibilityLabel(localized("Transfer-Warteschlange"))
        .accessibilityValue(open.formatted(.number.locale(AppLocalization.locale)))
        .popover(isPresented: $showsFileTransfers, arrowEdge: .bottom) {
            FileTransferQueueView(model: model)
        }
    }

    private func paneHeader<Title: View, Trailing: View>(_ side: ManagerSide, state: Binding<ManagerPaneState>,
                                                         @ViewBuilder title: () -> Title, @ViewBuilder trailing: () -> Trailing) -> some View {
        let heading = title()
        let actions = trailing()
        let filter = fileSearchField(side, state: state)
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) {
                heading
                Spacer(minLength: 0)
                filter.frame(idealWidth: 144, maxWidth: 158)
                treeToggle(side)
                actions
            }
            VStack(alignment: .trailing, spacing: 6) {
                HStack(spacing: 8) {
                    heading
                    Spacer(minLength: 0)
                    actions
                }
                HStack(spacing: 8) {
                    filter.frame(maxWidth: .infinity)
                    treeToggle(side)
                }
            }
        }
    }

    private func fileSearchField(_ side: ManagerSide, state: Binding<ManagerPaneState>) -> some View {
        let value = state.wrappedValue
        let search = value.searchMode == .search
        let clear = localized(search ? "Suche leeren" : "Filter leeren")
        return HStack(spacing: 4) {
            searchModeButton(.filter, side: side, state: state)
            searchModeButton(.search, side: side, state: state)
            TextField("", text: state.searchText)
                .textFieldStyle(.plain)
                .focused($searchFocus, equals: side)
                .accessibilityLabel(localized(search ? "Ordner und Dateien suchen" : "Ordner und Dateien filtern"))
                .onExitCommand { state.wrappedValue.searchText = "" }
            if !value.searchText.isEmpty {
                Button { state.wrappedValue.searchText = "" } label: {
                    Label(clear, systemImage: "xmark.circle.fill")
                        .labelStyle(.iconOnly)
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help(clear)
            }
        }
        .padding(.horizontal, 6)
        .frame(height: 23)
        .background(.quaternary.opacity(0.65), in: RoundedRectangle(cornerRadius: 5))
    }

    private func searchModeButton(_ mode: BrowserSearchMode, side: ManagerSide, state: Binding<ManagerPaneState>) -> some View {
        let search = mode == .search
        let title = localized(search ? "Suchen" : "Filtern")
        let active = state.wrappedValue.searchMode == mode
        return Button {
            state.wrappedValue.searchMode = mode
            searchFocus = side
        } label: {
            HStack(spacing: 3) {
                Image(systemName: search ? "magnifyingglass" : "line.3.horizontal.decrease")
                if state.wrappedValue.searchText.isEmpty { Text(title) }
            }
            .fixedSize()
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
            .background(active ? Color.accentColor.opacity(0.17) : .clear, in: RoundedRectangle(cornerRadius: 3))
        }
        .buttonStyle(.plain)
        .font(.caption)
        .accessibilityLabel(title)
        .accessibilityAddTraits(active ? .isSelected : [])
        .help(localized(search ? "Alle Ordner und Unterordner durchsuchen" : "Sichtbare Ordner und Dateien filtern"))
    }

    private var serverEditMenu: some View {
        Menu {
            ForEach(editSessions) { edit in
                Menu([edit.file.lastPathComponent, edit.status].compactMap { $0 }.joined(separator: " · ")) {
                    Button(localized("Öffnen mit …")) { model.reopenServerEditor(edit) }
                    Button(localized("Arbeitskopie im Finder zeigen")) {
                        NSWorkspace.shared.activateFileViewerSelecting([edit.file])
                    }
                    if edit.paused {
                        Button(localized("Erneut synchronisieren")) {
                            guard let index = model.remoteEdits.firstIndex(where: { $0.id == edit.id }) else { return }
                            model.remoteEdits[index].observedStamp = nil
                            model.remoteEdits[index].paused = false
                            model.remoteEdits[index].conflict = false
                        }
                    }
                    Button(localized("Bearbeitung beenden")) { model.remoteEdits.removeAll { $0.id == edit.id } }
                }
            }
        } label: {
            Label(localized("Offene Serverbearbeitungen"), systemImage: "square.and.pencil").labelStyle(.iconOnly)
        }
        .help(localized("Offene Serverbearbeitungen"))
    }

    private func treeIsVisible(_ side: ManagerSide) -> Bool {
        let workspace = model.workspace
        return (side == .remote ? workspace.serverFolderTree : workspace.sourceFolderTree) ?? workspace.folderTree
    }

    private func treeToggle(_ side: ManagerSide) -> some View {
        Toggle(isOn: Binding(get: { treeIsVisible(side) }, set: { visible in
            if side == .remote { model.workspace.serverFolderTree = visible }
            else { model.workspace.sourceFolderTree = visible }
        })) {
            Label(localized("Ordnerbaum"), systemImage: "list.bullet.indent")
                .labelStyle(.iconOnly)
        }
        .toggleStyle(.button)
        .controlSize(.small)
        .help(treeIsVisible(side) ? localized("Ordnerbaum ausblenden") : localized("Ordnerbaum einblenden"))
    }

    private func browserPane(_ side: ManagerSide, state: Binding<ManagerPaneState>, root: String, treeTitle: String) -> some View {
        browserLayout(side, state: state, root: root, treeTitle: treeTitle)
            .task(id: state.wrappedValue.showsSearch ? listingScope(side) : nil) {
                if state.wrappedValue.showsSearch { await search(side, state: state) }
            }
    }

    @ViewBuilder private func browserLayout(_ side: ManagerSide, state: Binding<ManagerPaneState>, root: String, treeTitle: String) -> some View {
        let highlighted = favoritePaths(for: side)
        if treeIsVisible(side) {
            VSplitView {
                ManagerFolderTree(title: treeTitle, state: state.wrappedValue, select: { path in
                    state.wrappedValue.path = path
                }, toggle: { path in
                    toggleFolder(path, side: side, state: state)
                }, favoriteActions: { path in
                    favoriteActions(path, side: side)
                }, createActions: { path in
                    creationActions(on: side, in: path)
                }, locationActions: { path in
                    locationActions(on: side, paths: [path], folder: true)
                }, favoritePaths: highlighted,
                                  canRename: !running && canManageEntries(side, containsFolders: true),
                                  rename: { entry, name in rename(entry, to: name, side: side) },
                                  deleteAction: { entry in
                                      !running && canManageEntries(side, containsFolders: true) ? deletionItem([entry], on: side) : nil
                                  }, moveAction: { entry in
                                      !running && canRelocate(side) ? relocationItem([entry], on: side) : nil
                                  }, drag: { entry in
                                      makeDrag(from: side, directory: entry.parentDirectory, paths: [entry.path])
                                  }, dropOperation: { items, destination in
                                      self.dropOperation(items, on: side, at: destination)
                                  }, receiveDrop: { items, destination in
                                      receive(items, on: side, at: destination)
                                  })
                .frame(minHeight: FileBrowserTreeDividers.minimumTreeHeight, idealHeight: 150, maxHeight: .infinity)
                .background {
                    WorkspaceSplitPosition(position: workspacePosition(side == .remote ? \.serverTreeDivider : \.sourceTreeDivider)) {
                        treeDividers.observe($0, on: side)
                    }
                }
                .task(id: listingScope(side) + [state.wrappedValue.path, state.wrappedValue.markedSearchFile?.path ?? ""]) {
                    await loadAncestors(side, state: state)
                }
                paneContents(side, state: state, root: root, favoritePaths: highlighted)
                    .frame(minHeight: FileBrowserTreeDividers.minimumListHeight, maxHeight: .infinity)
            }
        } else {
            paneContents(side, state: state, root: root, favoritePaths: highlighted)
        }
    }

    @ViewBuilder private func paneContents(_ side: ManagerSide, state: Binding<ManagerPaneState>, root: String,
                                           favoritePaths: Set<String>) -> some View {
        if state.wrappedValue.showsSearch {
            searchResults(side, state: state, favoritePaths: favoritePaths)
        } else {
            directory(side, state: state, root: root, favoritePaths: favoritePaths)
        }
    }

    private func searchResults(_ side: ManagerSide, state: Binding<ManagerPaneState>, favoritePaths: Set<String>) -> some View {
        let index = state.wrappedValue.searchIndex
        let current = index?.scope == listingScope(side) ? index : nil
        let results = current?.results ?? []
        func reveal(_ entry: BrowserEntry) {
            let folder = entry.directory ? entry.path : entry.parentDirectory
            state.wrappedValue.navigateToFavorite(folder, keeping: entry)
        }
        let selection = Binding<Set<String>> {
            state.wrappedValue.searchSelection.map { [$0] } ?? []
        } set: { paths in
            state.wrappedValue.searchSelection = paths.first
        }
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                if current?.complete != true && current?.error == nil {
                    ProgressView().controlSize(.small)
                    Text(localized("Ordner und Unterordner werden durchsucht …"))
                } else if let error = current?.error {
                    Text(AppLocalization.message(error))
                }
                Spacer(minLength: 0)
                if !results.isEmpty {
                    Text(localized("{0} Treffer", results.count))
                }
            }
            .font(.caption)
            .foregroundStyle(current?.error == nil ? Color.secondary : Color.red)
            ManagerNativeTable(
                entries: results, selection: selection, sort: state.sort, allowsDrop: false,
                payload: { paths in
                    guard let path = paths.first else { return nil }
                    return makeDrag(from: side, directory: (path as NSString).deletingLastPathComponent, paths: paths)
                }, dropOperation: { _, _ in [] }, performDrop: { _, _ in false },
                open: reveal, favoritePaths: favoritePaths, actions: { entries in
                    guard entries.count == 1, let entry = entries.first else { return [] }
                    return [.init(title: localized("Ordner anzeigen")) { reveal(entry) }]
                        + locationActions(on: side, paths: [entry.path], folder: entry.directory)
                }, canRename: false, renameRequest: nil, consumeRenameRequest: { _ in }, rename: { _, _ in },
                showsFileExtensions: showsFileExtensions, showsParentFolder: true, allowsMultipleSelection: false,
                preview: { showPreview($0, side: side) }, fileDrag: fileDrag
            )
            .overlay {
                if results.isEmpty && current?.complete == true {
                    Text(localized("Keine Treffer.")).foregroundStyle(.secondary).allowsHitTesting(false)
                }
            }
        }
    }

    private func workspacePosition(_ key: WritableKeyPath<WorkspaceViewSettings, Double?>) -> Binding<Double?> {
        Binding {
            model.workspace[keyPath: key]
        } set: { position in
            guard workspaceRevision == model.workspaceRevision else { return }
            model.workspace[keyPath: key] = position
        }
    }

    private func directory(_ side: ManagerSide, state: Binding<ManagerPaneState>, root: String, favoritePaths: Set<String>) -> some View {
        let value = state.wrappedValue
        let uploads = side == .remote
            ? model.serverUploadRows(for: profile, folder: value.path, entries: value.entries) : ServerUploadRows()
        let pending = uploads.virtualEntries.filter { !value.filter.isActive || value.filter.matches($0.name) }
        let displayed = pending.isEmpty ? value.visibleEntries : value.sort.ordered(value.visibleEntries + pending)
        let fullPath = side == .local
            ? URL(fileURLWithPath: root, isDirectory: true).appending(path: value.path).path
            : root + " /" + value.path
        let displayPath = side == .local && fullPath == WorkspaceViewSettings.startupVolume.path ? macRootName : fullPath
        return VStack(alignment:.leading,spacing:7) {
            HStack(spacing: 5) {
                Button {
                    if let parent = state.wrappedValue.parentPath {
                        state.wrappedValue.path = parent
                    } else if side == .local, let parent = macParentRoot {
                        localRoot = parent
                    }
                } label: {
                    Label(localized("Übergeordneter Ordner"),systemImage:"arrow.up").labelStyle(.iconOnly)
                }
                .disabled(value.parentPath == nil && (side != .local || macParentRoot == nil))
                Text(displayPath)
                    .font(.caption.monospaced())
                    .lineLimit(1).truncationMode(.middle)
                    .help(fullPath)
                    .contextMenu {
                        ForEach(locationActions(on: side, paths: [value.path], folder: true), id: \.title) { item in
                            Button(item.title, action: item.perform)
                        }
                    }
                if value.loading && (!value.entries.isEmpty || !displayed.isEmpty) {
                    ProgressView().controlSize(.small).accessibilityLabel(localized("Ordnerinhalt aktualisieren"))
                }
                Spacer(minLength: 0)
                Menu {
                    actions(side,entries:value.selected)
                } label: {
                    Label(localized("Aktionen"),systemImage:"ellipsis.circle").labelStyle(.iconOnly)
                }
                .disabled(side != .remote && actionItems(side, entries: value.selected).isEmpty)
            }
            if let error = value.error {
                Text(AppLocalization.message(error)).font(.callout).foregroundStyle(.red)
            }
            if side == .remote && (archiveSyncTarget != nil || comparisonRequest != nil) {
                if let error = currentSyncedDifferences?.error {
                    Text(AppLocalization.message(error)).font(.caption).foregroundStyle(.red)
                } else if currentSyncedDifferences?.pending == true {
                    ProgressView(localized("Sicherung wird verglichen …")).controlSize(.small)
                } else if let count = currentSyncedDifferences?.value.count ?? backupDifferences?.count {
                    Text(localized("{0} Abweichungen zur Sicherung", count))
                        .font(.caption).foregroundStyle(.secondary)
                } else if value.error == nil && (archiveSyncTarget == nil || archive.error == nil) {
                    ProgressView(localized("Sicherung wird verglichen …")).controlSize(.small)
                }
            }
            if value.loading && value.entries.isEmpty && displayed.isEmpty {
                ProgressView().controlSize(.small).accessibilityLabel(localized("Ordnerinhalt laden"))
                Spacer()
            } else if value.error != nil && value.entries.isEmpty && displayed.isEmpty {
                Spacer()
            } else {
                ManagerNativeTable(
                    entries: displayed,
                    selection: Binding(get: { state.wrappedValue.selection }, set: { state.wrappedValue.selectRows($0) }),
                    sort: state.sort,
                    allowsDrop: side == .local || (side == .remote && serverAcceptsCopies),
                    payload: { paths in
                        makeDrag(from: side, directory: value.path, paths: paths)
                    },
                    dropOperation: { items, entry in
                        self.dropOperation(items, on: side, at: entry?.path ?? value.path)
                    },
                    performDrop: { items, entry in
                        receive(items,on:side,at:entry?.path ?? value.path)
                    },
                    open: { open($0, side: side) },
                    favoritePaths: favoritePaths,
                    actions: { actionItems(side,entries:$0) },
                    canRename: !running && canManageEntries(side),
                    renameRequest: renameRequest?.side == side ? renameRequest : nil,
                    consumeRenameRequest: { id in
                        if renameRequest?.id == id { renameRequest = nil }
                    },
                    rename: { entry, name in rename(entry, to: name, side: side) },
                    canRenameFolders: canManageEntries(side, containsFolders: true),
                    showsFileExtensions: showsFileExtensions,
                    preview: { showPreview($0, side: side) },
                    deleteSelection: !running && canManageEntries(side) ? { delete($0, from: side) } : nil,
                    backupDifferences: side == .remote ? currentSyncedDifferences?.value.server ?? backupDifferences?.server ?? [:]
                        : side == .archive ? currentSyncedDifferences?.value.archive ?? (
                            snapshotID == snapshots.first?.id && archive.path.utf8.elementsEqual(server.path.utf8)
                            ? backupDifferences?.archive ?? [:] : [:]) : [:],
                    uploadAnnotations: uploads.annotations,
                    editAnnotations: side == .remote ? Dictionary(editSessions.filter { $0.address == profile.editAddress }
                        .compactMap { edit in edit.status.map { (edit.path, $0) } },
                        uniquingKeysWith: { first, _ in first }) : [:],
                    recentlySaved: side == .remote ? Set(editSessions.filter { $0.address == profile.editAddress && $0.savedHighlight != nil }
                        .map { Data($0.path.utf8) }) : [],
                    fileDrag: fileDrag,
                    externalDrop: side == .archive ? nil : { urls, entry, scratch in
                        let relative = entry?.path ?? value.path
                        let destination = side == .local ? URL(fileURLWithPath: root, isDirectory: true).appending(path: relative).path : relative
                        return acceptExternalFiles(urls, on: side, at: destination, absoluteLocalPath: true, scratch: scratch)
                    }, externalDropError: { model.error = $0.localizedDescription }
                )
                .overlay {
                    if displayed.isEmpty {
                        Text(value.filter.isActive ? localized("Keine Treffer.") : localized("Dieser Ordner ist leer."))
                            .foregroundStyle(.secondary)
                            .allowsHitTesting(false)
                    }
                }
            }
        }
    }

    private func actionItems(_ side: ManagerSide, entries: [BrowserEntry]) -> [ManagerMenuItem] {
        var result: [ManagerMenuItem] = []
        if side == .remote && profile.supportsServerTrash {
            result.append(.init(title: localized("Papierkorb anzeigen")) { model.showServerTrash(for: profile) })
        }
        if side == .remote && snapshots.first != nil && !server.loading {
            result.append(.init(title: localized("Ordner mit letzter Sicherung vergleichen")) {
                syncArchiveFolder = false
                backupDifferences = nil
                comparisonRequest = UUID()
            })
        }
        let entry = entries.count == 1 ? entries.first : nil
        let folder = entry.map { $0.directory ? $0.path : $0.parentDirectory } ?? path(for: side)
        result += creationActions(on: side, in: folder)
        result += locationActions(on: side, paths: entries.isEmpty ? [folder] : entries.map(\.path),
                                  folder: entries.isEmpty || entry?.directory == true)
        guard !entries.isEmpty else { return result }
        if let entry = entries.first, entries.count == 1 {
            let title = entry.directory ? "Ordner öffnen" : side == .remote ? "Dateivorschau laden" : "Datei öffnen"
            result.append(.init(title: localized(title)) { open(entry, side: side) })
            if !running && side == .remote && !entry.directory && (profile.fileTransport.usesSSH
                 || (profile.fileTransport == .https && profile.directConnectorUploads == true)) {
                result.append(.init(title: localized("Öffnen mit …")) {
                    model.openServerEditor(entry, profile: profile, directory: entry.parentDirectory)
                })
            }
            if side == .local && !entry.directory {
                result.append(.init(title: localized("Öffnen mit …")) {
                    guard let editor = model.chooseEditor(for: entry.name) else { return }
                    NSWorkspace.shared.open([macURL(entry.path)], withApplicationAt: editor, configuration: .init()) { _, error in
                        if let error { Task { @MainActor in model.error = error.localizedDescription } }
                    }
                })
            }
            if !running && side == .remote && (profile.fileTransport.usesSSH
                || (profile.fileTransport == .https && profile.directConnectorUploads == true)) {
                result.append(.init(title: localized("Berechtigungen …")) {
                    Task {
                        do {
                            let mode = try await model.filePermissions(for: entry, in: profile)
                            selectedPermissions = ServerPermissionSelection(entry: entry, mode: mode)
                        } catch is CancellationError {
                            return
                        } catch { model.error = error.localizedDescription }
                    }
                })
            }
            result += favoriteActions(entry.path, side: side, isFile: !entry.directory)
            if !running && side == .archive {
                result.append(.init(title:localized("Lokal wiederherstellen …")) { restoreEntry(entry) })
            } else if !running && canManageEntries(side, containsFolders: entry.directory) {
                result.append(.init(title:localized("Umbenennen")) { renameRequest = ManagerRenameRequest(side: side, path: entry.path) })
            }
        }
        if side == .archive {
            if serverAcceptsCopies {
                result.append(.init(title:localized("Auf den Server kopieren")) {
                    execute("copy",from:.archive,paths:entries.map(\.path),target:server.path)
                })
            }
        } else {
            if !running && canRelocate(side) {
                result.append(relocationItem(entries, on: side))
            }
            if (side == .remote ? serverAvailable : serverAcceptsCopies && left == .local) && !localRoot.isEmpty {
                let title = side == .local ? localized("Auf den Server kopieren") : (left == .archive ? localized("Auf den Mac laden …") : localized("Auf den Mac kopieren"))
                result.append(.init(title:title) {
                    crossTransfer(side,move:false,selection:entries)
                })
                if !running && serverWritable && left == .local {
                    result.append(.init(title:side == .local ? localized("Auf den Server verschieben") : localized("Auf den Mac verschieben")) {
                        crossTransfer(side,move:true,selection:entries)
                    })
                }
            }
            if !running && canManageEntries(side, containsFolders: entries.contains(where: \.directory)) {
                result.append(deletionItem(entries, on: side))
            }
        }
        return result
    }

    private func locationActions(on side: ManagerSide, paths: [String], folder: Bool) -> [ManagerMenuItem] {
        guard side != .archive else { return [] }
        let urls = side == .local ? paths.map { URL(fileURLWithPath: localRoot, isDirectory: true).appending(path: $0) } : []
        let pathsToCopy = side == .local ? urls.map(\.path) : paths.map { "/" + $0 }
        var actions: [ManagerMenuItem] = []
        if side == .local {
            actions.append(.init(title: localized("Im Finder öffnen")) {
                if folder, urls.count == 1, let url = urls.first {
                    NSWorkspace.shared.open(url)
                } else {
                    NSWorkspace.shared.activateFileViewerSelecting(urls)
                }
            })
        }
        actions.append(.init(title: localized("Pfad kopieren")) {
            let pasteboard = NSPasteboard.general
            pasteboard.clearContents()
            pasteboard.setString(pathsToCopy.joined(separator: "\n"), forType: .string)
        })
        return actions
    }

    private func compareServerFolder(_ request: UUID) async {
        guard let snapshot = snapshots.first else { return }
        let scope = comparisonScope
        do {
            let differences = try await compareFolderTree(server.path, snapshot: snapshot, latest: true)
            guard !Task.isCancelled, comparisonScope == scope, comparisonRequest == request else { return }
            backupDifferences = differences
        } catch {
            guard !Task.isCancelled, comparisonScope == scope, comparisonRequest == request else { return }
            comparisonRequest = nil
            model.error = AppLocalization.message(error.localizedDescription)
        }
    }

    private func compareFolderTree(_ directory: String, snapshot: Snapshot, latest: Bool) async throws -> SyncedFolderDifferences {
        let history = profile.backupPathHistory.flatMap {
            latest && $0.snapshotID == snapshot.id && $0.address == profile.editAddress && !$0.moves.isEmpty ? $0 : nil
        }
        let action = ManagerFileAction(command: "compareTree", side: ManagerSide.remote.rawValue, directory: directory, localRoot: "")
        async let live = model.managerEntries(in: profile, action: action, allowInteraction: latest)
        async let saved = model.browserEntries(in: profile, snapshot: snapshot, directory: history == nil ? directory : "",
                                               comparing: true, recursiveComparison: true, allowInteraction: latest)
        let (archiveEntries, liveEntries) = try await (saved, live)
        try Task.checkCancellation()
        return await Task.detached(priority: .userInitiated) {
            SyncedFolderDifferences(archive: archiveEntries, server: liveEntries, directory: directory, latest: latest, moves: history)
        }.value
    }

    private func archivedServerEntries(for paths: [String], snapshot: Snapshot,
                                       allowInteraction: Bool = true) async throws -> [Data: BrowserEntry] {
        let history = profile.backupPathHistory.flatMap {
            $0.snapshotID == snapshot.id && $0.address == profile.editAddress ? $0 : nil
        }
        var currentPathsByFolder: [Data: [(Data, Data)]] = [:]
        for path in paths {
            guard let archived = history.map({ $0.archivedPath(for: path) }) ?? path else { continue }
            let parent = String(archived.split(separator: "/").dropLast().joined(separator: "/"))
            currentPathsByFolder[Data(parent.utf8), default: []].append((Data(path.utf8), Data(archived.utf8)))
        }
        var result: [Data: BrowserEntry] = [:]
        for (folder, mappings) in currentPathsByFolder {
            let entries = try await model.browserEntries(in: profile, snapshot: snapshot, directory: String(decoding: folder, as: UTF8.self),
                                                         comparing: true, allowInteraction: allowInteraction)
            let indexed = Dictionary(entries.map { (Data($0.path.utf8), $0) }, uniquingKeysWith: { first, _ in first })
            for (current, archived) in mappings { result[current] = indexed[archived] }
        }
        return result
    }

    private func macURL(_ path: String) -> URL {
        URL(fileURLWithPath: localRoot, isDirectory: true).appending(path: path)
            .standardizedFileURL.resolvingSymlinksInPath()
    }

    private func favoriteFor(_ path: String, side: ManagerSide, isFile: Bool) -> BrowserFavorite? {
        if side == .archive && snapshot == nil { return nil }
        return BrowserFavorite(side: side, path: side == .local ? macURL(path).path : path,
                               snapshot: side == .archive ? snapshot?.id : nil, file: isFile ? true : nil)
    }

    private func favoritePaths(for side: ManagerSide) -> Set<String> {
        let matching = visibleFavorites(on: side).filter { side != .archive || $0.snapshot == snapshotID }
        guard side == .local else { return Set(matching.map(\.path)) }
        let root = macURL("").pathComponents
        return Set(matching.compactMap { favorite in
            let folder = URL(fileURLWithPath: favorite.path, isDirectory: true).pathComponents
            return folder.starts(with: root) ? folder.dropFirst(root.count).joined(separator: "/") : nil
        })
    }

    private func favoriteActions(_ path: String, side: ManagerSide, isFile: Bool = false) -> [ManagerMenuItem] {
        guard let favorite = favoriteFor(path, side: side, isFile: isFile) else { return [] }
        let workspace = model.workspace
        let current = visibleFavorites(on: side)
        if side == .local, let shared = workspace.systemFavorites?.first(where: { $0.path == favorite.path }) {
            return [.init(title: localized("System-Favorit entfernen")) { removeFavorite(shared) }]
        }
        var actions: [ManagerMenuItem] = []
        if current.contains(favorite) {
            actions.append(.init(title: localized("Als Favorit entfernen")) { removeFavorite(favorite) })
        } else if current.count < ProfileWorkspace.favoriteLimit {
            actions.append(.init(title: localized("Als Favorit festlegen")) {
                var view = model.profileView(profile.id)
                guard visibleFavorites(on: side).count < ProfileWorkspace.favoriteLimit else { return }
                if view.addFavorite(favorite) { model.setProfileView(view, for: profile.id) }
            })
        }
        if side == .local {
            actions.append(.init(title: localized("Als System-Favorit festlegen")) {
                var workspace = model.workspace
                guard workspace.canAddSystemFavorite(favorite.path) else {
                    model.error = localized("In mindestens einem Profil sind alle zehn Mac-Favoritenplätze belegt.")
                    return
                }
                guard workspace.systemFavorites?.contains(where: { $0.path == favorite.path }) != true else { return }
                var shared = favorite
                shared.system = true
                workspace.systemFavorites = (workspace.systemFavorites ?? []) + [shared]
                workspace.views[profile.id.uuidString]?.favorites?.removeAll { $0 == favorite }
                model.workspace = workspace
            })
        }
        return actions
    }

    private func removeFavorite(_ favorite: BrowserFavorite) {
        if favorite.system == true {
            model.workspace.systemFavorites?.removeAll { $0 == favorite }
            return
        }
        var view = model.profileView(profile.id)
        view.favorites?.removeAll { $0 == favorite }
        if favorite.side == .local { view.macFavoriteOrder?.removeAll { $0 == favorite.path } }
        model.setProfileView(view, for: profile.id)
    }

    private func searchEntry(for side: ManagerSide) -> BrowserEntry? {
        let state = switch side {
        case .local: mac
        case .remote: server
        case .archive: archive
        }
        guard state.searchIndex?.scope == listingScope(side) else { return nil }
        return state.selectedSearchEntry
    }

    private func favoriteTitle(_ favorite: BrowserFavorite) -> String {
        favorite.path.split(separator: "/").last.map(String.init)
            ?? (favorite.side == .remote ? profile.name : favorite.side == .archive ? localized("Sicherungsstand") : "/")
    }

    @ViewBuilder private func favoriteBar(_ side: ManagerSide) -> some View {
        let shortcuts = visibleFavorites(on: side).prefix(ProfileWorkspace.favoriteLimit)
        if let entry = searchEntry(for: side) {
            searchPathBar(side, entry: entry, shortcuts: shortcuts)
        } else if !shortcuts.isEmpty {
            favoriteLayout {
                ForEach(shortcuts) { favorite in
                    FavoriteDropButton(title: favoriteTitle(favorite),
                                       details: favoriteDetails(favorite),
                                       open: { openFavorite(favorite) }, remove: { removeFavorite(favorite) },
                                       operation: { favoriteDropOperation($0, destination: favorite) },
                                       drop: { receiveFavoriteDrop($0, destination: favorite) },
                                       drag: FavoriteDrag(session: session, favorite: favorite),
                                       canReorder: { canMoveFavorite($0, to: favorite) },
                                       reorder: { moveFavorite($0, to: favorite, after: $1) },
                                       externalDrop: favorite.side == .archive || favorite.file == true ? nil : { urls, scratch in
                                           acceptExternalFiles(urls, on: favorite.side, at: favorite.path, absoluteLocalPath: true, scratch: scratch)
                                       }, externalDropError: { model.error = $0.localizedDescription })
                }
            }
            .accessibilityLabel(localized("Favoriten"))
        } else {
            Color.clear.frame(height: 0)
        }
    }

    private func searchPathBar(_ side: ManagerSide, entry: BrowserEntry, shortcuts: ArraySlice<BrowserFavorite>) -> some View {
        let folder = entry.directory ? entry.path : entry.parentDirectory
        let rootTitle = switch side {
        case .local: macURL("").lastPathComponent
        case .remote: profile.name
        case .archive: localized("Sicherungsstand")
        }
        var path = ""
        let ancestors = [""] + folder.split(separator: "/").map { component in
            path = path.isEmpty ? String(component) : path + "/" + component
            return path
        }
        return HStack(spacing: 5) {
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    HStack(spacing: 5) {
                        ForEach(ancestors, id: \.self) { path in
                            if !path.isEmpty {
                                Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.secondary)
                                    .accessibilityHidden(true)
                            }
                            Button {
                                switch side {
                                case .local: mac.navigateToFavorite(path, keeping: entry)
                                case .remote: server.navigateToFavorite(path, keeping: entry)
                                case .archive: archive.navigateToFavorite(path, keeping: entry)
                                }
                            } label: {
                                Text(path.split(separator: "/").last.map(String.init) ?? (rootTitle.isEmpty ? "/" : rootTitle))
                                    .lineLimit(1)
                                    .padding(.horizontal, 10)
                                    .frame(height: 44)
                                    .foregroundStyle(Color.blue)
                                    .background(Color.blue.opacity(0.12), in: RoundedRectangle(cornerRadius: 7))
                            }
                            .buttonStyle(.plain)
                            .help(side == .local ? macURL(path).path : "/" + path)
                            .id(path)
                        }
                    }
                    .frame(height: favoriteLayout.rowHeight)
                }
                .onChange(of: folder, initial: true) { _, path in reader.scrollTo(path, anchor: .trailing) }
            }
            if !shortcuts.isEmpty {
                Menu {
                    ForEach(shortcuts) { favorite in
                        Button(favoriteTitle(favorite)) { openFavorite(favorite) }
                            .help(favoriteDetails(favorite))
                    }
                } label: {
                    Label(localized("Favoriten"), systemImage: "star")
                        .labelStyle(.iconOnly)
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                .help(localized("Favoriten"))
            }
        }
        .frame(height: favoriteLayout.rowHeight)
    }

    private func canMoveFavorite(_ drag: FavoriteDrag, to target: BrowserFavorite) -> Bool {
        drag.session == session && drag.favorite != target && drag.favorite.side == target.side
    }

    private func moveFavorite(_ drag: FavoriteDrag, to target: BrowserFavorite, after: Bool) -> Bool {
        guard canMoveFavorite(drag, to: target) else { return false }
        var view = model.profileView(profile.id)
        if target.side == .local {
            var order = visibleFavorites(on: .local).map(\.path)
            guard let source = order.firstIndex(of: drag.favorite.path), let destination = order.firstIndex(of: target.path) else { return false }
            let path = order.remove(at: source)
            order.insert(path, at: destination - (source < destination ? 1 : 0) + (after ? 1 : 0))
            guard order != visibleFavorites(on: .local).map(\.path) else { return false }
            view.macFavoriteOrder = order
        } else if !view.moveFavorite(drag.favorite, relativeTo: target, after: after) {
            return false
        }
        model.setProfileView(view, for: profile.id)
        return true
    }

    private func favoriteDetails(_ favorite: BrowserFavorite) -> String {
        if let id = favorite.snapshot, let backup = snapshots.first(where: { $0.id == id }) {
            return "\(backup.displayDate) · /\(favorite.path)"
        }
        return favorite.side == .local ? favorite.path : "/" + favorite.path
    }

    private func openFavorite(_ favorite: BrowserFavorite) {
        if favorite.file == true {
            openFavoriteFile(favorite)
            return
        }
        switch favorite.side {
        case .local:
            var directory: ObjCBool = false
            guard FileManager.default.fileExists(atPath: favorite.path, isDirectory: &directory), directory.boolValue else {
                model.error = localized("Der Favoritenordner „{0}“ ist auf diesem Mac nicht verfügbar.", favorite.path)
                return
            }
            let root = macURL("").pathComponents
            let folder = URL(fileURLWithPath: favorite.path, isDirectory: true).pathComponents
            if folder.starts(with: root) {
                mac.navigateToFavorite(folder.dropFirst(root.count).joined(separator: "/"))
            } else {
                mac.searchMode = .filter
                localRoot = favorite.path
                mac.path = ""
            }
        case .remote:
            server.navigateToFavorite(favorite.path)
        case .archive:
            guard snapshots.contains(where: { $0.id == favorite.snapshot }) else {
                model.error = localized("Der Sicherungsstand dieses Favoriten ist derzeit nicht verfügbar.")
                return
            }
            if snapshotID == favorite.snapshot {
                archive.navigateToFavorite(favorite.path)
            } else {
                archive.searchMode = .filter
                pendingArchiveFavorite = favorite
                snapshotID = favorite.snapshot
            }
        }
    }

    private func openFavoriteFile(_ favorite: BrowserFavorite) {
        let name = favoriteTitle(favorite)
        if favorite.side == .local {
            let folder = URL(fileURLWithPath: favorite.path).deletingLastPathComponent().path
            let entry = BrowserEntry(path: name, name: name, directory: false, size: nil, modified: nil)
            showPreview(.init(entries: [entry], start: 0, highlight: { _ in }), side: .local, root: folder)
            return
        }
        let saved = favorite.snapshot.flatMap { id in snapshots.first { $0.id == id } }
        if favorite.side == .archive && saved == nil {
            model.error = localized("Der Sicherungsstand dieses Favoriten ist derzeit nicht verfügbar.")
            return
        }
        let entry = BrowserEntry(path: favorite.path, name: name, directory: false, size: nil, modified: nil)
        showPreview(.init(entries: [entry], start: 0, highlight: { _ in }), side: favorite.side, snapshot: saved, loadMetadata: true)
    }

    private func favoriteDropOperation(_ items: [ManagerDrag], destination: BrowserFavorite) -> NSDragOperation {
        guard destination.file != true else { return [] }
        switch destination.side {
        case .archive: return []
        case .remote:
            return dropOperation(items, on: .remote, at: destination.path)
        case .local:
            guard left == .local, let item = ManagerDrag.combined(items, in: session), item.side != .archive,
                  isVisibleDragSource(item) else { return [] }
            var directory: ObjCBool = false
            guard FileManager.default.fileExists(atPath: destination.path, isDirectory: &directory), directory.boolValue else { return [] }
            if item.side == .remote { return serverAvailable ? .copy : [] }
            guard !running else { return [] }
            let target = URL(fileURLWithPath: destination.path, isDirectory: true).pathComponents
            guard target != macURL(item.directory).pathComponents,
                  item.paths.allSatisfy({ !target.starts(with: macURL($0).pathComponents) }) else { return [] }
            return .move
        }
    }

    private func receiveFavoriteDrop(_ items: [ManagerDrag], destination: BrowserFavorite) -> Bool {
        guard destination.file != true else { return false }
        if destination.side == .remote { return receive(items, on: .remote, at: destination.path) }
        guard !favoriteDropOperation(items, destination: destination).isEmpty,
              let item = ManagerDrag.combined(items, in: session) else { return false }
        if item.side == .remote {
            execute("copy", from: .remote, paths: item.paths, macFolder: destination.path, sourceDirectory: item.directory)
        } else {
            execute("relocate", from: .local, paths: item.paths, localTargetRoot: destination.path,
                    sourceDirectory: item.directory)
        }
        return true
    }

    @ViewBuilder private func actions(_ side: ManagerSide, entries: [BrowserEntry]) -> some View {
        if side == .remote {
            Button(localized("Aktualisieren"), systemImage: "arrow.clockwise") { serverRefresh += 1 }
                .disabled(server.loading)
        }
        ForEach(Array(actionItems(side,entries:entries).enumerated()),id:\.offset) { _, item in
            Button(item.title,role:item.destructive ? .destructive : nil,action:item.perform)
        }
    }

    private func open(_ entry: BrowserEntry, side: ManagerSide) {
        if entry.directory {
            switch side {
            case .local: mac.path = entry.path
            case .remote: server.path = entry.path
            case .archive: archive.path = entry.path
            }
        } else {
            let state = switch side {
            case .local: $mac
            case .remote: $server
            case .archive: $archive
            }
            let files = state.wrappedValue.visibleEntries.filter { !$0.directory }
            let start = files.firstIndex(of: entry)
            showPreview(BrowserPreviewSelection(entries: start == nil ? [entry] : files, start: start ?? 0,
                                                highlight: { state.wrappedValue.selectRows([$0.path]) }), side: side)
        }
    }

    private func showPreview(_ selection: BrowserPreviewSelection, side: ManagerSide,
                             snapshot selectedSnapshot: Snapshot? = nil, root selectedRoot: String? = nil, loadMetadata: Bool = false) {
        let capturedSnapshot = selectedSnapshot ?? snapshot
        let root = selectedRoot ?? localRoot
        let remoteScope = side == .remote ? [profile.id.uuidString] + listingScope(side) : nil
        filePreview.show(selection, remoteScope: remoteScope) { [model, profile] entry, limit in
            if side == .local {
                let url = URL(fileURLWithPath: root, isDirectory: true).appending(path: entry.path)
                let values = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
                guard values.isRegularFile == true, values.isSymbolicLink != true else {
                    throw AppError(localized("Die Datei ist nicht mehr verfügbar."))
                }
                return Reply(previewFile: url.path)
            }
            var file = entry
            if loadMetadata {
                let folder = entry.parentDirectory
                let entries: [BrowserEntry]
                if side == .archive {
                    entries = try await model.browserEntries(in: profile, snapshot: capturedSnapshot, directory: folder)
                } else {
                    let action = ManagerFileAction(command: "list", side: side.rawValue, directory: folder, localRoot: "")
                    entries = try await model.managerEntries(in: profile, action: action)
                }
                guard let match = entries.first(where: { !$0.directory && $0.path.utf8.elementsEqual(entry.path.utf8) }) else {
                    throw AppError(localized("Die Datei ist nicht mehr verfügbar."))
                }
                file = match
            }
            return try await model.previewEntry(file, in: profile, side: side, snapshot: capturedSnapshot, localRoot: root, limit: limit)
        }
    }

    private func rename(_ entry: BrowserEntry, to name: String, side: ManagerSide) {
        guard canManageEntries(side, containsFolders: entry.directory), !entry.path.isEmpty else { return }
        execute("rename", from: side, paths: [entry.path], name: name, sourceDirectory: entry.parentDirectory)
    }

    private func makeDrag(from side: ManagerSide, directory: String, paths: [String]) -> ManagerDrag {
        let source = model.dragSource(for: profile, side: side, root: localRoot, snapshot: side == .archive ? snapshot : nil)
        return ManagerDrag(session: session, side: side, directory: directory, paths: paths, source: source)
    }

    private func fileDrag(_ entry: BrowserEntry, _ drag: ManagerDrag) -> NSPasteboardWriting? {
        if drag.side == .local { return drag.pasteboardItem(fileURL: macURL(entry.path)) }
        return BrowserFilePromise(entry: entry, drag: drag) { [model] target in
            try await model.fulfillDrag(drag, name: entry.name, to: target)
        }
    }

    private func acceptExternalFiles(_ urls: [URL], on side: ManagerSide, at destination: String,
                                     absoluteLocalPath: Bool = false, scratch: FileTransferScratch? = nil) -> Bool {
        guard !urls.isEmpty, urls.allSatisfy(\.isFileURL) else { return false }
        if side == .remote && serverAcceptsCopies {
            model.enqueueDroppedFiles(urls, to: profile, directory: destination, scratch: scratch)
            return true
        }
        guard side == .local else { return false }
        let target = absoluteLocalPath ? destination : macURL(destination).path
        let action = ManagerFileAction(command: "importLocal", side: "local", directory: "", localRoot: "",
                                       paths: urls.map(\.lastPathComponent), localTargetRoot: target, importSources: urls.map(\.path))
        model.enqueueFileTransfer(action, for: profile, snapshot: nil, scratch: scratch)
        return true
    }

    private func acceptableDrop(_ items: [ManagerDrag], on side: ManagerSide, at destination: String) -> ManagerDrag? {
        guard side != .archive, let item = ManagerDrag.combined(items,in:session), isVisibleDragSource(item) else { return nil }
        if item.side == side && (running || !canRelocate(side)) { return nil }
        if side == .remote && item.side != .remote && !serverAcceptsCopies { return nil }
        if (side == .local || item.side == .local) && left != .local { return nil }
        if item.side == .archive {
            guard left == .archive, side == .remote, snapshot != nil else { return nil }
        } else if item.side != side && (left != .local || localRoot.isEmpty) {
            return nil
        }
        if item.side == side && (destination == item.directory
            || item.paths.contains(where: { destination == $0 || destination.hasPrefix($0 + "/") })) { return nil }
        return item
    }

    private func isVisibleDragSource(_ item: ManagerDrag) -> Bool {
        if item.directory == path(for: item.side) { return true }
        let folders = browserState(for: item.side).listings[item.directory] ?? []
        let paths = Set(folders.lazy.filter(\.directory).map(\.path))
        return item.paths.allSatisfy { paths.contains($0) }
    }

    private func dropOperation(_ items: [ManagerDrag], on side: ManagerSide, at destination: String) -> NSDragOperation {
        if side == .remote, serverAcceptsCopies, let drag = ManagerDrag.combined(items), drag.source?.token == model.dragToken,
           drag.source?.profileID != profile.id { return .copy }
        guard let item = acceptableDrop(items, on: side, at: destination) else { return [] }
        return item.side == side ? .move : .copy
    }

    private func receive(_ items: [ManagerDrag], on side: ManagerSide, at destination: String) -> Bool {
        if side == .remote, serverAcceptsCopies, let drag = ManagerDrag.combined(items), drag.source?.token == model.dragToken,
           drag.source?.profileID != profile.id {
            model.copyDrag(drag, to: profile, directory: destination)
            return true
        }
        guard let item = acceptableDrop(items,on:side,at:destination) else { return false }
        execute(item.side == side ? "relocate" : "copy",from:item.side,paths:item.paths,target:destination,sourceDirectory:item.directory)
        return true
    }

    private func crossTransfer(_ side: ManagerSide, move: Bool, selection: [BrowserEntry]? = nil) {
        let selected = selection ?? (side == .local ? mac.selected : server.selected)
        guard (!move || !running), !selected.isEmpty, !localRoot.isEmpty, serverAvailable else { return }
        if side == .remote && left == .archive {
            guard !move, let folder = model.chooseFolder(title: localized("Mac-Zielordner für Serverdateien")) else { return }
            execute("copy", from: .remote, paths: selected.map(\.path), macFolder: folder)
            return
        }
        execute(move ? "move" : "copy",from:side,paths:selected.map(\.path),target:side == .local ? server.path : mac.path)
    }

    private func show(_ request: ManagerPrompt) {
        prompt = request
        text = request.command == "relocate" ? "/" : ""
        showingPrompt = true
    }

    private func confirm(_ request: ManagerPrompt) {
        execute(request.command,from:request.side,paths:request.entries.map(\.path),
                target:request.command == "relocate" ? text.trimmingCharacters(in:CharacterSet(charactersIn:"/")) : "",
                name:request.command == "relocate" ? nil : text,
                sourceDirectory: request.directory ?? request.entries.first?.parentDirectory,
                enterFolder: request.enterFolder ? true : nil)
    }

    private func creationActions(on side: ManagerSide, in folder: String) -> [ManagerMenuItem] {
        guard !running && (side == .local || (side == .remote && serverAcceptsCopies)) else { return [] }
        let newFolder = ManagerPrompt(command: "mkdir", side: side, entries: [], directory: folder)
        let enter = ManagerPrompt(command: "mkdir", side: side, entries: [], directory: folder, enterFolder: true)
        let newFile = ManagerPrompt(command: "createFile", side: side, entries: [], directory: folder)
        return [
            .init(title: localized("Neuer Ordner …")) { show(newFolder) },
            .init(title: enter.title) { show(enter) },
            .init(title: newFile.title) { show(newFile) },
        ]
    }

    private func relocationItem(_ entries: [BrowserEntry], on side: ManagerSide) -> ManagerMenuItem {
        .init(title: localized("Verschieben nach …")) {
            show(.init(command: "relocate", side: side, entries: entries))
        }
    }

    private func deletionItem(_ entries: [BrowserEntry], on side: ManagerSide) -> ManagerMenuItem {
        let title = side == .local ? localized("In den Papierkorb legen")
            : localized("Löschen …")
        return .init(title: title, destructive: true) {
            delete(entries, from: side)
        }
    }

    private func delete(_ entries: [BrowserEntry], from side: ManagerSide) {
        guard !running, canManageEntries(side, containsFolders: entries.contains(where: \.directory)),
              let first = entries.first, !first.path.isEmpty,
              entries.allSatisfy({ $0.parentDirectory == first.parentDirectory }) else { return }
        if side == .remote && profile.fileTransport == .s3 {
            let dialog = NSAlert()
            dialog.alertStyle = .warning
            dialog.messageText = localized("Auswahl dauerhaft löschen?")
            dialog.informativeText = entries.prefix(3).map(\.name).joined(separator: "\n")
            let button = dialog.addButton(withTitle: localized("Dauerhaft löschen"))
            button.keyEquivalent = ""
            button.hasDestructiveAction = true
            dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
            guard dialog.runModal() == .alertFirstButtonReturn else { return }
            execute("delete", from: side, paths: entries.map(\.path), sourceDirectory: first.parentDirectory)
            return
        }
        if side == .remote {
            guard !planningServerDeletion else { return }
            planningServerDeletion = true
            Task {
                defer { planningServerDeletion = false }
                do {
                    try await planServerDeletion(paths: entries.map(\.path), directory: first.parentDirectory)
                } catch {
                    model.error = AppLocalization.message(error.localizedDescription)
                }
            }
            return
        }
        if confirmDeletion {
            let dialog = NSAlert()
            dialog.alertStyle = .warning
            dialog.messageText = localized("Auswahl in den Papierkorb legen?")
            dialog.showsSuppressionButton = true
            dialog.suppressionButton?.title = localized("Diese Meldung nicht mehr anzeigen")
            let remove = dialog.addButton(withTitle: localized("In den Papierkorb legen"))
            remove.keyEquivalent = ""
            dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
            guard dialog.runModal() == .alertFirstButtonReturn else { return }
            if dialog.suppressionButton?.state == .on { confirmDeletion = false }
        }
        execute("trash", from: side, paths: entries.map(\.path), sourceDirectory: first.parentDirectory)
    }

    private func planServerDeletion(paths: [String], directory: String) async throws {
        var request = ManagerFileAction(command: "serverTrashPlan", side: "remote", directory: directory,
                                        localRoot: "", paths: paths)
        func currentProfile() -> Profile? {
            guard let current = model.selectedProfile, current.id == profile.id, !running,
                  request.trashAddress(on: current) == request.trashAddress(on: profile) else { return nil }
            return current
        }
        var plan = try await model.serverTrashPlan(in: profile, action: request)
        guard currentProfile() != nil else { return }
        if plan.full {
            let dialog = NSAlert()
            dialog.messageText = localized("Der Serverpapierkorb ist voll.")
            dialog.informativeText = localized("Die Auswahl kann stattdessen endgültig gelöscht werden.")
            dialog.addButton(withTitle: localized("Dauerhaft löschen …")).keyEquivalent = ""
            dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
            guard dialog.runModal() == .alertFirstButtonReturn else { return }
            request.trashPermanent = true
            plan = try await model.serverTrashPlan(in: profile, action: request)
        }
        if plan.requiresPermanentDeletion || confirmDeletion {
            var detail: [String] = []
            if plan.retained > 0 {
                detail.append(localized("{0} Einträge ({1}) kommen für {2} Tage in den Serverpapierkorb.", plan.retained,
                                        ByteCountFormatter.string(fromByteCount: plan.retainedBytes, countStyle: .file),
                                        plan.retentionDays ?? 7))
            }
            if plan.requiresPermanentDeletion {
                if plan.permanentFallback == true {
                    detail.append(localized("Mit diesem Connector wird die gesamte Auswahl einschließlich ihrer Unterordner endgültig gelöscht.")
                                  + "\n" + paths.prefix(3).joined(separator: "\n"))
                }
                if plan.permanent > 0 {
                    detail.append(localized("{0} Dateien ({1}) werden endgültig gelöscht.", plan.permanent,
                                            ByteCountFormatter.string(fromByteCount: plan.permanentBytes, countStyle: .file)))
                }
                var missing: [String] = []
                if let snapshot = snapshots.first, !plan.examples.isEmpty,
                   let archived = try? await archivedServerEntries(for: plan.examples, snapshot: snapshot, allowInteraction: false) {
                    missing = plan.examples.filter { archived[Data($0.utf8)] == nil }
                }
                if plan.permanent == 1, missing.count == 1 {
                    detail.append(localized("Diese Datei ist nicht im letzten Sicherungsstand enthalten und wird endgültig gelöscht."))
                } else {
                    detail.append(localized("Eine inhaltlich übereinstimmende Sicherung konnte nicht bestätigt werden."))
                    if !missing.isEmpty {
                        detail.append(localized("Im letzten Sicherungsstand fehlen unter anderem diese Pfade.") + "\n" + missing.prefix(3).joined(separator: "\n"))
                    }
                }
            }
            guard currentProfile() != nil else { return }
            let dialog = NSAlert()
            dialog.alertStyle = .warning
            dialog.messageText = plan.permanentOnly ? localized("Auswahl dauerhaft löschen?")
                : plan.requiresPermanentDeletion ? localized("Auswahl teilweise endgültig löschen?")
                : localized("Auswahl in den Serverpapierkorb legen?")
            dialog.informativeText = detail.joined(separator: "\n\n")
            dialog.showsSuppressionButton = !plan.requiresPermanentDeletion
            dialog.suppressionButton?.title = localized("Diese Meldung nicht mehr anzeigen")
            let title = plan.permanentFallback == true ? localized("Dauerhaft löschen")
                : plan.requiresPermanentDeletion ? localized("Löschen") : localized("In den Papierkorb legen")
            let button = dialog.addButton(withTitle: title)
            button.keyEquivalent = ""
            button.hasDestructiveAction = plan.requiresPermanentDeletion
            dialog.addButton(withTitle: localized("Abbrechen")).keyEquivalent = "\r"
            guard dialog.runModal() == .alertFirstButtonReturn else { return }
            if dialog.suppressionButton?.state == .on { confirmDeletion = false }
        }
        guard let current = currentProfile() else { return }
        let action = ManagerFileAction(command: "serverTrashApply", side: "remote", directory: directory, localRoot: "", paths: paths,
                                       trashToken: plan.token, trashPermanent: plan.permanentFallback == true ? true : request.trashPermanent)
        model.launch("manageFiles", profile: current, fileAction: action)
    }

    private func canManageEntries(_ side: ManagerSide, containsFolders: Bool = false) -> Bool {
        side == .local || (side == .remote && serverAvailable && (!containsFolders || profile.fileTransport != .s3))
    }

    private func canRelocate(_ side: ManagerSide) -> Bool {
        side == .local || (side == .remote && serverAcceptsCopies && profile.fileTransport != .s3)
    }

    private func execute(_ command: String, from side: ManagerSide, paths: [String] = [],
                         target: String = "", name: String? = nil, macFolder: String? = nil,
                         localTargetRoot: String? = nil, sourceDirectory: String? = nil, enterFolder: Bool? = nil) {
        let sourceSnapshot = side == .archive ? snapshot : nil
        if side == .archive && sourceSnapshot == nil { return }
        let folder = macFolder ?? localRoot
        let transferRoot = command == "copy" && !folder.isEmpty
            ? URL(fileURLWithPath: folder, isDirectory: true).standardizedFileURL.resolvingSymlinksInPath().path : folder
        let action = ManagerFileAction(command:command,side:side.rawValue,directory:sourceDirectory ?? path(for:side),
                                       localRoot:transferRoot,paths:paths,targetDirectory:target,name:name,
                                       localTargetRoot:localTargetRoot,enterFolder:enterFolder)
        if command == "copy" {
            let source = browserState(for: side)
            let entries = source.path == action.directory ? source.entries : source.listings[action.directory] ?? []
            let selected = Set(paths)
            let sources = entries.filter { selected.contains($0.path) }
            let sizes = sources.compactMap(\.size)
            model.enqueueFileTransfer(action, for: profile, snapshot: sourceSnapshot,
                                      estimatedBytes: sizes.count == selected.count ? sizes.reduce(0,+) : nil,
                                      sourceEntries: sources)
        } else if !running {
            model.launch("manageFiles", profile: profile, snapshot: sourceSnapshot, fileAction: action)
        }
    }

    private func path(for side: ManagerSide) -> String {
        browserState(for: side).path
    }

    private func browserState(for side: ManagerSide) -> ManagerPaneState {
        switch side {
        case .local: mac
        case .archive: archive
        case .remote: server
        }
    }

    private func listingScope(_ side: ManagerSide) -> [String] {
        switch side {
        case .local:
            [localRoot, model.localFileRevision.uuidString]
        case .archive:
            [snapshotID ?? "", model.destination(for: profile), profile.linkedBackupFolder?.name ?? "",
             profile.linkedBackupFolder?.owner.uuidString ?? ""]
        case .remote:
            [profile.fileTransport.rawValue, profile.host, profile.user, profile.sshAlias ?? "", profile.root, String(profile.port ?? 0),
             String(profile.implicitTLS ?? false), profile.directConnectorURL ?? "", profile.directConnectorIdentity ?? "",
             String(serverRefresh), model.serverFileRevision.uuidString] + (profile.fileTransport == .s3 ? [profile.s3Region ?? ""] : [])
        }
    }

    private func prepareListings(_ side: ManagerSide, state: Binding<ManagerPaneState>) {
        let scope = listingScope(side)
        if state.wrappedValue.scope != scope { state.wrappedValue.resetListings(for: scope, keepExpansion: true) }
    }

    private func search(_ side: ManagerSide, state: Binding<ManagerPaneState>) async {
        let scope = listingScope(side)
        if state.wrappedValue.searchIndex?.scope == scope && state.wrappedValue.searchIndex?.complete == true { return }
        let cached = state.wrappedValue.scope == scope ? state.wrappedValue.listings.values.flatMap { $0 } : []
        let index = BrowserSearchIndex(scope: scope, cached: cached)
        state.wrappedValue.searchIndex = index
        state.wrappedValue.updateSearchResults()

        func isCurrent() -> Bool {
            !Task.isCancelled && state.wrappedValue.showsSearch && state.wrappedValue.searchIndex?.id == index.id
                && listingScope(side) == scope
        }

        var pending: [BrowserEntry] = []
        func publish() {
            state.wrappedValue.searchIndex?.append(pending)
            pending.removeAll(keepingCapacity: true)
            state.wrappedValue.updateSearchResults()
        }

        do {
            try await Task.sleep(for: .milliseconds(150))
            guard isCurrent() else { return }
            let stream = try model.searchEntries(in: profile, side: side, snapshot: snapshot, localRoot: localRoot)
            var nextUpdate = ContinuousClock.now
            for try await batch in stream {
                guard isCurrent() else { return }
                pending.append(contentsOf: batch)
                if ContinuousClock.now >= nextUpdate {
                    publish()
                    nextUpdate = .now + .milliseconds(300)
                }
            }
            guard isCurrent() else { return }
            state.wrappedValue.searchIndex?.cached = []
            state.wrappedValue.searchIndex?.complete = true
            publish()
        } catch {
            guard isCurrent(), !(error is CancellationError) else { return }
            state.wrappedValue.searchIndex?.error = error.localizedDescription
            publish()
        }
    }

    private func loadPane(_ side: ManagerSide, state: Binding<ManagerPaneState>) async {
        guard !Task.isCancelled else { return }
        prepareListings(side, state: state)
        let folder = state.wrappedValue.path
        let generation = state.wrappedValue.generation
        let scope = state.wrappedValue.scope
        state.wrappedValue.reveal(folder)
        state.wrappedValue.beginLoading(cached: state.wrappedValue.listings[folder] ?? [])
        do {
            let entries = try await listing(folder, side: side, state: state, refresh: side != .archive)
            guard !Task.isCancelled, state.wrappedValue.generation == generation,
                  state.wrappedValue.path == folder, listingScope(side) == scope else { return }
            state.wrappedValue.showEntries(entries)
        } catch {
            guard !Task.isCancelled, state.wrappedValue.generation == generation,
                  state.wrappedValue.path == folder, listingScope(side) == scope else { return }
            state.wrappedValue.error = error.localizedDescription
        }
        state.wrappedValue.finishLoading()
        await loadFolderHints(in: folder, side: side, state: state)
    }

    private func observeServerUploads() async {
        guard !Task.isCancelled else { return }
        let folder = server.path
        let scope = listingScope(.remote)
        let key = Data(folder.utf8)
        let (updates, continuation) = AsyncStream<UUID?>.makeStream(bufferingPolicy: .bufferingNewest(1))
        let subscription = model.$uploadListingChanges
            .map { $0[profile.id]?[key] }
            .removeDuplicates()
            .sink { continuation.yield($0) }
        defer { subscription.cancel(); continuation.finish() }

        for await revision in updates {
            guard !Task.isCancelled, server.path.utf8.elementsEqual(folder.utf8), listingScope(.remote) == scope else { return }
            guard revision != nil else { continue }
            if let entries = try? await listing(folder, side: .remote, state: $server, refresh: true) {
                guard !Task.isCancelled, server.path.utf8.elementsEqual(folder.utf8), listingScope(.remote) == scope else { return }
                server.showEntries(entries)
            }
        }
    }

    private func loadAncestors(_ side: ManagerSide, state: Binding<ManagerPaneState>) async {
        guard !Task.isCancelled else { return }
        prepareListings(side, state: state)
        let target = state.wrappedValue.path
        let generation = state.wrappedValue.generation
        var ancestors = Set<String>()
        var parent = ""
        for part in target.split(separator: "/") {
            ancestors.insert(parent)
            parent += (parent.isEmpty ? "" : "/") + part
        }
        let branches = state.wrappedValue.expanded.union(ancestors).sorted(by: { ($0.count, $0) < ($1.count, $1) })
        for folder in branches {
            guard !Task.isCancelled, state.wrappedValue.generation == generation else { return }
            let parent = folder.split(separator: "/").dropLast().joined(separator: "/")
            if !folder.isEmpty && state.wrappedValue.listings[parent]?.contains(where: { $0.directory && $0.path == folder }) != true { continue }
            do { _ = try await listing(folder, side: side, state: state) }
            catch { continue }
        }
        for folder in branches {
            guard state.wrappedValue.generation == generation, !Task.isCancelled else { return }
            await loadFolderHints(in: folder, side: side, state: state)
        }
    }

    private func toggleFolder(_ folder: String, side: ManagerSide, state: Binding<ManagerPaneState>) {
        if state.wrappedValue.expanded.remove(folder) != nil { return }
        state.wrappedValue.expanded.insert(folder)
        let generation = state.wrappedValue.generation
        Task {
            guard state.wrappedValue.generation == generation else { return }
            do {
                _ = try await listing(folder, side: side, state: state)
                await loadFolderHints(in: folder, side: side, state: state)
            }
            catch { /* The folder row shows the listing error. */ }
        }
    }

    private func loadFolderHints(in folder: String, side: ManagerSide, state: Binding<ManagerPaneState>) async {
        let value = state.wrappedValue
        let scope = listingScope(side)
        guard !Task.isCancelled, treeIsVisible(side), value.scope == scope, !value.loadingHints.contains(folder),
              let entries = value.listings[folder] else { return }
        if value.searchIndex?.scope == scope && value.searchIndex?.complete == true { return }
        let checked = value.checkedHints[folder] ?? []
        let paths = entries.compactMap { entry in
            entry.directory && value.listings[entry.path] == nil && !checked.contains(entry.path) ? entry.path : nil
        }
        guard !paths.isEmpty else { return }
        state.wrappedValue.loadingHints.insert(folder)
        defer {
            if state.wrappedValue.generation == value.generation { state.wrappedValue.loadingHints.remove(folder) }
        }

        for offset in stride(from: 0, to: paths.count, by: 32) {
            guard !Task.isCancelled, state.wrappedValue.generation == value.generation, listingScope(side) == scope else { return }
            let batch = Array(paths[offset..<min(offset + 32, paths.count)])
            do {
                let hints = try await model.folderHints(in: profile, side: side, snapshot: snapshot, localRoot: localRoot,
                                                       directory: folder, paths: batch)
                guard !Task.isCancelled, state.wrappedValue.generation == value.generation, listingScope(side) == scope else { return }
                state.wrappedValue.folderHints[folder, default: []].formUnion(hints)
                state.wrappedValue.checkedHints[folder, default: []].formUnion(batch)
            } catch {
                return
            }
        }
    }

    private func listing(_ folder: String, side: ManagerSide, state: Binding<ManagerPaneState>,
                         refresh: Bool = false) async throws -> [BrowserEntry] {
        if !refresh, let cached = state.wrappedValue.listings[folder] { return cached }
        if let pending = state.wrappedValue.requests[folder] { return try await pending.value }
        let generation = state.wrappedValue.generation
        let scope = state.wrappedValue.scope
        let request = ManagerFileAction(command: "list", side: side.rawValue, directory: folder, localRoot: localRoot)
        let awaiting = side == .remote ? model.uploadsAwaitingListing(for: profile, folder: folder) : []
        let currentSnapshot = snapshot
        let task = Task { () throws -> [BrowserEntry] in
            switch side {
            case .archive:
                guard let currentSnapshot else { throw CancellationError() }
                return try await model.browserEntries(in: profile, snapshot: currentSnapshot, directory: folder)
            case .local:
                return try await model.managerEntries(in: profile, action: request)
            case .remote:
                return try await withThrowingTaskGroup(of: [BrowserEntry].self) { group in
                    group.addTask { try await model.managerEntries(in: profile, action: request) }
                    group.addTask {
                        try await Task.sleep(for: .seconds(20))
                        throw AppError(localized("Der Server hat den Ordner nicht innerhalb von 20 Sekunden geliefert. Bitte erneut laden."))
                    }
                    defer { group.cancelAll() }
                    guard let entries = try await group.next() else { throw CancellationError() }
                    return entries
                }
            }
        }
        state.wrappedValue.requests[folder] = task
        state.wrappedValue.treeErrors[folder] = nil
        defer {
            if state.wrappedValue.generation == generation { state.wrappedValue.requests[folder] = nil }
        }
        do {
            let entries = try await task.value
            guard state.wrappedValue.generation == generation, listingScope(side) == scope else { throw CancellationError() }
            state.wrappedValue.listings[folder] = entries
            model.confirmServerUploadListing(awaiting)
            return entries
        } catch {
            if !(error is CancellationError), state.wrappedValue.generation == generation {
                state.wrappedValue.treeErrors[folder] = error.localizedDescription
            }
            throw error
        }
    }

    private func restoreEntry(_ entry: BrowserEntry) {
        guard let snapshot, !running, let destination = model.chooseFolder(title:localized("Ziel für {0}", entry.name)) else { return }
        model.launch("restoreEntry",profile:profile,snapshot:snapshot,restoreFolder:destination,directory:entry.path)
    }
}

private struct FileConflictView: View {
    let prompt: FileConflictPrompt
    let hasAdditional: Bool
    let resolve: (FileConflictPrompt.Choice, String, Bool) -> Void
    @State private var choice = FileConflictPrompt.Choice.skip
    @State private var name = ""
    @State private var applyToTransfer = false

    private var validName: Bool {
        !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && name != "." && name != ".." && !name.contains("/") && !name.contains("\\")
            && !name.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(localized(prompt.isTransfer ? "Zielname ist bereits vorhanden" : "Serverdatei wurde inzwischen geändert"))
                .font(.title2.bold())
            fileDetails(localized("Quelle"), path: prompt.sourcePath, file: prompt.files.source)
            fileDetails(localized("Ziel"), path: prompt.targetPath, file: prompt.files.target)
            Picker(localized("Aktion"), selection: $choice) {
                ForEach(prompt.choices, id: \.self) { action in
                    Text(action.title).tag(action)
                }
            }
            .labelsHidden()
            .pickerStyle(.radioGroup)
            if choice == .rename {
                TextField(localized("Neuer Dateiname"), text: $name)
            } else if hasAdditional {
                Toggle(localized("Auf weitere Konflikte dieses Transfers anwenden"), isOn: $applyToTransfer)
            }
            HStack {
                Spacer()
                Button(localized("Abbrechen"), role: .cancel) { resolve(.skip, "", true) }
                    .keyboardShortcut(.cancelAction)
                Button(localized("Fortfahren")) { resolve(choice, name, applyToTransfer) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(choice == .rename && !validName)
            }
        }
        .padding(24)
        .frame(width: 520)
        .onAppear {
            let filename = prompt.files.source.name as NSString
            let suffix = prompt.files.source.directory ? "" : filename.pathExtension
            let stem = suffix.isEmpty ? filename as String : filename.deletingPathExtension
            name = stem + " " + localized("(Kopie)") + (suffix.isEmpty ? "" : "." + suffix)
        }
    }

    private func fileDetails(_ title: String, path: String, file: TransferFile) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.headline)
            Text(path).font(.system(.body, design: .monospaced))
                .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            let size = file.directory ? localized("Ordner") : file.size.map { ByteCountFormatter.string(fromByteCount: $0, countStyle: .file) }
            let date = file.modified.map { AppLocalization.date(Date(timeIntervalSince1970: $0)) }
            Text([size, date].compactMap { $0 }.joined(separator: " · "))
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
    }
}

private struct FileTransferQueueView: View {
    @ObservedObject var model: BackupModel

    private var displayedTransfers: [QueuedFileTransfer] {
        let transfers = model.fileTransfers
        let active = transfers.filter { $0.state == .running }
        let waiting = transfers.filter { $0.state == .waiting }
        let finished = transfers.reversed().filter { $0.state != .running && $0.state != .waiting }
        return active + waiting + finished
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(localized("Transfer-Warteschlange")).font(.headline)
                Spacer()
                Toggle(localized("Automatisch starten"), isOn: Binding(
                    get: { !model.fileTransferQueuePaused },
                    set: { model.setFileTransferQueuePaused(!$0) }
                ))
                .toggleStyle(.switch)
                .controlSize(.small)
                .help(localized("Laufende Übertragungen werden fertiggestellt. Wartende Aufträge bleiben in der Liste."))
            }
            if model.fileTransfers.isEmpty {
                Text(localized("Keine Übertragungen")).foregroundStyle(.secondary)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(displayedTransfers) { transfer in
                            HStack(alignment: .top, spacing: 8) {
                                Image(systemName: transfer.action.transferDirection == .toMac ? "arrow.down" : "arrow.up")
                                    .foregroundStyle(.secondary).accessibilityHidden(true)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(transfer.name).fontWeight(.medium).lineLimit(1)
                                        .help(transfer.action.paths.prefix(5).joined(separator: "\n"))
                                    Text(transfer.destination)
                                        .lineLimit(1).truncationMode(.middle).help(transfer.destination)
                                        .foregroundStyle(.secondary)
                                    status(for: transfer)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                if case .failed = transfer.state {
                                    Button(localized("Erneut versuchen"), systemImage: "arrow.clockwise") {
                                        model.retryFileTransfer(transfer.id)
                                    }
                                    .help(localized("Erneut versuchen"))
                                }
                                if transfer.state != .running {
                                    Button(localized("Auftrag entfernen"), systemImage: "xmark") {
                                        model.removeFileTransfer(transfer.id)
                                    }
                                    .help(localized("Auftrag entfernen"))
                                }
                            }
                            .font(.callout)
                            .buttonStyle(.borderless)
                            .labelStyle(.iconOnly)
                            Divider()
                        }
                    }
                }
                .frame(maxHeight: 300)
            }
        }
        .padding(12)
        .frame(width: 350)
    }

    @ViewBuilder private func status(for transfer: QueuedFileTransfer) -> some View {
        switch transfer.state {
        case .waiting:
            Text(localized("Wartet")).foregroundStyle(.secondary)
        case .running:
            Text(localized("Übertragung läuft")).foregroundStyle(.secondary)
        case .awaitingDecision:
            Text(localized("Dateikonflikt")).foregroundStyle(.orange)
        case .completed(let message):
            Text(AppLocalization.message(message)).foregroundStyle(.secondary)
        case .failed(let message):
            Text(AppLocalization.message(message)).foregroundStyle(.red)
        }
    }
}

private struct FolderScopeView: View {
    @Binding var profile: Profile
    @ObservedObject var model: BackupModel
    @State private var children: [String: [BackupFolder]] = [:]
    @State private var failures: [String: String] = [:]
    @State private var expanded: Set<String> = []
    @State private var loading: Set<String> = []

    private struct Row: Identifiable {
        let folder: BackupFolder
        let depth: Int
        var id: String { folder.path }
    }

    private var excluded: [String] { profile.excludedFolders ?? [] }

    private func rows(in path: String, depth: Int = 0) -> [Row] {
        (children[path] ?? []).flatMap { folder in
            [Row(folder: folder, depth: depth)] + (expanded.contains(folder.path) ? rows(in: folder.path, depth: depth + 1) : [])
        }
    }

    var body: some View {
        GroupBox(localized("Ordner für die Sicherung")) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    if !excluded.isEmpty || !profile.excludes.isEmpty {
                        Text(localized("{0} Ordner abgewählt", excluded.count)).font(.callout.weight(.medium))
                    } else if (profile.excludedFiles ?? []).isEmpty {
                        Text(localized("Alles ausgewählt")).font(.callout.weight(.medium))
                    }
                    if let files = profile.excludedFiles, !files.isEmpty {
                        Text(localized("Ausgeschlossene Dateien · {0}", files.count)).font(.callout)
                    }
                    Spacer()
                    if !excluded.isEmpty || !profile.excludes.isEmpty || !(profile.excludedFiles ?? []).isEmpty {
                        Button(localized("Alles auswählen")) {
                            profile.excludedFolders = []
                            profile.excludedFiles = nil
                            profile.excludes = ""
                            model.estimates.removeValue(forKey: profile.id)
                        }
                    }
                    Button(children[""] == nil ? localized("Ordner laden") : localized("Neu laden")) { reload() }
                        .disabled(!loading.isEmpty)
                }
                if loading.contains("") {
                    ProgressView(localized("Ordner werden geladen …")).controlSize(.small)
                }
                if let failure = failures[""] {
                    Text(failure).foregroundStyle(.secondary).font(.callout)
                } else if children[""]?.isEmpty == true {
                    Text(localized("Dieser Pfad enthält keine Unterordner.")).foregroundStyle(.secondary).font(.callout)
                }
                LazyVStack(alignment: .leading, spacing: 2) {
                    ForEach(rows(in: "")) { item in
                        row(item)
                    }
                }
                DisclosureGroup(localized("Erweiterte Ausschlussmuster")) {
                    TextEditor(text: $profile.excludes)
                        .font(.system(.body, design: .monospaced))
                        .frame(minHeight: 75)
                        .accessibilityLabel(localized("Ausschlussmuster"))
                        .onChange(of: profile.excludes) { _, _ in model.estimates.removeValue(forKey: profile.id) }
                    Text(localized("Genau ein Pfad oder Muster pro Zeile. Beispiel: *.bak"))
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func row(_ item: Row) -> some View {
        let path = item.folder.path
        let hiddenByAncestor = excluded.contains { path.hasPrefix($0 + "/") }
        let isExcluded = excluded.contains(path)
        let mixed = excluded.contains { $0.hasPrefix(path + "/") }
        let opened = expanded.contains(path)
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 7) {
                Button {
                    if opened { expanded.remove(path) }
                    else {
                        expanded.insert(path)
                        if children[path] == nil { load(path) }
                    }
                } label: {
                    Image(systemName: opened ? "chevron.down" : "chevron.right").frame(width: 14)
                }
                .accessibilityLabel(opened ? localized("{0} einklappen", item.folder.name) : localized("{0} aufklappen", item.folder.name))
                Button {
                    var edited = excluded.filter { $0 != path && !$0.hasPrefix(path + "/") }
                    if !isExcluded && !mixed { edited.append(path) }
                    profile.excludedFolders = edited.sorted()
                    model.estimates.removeValue(forKey: profile.id)
                } label: {
                    Image(systemName: isExcluded || hiddenByAncestor ? "square" : (mixed ? "minus.square" : "checkmark.square.fill"))
                        .foregroundStyle(isExcluded || hiddenByAncestor ? Color.secondary : Color.accentColor)
                        .frame(width: 16)
                }
                .accessibilityLabel(item.folder.name)
                .accessibilityValue(isExcluded || hiddenByAncestor ? localized("Abgewählt") : (mixed ? localized("Teilweise ausgewählt") : localized("Ausgewählt")))
                .disabled(hiddenByAncestor)
                Label(item.folder.name, systemImage: opened ? "folder.fill" : "folder")
                    .lineLimit(1)
                    .foregroundStyle(hiddenByAncestor || isExcluded ? Color.secondary : Color.primary)
                Spacer()
            }
            .buttonStyle(.plain)
            .padding(.vertical, 3)
            if loading.contains(path) {
                ProgressView().controlSize(.small).padding(.leading, 35)
            } else if opened, let failure = failures[path] {
                Text(failure).font(.callout).foregroundStyle(.secondary).padding(.leading, 35)
            }
        }
        .padding(.leading, CGFloat(item.depth * 17))
    }

    private func reload() {
        children = [:]
        expanded = []
        failures = [:]
        load("")
    }

    private func load(_ path: String) {
        guard !loading.contains(path) else { return }
        loading.insert(path)
        failures.removeValue(forKey: path)
        let request = profile
        Task {
            defer { loading.remove(path) }
            do { children[path] = try await model.folders(in: request, directory: path) }
            catch { failures[path] = error.localizedDescription }
        }
    }
}

private struct ArchiveFormatControl: View {
    @Binding var encryption: Bool?

    var body: some View {
        if let encryption {
            Toggle(localized("Sicherung verschlüsseln"), isOn: Binding(get: { self.encryption == true }, set: { self.encryption = $0 }))
            Text(encryption ? localized("Neue Sicherungsstände werden mit dem Archivkennwort geschützt.")
                 : localized("Neue Sicherungsstände sind direkt im Finder lesbar. Das gilt auch für Datenbank und Konfigurationsdateien."))
                .font(.callout).foregroundStyle(.secondary)
        } else {
            Text(localized("Archivformat auswählen"))
            HStack {
                Button(localized("Ordnersicherung")) { encryption = false }
                Button(localized("Verschlüsseltes Archiv")) { encryption = true }
            }
        }
    }
}

private struct DestinationView: View {
    @ObservedObject var model: BackupModel
    let backupProfile: Profile?
    @Environment(\.dismiss) private var dismiss
    @State private var draftFolder: String
    @State private var draftEncryption: Bool?
    @State private var setupError: String?
    @State private var hasSavedPassword = false
    @State private var password = ""
    @State private var loginStatus = SMAppService.mainApp.status

    init(model: BackupModel, backupProfile: Profile?) {
        self.model = model
        self.backupProfile = backupProfile
        _draftFolder = State(initialValue: backupProfile.map { model.destination(for: $0) } ?? "")
        _draftEncryption = State(initialValue: backupProfile?.encryptArchive)
    }

    var body: some View {
        let folder = backupProfile == nil ? model.settings.destination : draftFolder
        VStack(alignment: .leading, spacing: 15) {
            Label(backupProfile.map { localized("Sicherungsziel für {0}", $0.name) } ?? localized("Sicherungsziel"),
                  systemImage: "externaldrive.badge.timemachine").font(.title2.weight(.semibold))
            Text(localized("Wähle einen Ordner auf diesem Mac, einer externen SSD oder einem eingebundenen NAS."))
                .foregroundStyle(.secondary)
            HStack {
                Text(folder.isEmpty ? localized("Kein Ordner ausgewählt") : folder)
                    .lineLimit(1).truncationMode(.middle).frame(maxWidth: .infinity, alignment: .leading)
                Button(localized("Auswählen …"), action: selectFolder)
                    .disabled(backupProfile == nil && model.hasActiveJobs)
            }
            if backupProfile != nil {
                Divider()
                ArchiveFormatControl(encryption: $draftEncryption)
            }
            if backupProfile == nil || draftEncryption == true {
                Divider()
                Text(localized("Archivkennwort")).font(.headline)
                if backupProfile != nil && hasSavedPassword {
                    Text(localized("Im macOS-Schlüsselbund gespeichert.")).foregroundStyle(.secondary)
                } else {
                    HStack {
                        SecureField(localized("Archivkennwort"), text: $password).textFieldStyle(.roundedBorder)
                        if backupProfile == nil {
                            Button(localized("Speichern")) { model.saveCredential(password, key: Credential.archiveKey); password = "" }
                                .disabled(password.isEmpty)
                        }
                    }
                    Text(localized("Das Kennwort wird für verschlüsselte Archive benötigt."))
                        .font(.callout).foregroundStyle(.secondary)
                }
                if backupProfile == nil, let message = model.message {
                    Text(AppLocalization.message(message)).foregroundStyle(.secondary)
                }
            }
            if backupProfile == nil {
                Divider()
                Toggle(localized("App bei der Anmeldung öffnen"), isOn: Binding(get: { loginStatus == .enabled || loginStatus == .requiresApproval }, set: { enabled in
                    do {
                        if enabled { try SMAppService.mainApp.register() }
                        else { try SMAppService.mainApp.unregister() }
                        loginStatus = SMAppService.mainApp.status
                    } catch { model.error = error.localizedDescription }
                }))
                if loginStatus == .requiresApproval {
                    Text(localized("Anmeldeobjekt in den macOS-Systemeinstellungen bestätigen.")).font(.callout).foregroundStyle(.secondary)
                }
            }
            if let setupError { Text(AppLocalization.message(setupError)).font(.callout).foregroundStyle(.red) }
            HStack {
                Spacer()
                if backupProfile == nil {
                    Button(localized("Fertig")) { dismiss() }.keyboardShortcut(.defaultAction)
                } else {
                    Button(localized("Abbrechen"), role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                    Button(localized("Jetzt sichern"), action: confirmBackup)
                        .keyboardShortcut(.defaultAction)
                        .disabled(draftFolder.isEmpty || draftEncryption == nil)
                }
            }
        }
        .padding(24)
        .frame(width: 500)
        .task(id: draftEncryption) {
            if backupProfile != nil, draftEncryption == true {
                hasSavedPassword = Credential.hasEntry(Credential.archiveKey)
            }
        }
    }

    private func selectFolder() {
        if backupProfile == nil {
            model.changeDestination()
        } else if let folder = model.chooseFolder(title: localized("Sicherungsziel auswählen")) {
            draftFolder = folder
            setupError = nil
        }
    }

    private func confirmBackup() {
        guard let backupProfile, let draftEncryption else { return }
        do {
            try model.startBackupAfterSetup(backupProfile.id, folder: draftFolder, encrypted: draftEncryption, password: password)
            dismiss()
        } catch { setupError = error.localizedDescription }
    }
}
