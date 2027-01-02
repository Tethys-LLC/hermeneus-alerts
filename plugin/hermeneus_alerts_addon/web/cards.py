"""POST /cards: the app hands over the Live Activity it put up for a run."""
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .. import cards, keys, settings
from . import common

TOKEN = r"^(?:[a-f0-9]{2}){16,200}$"


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    card_token: str = Field(pattern=TOKEN)
    environment: Literal["sandbox", "production"]
    session_id: str = Field(min_length=1, max_length=256)
    state: Literal["going", "approval", "question"]
    steps: int = Field(ge=0, le=9999)
    started_at: int = Field(ge=0, le=2**40)


def _take(asked):
    card = {"environment": asked.environment, "session_id": asked.session_id, "steps": asked.steps,
            "state": asked.state, "started_at": asked.started_at, "at": cards.wall()}
    # Told once from here, so that the app learns now whether this sender can.
    status = cards.post(asked.card_token, card, asked.state, asked.steps)
    if status is not None and 200 <= status < 300:
        cards.remember(asked.card_token, card)
        cards.feeder.look()
        return common.reply({"ok": True, "life": cards.LIFE})
    if status == 410:
        return common.reply({"detail": "This card is gone."}, 410)
    if status in (400, 401, 403, 404, 409):        # 409: this server's cards for today are used up
        return common.reply({"detail": "The alert sender cannot keep a Live Activity."}, 501)
    return common.reply({"detail": "The alert sender did not answer."}, 503)


def add(router):
    @router.post("/cards")
    async def take(request: Request):
        asked = await common.json_body(request, Card)
        if not settings.address():
            return common.reply({"detail": f"Set {settings.NAME} on this server first."}, 409)
        try:
            return await run_in_threadpool(_take, asked)
        except keys.KeyProblem as error:
            return common.reply({"detail": str(error)}, 503)
