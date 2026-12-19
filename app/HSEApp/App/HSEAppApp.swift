import SwiftUI

/// Точка входа SwiftUI и корневая сцена приложения.
@main
struct HSEAppApp: App {
    /// Создаёт окно с корневым экраном.
    var body: some Scene {
        WindowGroup {
            RootView()
                .preferredColorScheme(.light)
        }
    }
}
