import SwiftUI

private enum BackupHelpTopic: String, CaseIterable, Identifiable {
    case start, destination, connection, database, scope, check, backup, batch, files, restore, schedule
    case groups, compare, trash, security, keys, transfer

    var id: String { rawValue }
    var target: BackupHelpTarget { BackupHelpTarget(rawValue: rawValue) ?? .profiles }

    var title: String {
        switch self {
        case .start: localized("Erste Schritte")
        case .destination: localized("Sicherungsziel")
        case .connection: localized("Dateizugang")
        case .database: localized("Datenbank")
        case .scope: localized("Sicherungsumfang")
        case .check: localized("Verbindung prüfen")
        case .backup: localized("Jetzt sichern")
        case .batch: localized("Alle sichern")
        case .files: localized("Dateien und Ordner")
        case .restore: localized("Wiederherstellung")
        case .schedule: localized("Automatische Sicherung")
        case .groups: localized("Profilgruppen und Übersicht")
        case .compare: localized("Dateien vergleichen und übertragen")
        case .trash: localized("Serverpapierkorb")
        case .security: localized("Sicherheit")
        case .keys: localized("Notizen und Keys")
        case .transfer: localized("Datenübertragung")
        }
    }

    var icon: String {
        switch self {
        case .start: "globe"
        case .destination: "externaldrive"
        case .connection: "network"
        case .database: "cylinder"
        case .scope: "list.bullet.indent"
        case .check: "checkmark.shield"
        case .backup: "arrow.down.to.line"
        case .batch: "square.stack"
        case .files: "folder"
        case .restore: "clock.arrow.circlepath"
        case .schedule: "calendar"
        case .groups: "rectangle.split.1x2"
        case .compare: "arrow.left.arrow.right"
        case .trash: "trash"
        case .security: "shield.lefthalf.filled"
        case .keys: "key.horizontal"
        case .transfer: "square.and.arrow.up.on.square"
        }
    }

    var position: String {
        switch self {
        case .start: localized("Seitenleiste → Profile")
        case .destination: localized("Seitenleiste → Ziel")
        case .connection: localized("Profil → Dateizugang")
        case .database: localized("Profil → Datenbank")
        case .scope: localized("Profil → Sicherungsumfang")
        case .check: localized("Profil")
        case .backup: localized("Profilkopf → Jetzt sichern")
        case .batch: localized("Seitenleiste → Alle sichern")
        case .files: localized("Profilkopf → Dateien")
        case .restore: localized("Profil → Wiederherstellen")
        case .schedule: localized("Profil → Sicherungsumfang")
        case .groups: localized("Seitenleiste → Profile")
        case .compare: localized("Profilkopf → Dateien")
        case .trash: localized("Profil → Papierkorb")
        case .security: localized("Profil → Sicherheit")
        case .keys: localized("Seitenleiste → Keys")
        case .transfer: localized("Einstellungen → Datenübertragung")
        }
    }
}

private struct BackupHelpArticle: Decodable {
    let introduction: String
    let steps: [String]
    let note: String
    let symbols: [String: String]?
}

struct BackupHelpView: View {
    let showTarget: (BackupHelpTarget) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var topic: BackupHelpTopic?
    @State private var search = ""

    init(initialTarget: BackupHelpTarget, showTarget: @escaping (BackupHelpTarget) -> Void) {
        self.showTarget = showTarget
        _topic = State(initialValue: BackupHelpTopic(rawValue: initialTarget.rawValue) ?? .start)
    }

    private let articles: [String: BackupHelpArticle] = {
        for language in [AppLocalization.language, .en, .de] {
            if let url = AppLocalization.resource("Help.json", for: language), let data = try? Data(contentsOf: url),
               let articles = try? JSONDecoder().decode([String: BackupHelpArticle].self, from: data) {
                return articles
            }
        }
        return [:]
    }()

