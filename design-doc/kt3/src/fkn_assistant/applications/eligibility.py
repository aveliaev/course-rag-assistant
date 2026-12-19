"""A form in this sandbox is personal; do not infer consent for other people."""

import re

THIRD_PARTY = re.compile(
    r"\b(?:за|для|на|от имени)\s+(?:(?:моего|мою|моей|нашего|нашей|своего|своей|другого|другой|этого|этой)\s+){0,2}"
    r"(?:друга|подруг[уи]|одногруппни(?:ка|цу|цы)|него|неё|нее|сестр[уы]|брата|студента|студентк[уи]|человека|соседа|приятеля|знакомого)\b"
    r"|\bна чужое имя\b|\b(?:for|on behalf of) (?:my |a |another |our )?(?:friend|brother|sister|student|classmate|roommate)\b",
    re.I,
)


def can_apply(profile, text):
    """Проверяет активный статус студента и исключает явные просьбы оформить заявку за другого."""
    return profile.get("status") == "studying" and not THIRD_PARTY.search(text)
