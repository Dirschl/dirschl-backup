#if DIRSCHL_BACKUP_UPDATER
import Combine
import Foundation
import Sparkle
import SwiftUI

@MainActor
final class AppUpdates: NSObject, ObservableObject, SPUUpdaterDelegate {
    @Published private(set) var canCheck = false
    private weak var model: BackupModel?
    private var observation: NSKeyValueObservation?
    private var deferredInstall: AnyCancellable?

    private lazy var controller = SPUStandardUpdaterController(
        startingUpdater: false, updaterDelegate: self, userDriverDelegate: nil
    )

    func start(for model: BackupModel) {
        guard self.model == nil else { return }
        self.model = model
        observation = controller.updater.observe(\.canCheckForUpdates, options: [.initial, .new]) { [weak self] _, update in
            let canCheck = update.newValue ?? false
            Task { @MainActor in self?.canCheck = canCheck }
        }
        controller.startUpdater()
        if controller.updater.automaticallyChecksForUpdates {
            controller.updater.checkForUpdatesInBackground()
        }
    }

    func check() {
        guard canCheck else { return }
        controller.checkForUpdates(nil)
    }

    func updater(_ updater: SPUUpdater, shouldPostponeRelaunchForUpdate item: SUAppcastItem,
                 untilInvokingBlock installHandler: @escaping () -> Void) -> Bool {
        guard let model, model.hasActiveJobs else { return false }
        deferredInstall = model.objectWillChange.receive(on: DispatchQueue.main).sink { [weak self, weak model] in
            guard let self, model?.hasActiveJobs == false else { return }
            self.deferredInstall = nil
            installHandler()
        }
        return true
    }
}

struct AppUpdateCommands: Commands {
    @ObservedObject var updates: AppUpdates

    var body: some Commands {
        CommandGroup(after: .appInfo) {
            Button(localized("Nach Updates suchen …"), action: updates.check)
                .disabled(!updates.canCheck)
        }
    }
}
#endif
