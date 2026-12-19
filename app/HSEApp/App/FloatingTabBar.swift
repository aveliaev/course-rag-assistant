import SwiftUI

/// Плавающая панель с выделенной кнопкой Ворона в центре.
struct FloatingTabBar: View {
    @Binding var selection: AppTab

    /// Собирает кнопки разделов вокруг кнопки чата.
    var body: some View {
        HStack(spacing: 0) {
            tabButton(.schedule)
            tabButton(.search)
            assistantButton
            tabButton(.deadlines)
            tabButton(.profile)
        }
        .padding(.horizontal, 10)
        .frame(height: 62)
        .background {
            Capsule()
                .fill(Color.white.opacity(0.97))
                .shadow(color: HSETheme.secondary.opacity(0.12), radius: 18, y: 6)
        }
    }

    /// Выбирает вкладку и подсвечивает её в панели.
    private func tabButton(_ tab: AppTab) -> some View {
        Button {
            withAnimation(.snappy(duration: 0.25)) { selection = tab }
        } label: {
            Group {
                if tab == .profile {
                    Image("StudentReference")
                        .resizable()
                        .frame(width: 156, height: 339)
                        .offset(x: -122, y: -57)
                        .frame(width: 28, height: 28, alignment: .topLeading)
                        .clipShape(Circle())
                } else {
                    Image(systemName: tab.icon)
                        .font(.system(size: tab == .search ? 27 : 24, weight: .semibold))
                }
            }
                .foregroundStyle(selection == tab ? HSETheme.blue : HSETheme.secondary.opacity(0.72))
                .frame(maxWidth: .infinity)
                .frame(height: 52)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibilityName(for: tab))
    }

    /// Открывает чат по нажатию на изображение Ворона.
    private var assistantButton: some View {
        Button {
            withAnimation(.snappy(duration: 0.25)) { selection = .assistant }
        } label: {
            ZStack {
                Circle()
                    .fill(Color.white)
                    .frame(width: 58, height: 58)
                    .overlay { Circle().stroke(HSETheme.blue, lineWidth: 2) }
                    .overlay { Circle().stroke(HSETheme.blue.opacity(0.10), lineWidth: 2).padding(-7) }
                    .shadow(color: HSETheme.blue.opacity(0.18), radius: 12, y: 5)
                Image("Voron")
                    .resizable()
                    .scaledToFit()
                    .frame(width: 49, height: 49)
            }
            .frame(maxWidth: .infinity)
            .offset(y: -11)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Помощник Ворон")
    }

    /// Возвращает название вкладки для озвучивания VoiceOver.
    private func accessibilityName(for tab: AppTab) -> String {
        switch tab {
        case .schedule: "Расписание"
        case .search: "Поиск"
        case .assistant: "Помощник"
        case .deadlines: "Дедлайны"
        case .profile: "Профиль"
        }
    }
}
