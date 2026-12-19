import SwiftUI

/// Лента расписания с карточками новостей и учебных дней.
struct ScheduleView: View {
    private let stories = [
        ("Олимпиады", "StoryScience"),
        ("Статдиктант", "StoryStats"),
        ("HSE FEST", "StoryFest"),
        ("Карьера", "StoryCareer")
    ]

    @ObservedObject var agenda: StudentAgenda
    @State private var choosingDay = false

    /// Группирует занятия по местной дате начала, сохраняя порядок пар внутри дня.
    private var schedule: [Date: [StudentLesson]] {
        let lessons = agenda.overview?.lessons.sorted { $0.start < $1.start } ?? []
        return Dictionary(grouping: lessons) { StudentClock.calendar.startOfDay(for: $0.start) }
    }

    /// Показывает доступные дни и позволяет перейти к нужной дате из календаря.
    var body: some View {
        let groups = schedule
        let days = groups.keys.sorted()
        ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                LazyVStack(spacing: 16) {
                    ScreenHeader(title: "Расписание", actionIcon: "calendar", actionLabel: "Выбрать день") {
                        choosingDay = true
                    }
                    .disabled(days.isEmpty)
                    news
                    AgendaStatus(agenda: agenda, schedule: true).padding(.horizontal, 16)
                    if let overview = agenda.overview {
                        if !days.isEmpty {
                            Text(overview.demo ? "Учебное расписание · МСК" : "Московское время")
                                .font(.caption.weight(.medium)).foregroundStyle(HSETheme.secondary)
                            ForEach(days, id: \.self) { day in
                                DayCard(day: day, lessons: groups[day] ?? [])
                                    .padding(.horizontal, 16).id(day)
                            }
                        } else if overview.scheduleError == nil {
                            ContentUnavailableView("Занятий пока нет", systemImage: "calendar")
                        }
                    }
                }
                .padding(.bottom, 24)
            }
            .sheet(isPresented: $choosingDay) {
                NavigationStack {
                    List(days, id: \.self) { day in
                        Button(day.formatted(StudentClock.day).capitalized) {
                            choosingDay = false
                            proxy.scrollTo(day, anchor: .top)
                        }
                    }
                    .navigationTitle("Перейти к дате")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("Закрыть") { choosingDay = false }
                        }
                    }
                }
                .presentationDetents([.medium, .large])
            }
        }
        .task { await agenda.refresh() }
        .refreshable { await agenda.refresh() }
    }

    /// Сохраняет горизонтальную ленту новостей над календарём.
    private var news: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(stories.indices, id: \.self) { index in
                    StoryCard(title: stories[index].0, image: stories[index].1)
                }
            }
            .padding(.horizontal, 9)
        }
    }
}

/// Обложка новости с заголовком поверх иллюстрации.
private struct StoryCard: View {
    let title: String
    let image: String

    /// Накладывает заголовок на обложку новости.
    var body: some View {
        ZStack(alignment: .bottomLeading) {
            Image(image).resizable().scaledToFill()
            LinearGradient(colors: [.clear, .black.opacity(0.72)], startPoint: .center, endPoint: .bottom)
            Text(title.uppercased())
                .font(.system(size: 9.5, weight: .heavy, design: .rounded))
                .lineLimit(2)
                .foregroundStyle(.white)
                .padding(10)
        }
        .frame(width: 88, height: 112)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(HSETheme.blue, lineWidth: 1.5) }
    }
}

/// Занятия одного дня с общим заголовком и разделителями.
private struct DayCard: View {
    let day: Date
    let lessons: [StudentLesson]

    /// Показывает полную дату и все пары, включая совпадающие по времени.
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(day.formatted(StudentClock.day).uppercased())
                .font(.system(size: 16, weight: .bold))
                .foregroundStyle(HSETheme.secondary)
                .padding(.bottom, 20)
            ForEach(lessons.indices, id: \.self) { index in
                if index > 0 { Divider().padding(.vertical, 18) }
                LessonRow(lesson: lessons[index])
            }
        }
        .padding(22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .hseCard()
    }
}

/// Вид занятия, время, дисциплина и место проведения.
private struct LessonRow: View {
    let lesson: StudentLesson

    /// Отображает ссылку для подключения именно к этому занятию.
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text(lesson.kind)
                    .foregroundStyle(lesson.kind == "Экзамен" ? Color.orange : HSETheme.secondary)
                Spacer()
                Text("\(lesson.start.formatted(StudentClock.time))–\(lesson.end.formatted(StudentClock.time))")
                    .foregroundStyle(HSETheme.secondary).monospacedDigit().fixedSize()
            }
            .font(.subheadline.weight(.semibold))
            Text(lesson.title)
                .font(.system(size: 18, weight: .bold))
                .foregroundStyle(HSETheme.ink)
            if !lesson.teacher.isEmpty {
                Label(lesson.teacher, systemImage: "person.crop.circle.fill")
                    .font(.subheadline.weight(.medium))
            }
            if !lesson.room.isEmpty {
                Text(lesson.room)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(HSETheme.secondary)
            }
            if let url = lesson.meeting {
                Link(destination: url) {
                    Label("Подключиться", systemImage: "video.fill").font(.subheadline.bold())
                }
                .buttonStyle(.bordered)
            }
        }
    }
}
