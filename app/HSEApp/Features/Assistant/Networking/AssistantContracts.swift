import Foundation

/// Ответ сервера с проверенными источниками и необязательной карточкой заявки.
struct AssistantReply: Decodable {
    let status: String
    let text: String
    let sources: [Source]
    let draft: Draft?
    let number: String?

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
        self.question = question
        button = nil
    }

    /// Привязывает нажатие к сессии, в которой пользователь видел карточку.
    init(session: UUID, action: Action) {
        sessionId = session
        question = nil
        button = action
    }
}
