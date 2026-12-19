import SwiftUI

/// Разделы в порядке их размещения в нижней панели.
enum AppTab: Int, CaseIterable {
    case schedule, search, assistant, deadlines, profile

    /// Возвращает имя символа SF Symbols для вкладки.
    var icon: String {
        switch self {
        case .schedule: "rectangle.grid.1x2.fill"
        case .search: "magnifyingglass"
        case .assistant: "sparkles"
        case .deadlines: "flame.fill"
        case .profile: "person.crop.circle.fill"
        }
    }
}

/// Владелец активной вкладки и общего для неё и чата состояния диалога.
struct RootView: View {
    @StateObject private var conversation = AssistantConversation()
    @StateObject private var agenda = StudentAgenda()
    @State private var selection: AppTab = .schedule

    /// Открывает Ворона при запуске с параметром `--assistant`, иначе показывает расписание.
    init() {
        let initialTab: AppTab = ProcessInfo.processInfo.arguments.contains("--assistant") ? .assistant : .schedule
        _selection = State(initialValue: initialTab)
    }

    /// Переключает разделы и скрывает нижнюю панель на время диалога.
    var body: some View {
        ZStack(alignment: .bottom) {
            LinearGradient(
                colors: [Color.white, HSETheme.background, Color(red: 0.93, green: 0.95, blue: 0.99)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            if selection == .assistant {
                AssistantView(conversation: conversation) { tab in
                    withAnimation(.snappy(duration: 0.25)) { selection = tab }
                }
                .transition(.move(edge: .trailing))
            } else {
                Group {
                    switch selection {
                    case .schedule: ScheduleView(agenda: agenda)
                    case .search: SearchView()
                    case .deadlines: DeadlinesView(agenda: agenda)
                    case .profile: ProfileView()
                    case .assistant: EmptyView()
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .safeAreaPadding(.bottom, 72)

                FloatingTabBar(selection: $selection)
                    .padding(.horizontal, 21)
                    .padding(.bottom, 2)
            }
        }
        .tint(HSETheme.blue)
        .onChange(of: conversation.deadlineUpdate) { _, _ in
            Task { await agenda.refresh() }
        }
    }
}
