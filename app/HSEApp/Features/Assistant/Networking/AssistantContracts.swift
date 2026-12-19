import Foundation

/// Один ответ может объединять документы, расписание, задачи и несколько разных заявок.
struct AssistantReply: Decodable {
    let status: String
    let text: String
    let sources: [Source]
    let draft: Draft?
    let number: String?
    let route: String?
    let drafts: [Draft]?
    let tools: [String]?
    let lessons: [StudentLesson]?
    let deadlines: [StudentDeadline]?
    let demo: Bool?

    /// Использует массив карточек или старое поле draft, не дублируя последнюю карточку.
    var cards: [Draft] {
        if let drafts, !drafts.isEmpty { return drafts }
        return draft.map { [$0] } ?? []
    }

    /// Публичная ссылка на использованный раздел документа ВШЭ.
    struct Source: Decodable {
        let title: String
        let clause: String
        let version: String
        let url: String?

        /// Разрешает открыть только HTTPS-ссылку на hse.ru или его поддомен без учётных данных.
        var link: URL? {
            guard let url, let link = URL(string: url), link.scheme == "https",
                  link.user == nil, link.port == nil || link.port == 443,
                  let host = link.host?.lowercased(), host == "hse.ru" || host.hasSuffix(".hse.ru")
            else { return nil }
            return link
        }
    }

    /// Версия заявки с полями для проверки и токеном подтверждения для этой версии.
    struct Draft: Decodable {
        let route: String
        let draftId: UUID
        let revision: Int
        let confirmation: String?
        let fields: [String: String]
    }
}

/// Один ход диалога с вопросом или действием над черновиком.
struct AssistantRequest: Encodable {
    let sessionId: UUID
    let requestId: UUID?
    let question: String?
    let button: Action?

    /// Событие кнопки, привязанное к идентификатору и версии показанной заявки.
    struct Action: Encodable {
        /// Допустимые операции над карточкой, передаваемые в JSON.
        enum Kind: String, Encodable { case confirm, cancel }
        let action: Kind
        let draftId: UUID
        let revision: Int
        let confirmation: String?

        /// Копирует версию показанного черновика и добавляет подтверждение только для отправки.
        init(_ action: Kind, draft: AssistantReply.Draft) {
            self.action = action
            draftId = draft.draftId
            revision = draft.revision
            confirmation = action == .confirm ? draft.confirmation : nil
        }
    }

    /// Формирует текстовый запрос в указанной сессии без события кнопки.
    init(session: UUID, question: String) {
        sessionId = session
        requestId = UUID()
        self.question = question
        button = nil
    }

    /// Привязывает нажатие к сессии, в которой пользователь видел карточку.
    init(session: UUID, action: Action) {
        sessionId = session
        requestId = nil
        question = nil
        button = action
    }
}

/// Занятие из общего для приложения и Ворона календаря.
struct StudentLesson: Decodable {
    let title: String
    let kind: String
    let start: Date
    let end: Date
    let room: String
    let teacher: String
    let url: String?

    /// Ссылки на занятие открываются только по нажатию и только по HTTPS.
    var meeting: URL? {
        guard let url, let link = URL(string: url), link.scheme?.lowercased() == "https",
              link.user == nil, link.password == nil, link.host?.isEmpty == false,
              link.port == nil || link.port == 443 else { return nil }
        return link
    }
}

/// Серверная задача с постоянным идентификатором для отметки о выполнении.
struct StudentDeadline: Decodable, Identifiable {
    let id: UUID
    let title: String
    let due: Date
    let completed: Bool
}

/// Полное состояние двух вкладок. Ответ чата может содержать лишь часть записей.
struct StudentOverview: Decodable {
    let lessons: [StudentLesson]
    let deadlines: [StudentDeadline]
    let demo: Bool
    let scheduleError: String?
}

/// Владелец данных определяется сервером по текущему профилю.
enum StudentOperation: Encodable {
    case overview
    case setCompleted(id: UUID, completed: Bool)
    case addDeadline(title: String, due: Date)

    private enum Key: String, CodingKey { case action, id, completed, title, due }

    /// Передаёт только поля выбранной операции.
    func encode(to encoder: Encoder) throws {
        var fields = encoder.container(keyedBy: Key.self)
        switch self {
        case .overview:
            try fields.encode("overview", forKey: .action)
        case .setCompleted(let id, let completed):
            try fields.encode("set_completed", forKey: .action)
            try fields.encode(id, forKey: .id)
            try fields.encode(completed, forKey: .completed)
        case .addDeadline(let title, let due):
            try fields.encode("add_deadline", forKey: .action)
            try fields.encode(title, forKey: .title)
            try fields.encode(due, forKey: .due)
        }
    }
}
