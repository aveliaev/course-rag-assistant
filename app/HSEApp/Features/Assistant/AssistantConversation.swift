import Foundation
import Combine

/// Элемент ленты со стабильным идентификатором для прокрутки и действий.
struct ChatMessage: Identifiable {
    let id = UUID()
    let text: String
    var isMine = false
    var reply: AssistantReply?
    var draft: AssistantReply.Draft?
}

/// Состояние текущего диалога и последовательная отправка запросов из интерфейса.
@MainActor
final class AssistantConversation: ObservableObject {
    @Published private(set) var messages: [ChatMessage] = []
    @Published private(set) var sending = false
    @Published private(set) var error: String?
    @Published private var activeCards: [String: ChatMessage] = [:]
    @Published private(set) var deadlineUpdate: UUID?
    @Published var text = ""

    private let api = AssistantAPI()
    private var session = UUID()
    private var lastActivity = Date()
    private var failedRequest: AssistantRequest?
    /// Определяет, прошло ли 30 минут с последнего ответа сервера.
    private var expired: Bool { Date().timeIntervalSince(lastActivity) >= 30 * 60 }

    /// Подсказки остаются у незавершённых заявок, даже когда в ответе было несколько карточек.
    var pendingDrafts: [AssistantReply.Draft] {
        activeCards.values.compactMap(\.draft)
            .filter { $0.confirmation == nil }
            .sorted { $0.route < $1.route }
    }

    /// Повторный показ карточки отключает старые кнопки даже при неизменной ревизии.
    func isActive(_ message: ChatMessage) -> Bool {
        guard let draft = message.draft, let active = activeCards[draft.route] else { return false }
        return active.id == message.id && active.draft?.draftId == draft.draftId
            && active.draft?.revision == draft.revision
    }

    /// Создаёт новую сессию и очищает ленту, если нет незавершённого запроса.
    func reset() {
        guard !sending else { return }
        session = UUID()
        lastActivity = Date()
        messages = []
        activeCards.removeAll()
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
        guard !sending, isActive(message), let draft = message.draft else { return }
        guard !expired else { expireCard(); return }
        if kind == .confirm && draft.confirmation == nil { return }
        submit(.init(session: session, action: .init(kind, draft: draft)))
    }

    /// Повторяет последний неудачный запрос без дублирования сообщения в ленте.
    /// Сохраняет requestId для защиты дедлайна от повторного создания.
    func retry() {
        guard !sending, let request = failedRequest else { return }
        guard !expired else { expireCard(); return }
        submit(request)
    }

    /// Блокирует устаревшие кнопки и предлагает заново запросить черновик.
    private func expireCard() {
        activeCards.removeAll()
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
                append(reply, for: request)
            } catch {
                failedRequest = request
                self.error = error.localizedDescription
            }
        }
    }

    /// Публикует общее резюме один раз и заменяет только карточки затронутых заявок.
    private func append(_ reply: AssistantReply, for request: AssistantRequest) {
        if let action = request.button {
            activeCards = activeCards.filter { _, card in
                card.draft?.draftId != action.draftId || card.draft?.revision != action.revision
            }
        } else if let route = reply.route, ["cancelled", "submitted"].contains(reply.status) {
            activeCards[route] = nil
        }

        let cards = reply.cards
        if cards.isEmpty {
            messages.append(ChatMessage(text: reply.text, reply: reply))
        } else {
            for (index, card) in cards.enumerated() {
                let message = ChatMessage(text: index == 0 ? reply.text : "",
                                          reply: index == 0 ? reply : nil, draft: card)
                activeCards[card.route] = message
                messages.append(message)
            }
        }
        if reply.tools?.contains("create_deadline") == true {
            deadlineUpdate = request.requestId
        }
    }

    /// Указывает, сохранился ли запрос для повторной отправки.
    var canRetry: Bool { failedRequest != nil }
}
