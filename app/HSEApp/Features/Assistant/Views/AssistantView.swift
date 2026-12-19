import SwiftUI

/// Экран диалога с Вороном. Состояние переживает переключение вкладок.
struct AssistantView: View {
    @ObservedObject var conversation: AssistantConversation
    let openTab: (AppTab) -> Void
    /// Проверяет, содержит ли поле ввода только пробельные символы.
    private var empty: Bool {
        conversation.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Прокручивает ленту к последнему ответу и показывает состояние отправки.
    var body: some View {
        VStack(spacing: 0) {
            assistantHeader
            ScrollViewReader { proxy in
                ScrollView(showsIndicators: false) {
                    LazyVStack(spacing: 14) {
                        if conversation.messages.isEmpty {
                            bubble(ChatMessage(text: "Привет! Я Ворон. Могу проверить расписание, добавить дедлайн, подготовить заявку и найти ответ в документах ВШЭ. Можешь попросить сразу о нескольких делах."))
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

    /// Подбирает варианты ответа к активной заявке или предлагает начать новую тему.
    private var quickActions: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(conversation.pendingDrafts, id: \.draftId) { draft in
                    draftActions(draft)
                }
                if conversation.pendingDrafts.isEmpty {
                    quickButton("Первый экзамен", icon: "calendar", question: "Когда у меня первый экзамен?")
                    quickButton("Напомнить за 3 дня до экзамена", icon: "bell",
                                question: "Напомни подготовиться за три дня до первого экзамена")
                    quickButton("Мои дедлайны", icon: "checkmark.circle")
                    quickButton("Расписание на завтра", icon: "clock")
                    quickButton("Как подать апелляцию?", icon: "questionmark.circle")
                    quickButton("Заказать справку", icon: "doc.text", question: "Нужна справка об обучении")
                    quickButton("Забыл пропуск", icon: "person.text.rectangle")
                }
            }
            .padding(.horizontal, 14)
        }
        .disabled(conversation.sending)
        .frame(height: 40)
    }

    /// Явно называет заявку, чтобы при двух черновиках уточнение попало в нужную форму.
    @ViewBuilder
    private func draftActions(_ draft: AssistantReply.Draft) -> some View {
        if draft.route == "temp_pass" {
            if !["DEMO_A", "DEMO_B"].contains(draft.fields["building"] ?? "") {
                quickButton("DEMO_A", icon: "building.2", question: "Временный пропуск в DEMO_A")
                quickButton("DEMO_B", icon: "building.2", question: "Временный пропуск в DEMO_B")
            }
            if draft.fields["reason"] == nil {
                quickButton("Забыл пропуск", icon: "person.text.rectangle")
                quickButton("Потерял пропуск", icon: "person.text.rectangle")
            }
            quickButton("Пропуск на сегодня", icon: "calendar")
        } else {
            quickButton("На русском", icon: "text.bubble", question: "Справка об обучении на русском")
            quickButton("На английском", icon: "text.bubble", question: "Справка об обучении на английском")
        }
    }

    /// Отправляет текст подсказки или её полную формулировку как обычный запрос.
    private func quickButton(_ title: String, icon: String, question: String? = nil) -> some View {
        Button { conversation.ask(question ?? title) } label: {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
                .foregroundStyle(HSETheme.blue)
                .padding(.horizontal, 12).padding(.vertical, 7)
                .background(Color.white.opacity(0.9), in: Capsule())
                .overlay { Capsule().stroke(HSETheme.blue.opacity(0.18)) }
        }
        .buttonStyle(.plain)
    }

    /// Объединяет переход назад и начало нового диалога.
    private var assistantHeader: some View {
        HStack(spacing: 12) {
            Button(action: { openTab(.schedule) }) {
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

    /// Связывает поле ввода с диалогом и блокирует повторную отправку до ответа.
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

    /// Показывает сообщение с источниками, номером заявки и действиями только для текущей карточки.
    private func bubble(_ message: ChatMessage) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            if message.isMine { Spacer(minLength: 52) }
            else {
                Image("Voron").resizable().scaledToFit().frame(width: 34, height: 34)
                    .background(Color.white, in: Circle())
            }
            VStack(alignment: .leading, spacing: 10) {
                if !message.text.isEmpty {
                    Text(message.text)
                        .font(.system(size: 16))
                        .foregroundStyle(message.isMine ? Color.white : HSETheme.ink)
                        .textSelection(.enabled)
                }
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
                    agendaLinks(reply)
                }
                if let draft = message.draft {
                    DraftDetails(draft: draft)
                    if conversation.isActive(message) {
                        VStack(spacing: 8) {
                            if draft.confirmation != nil {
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
            .padding(.horizontal, 16).padding(.vertical, 12)
            .background(message.isMine ? HSETheme.blue : Color.white.opacity(0.9))
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .shadow(color: message.isMine ? .clear : Color.black.opacity(0.035), radius: 8, y: 3)
            if !message.isMine { Spacer(minLength: 20) }
        }
    }

    /// Открывает конкретную встречу из ответа и полные списки без потери диалога.
    @ViewBuilder
    private func agendaLinks(_ reply: AssistantReply) -> some View {
        let lessons = reply.lessons ?? []
        let tools = reply.tools ?? []
        ForEach(lessons.indices, id: \.self) { index in
            let lesson = lessons[index]
            if let url = lesson.meeting {
                Link(destination: url) {
                    Label("\(lesson.title) · \(lesson.start.formatted(StudentClock.timestamp)) МСК",
                          systemImage: "video.fill")
                        .font(.footnote.weight(.semibold))
                }
            }
        }
        if !lessons.isEmpty || tools.contains("get_schedule") || tools.contains("get_breaks") {
            Button { openTab(.schedule) } label: {
                Label("Открыть расписание", systemImage: "calendar").font(.subheadline.bold())
            }
            .buttonStyle(.bordered)
        }
        if reply.deadlines?.isEmpty == false || tools.contains("create_deadline") || tools.contains("list_deadlines") {
            Button { openTab(.deadlines) } label: {
                Label("Мои дедлайны", systemImage: "checkmark.circle").font(.subheadline.bold())
            }
            .buttonStyle(.bordered)
        }
    }
}
