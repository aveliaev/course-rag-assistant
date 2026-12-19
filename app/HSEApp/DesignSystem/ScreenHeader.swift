import SwiftUI

/// Общая шапка раздела с необязательной иконкой действия.
struct ScreenHeader: View {
    let title: String
    var actionIcon: String? = nil
    var actionLabel = ""
    var action: (() -> Void)? = nil

    /// Центрирует заголовок независимо от наличия кнопки справа.
    var body: some View {
        ZStack {
            Text(title)
                .font(.system(size: 22, weight: .bold, design: .rounded))
                .foregroundStyle(HSETheme.ink)
            if let actionIcon {
                HStack {
                    Spacer()
                    Button(action: action ?? {}) {
                        Image(systemName: actionIcon)
                            .font(.system(size: 21, weight: .semibold))
                            .foregroundStyle(HSETheme.blue)
                            .frame(width: 44, height: 44)
                            .background(Color.white.opacity(0.88))
                            .clipShape(Circle())
                            .shadow(color: Color.black.opacity(0.05), radius: 10, y: 4)
                    }
                    .accessibilityLabel(actionLabel.isEmpty ? actionIcon : actionLabel)
                    .disabled(action == nil)
                }
            }
        }
        .padding(.horizontal, 20)
        .frame(height: 62)
    }
}
