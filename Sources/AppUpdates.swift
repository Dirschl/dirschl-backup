#if DIRSCHL_BACKUP_UPDATER
import Combine
import Foundation
import Sparkle

@MainActor
final class AppUpdates: NSObject, ObservableObject, SPUUpdaterDelegate {
    @Published private(set) var canCheck = false
    private weak var model: BackupModel?
    private var observation: NSKeyValueObservation?
    private var deferredInstall: (() -> Void)?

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
    }

    func check() {
        guard model?.hasActiveJobs == false, canCheck else { return }
        controller.checkForUpdates(nil)
    }

    func activityChanged(_ busy: Bool) {
        guard !busy, let install = deferredInstall else { return }
        deferredInstall = nil
        install()
    }

    func updater(_ updater: SPUUpdater, mayPerform updateCheck: SPUUpdateCheck) throws {
        if model?.hasActiveJobs == true {
            throw AppError(localized("Warte, bis die laufenden Vorgänge beendet sind."))
        }
    }

    func updater(_ updater: SPUUpdater, shouldPostponeRelaunchForUpdate item: SUAppcastItem,
                 untilInvokingBlock installHandler: @escaping () -> Void) -> Bool {
        guard model?.hasActiveJobs == true else { return false }
        deferredInstall = installHandler
        return true
    }
}
#endif
