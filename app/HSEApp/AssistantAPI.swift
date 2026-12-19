import Foundation

struct AssistantReply: Decodable {
    let status: String
    let text: String
    let sources: [Source]
    let draft: Draft?
    let number: String?

    struct Source: Decodable {
        let title: String
        let clause: String
        let version: String
        let url: String?

        var link: URL? {
            guard let url, let link = URL(string: url), link.scheme == "https",
                  link.user == nil, link.port == nil || link.port == 443,
                  let host = link.host?.lowercased(), host == "hse.ru" || host.hasSuffix(".hse.ru")
            else { return nil }
            return link
        }
    }

    struct Draft: Decodable {
        let route: String
        let draftId: UUID
        let revision: Int
        let confirmation: String?
        let fields: [String: String]
    }
}

struct AssistantRequest: Encodable {
    let sessionId: UUID
    let question: String?
    let button: Action?

    struct Action: Encodable {
        enum Kind: String, Encodable { case confirm, cancel }
        let action: Kind
        let draftId: UUID
        let revision: Int
        let confirmation: String?

        init(_ action: Kind, draft: AssistantReply.Draft) {
            self.action = action
            draftId = draft.draftId
            revision = draft.revision
            confirmation = action == .confirm ? draft.confirmation : nil
        }
    }

    init(session: UUID, question: String) {
        sessionId = session
        self.question = question
        button = nil
    }

    init(session: UUID, action: Action) {
        sessionId = session
        question = nil
        button = action
    }
}

enum AssistantError: LocalizedError {
    case token, unauthorized, invalidRequest, unavailable, invalidReply

    var errorDescription: String? {
        switch self {
        case .token: "Для подключения к Ворону задай KT3_MOBILE_TOKEN при запуске приложения."
        case .unauthorized: "Не удалось подключиться. Проверь, что у приложения и сервера одинаковый токен."
        case .invalidRequest: "Проверь сообщение. Максимальная длина — 2000 символов."
        case .unavailable: "Не удалось получить ответ. Проверь, запущен ли сервер Ворона на Mac."
        case .invalidReply: "Не получилось прочитать ответ сервера."
        }
    }
}

private final class BlockRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct AssistantAPI {
    // Loopback on the iOS Simulator reaches the Mac running mobile_api.
    private let endpoint = URL(string: "http://127.0.0.1:18084/api/chat")!
    private let session = URLSession(configuration: .ephemeral)

    func send(_ turn: AssistantRequest) async throws -> AssistantReply {
        guard let token = ProcessInfo.processInfo.environment["KT3_MOBILE_TOKEN"],
              !token.isEmpty else { throw AssistantError.token }
        var request = URLRequest(url: endpoint, timeoutInterval: 25)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        request.httpBody = try encoder.encode(turn)

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request, delegate: BlockRedirects())
        } catch {
            throw AssistantError.unavailable
        }
        switch (response as? HTTPURLResponse)?.statusCode {
        case 200: break
        case 401: throw AssistantError.unauthorized
        case 422: throw AssistantError.invalidRequest
        default: throw AssistantError.unavailable
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let reply = try? decoder.decode(AssistantReply.self, from: data) else {
            throw AssistantError.invalidReply
        }
        return reply
    }
}
