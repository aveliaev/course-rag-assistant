import SwiftUI

/// Задачи текущего профиля, включая созданные в диалоге с Вороном.
struct DeadlinesView: View {
    @ObservedObject var agenda: StudentAgenda
    @State private var adding = false

    /// Разделяет активные и выполненные задачи, сохраняя сортировку по сроку.
    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(spacing: 18) {
                ScreenHeader(title: "Дедлайны", actionIcon: "plus", actionLabel: "Добавить дедлайн") {
                    adding = true
                }
                .disabled(agenda.saving)
                AgendaStatus(agenda: agenda)
                if let overview = agenda.overview {
                    let tasks = overview.deadlines.sorted { $0.due < $1.due }
                    let active = tasks.filter { !$0.completed }
                    let completed = tasks.filter(\.completed)
                    if tasks.isEmpty {
                        ContentUnavailableView {
                            Label("Пока нет дедлайнов", systemImage: "checkmark.circle")
                        } description: {
                            Text("Добавь задачу здесь или попроси Ворона в чате.")
                        } actions: {
                            Button("Добавить дедлайн") { adding = true }
                        }
                    } else {
                        summary(total: tasks.count, done: completed.count)
                        if !active.isEmpty { section("Активные", tasks: active) }
                        if !completed.isEmpty { section("Выполненные", tasks: completed) }
                    }
                }
            }
            .padding(.top, 8)
            .padding(.bottom, 24)
            .padding(.horizontal, 16)
        }
        .task { await agenda.refresh() }
        .refreshable { await agenda.refresh() }
        .sheet(isPresented: $adding) { DeadlineEditor(agenda: agenda) }
    }

    /// Показывает долю выполненных задач по последнему ответу сервера.
    private func summary(total: Int, done: Int) -> some View {
        let fraction = Double(done) / Double(max(total, 1))
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 5) {
                Text("Выполнено").font(.caption).foregroundStyle(HSETheme.secondary)
                Text("\(done) из \(total)").font(.title3.bold())
            }
            Spacer()
            ZStack {
                Circle().stroke(HSETheme.line, lineWidth: 7)
                Circle().trim(from: 0, to: fraction)
                    .stroke(HSETheme.blue, style: StrokeStyle(lineWidth: 7, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text(fraction, format: .percent.precision(.fractionLength(0)))
                    .font(.caption.bold()).foregroundStyle(HSETheme.blue)
            }
            .frame(width: 54, height: 54)
        }
        .padding(18)
        .hseCard(cornerRadius: 22)
    }

    /// Формирует карточку с числом задач и интерактивными строками.
    private func section(_ title: String, tasks: [StudentDeadline]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title.uppercased()).font(.caption.bold()).foregroundStyle(HSETheme.secondary)
                Spacer()
                Text("\(tasks.count)").font(.caption.weight(.semibold)).foregroundStyle(HSETheme.blue)
            }
            ForEach(tasks) { task in
                if task.id != tasks.first?.id { Divider().padding(.leading, 40) }
                deadlineRow(task)
            }
        }
        .padding(20)
        .hseCard()
    }

    /// Запрашивает смену отметки на сервере и позволяет вернуть задачу в активные.
    private func deadlineRow(_ task: StudentDeadline) -> some View {
        Button {
            Task { await agenda.save(.setCompleted(id: task.id, completed: !task.completed)) }
        } label: {
            HStack(spacing: 12) {
                Image(systemName: task.completed ? "checkmark.circle.fill" : "circle")
                    .font(.title2).foregroundStyle(task.completed ? Color.green : HSETheme.secondary)
                VStack(alignment: .leading, spacing: 4) {
                    Text(task.title).font(.subheadline.weight(.semibold)).strikethrough(task.completed)
                    Text("\(task.due.formatted(StudentClock.timestamp)) МСК")
                        .font(.caption)
                        .foregroundStyle(!task.completed && task.due < .now ? Color.red : HSETheme.secondary)
                }
                Spacer()
            }
            .padding(.vertical, 9)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(agenda.saving)
        .accessibilityHint(task.completed ? "Вернуть в активные" : "Отметить выполненным")
    }
}

/// Ручное добавление задачи в тот же список, который использует Ворон.
private struct DeadlineEditor: View {
    @ObservedObject var agenda: StudentAgenda
    @Environment(\.dismiss) private var dismiss
    @State private var title = ""
    @State private var due = Date.now.addingTimeInterval(24 * 60 * 60)
    @State private var error: String?

    /// Проверяет длину названия и срок, оставляя введённые данные при ошибке.
    var body: some View {
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
        let deadline = StudentClock.calendar.dateInterval(of: .minute, for: due)?.start ?? due
        NavigationStack {
            Form {
                Section {
                    TextField("Название задачи", text: $title, axis: .vertical)
                        .lineLimit(1...4)
                    DatePicker("Срок", selection: $due, in: Date.now..., displayedComponents: [.date, .hourAndMinute])
                        .environment(\.timeZone, StudentClock.zone)
                        .environment(\.locale, Locale(identifier: "ru_RU"))
                } footer: {
                    Text("Время московское · \(name.count) из 160 символов")
                }
                if let error { Text(error).font(.footnote).foregroundStyle(.red) }
            }
            .disabled(agenda.saving)
            .navigationTitle("Новый дедлайн")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Отмена") { dismiss() }.disabled(agenda.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Добавить") {
                        Task {
                            if await agenda.save(.addDeadline(title: name, due: deadline)) {
                                dismiss()
                            } else {
                                error = agenda.error
                            }
                        }
                    }
                    .disabled(name.isEmpty || name.count > 160 || deadline <= .now || agenda.saving)
                }
            }
        }
        .interactiveDismissDisabled(agenda.saving)
        .presentationDetents([.medium, .large])
    }
}
