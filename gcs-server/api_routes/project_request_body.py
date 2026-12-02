"""Read bounded project JSON after the route has authorized the caller."""

import json

from fastapi import HTTPException, Request

from src.project_data.contracts import MAX_PAYLOAD_BYTES


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object keys are not permitted")
        result[key] = value
    return result


def _reject_json_constant(_value):
    raise ValueError("Non-finite JSON constants are not permitted")


def parse_project_json(body, model, invalid):
    try:
        return model.model_validate(json.loads(
            body, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant,
        ))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise invalid(exc) from None


async def read_project_body(request: Request, model, invalid):
    content_type = request.headers.get("content-type")
    if content_type is not None and content_type.split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Project requests require application/json.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Project request exceeds the storage payload limit.")
        body.extend(chunk)
    return parse_project_json(body, model, invalid)
