import SwiftUI

struct HSEBrand: View {
    var body: some View {
        Image("HSEBrand")
            .resizable()
            .scaledToFit()
            .frame(width: 80, height: 35)
            .frame(maxWidth: .infinity)
        .accessibilityLabel("HSE app")
    }
}
