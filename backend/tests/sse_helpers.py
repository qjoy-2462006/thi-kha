"""SSE test helpers.

httpx's ASGITransport buffers response bodies, so an infinite SSE stream
cannot be consumed through the test client (the request never returns).
These helpers drive the REAL route generator directly instead — same code
path (subscription, snapshot frame, frame serialization), no transport.
"""

import json
import uuid

from app.api.routes_translate import book_events

TERMINAL = ("completed", "failed", "cancelled")


async def open_sse(book_id: uuid.UUID):
    """Open the events route; returns (StreamingResponse, session).

    Caller must call `close_sse` when done. The route manages its own
    short-lived DB session; the returned session is unused (kept for
    signature symmetry with older tests).
    """
    response = await book_events(book_id)
    return response, None


async def close_sse(response, session) -> None:
    iterator = response.body_iterator
    await iterator.aclose()
    if session is not None:
        await session.close()


def parse_frame(frame: str) -> tuple[str | None, dict]:
    event = None
    data: dict = {}
    for line in frame.splitlines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
    return event, data


async def next_frame(response) -> tuple[str | None, dict]:
    frame = await anext(response.body_iterator)
    return parse_frame(frame)


async def read_until_terminal(response) -> list[tuple[str | None, dict]]:
    """Consume frames until a terminal status event arrives."""
    frames: list[tuple[str | None, dict]] = []
    while True:
        event, data = await next_frame(response)
        frames.append((event, data))
        if event == "status" and data.get("status") in TERMINAL:
            return frames
