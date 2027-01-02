import base64

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError


def reply(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def base64_text(raw):
    return base64.b64encode(raw).decode("ascii")


def require_json(request: Request):
    """A browser cannot send this type to another site without asking first."""
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "application/json":
        raise HTTPException(415, "Send this request as JSON.")


MAX_BODY = 16_384


async def _body(request):
    found = bytearray()
    async for piece in request.stream():
        found += piece
        if len(found) > MAX_BODY:
            raise HTTPException(413, "That is too long.")
    return bytes(found)


async def json_body(request, model):
    """The type check comes before the body is read, so it wins over a 422."""
    require_json(request)
    try:
        return model.model_validate_json(await _body(request))
    except ValidationError as error:
        found = error.errors(include_url=False, include_context=False, include_input=False)
        raise RequestValidationError([{**e, "loc": ("body", *e["loc"])} for e in found]) from None
