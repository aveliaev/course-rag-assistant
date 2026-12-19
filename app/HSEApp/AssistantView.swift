import SwiftUI

struct AssistantView: View {
    @ObservedObject var conversation: AssistantConversation
    let onBack: () -> Void
    private var empty: Bool {
        conversation.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(spacing: 0) {
            assistantHeader
            ScrollViewReader { proxy in
                ScrollView(showsIndicators: false) {
                    LazyVStack(spacing: 14) {
                        if conversation.messages.isEmpty {
                            bubble(ChatMessage(text: "Привет! Я Ворон. Помогу разобраться в правилах ВШЭ, найти информацию о курсе или заполнить учебную заявку."))
                        }
                        ForEach(conversation.messages) { message in
                            bubble(message)
                        }
                        if conversation.sending {
                            ProgressView("Ворон отвечает…").font(.footnote)
                        }
                        if let error = conversation.error {
                            VStack(spacing: 8) {
                                Text(error).font(.footnote).foregroundStyle(HSETheme.secondary)
                                if conversation.canRetry {
                                    Button("Повторить", action: conversation.retry).font(.subheadline.bold())
                                }
                            }
                            .padding(12).hseCard(cornerRadius: 16)
                        }
                        Color.clear.frame(height: 1).id("end")
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 12)
                }
                .scrollDismissesKeyboard(.interactively)
                .onAppear {
                    if !conversation.messages.isEmpty { proxy.scrollTo("end", anchor: .bottom) }
                }
                .onChange(of: conversation.sending) { _, _ in
                    withAnimation { proxy.scrollTo("end", anchor: .bottom) }
                }
            }
            quickActions
            composer
                .padding(.horizontal, 14)
                .padding(.top, 8)
                .padding(.bottom, 6)
        }
    }

