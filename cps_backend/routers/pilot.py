import json

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from cps_backend.schemas.pilot import INQUIRY_PATH, PilotInquiry, PilotInquiryReceipt
from cps_backend.services import pilot_inquiry_store
from cps_backend.services.durable_json import invalid_constant, unique_object
from cps_backend.utils.logging_setup import logger
from cps_backend.webhooks import notify_all

router = APIRouter(tags=["pilot"])

_NO_STORE = {"Cache-Control": "no-store"}


def _error(code: int, error: str, detail: str) -> JSONResponse:
    headers = dict(_NO_STORE)
    if code == 503:
        headers["Retry-After"] = "1"
    return JSONResponse({"error": error, "detail": detail}, status_code=code, headers=headers)


@router.post(
    INQUIRY_PATH,
    status_code=201,
    response_model=PilotInquiryReceipt,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": PilotInquiry.model_json_schema()}},
        }
    },
    responses={
        400: {"description": "Malformed JSON"},
        408: {"description": "Body stream timed out"},
        413: {"description": "Body exceeded the 16 KiB cap"},
        415: {"description": "application/json required"},
        422: {"description": "Invalid inquiry fields"},
        429: {"description": "Public intake quota exhausted"},
    },
)
async def submit_inquiry(request: Request, background_tasks: BackgroundTasks):
    # Parse manually to forbid duplicate fields/nonstandard constants and to
    # prevent FastAPI's decoder/validation errors from retaining submitted PII.
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
        return _error(415, "unsupported_media_type", "Use application/json.")

    try:
        raw = await request.body()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        return _error(400, "invalid_json", "Provide a valid JSON object.")

    try:
        inquiry = PilotInquiry.model_validate(data)
    except ValidationError:
        return _error(422, "invalid_inquiry", "Provide only valid name, work_email and workflow_note fields.")

    try:
        inquiry_id = await run_in_threadpool(pilot_inquiry_store.record_inquiry, inquiry)
    except Exception:
        # No exception text/traceback, path, body, email, client IP or headers.
        logger.warning("pilot inquiry status=unavailable")
        return _error(503, "inquiry_unavailable", "Inquiry intake is temporarily unavailable. Please retry later.")

    logger.info("pilot inquiry status=received inquiry_id=%s", inquiry_id)
    background_tasks.add_task(
        notify_all,
        "pilot.inquiry.created",
        inquiry_id,
        {
            "inquiry_id": inquiry_id,
            "name": inquiry.name,
            "work_email": inquiry.work_email,
            "workflow_note": inquiry.workflow_note,
        },
    )
    receipt = PilotInquiryReceipt(inquiry_id=inquiry_id)
    return JSONResponse(receipt.model_dump(), status_code=201, headers=_NO_STORE)
    
