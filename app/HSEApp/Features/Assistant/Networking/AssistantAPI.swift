import Foundation

/// Ошибки подключения, авторизации и разбора ответа, видимые пользователю.
enum AssistantError: LocalizedError {
    case token, unauthorized, invalidRequest, invalidDeadline, unavailable, invalidReply

    /// Показывает причину ошибки без вывода ключей и содержимого ответа.
    var errorDescription: String? {
        switch self {
        case .token: "Для подключения к Ворону задай KT3_MOBILE_TOKEN при запуске приложения."
        case .unauthorized: "Не удалось подключиться. Проверь, что у приложения и сервера одинаковый токен."
        case .invalidRequest: "Проверь сообщение. Максимальная длина — 2000 символов."
        case .invalidDeadline: "Проверь название и срок задачи. Выбери дату в будущем."
        case .unavailable: "Не удалось получить ответ. Проверь, запущен ли сервер Ворона на Mac."
        case .invalidReply: "Не получилось прочитать ответ сервера."
        }
    }
}

/// Защищает токен локального API от передачи при перенаправлении.
private final class BlockRedirects: NSObject, URLSessionTaskDelegate {
    /// Отклоняет переход даже при перенаправлении с локального адреса.
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

/// Клиент локального API Ворона для симулятора iPhone.
struct AssistantAPI {
    // Loopback on the iOS Simulator reaches the Mac running mobile_api.
    private let endpoint = URL(string: "http://127.0.0.1:18084/api")!
    private let session = URLSession(configuration: .ephemeral)

    /// Передаёт один ход на локальный сервер и преобразует JSON в типизированный ответ.
    /// - Throws: `AssistantError`, если нет токена, сервер недоступен или ответ не соответствует контракту.
    func send(_ turn: AssistantRequest) async throws -> AssistantReply {
        try await post("chat", body: turn)
    }

    /// Получает расписание и дедлайны после чтения или изменения задачи в текущем профиле.
    func student(_ operation: StudentOperation = .overview) async throws -> StudentOverview {
        try await post("student", body: operation)
    }

    /// Выполняет авторизованный запрос без перенаправлений и читает даты с часовым поясом.
    private func post<Body: Encodable, Reply: Decodable>(_ path: String, body: Body) async throws -> Reply {
        guard let token = ProcessInfo.processInfo.environment["KT3_MOBILE_TOKEN"],
              !token.isEmpty else { throw AssistantError.token }
        var request = URLRequest(url: endpoint.appendingPathComponent(path), timeoutInterval: 45)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.dateEncodingStrategy = .iso8601
        request.httpBody = try encoder.encode(body)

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
        case 422: throw path == "student" ? AssistantError.invalidDeadline : AssistantError.invalidRequest
        default: throw AssistantError.unavailable
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        decoder.dateDecodingStrategy = .custom { input in
            let raw = try input.singleValueContainer().decode(String.self)
            if let date = try? Date.ISO8601FormatStyle().parse(raw) { return date }
            return try Date.ISO8601FormatStyle(includingFractionalSeconds: true).parse(raw)
        }
        guard let reply = try? decoder.decode(Reply.self, from: data) else {
            throw AssistantError.invalidReply
        }
        return reply
    }
}
