"""Общая форма ответа для поиска, отказов и учебных заявок."""

def result(status, route, answer, fields=None, missing=(), invalid=(), **extra):
    """Собирает единый ответ с маршрутом, полями заявки и пустым списком цитат."""
    return dict(
        status=status,
        route=route,
        answer=answer,
        fields=fields or {},
        missing_fields=list(missing),
        invalid_fields=list(invalid),
        citations=[],
        **extra,
    )
