class ApiError(Exception):
    def __init__(self, status: int, message: str, code: int | str | None = None):
        self.status = status
        self.code = status if code is None else code
        self.message = message
        super().__init__(message)


def success(data=None) -> dict:
    return {"code": 0, "data": data, "message": "ok"}
