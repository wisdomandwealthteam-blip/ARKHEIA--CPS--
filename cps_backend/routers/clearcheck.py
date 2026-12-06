"""Consumer reports and billing, exclusively bound to server-issued owners.

Checkout return parameters do not grant access. Only signed, purchase-matched
fulfillment does. No raw owner/customer/Stripe session IDs appear in logs/orders.
"""
from __future__ import annotations

from datetime import datetime, timezone

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from cps_backend.schemas.billing import TrialExchangeRequest, TrialPortalRequest, TrialPortalResponse, TrialStatusResponse
from cps_backend.schemas.clearcheck import (
    ClearCheckCheckoutRequest, ClearCheckCheckoutResponse, ClearCheckPreviewRequest,
    ClearCheckPreviewResponse, ClearCheckReportResponse, ConsumerOrdersResponse,
    Finding, OwnerSessionRequest, OwnerSessionResponse,
)
from cps_backend.services import clearcheck_store
from cps_backend.services.consumer_owner import issue_owner, require_owner
from cps_backend.services.clearcheck_engine import (
    NON_LEGAL_ADVICE_NOTICE, JURISDICTION_METADATA, compute_check_id,
    jurisdiction_metadata, redacted_summary, run_checks,
)
from cps_backend.services.stripe_service import (
    ClearCheckNoRecurringSubscriptionError, ClearCheckUnknownCheckError,
    StripeCheckoutConfigurationError, StripeCheckoutInvalidSessionError,
    StripeNotConfiguredError, create_clearcheck_checkout_session,
    create_clearcheck_trial_checkout_session, create_clearcheck_trial_portal_session,
)
from cps_backend.utils.logging_setup import logger

router = APIRouter(prefix="/api/clearcheck", tags=["clearcheck"])
_NO_STORE = {"Cache-Control": "no-store"}


def unavailable():
    return HTTPException(503, "Consumer records are temporarily unavailable.", headers=_NO_STORE)


def trial_response(trial: dict | None) -> TrialStatusResponse:
    now = datetime.now(timezone.utc).timestamp()
    return TrialStatusResponse(
        trial_active=bool(trial and trial["status"] == "trial_active" and trial["trial_expires_at"] > now),
        trial_expires_at=trial["trial_expires_at"] if trial else None,
        has_recurring_subscription=bool(trial and trial["stripe_subscription_id"]),
    )


@router.post("/session", response_model=OwnerSessionResponse, status_code=201)
def clearcheck_session(body: OwnerSessionRequest, request: Request, response: Response):
    response.headers.update(_NO_STORE)
    try:
        return OwnerSessionResponse(owner_token=issue_owner(request))
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None


@router.post("/preview", response_model=ClearCheckPreviewResponse)
def clearcheck_preview(body: ClearCheckPreviewRequest, response: Response,
                       owner_id: str = Depends(require_owner)) -> ClearCheckPreviewResponse:
    response.headers.update(_NO_STORE)
    findings = run_checks(body)
    summary = redacted_summary(findings)
    juris = body.jurisdiction
    try:
        record = clearcheck_store.save_owned_check({
            "jurisdiction": juris, "findings": [f.model_dump() for f in findings],
            "findings_count": len(findings), "redacted_summary": summary,
        }, owner_id, compute_check_id(body)[4:])
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None
    logger.info("clearcheck preview findings=%d jurisdiction=%s", len(findings), juris if juris in JURISDICTION_METADATA else "UNKNOWN")
    return ClearCheckPreviewResponse(check_id=record["check_id"], findings_count=record["findings_count"],
        redacted_summary=record["redacted_summary"], jurisdiction=juris,
        jurisdiction_metadata=jurisdiction_metadata(juris), notice=NON_LEGAL_ADVICE_NOTICE,
        unlock_required=not record.get("unlocked", False))


@router.get("/report/{check_id:path}", response_model=ClearCheckReportResponse)
def clearcheck_report(check_id: str, response: Response,
                      owner_id: str = Depends(require_owner)) -> ClearCheckReportResponse:
    response.headers.update(_NO_STORE)
    if len(check_id) > 128:
        raise HTTPException(404, "Report not found.", headers=_NO_STORE)
    try:
        record = clearcheck_store.get_check(check_id, owner_id)
        if record is None:
            raise HTTPException(404, "Report not found.", headers=_NO_STORE)
        if not record.get("unlocked") and not trial_response(clearcheck_store.owner_trial(owner_id)).trial_active:
            raise HTTPException(402, "This report is locked. Complete an owned checkout first.", headers=_NO_STORE)
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None
    juris = record.get("jurisdiction", "US")
    return ClearCheckReportResponse(check_id=check_id, unlocked=True,
        findings_count=record.get("findings_count", 0),
        findings=[Finding(**f) for f in record.get("findings", [])], jurisdiction=juris,
        jurisdiction_metadata=jurisdiction_metadata(juris), notice=NON_LEGAL_ADVICE_NOTICE)


