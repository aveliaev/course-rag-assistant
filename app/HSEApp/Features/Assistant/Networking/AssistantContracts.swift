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
