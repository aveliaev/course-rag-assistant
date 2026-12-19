import SwiftUI

/// Поля учебной заявки для проверки перед подтверждением.
struct DraftDetails: View {
    let draft: AssistantReply.Draft

    private static let labels = [
        "full_name": "ФИО", "study_group": "Группа", "faculty": "Факультет",
        "educational_program": "Программа", "level": "Уровень", "course": "Курс",
        "language": "Язык", "format": "Формат", "purpose": "Цель", "copies": "Экземпляров",
        "date": "Дата", "building": "Корпус", "reason": "Причина"
    ]
    private static let values = [
        "ru": "Русский", "en": "Английский", "electronic": "Электронный",
        "paper": "Бумажный", "forgot": "Забыл", "lost": "Потерял"
    ]

    /// Выводит поля в стабильном порядке с понятными названиями и значениями.
    var body: some View {
        Divider()
        Label(draft.route == "temp_pass" ? "Временный пропуск" : "Справка об обучении",
              systemImage: "doc.text").font(.subheadline.bold())
        ForEach(draft.fields.keys.sorted(), id: \.self) { key in
            let value = draft.fields[key] ?? ""
            LabeledContent(Self.labels[key] ?? key, value: Self.values[value] ?? value)
                .font(.footnote)
        }
        Text("Учебная заявка. В ВШЭ не отправляется.").font(.caption).foregroundStyle(HSETheme.secondary)
    }
}