@router.post("/checkout", response_model=ClearCheckCheckoutResponse, response_model_exclude_none=True)
def clearcheck_checkout(request: Request, body: ClearCheckCheckoutRequest, response: Response,
                        owner_id: str = Depends(require_owner)) -> ClearCheckCheckoutResponse | JSONResponse:
    response.headers.update(_NO_STORE)
    request_id = getattr(request.state, "request_id", "unavailable")
    def error_response(code: int, error: str, detail: str):
        logger.warning("clearcheck checkout request_id=%s error_code=%s", request_id, error)
        return JSONResponse(status_code=code,
            content={"error": error, "detail": detail, "request_id": request_id}, headers=_NO_STORE)
    try:
        if body.check_id is not None:
            record = clearcheck_store.get_check(body.check_id, owner_id)
            if record is None:
                return error_response(404, "check_not_found", "Report not found.")
            if body.plan == "single_report" and record.get("unlocked"):
                return error_response(400, "check_already_unlocked", "This check is already unlocked — fetch the report directly.")
        if body.plan == "trial_7d":
            url = create_clearcheck_trial_checkout_session(customer_email=body.customer_email,
                owner_id=owner_id, check_id=body.check_id, request_base_url=str(request.base_url))
        else:
            url = create_clearcheck_checkout_session(check_id=body.check_id,
                customer_email=body.customer_email, owner_id=owner_id, request_base_url=str(request.base_url))
    except clearcheck_store.ClearCheckStoreCorruptError:
        return error_response(503, "check_store_corrupt", "Check records are temporarily unavailable.")
    except clearcheck_store.ClearCheckStoreError:
        return error_response(503, "check_store_unavailable", "Check records are temporarily unavailable.")
    except ClearCheckUnknownCheckError:
        return error_response(404, "check_not_found", "Report not found.")
    except StripeNotConfiguredError:
        return error_response(503, "stripe_not_configured", "Checkout is not configured.")
    except StripeCheckoutConfigurationError:
        return error_response(503, "checkout_config_invalid", "Checkout is temporarily unavailable due to a configuration issue.")
    except StripeCheckoutInvalidSessionError:
        return error_response(502, "stripe_invalid_session", "The payment provider returned an invalid checkout session.")
    except stripe.StripeError as exc:
        logger.warning("clearcheck checkout stripe_error_class=%s", type(exc).__name__)
        return error_response(502, "stripe_upstream_error", "The payment provider is temporarily unavailable.")
    return ClearCheckCheckoutResponse(checkout_url=url, url=url if body.plan == "trial_7d" else None)


@router.post("/trial/exchange", response_model=TrialStatusResponse)
def clearcheck_trial_exchange(body: TrialExchangeRequest, response: Response,
                              owner_id: str = Depends(require_owner)) -> TrialStatusResponse:
    response.headers.update(_NO_STORE)
    try:
        purchase = clearcheck_store.get_purchase(body.session_id, owner_id)
        if purchase is None or purchase["plan"] != "trial_7d":
            raise HTTPException(404, "Trial checkout not found.", headers=_NO_STORE)
        return trial_response(clearcheck_store.get_owned_trial(body.session_id, owner_id))
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None


@router.get("/trial/status", response_model=TrialStatusResponse)
def clearcheck_trial_status(response: Response, owner_id: str = Depends(require_owner)) -> TrialStatusResponse:
    response.headers.update(_NO_STORE)
    try:
        return trial_response(clearcheck_store.owner_trial(owner_id))
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None


@router.post("/trial/portal", response_model=TrialPortalResponse)
def clearcheck_trial_portal(body: TrialPortalRequest, response: Response, request: Request,
                           owner_id: str = Depends(require_owner)) -> TrialPortalResponse:
    response.headers.update(_NO_STORE)
    try:
        url = create_clearcheck_trial_portal_session(owner_id, request_base_url=str(request.base_url))
    except ClearCheckNoRecurringSubscriptionError as exc:
        raise HTTPException(409, str(exc), headers=_NO_STORE) from None
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None
    except StripeNotConfiguredError:
        raise HTTPException(503, "Billing portal is not configured.", headers=_NO_STORE) from None
    except StripeCheckoutConfigurationError:
        raise HTTPException(503, "Billing portal is temporarily unavailable due to a configuration issue.", headers=_NO_STORE) from None
    except StripeCheckoutInvalidSessionError:
        raise HTTPException(502, "The payment provider returned an invalid portal session.", headers=_NO_STORE) from None
    except stripe.StripeError:
        logger.warning("clearcheck trial portal provider error")
        raise HTTPException(502, "The payment provider is temporarily unavailable.", headers=_NO_STORE) from None
    if url is None:
        raise HTTPException(404, "No paid trial is on file for this owner.", headers=_NO_STORE)
    return TrialPortalResponse(url=url, portal_url=url)


@router.get("/orders", response_model=ConsumerOrdersResponse)
def clearcheck_orders(response: Response, owner_id: str = Depends(require_owner)) -> ConsumerOrdersResponse:
    response.headers.update(_NO_STORE)
    try:
        return ConsumerOrdersResponse(orders=clearcheck_store.list_orders(owner_id))
    except clearcheck_store.ClearCheckStoreError:
        raise unavailable() from None
