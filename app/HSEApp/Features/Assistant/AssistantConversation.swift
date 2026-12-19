import Foundation
import Combine

/// Элемент ленты со стабильным идентификатором для прокрутки и действий.
struct ChatMessage: Identifiable {
    let id = UUID()
    let text: String
    var isMine = false
    var reply: AssistantReply?
}

/// Состояние текущего диалога и последовательная отправка запросов из интерфейса.
@MainActor
final class AssistantConversation: ObservableObject {
    @Published private(set) var messages: [ChatMessage] = []
    @Published private(set) var sending = false
    @Published private(set) var error: String?
    @Published private(set) var activeCard: UUID?
    @Published var text = ""

    private let api = AssistantAPI()
    private var session = UUID()
    private var lastActivity = Date()
    private var failedRequest: AssistantRequest?
    /// Определяет, прошло ли 30 минут с последнего ответа сервера.
    private var expired: Bool { Date().timeIntervalSince(lastActivity) >= 30 * 60 }

    /// Возвращает только черновик, на который сейчас можно ответить.
    var draft: AssistantReply.Draft? {
        guard let activeCard else { return nil }
        return messages.last(where: { $0.id == activeCard })?.reply?.draft
    }

    /// Создаёт новую сессию и очищает ленту, если нет незавершённого запроса.
    func reset() {
        guard !sending else { return }
        session = UUID()
        lastActivity = Date()
        messages = []
        activeCard = nil
        failedRequest = nil
        error = nil
        text = ""
    }

    /// Добавляет непустой вопрос в ленту и начинает новую сессию после долгой паузы.
    func ask(_ input: String) {
        let question = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !sending, !question.isEmpty else { return }
        if expired { reset() }
        messages.append(ChatMessage(text: question, isMine: true))
        submit(.init(session: session, question: question))
    }

    /// Проверяет, что кнопка принадлежит активной карточке и сессия ещё действует.
    /// - Parameter message: Сообщение, на котором нажали кнопку.
    func act(_ kind: AssistantRequest.Action.Kind, on message: ChatMessage) {
        guard !sending, activeCard == message.id, let draft else { return }
        guard !expired else { expireCard(); return }
        if kind == .confirm && draft.confirmation == nil { return }
        submit(.init(session: session, action: .init(kind, draft: draft)))
    }

    /// Повторяет последний неудачный запрос без дублирования сообщения в ленте.
    /// После истечения сессии повторно отправить можно только текст вопроса.
    func retry() {
        guard !sending, let request = failedRequest else { return }
        if expired {
            if let question = request.question { ask(question) } else { expireCard() }
        } else {
            submit(request)
        }
    }

    /// Блокирует устаревшие кнопки и предлагает заново запросить черновик.
    private func expireCard() {
        activeCard = nil
        failedRequest = nil
        error = "Сессия истекла. Запроси новую карточку."
    }

    /// Выполняет один запрос за раз и сохраняет исходное действие для ручного повтора при сбое.
    private func submit(_ request: AssistantRequest) {
        sending = true
        failedRequest = nil
        error = nil
        Task {
            defer { sending = false }
            do {
                let reply = try await api.send(request)
                lastActivity = Date()
                if reply.status == "temporary_error" {
                    failedRequest = request
                    error = reply.text
                    return
                }
                let message = ChatMessage(text: reply.text, reply: reply)
                activeCard = reply.draft == nil ? nil : message.id
                messages.append(message)
            } catch {
                failedRequest = request
                self.error = error.localizedDescription
            }
        }
    }

    /// Указывает, сохранился ли запрос для повторной отправки.
    var canRetry: Bool { failedRequest != nil }
}
