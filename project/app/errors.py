from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    status: int
    retryable: bool
    message: str


CATALOG: dict[str, Kind] = {
    "validation": Kind(422, False, "Перевірте поля форми."),
    "bad_request": Kind(400, False, "Неправильний запит."),
    "unauthorized": Kind(401, False, "Потрібен токен доступу."),
    "not_found": Kind(404, False, "Не знайдено."),
    "conflict": Kind(409, False, "Дія неможлива в поточному стані."),
    "user_limit": Kind(429, True, "Забагато розборів за хвилину з вашого акаунта, зачекайте трохи."),
    "rate_limit": Kind(429, True, "Перевищено ліміт запитів до моделі, повторіть пізніше."),
    "budget": Kind(429, False, "Денний ліміт витрат на модель вичерпано, розбір моделлю відновиться завтра."),
    "invalid_output": Kind(502, False, "Модель повернула результат, який не пройшов перевірку."),
    "auth": Kind(503, False, "Сервер не має доступу до моделі: потрібне налаштування ключа."),
    "disabled": Kind(503, False, "Розбір моделлю зараз вимкнено."),
    "unavailable": Kind(503, True, "Сервіс моделі тимчасово недоступний."),
    "busy": Kind(503, True, "Сервер зараз обробляє інші розбори, повторіть за кілька секунд."),
    "timeout": Kind(504, True, "Модель не відповіла вчасно."),
    "interrupted": Kind(503, True, "Розбір перервано перезапуском сервера."),
    "internal": Kind(500, False, "Внутрішній збій застосунку."),
}


class AppError(Exception):
    def __init__(self, kind: str, message: str | None = None, *, retry_after: float | None = None,
                 fields: list[dict] | None = None, detail: str | None = None) -> None:
        if kind not in CATALOG:
            kind = "internal"
        spec = CATALOG[kind]
        super().__init__(message or spec.message)
        self.kind = kind
        self.message = message or spec.message
        self.status = spec.status
        self.retryable = spec.retryable
        self.retry_after = retry_after
        self.fields = fields
        self.detail = detail

    def body(self, request_id: str | None) -> dict:
        return {"error": {"kind": self.kind, "message": self.message, "retryable": self.retryable,
                          "request_id": request_id,
                          "retry_after": round(self.retry_after) if self.retry_after else None,
                          "fields": self.fields}}