    private var visibleTopics: [BackupHelpTopic] {
        let query = search.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return BackupHelpTopic.allCases }
        return BackupHelpTopic.allCases.filter { topic in
            let article = articles[topic.rawValue]
            let symbols = SnapshotAction.allCases.flatMap { action in
                article?.symbols?[action.rawValue].map { [action.title, $0] } ?? []
            }
            let text = [topic.title, topic.position, article?.introduction ?? "", article?.note ?? ""] + (article?.steps ?? []) + symbols
            return text.contains { $0.range(of: query, options: [.caseInsensitive, .diacriticInsensitive], locale: AppLocalization.locale) != nil }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Label(localized("DIRSCHL Backup Hilfe"), systemImage: "questionmark.circle")
                    .font(.title2.weight(.semibold))
                Spacer()
                Button(localized("Fertig")) { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(18)
            Divider()
            HStack(spacing: 0) {
                VStack(spacing: 8) {
                    TextField(localized("Hilfe durchsuchen"), text: $search)
                        .textFieldStyle(.roundedBorder)
                        .padding(.horizontal, 12)
                    List(visibleTopics, selection: $topic) { item in
                        Label(item.title, systemImage: item.icon).tag(item)
                    }
                    .listStyle(.sidebar)
                }
                .padding(.top, 12)
                .frame(width: 235)
                Divider()
                if let topic, visibleTopics.contains(topic), let article = articles[topic.rawValue] {
                    ScrollView {
                        articleView(topic, article: article)
                            .frame(maxWidth: 650, alignment: .leading)
                            .padding(24)
                            .frame(maxWidth: .infinity, alignment: .topLeading)
                    }
                    .id(topic)
                } else {
                    ContentUnavailableView(localized("Kein Hilfethema gefunden"), systemImage: "magnifyingglass")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .frame(minWidth: 790, idealWidth: 870, minHeight: 575, idealHeight: 650)
        .onChange(of: search) { _, _ in
            if topic.map({ !visibleTopics.contains($0) }) != false { topic = visibleTopics.first }
        }
    }

    private func articleView(_ topic: BackupHelpTopic, article: BackupHelpArticle) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(topic.title).font(.largeTitle.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            helpText(article.introduction)
            HStack(alignment: .center, spacing: 12) {
                Label(topic.position, systemImage: "location.viewfinder")
                    .font(.callout.weight(.medium))
                Spacer(minLength: 0)
                Button(localized("In der App zeigen")) {
                    dismiss()
                    showTarget(topic.target)
                }
                .buttonStyle(.bordered)
                .fixedSize()
            }
            .padding(12)
            .background(Color.accentColor.opacity(0.10), in: RoundedRectangle(cornerRadius: 9))
            ForEach(Array(article.steps.enumerated()), id: \.offset) { index, step in
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text("\(index + 1)").font(.callout.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.accentColor)
                        .frame(minWidth: 20, alignment: .leading)
                    helpText(step)
                }
            }
            if let symbols = article.symbols {
                Divider()
                ForEach(SnapshotAction.allCases) { action in
                    if let description = symbols[action.rawValue] {
                        HStack(alignment: .top, spacing: 12) {
                            Image(systemName: action.symbol)
                                .symbolRenderingMode(.monochrome)
                                .frame(width: 20)
                                .accessibilityHidden(true)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(action.title).font(.callout.weight(.semibold))
                                helpText(description)
                            }
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
            if !article.note.isEmpty {
                Divider()
                helpText(article.note).foregroundStyle(.secondary)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func helpText(_ markdown: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return Text((try? AttributedString(markdown: markdown, options: options)) ?? AttributedString(markdown))
    }
}

extension View {
    func guideHighlight(_ target: BackupHelpTarget, active: BackupHelpTarget?) -> some View {
        overlay {
            if active == target {
                RoundedRectangle(cornerRadius: 8).strokeBorder(Color.accentColor, lineWidth: 3)
                    .padding(-4)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
    }
}
