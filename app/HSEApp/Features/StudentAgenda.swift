import SwiftUI

/// Единый снимок расписания и задач текущего профиля для обеих вкладок.
@MainActor
final class StudentAgenda: ObservableObject {
    @Published private(set) var overview: StudentOverview?
    @Published private(set) var error: String?
    @Published private(set) var saving = false
    private let api = AssistantAPI()
    private var readVersion = 0
    private var refreshAfterSave = false

    /// Загружает все записи. Ответ на более раннее чтение не может затереть изменения.
    func refresh() async {
        guard !saving else {
            refreshAfterSave = true
            return
        }
        readVersion += 1
        let version = readVersion
        do {
            let result = try await api.student()
            guard version == readVersion, !Task.isCancelled else { return }
            apply(result)
        } catch {
            guard version == readVersion, !Task.isCancelled else { return }
            self.error = error.localizedDescription
        }
    }

    /// Отправляет изменение на сервер и возвращает результат для формы добавления.
    /// При одновременной записи из чата повторно запрашивает полный список.
    @discardableResult
    func save(_ operation: StudentOperation) async -> Bool {
        guard !saving else { return false }
        saving = true
        readVersion += 1
        error = nil
        let success: Bool
        do {
            apply(try await api.student(operation))
            success = true
        } catch {
            self.error = error.localizedDescription
            success = false
        }
        saving = false
        if refreshAfterSave {
            refreshAfterSave = false
            await refresh()
        }
        return success
    }

    /// При сбое календаря сохраняет ранее полученные занятия и обновляет задачи.
    private func apply(_ result: StudentOverview) {
        if result.scheduleError != nil, let previous = overview {
            overview = StudentOverview(lessons: previous.lessons, deadlines: result.deadlines,
                                       demo: previous.demo, scheduleError: result.scheduleError)
        } else {
            overview = result
        }
        error = nil
    }
}

/// Состояние загрузки и повторная попытка без скрытия уже доступных данных.
struct AgendaStatus: View {
    @ObservedObject var agenda: StudentAgenda
    var schedule = false

    /// Показывает ошибку календаря только на вкладке расписания.
    var body: some View {
        if let message = agenda.error ?? (schedule ? agenda.overview?.scheduleError : nil) {
            VStack(spacing: 10) {
                Text(message).font(.footnote).foregroundStyle(HSETheme.secondary)
                Button("Обновить") { Task { await agenda.refresh() } }.font(.subheadline.bold())
            }
            .padding(16)
            .frame(maxWidth: .infinity)
            .hseCard(cornerRadius: 18)
        } else if agenda.overview == nil || agenda.saving {
            ProgressView()
        }
    }
}

/// Время московского кампуса независимо от часового пояса устройства.
enum StudentClock {
    static let zone = TimeZone(identifier: "Europe/Moscow")!
    static let calendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar
    }()

    private static let format = Date.FormatStyle(
        locale: Locale(identifier: "ru_RU"), calendar: calendar, timeZone: zone
    )
    static let day = format.weekday(.wide).day().month(.wide)
    static let time = format.hour().minute()
    static let timestamp = format.day().month(.abbreviated).year().hour().minute()
}
