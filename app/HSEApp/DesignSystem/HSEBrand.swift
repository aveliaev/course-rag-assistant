import SwiftUI

/// Фирменное изображение для заголовков приложения.
struct HSEBrand: View {
    /// Масштабирует изображение бренда с сохранением пропорций.
    var body: some View {
        Image("HSEBrand")
            .resizable()
            .scaledToFit()
            .frame(width: 80, height: 35)
            .frame(maxWidth: .infinity)
        .accessibilityLabel("HSE app")
    }
}