    private var quickActions: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                if let draft = conversation.draft {
                    if draft.route == "temp_pass" {
                        quickButton("DEMO_A", icon: "building.2")
                        quickButton("DEMO_B", icon: "building.2")
                    } else {
                        quickButton("На русском", icon: "text.bubble")
                        quickButton("На английском", icon: "text.bubble")
                    }
                } else {
                    quickButton("Как подать апелляцию?", icon: "questionmark.circle")
                    quickButton("Заказать справку", icon: "doc.text")
                    quickButton("Забыл пропуск", icon: "person.text.rectangle")
                }
            }
            .padding(.horizontal, 14)
        }
        .disabled(conversation.sending)
        .frame(height: 40)
    }

    private func quickButton(_ title: String, icon: String) -> some View {
        Button { conversation.ask(title) } label: {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
                .foregroundStyle(HSETheme.blue)
                .padding(.horizontal, 12).padding(.vertical, 7)
                .background(Color.white.opacity(0.9), in: Capsule())
                .overlay { Capsule().stroke(HSETheme.blue.opacity(0.18)) }
        }
        .buttonStyle(.plain)
    }

    private var assistantHeader: some View {
        HStack(spacing: 12) {
            Button(action: onBack) {
                Image(systemName: "chevron.left")
                    .font(.system(size: 23, weight: .semibold))
                    .frame(width: 30, height: 56)
            }.accessibilityLabel("Назад")
            Image("Voron").resizable().scaledToFit().frame(width: 56, height: 56)
                .background(Color.white, in: Circle())
            VStack(alignment: .leading, spacing: 2) {
                Text("ВОРОН").font(.system(size: 21, weight: .heavy, design: .rounded))
                Text("Помощник студента").font(.subheadline).foregroundStyle(HSETheme.secondary)
            }
            Spacer()
            Button(action: conversation.reset) {
                Image(systemName: "square.and.pencil").font(.title2).frame(width: 44, height: 44)
            }.accessibilityLabel("Новый чат").disabled(conversation.sending)
        }
        .padding(.horizontal, 14)
        .padding(.bottom, 12)
    }

    private var composer: some View {
        HStack(spacing: 10) {
            TextField("Напиши сообщение…", text: $conversation.text, axis: .vertical)
                .lineLimit(1...3)
                .padding(.horizontal, 14)
                .frame(minHeight: 46)
                .background(HSETheme.background, in: Capsule())
            Button {
                conversation.ask(conversation.text)
                conversation.text = ""
            } label: {
                Image(systemName: "arrow.up")
                    .font(.system(size: 18, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 46, height: 46)
                    .background(HSETheme.blue, in: Circle())
            }
            .accessibilityLabel("Отправить")
            .disabled(empty || conversation.sending)
            .opacity(empty || conversation.sending ? 0.45 : 1)
        }
        .padding(8)
        .background(Color.white.opacity(0.9), in: Capsule())
        .shadow(color: Color.black.opacity(0.07), radius: 16, y: 5)
    }

    private func bubble(_ message: ChatMessage) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            if message.isMine { Spacer(minLength: 52) }
            else {
                Image("Voron").resizable().scaledToFit().frame(width: 34, height: 34)
                    .background(Color.white, in: Circle())
            }
            VStack(alignment: .leading, spacing: 10) {
                Text(message.text)
                    .font(.system(size: 16))
                    .foregroundStyle(message.isMine ? Color.white : HSETheme.ink)
                    .textSelection(.enabled)
                if let reply = message.reply {
                    ForEach(reply.sources.indices, id: \.self) { i in
                        let source = reply.sources[i]
                        let title = [source.title, source.clause, source.version]
                            .filter { !$0.isEmpty }.joined(separator: " · ")
                        if let url = source.link {
                            Link(destination: url) {
                                Label(title, systemImage: "arrow.up.right.square").font(.footnote)
                            }
                        } else {
                            Text(title).font(.footnote).foregroundStyle(HSETheme.secondary)
                        }
                    }
                    if let number = reply.number {
                        Text("№ \(number)").font(.caption).textSelection(.enabled)
                    }
                    if let draft = reply.draft {
                        DraftDetails(draft: draft)
                        if conversation.activeCard == message.id {
                            VStack(spacing: 8) {
                                if reply.status == "draft_ready", draft.confirmation != nil {
                                    Button { conversation.act(.confirm, on: message) } label: {
                                        Text("Подтвердить").bold().frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.borderedProminent)
                                }
                                Button("Отменить заявку") { conversation.act(.cancel, on: message) }
                                    .font(.subheadline)
                            }
                            .disabled(conversation.sending)
                        }
                    }
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .background(message.isMine ? HSETheme.blue : Color.white.opacity(0.9))
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .shadow(color: message.isMine ? .clear : Color.black.opacity(0.035), radius: 8, y: 3)
            if !message.isMine { Spacer(minLength: 20) }
        }
    }
}

private struct DraftDetails: View {
    let draft: AssistantReply.Draft

    private static let labels = [
        "full_name": "ФИО", "study_group": "Группа", "faculty": "Факультет",
        "educational_program": "Программа", "level": "Уровень", "course": "Курс",
        "language": "Язык", "format": "Формат", "purpose": "Цель", "copies": "Экземпляров",
        "date": "Дата", "building": "Корпус", "reason": "Причина"
    ]
    private static let values = [
        "ru": "Русский", "en": "Английский", "electronic": "Электронный",
        "paper": "Бумажный", "forgot": "Забыл", "lost": "Потерял"
    ]

    var body: some View {
        Divider()
        Label(draft.route == "temp_pass" ? "Временный пропуск" : "Справка об обучении",
              systemImage: "doc.text").font(.subheadline.bold())
        ForEach(draft.fields.keys.sorted(), id: \.self) { key in
            let value = draft.fields[key] ?? ""
            LabeledContent(Self.labels[key] ?? key, value: Self.values[value] ?? value)
                .font(.footnote)
        }
        Text("Учебная заявка. В ВШЭ не отправляется.").font(.caption).foregroundStyle(HSETheme.secondary)
    }
}
