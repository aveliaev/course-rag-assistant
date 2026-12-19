import SwiftUI

enum AppTab: Int, CaseIterable {
    case schedule, search, assistant, deadlines, profile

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

struct RootView: View {
    @StateObject private var conversation = AssistantConversation()
    @State private var selection: AppTab = .schedule

    init() {
        let initialTab: AppTab = ProcessInfo.processInfo.arguments.contains("--assistant") ? .assistant : .schedule
        _selection = State(initialValue: initialTab)
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            LinearGradient(
                colors: [Color.white, HSETheme.background, Color(red: 0.93, green: 0.95, blue: 0.99)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            if selection == .assistant {
                AssistantView(conversation: conversation) {
                    withAnimation(.snappy(duration: 0.25)) { selection = .schedule }
                }
                .transition(.move(edge: .trailing))
            } else {
                Group {
                    switch selection {
                    case .schedule: ScheduleView()
                    case .search: SearchView()
                    case .deadlines: DeadlinesView()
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
    }
}
