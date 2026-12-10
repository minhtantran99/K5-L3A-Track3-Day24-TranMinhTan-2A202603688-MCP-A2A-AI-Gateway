from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def _parse_date(value: str | None) -> str | None:
    if not value:
        return None
    match = _DATE_PREFIX_RE.match(value.strip())
    return match.group(1) if match else None


def _classify_claim_intent(message: str) -> str:
    """Rule-based intent classification of customer complaint (no LLM required)."""
    text = message.lower()
    if any(
        k in text
        for k in (
            "late", "delayed", "promised date", "after the", "arrived",
            "delivery", "never received", "not received", "did not receive", "didn't receive",
        )
    ):
        return "late_delivery"
    if any(k in text for k in ("twice", "duplicate", "double", "several payments", "more than", "does not match", "overcharg")):
        return "payment_issue"
    if any(k in text for k in ("out of stock", "unavailable")):
        return "unavailable"
    if any(k in text for k in ("refund", "haven't received", "still gone")):
        return "refund_or_canceled"
    if "cancel" in text:
        return "refund_or_canceled"
    return "general"


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    affected_entities: dict[str, list[str]],
    ranked_causes: list[dict[str, Any]],
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
        },
        "affected_entities": {
            key: list(dict.fromkeys(vals))[:20]
            for key, vals in affected_entities.items()
        },
        "root_cause_analysis": {
            "ranked_causes": ranked_causes[:5],
            "responsible_parties": responsible_parties[:5],
        },
        "evidence_refs": list(dict.fromkeys(evidence_refs))[:30],
        "data_conflicts": data_conflicts[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(recommended_refund_brl, 2),
            "refund_lines": refund_lines[:10],
        },
        "resolution_actions": list(dict.fromkeys(resolution_actions))[:8],
    }


def _verify_output(
    output: dict[str, Any],
    valid_refs: set[str],
) -> tuple[bool, str]:
    """Verifier invariants check without calling external tools."""
    fin = output["financial_resolution"]
    total_lines = round(sum(line["amount_brl"] for line in fin["refund_lines"]), 2)
    rec_refund = round(fin["recommended_refund_brl"], 2)
    if abs(total_lines - rec_refund) > 0.01:
        return False, "REFUND_TOTAL_MISMATCH"

    assessment = output["assessment"]
    status = assessment["case_status"]
    issue = assessment["primary_issue"]
    conf = assessment["confidence"]

    if status == "no_action" and rec_refund > 0:
        return False, "NO_ACTION_WITH_REFUND"
    if status == "action_required" and not output["resolution_actions"]:
        return False, "ACTION_REQUIRED_WITHOUT_ACTIONS"
    if issue == "insufficient_evidence" and (conf > 0.35 or rec_refund > 0 or status != "needs_investigation"):
        return False, "INSUFFICIENT_EVIDENCE_INCONSISTENT"
    if not (0.0 <= conf <= 1.0):
        return False, "CONFIDENCE_OUT_OF_BOUNDS"

    cited_refs = output["evidence_refs"]
    if not cited_refs or any(ref not in valid_refs for ref in cited_refs):
        return False, "UNOWNED_OR_EMPTY_EVIDENCE_REFS"

    return True, "PASS"


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent coordinator + specialists + verifier workflow for L3A."""
    cid = case["case_id"]
    order_ids = case.get("referenced_order_ids") or []
    message = case.get("customer_message", "")
    intent = _classify_claim_intent(message)

    valid_refs: set[str] = set()
    used_refs: list[str] = []
    data_conflicts: list[dict[str, Any]] = []

    def assign(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="task_assigned",
            actor="coordinator",
            target=agent,
            decision_code=code,
        )

    def consumed(agent: str, tool: str, evidence: dict[str, Any], *, cite: bool = True) -> None:
        ref = evidence["evidence_ref"]
        valid_refs.add(ref)
        if cite:
            used_refs.append(ref)
        trace.emit(
            case_id=cid,
            event_type="tool_result_consumed",
            actor=agent,
            tool_name=tool,
            evidence_refs=[ref],
        )

    def handoff(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="handoff",
            actor=agent,
            target="coordinator",
            decision_code=code,
        )

    def finalize_with_verifier(draft: dict[str, Any]) -> dict[str, Any]:
        assign("verifier", "VERIFY_OUTPUT")
        ok, reason = _verify_output(draft, valid_refs)
        if not ok:
            draft["assessment"]["case_status"] = "needs_investigation"
            draft["assessment"]["confidence"] = 0.25
            draft["financial_resolution"]["recommended_refund_brl"] = 0.0
            draft["financial_resolution"]["refund_lines"] = []
            draft["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
        trace.emit(
            case_id=cid,
            event_type="verification_completed",
            actor="verifier",
            decision_code=reason,
            evidence_refs=draft["evidence_refs"][:20],
        )
        return draft

    if not order_ids:
        draft = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            affected_entities={"order_ids": [], "item_ids": [], "seller_ids": [], "payment_references": [], "shipment_ids": []},
            ranked_causes=[{"cause_code": "MISSING_ORDER_ID", "rank": 1}],
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["REQUEST_ORDER_ID"],
        )
        assign("verifier", "VERIFY_OUTPUT")
        trace.emit(case_id=cid, event_type="verification_completed", actor="verifier", decision_code="MISSING_ORDER_ID")
        return draft

    order_id = order_ids[0]
    entities: dict[str, list[str]] = {
        "order_ids": [order_id],
        "item_ids": [],
        "seller_ids": [],
        "payment_references": [],
        "shipment_ids": [],
    }

    # 1. Order Agent: lookup order
    assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    consumed("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]

    if order_data.get("found") is False:
        handoff("order-agent", "ORDER_NOT_FOUND")
        draft = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "ORDER_NOT_FOUND", "rank": 1}],
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=used_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return finalize_with_verifier(draft)

    items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
    consumed("order-agent", "get_order_items", items_ev)
    items = items_ev["data"].get("items", [])
    for it in items:
        if it.get("item_id"):
            entities["item_ids"].append(it["item_id"])
        if it.get("seller_id"):
            entities["seller_ids"].append(it["seller_id"])

    items_total = round(sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items), 2)
    freight_total = round(sum(float(it.get("freight_value", 0.0)) for it in items), 2)
    shipping_limits = [_parse_dt(it.get("shipping_limit_date")) for it in items if it.get("shipping_limit_date")]
    latest_shipping_limit = max((dt for dt in shipping_limits if dt is not None), default=None)
    order_status = str(order_data.get("order_status", "")).lower()
    handoff("order-agent", "ORDER_FOUND")

    # Helper to call Policy Agent
    async def fetch_policy(topic: str, decision_code: str) -> dict[str, Any]:
        assign("policy-agent", f"CHECK_POLICY_{topic.upper()}")
        pol_ev = await gateway.call("get_policy", case_id=cid, topic=topic)
        consumed("policy-agent", "get_policy", pol_ev)
        trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[pol_ev["evidence_ref"]],
        )
        handoff("policy-agent", f"POLICY_{topic.upper()}_APPLIED")
        return pol_ev["data"]

    # 2. Route based on order status & intent
    # Case group A: Canceled or unavailable orders, or explicit refund inquiry
    if order_status in ("canceled", "unavailable") or intent == "refund_or_canceled":
        assign("refund-agent", "CHECK_REFUNDS")
        ref_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
        consumed("refund-agent", "get_refunds", ref_ev)
        refunds = ref_ev["data"].get("refunds", [])

        if refunds:
            failed = [r for r in refunds if str(r.get("status", "")).lower() == "failed"]
            pending = [r for r in refunds if str(r.get("status", "")).lower() == "pending"]
            for r in refunds:
                if r.get("payment_reference"):
                    entities["payment_references"].append(r["payment_reference"])

            if failed:
                handoff("refund-agent", "REFUND_FAILED_FOUND")
                await fetch_policy("refund_sla", "REISSUE_FAILED_REFUND")
                refund_lines = [
                    {
                        "reason_code": "FAILED_REFUND_REISSUE",
                        "amount_brl": round(float(r["amount"]), 2),
                        "entity_id": r["refund_id"],
                    }
                    for r in failed
                ]
                total_ref = round(sum(line["amount_brl"] for line in refund_lines), 2)
                draft = _build_output(
                    case_id=cid,
                    primary_issue="refund_failed",
                    case_status="action_required",
                    confidence=0.95,
                    affected_entities=entities,
                    ranked_causes=[{"cause_code": "PAYMENT_PROVIDER_REFUND_FAILED", "rank": 1}],
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=used_refs,
                    data_conflicts=data_conflicts,
                    recommended_refund_brl=total_ref,
                    refund_lines=refund_lines,
                    resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                )
                return finalize_with_verifier(draft)

            if pending:
                handoff("refund-agent", "REFUND_PENDING_FOUND")
                await fetch_policy("refund_sla", "PENDING_WITHIN_SLA")
                draft = _build_output(
                    case_id=cid,
                    primary_issue="refund_pending",
                    case_status="no_action",
                    confidence=0.95,
                    affected_entities=entities,
                    ranked_causes=[{"cause_code": "REFUND_PROCESSING_WITHIN_SLA", "rank": 1}],
                    responsible_parties=[{"party_type": "platform", "party_id": None}],
                    evidence_refs=used_refs,
                    data_conflicts=data_conflicts,
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["INFORM_CUSTOMER_REFUND_ETA"],
                )
                return finalize_with_verifier(draft)

        handoff("refund-agent", "NO_ACTIVE_REFUND")

        # Check payments for canceled/unavailable order
        assign("payment-agent", "CHECK_PAYMENTS")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        consumed("payment-agent", "get_payments", pay_ev)
        payments = pay_ev["data"].get("payments", [])
        captured = [p for p in payments if str(p.get("status", "")).lower() == "captured"]
        for p in captured:
            if p.get("payment_reference"):
                entities["payment_references"].append(p["payment_reference"])
        total_captured = round(sum(float(p.get("payment_value", 0.0)) for p in captured), 2)

        if order_status == "canceled" and total_captured > 0:
            handoff("payment-agent", "CANCELED_ORDER_PAID")
            await fetch_policy("refund", "FULL_REFUND_CANCELED_ORDER")
            draft = _build_output(
                case_id=cid,
                primary_issue="canceled_order_paid",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "CANCELED_ORDER_CHARGED", "rank": 1}],
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=total_captured,
                refund_lines=[{"reason_code": "CANCELED_ORDER_REFUND", "amount_brl": total_captured, "entity_id": order_id}],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            return finalize_with_verifier(draft)

        if order_status == "unavailable" and total_captured > 0:
            handoff("payment-agent", "UNAVAILABLE_ORDER_PAID")
            await fetch_policy("refund", "FULL_REFUND_UNAVAILABLE_ORDER")
            seller_party = (
                {"party_type": "seller", "party_id": entities["seller_ids"][0]}
                if entities["seller_ids"]
                else {"party_type": "seller", "party_id": None}
            )
            draft = _build_output(
                case_id=cid,
                primary_issue="unavailable_order_paid",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "UNAVAILABLE_ORDER_CHARGED", "rank": 1}],
                responsible_parties=[seller_party],
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=total_captured,
                refund_lines=[{"reason_code": "UNAVAILABLE_ORDER_REFUND", "amount_brl": total_captured, "entity_id": order_id}],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            return finalize_with_verifier(draft)

        handoff("payment-agent", "NO_UNREFUNDED_CAPTURE")

    # Case group B: Late delivery check
    if intent == "late_delivery" or (intent == "general" and order_status == "delivered"):
        assign("shipment-agent", "CHECK_SHIPMENT")
        shp_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
        consumed("shipment-agent", "get_shipment", shp_ev)
        shp_data = shp_ev["data"]

        if shp_data.get("found") is False:
            handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
            draft = _build_output(
                case_id=cid,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.25,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "SHIPMENT_NOT_FOUND", "rank": 1}],
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            return finalize_with_verifier(draft)

        if shp_data.get("shipment_id"):
            entities["shipment_ids"].append(shp_data["shipment_id"])

        order_deliv = order_data.get("order_delivered_customer_date")
        shp_deliv = shp_data.get("delivered_at")
        if order_deliv and shp_deliv and order_deliv != shp_deliv:
            await fetch_policy("data_sources", "SHIPMENT_AUTHORITATIVE_DELIVERY_DATE")
            data_conflicts.append({
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            })

        auth_deliv_str = shp_deliv or order_deliv
        est_deliv_str = shp_data.get("estimated_delivery_date") or order_data.get("order_estimated_delivery_date")
        auth_deliv_day = _parse_date(auth_deliv_str)
        est_deliv_day = _parse_date(est_deliv_str)

        if not auth_deliv_day or not est_deliv_day:
            handoff("shipment-agent", "DELIVERY_DATES_MISSING")
            draft = _build_output(
                case_id=cid,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.25,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "MISSING_DELIVERY_DATE", "rank": 1}],
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            return finalize_with_verifier(draft)

        if auth_deliv_day > est_deliv_day:
            handed_at = _parse_dt(shp_data.get("handed_to_carrier_at"))
            limit_dt = latest_shipping_limit or _parse_dt(shp_data.get("shipping_limit_date"))
            seller_late = bool(handed_at and limit_dt and handed_at > limit_dt)
            handoff("shipment-agent", "LATE_DELIVERY_SELLER" if seller_late else "LATE_DELIVERY_LOGISTICS")
            await fetch_policy("late_delivery", "REFUND_FREIGHT_FOR_LATE_DELIVERY")

            if seller_late:
                issue = "late_delivery_seller"
                cause_code = "SELLER_LATE_HANDOFF"
                parties = [{"party_type": "seller", "party_id": sid} for sid in entities["seller_ids"]] or [{"party_type": "seller", "party_id": None}]
            else:
                issue = "late_delivery_logistics"
                cause_code = "CARRIER_TRANSIT_DELAY"
                parties = [{"party_type": "logistics_provider", "party_id": shp_data.get("carrier_id")}]

            draft = _build_output(
                case_id=cid,
                primary_issue=issue,
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": cause_code, "rank": 1}],
                responsible_parties=parties,
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=freight_total,
                refund_lines=[{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight_total, "entity_id": order_id}],
                resolution_actions=["REFUND_SHIPPING_FEE", "NOTIFY_CUSTOMER"],
            )
            return finalize_with_verifier(draft)
        else:
            handoff("shipment-agent", "DELIVERED_ON_TIME")
            await fetch_policy("late_delivery", "CLAIM_UNSUPPORTED_ON_TIME")
            draft = _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "DELIVERED_WITHIN_ESTIMATE", "rank": 1}],
                responsible_parties=[{"party_type": "customer", "party_id": order_data.get("customer_id")}],
                evidence_refs=used_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["CLOSE_AS_UNSUPPORTED", "NOTIFY_CUSTOMER"],
            )
            return finalize_with_verifier(draft)

    # Case group C: Payment investigation (duplicate_charge, payment_mismatch, valid_split_payment)
    assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
    consumed("payment-agent", "get_payments", pay_ev)
    payments = pay_ev["data"].get("payments", [])
    captured = [p for p in payments if str(p.get("status", "")).lower() == "captured"]
    for p in captured:
        if p.get("payment_reference"):
            entities["payment_references"].append(p["payment_reference"])

    total_captured = round(sum(float(p.get("payment_value", 0.0)) for p in captured), 2)

    # Check duplicate captures: same (authorization_id, payment_value)
    seen_auth: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for p in captured:
        key = (str(p.get("authorization_id", "")), round(float(p.get("payment_value", 0.0)), 2))
        seen_auth.setdefault(key, []).append(p)
    duplicates = [group[1:] for group in seen_auth.values() if len(group) > 1 and group[0].get("authorization_id")]
    dup_payments = [p for grp in duplicates for p in grp]

    if dup_payments:
        handoff("payment-agent", "DUPLICATE_CAPTURE_FOUND")
        await fetch_policy("payments", "REFUND_DUPLICATE_CAPTURE")
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE",
                "amount_brl": round(float(p["payment_value"]), 2),
                "entity_id": p["payment_reference"],
            }
            for p in dup_payments
        ]
        total_dup = round(sum(line["amount_brl"] for line in refund_lines), 2)
        draft = _build_output(
            case_id=cid,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "DUPLICATE_PAYMENT_CAPTURE", "rank": 1}],
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=used_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=total_dup,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_DUPLICATE_CHARGE", "NOTIFY_CUSTOMER"],
        )
        return finalize_with_verifier(draft)

    if items and total_captured > items_total + 0.01:
        overcharge = round(total_captured - items_total, 2)
        handoff("payment-agent", "PAYMENT_OVERCHARGE_FOUND")
        await fetch_policy("payments", "REFUND_OVERCHARGE")
        draft = _build_output(
            case_id=cid,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "CAPTURED_EXCEEDS_ORDER_TOTAL", "rank": 1}],
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=used_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=overcharge,
            refund_lines=[{"reason_code": "PAYMENT_OVERCHARGE", "amount_brl": overcharge, "entity_id": order_id}],
            resolution_actions=["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"],
        )
        return finalize_with_verifier(draft)

    if len(captured) >= 2 and abs(total_captured - items_total) <= 0.01:
        handoff("payment-agent", "VALID_SPLIT_PAYMENT")
        await fetch_policy("payments", "VALID_SPLIT_PAYMENT")
        draft = _build_output(
            case_id=cid,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "VALID_MULTI_TENDER_SPLIT", "rank": 1}],
            responsible_parties=[{"party_type": "customer", "party_id": order_data.get("customer_id")}],
            evidence_refs=used_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_SPLIT_PAYMENT", "NOTIFY_CUSTOMER"],
        )
        return finalize_with_verifier(draft)

    # Fallback if payment matches single charge and no issue found -> unsupported_claim
    handoff("payment-agent", "NO_PAYMENT_ANOMALY")
    await fetch_policy("payments", "NO_ANOMALY_FOUND")
    draft = _build_output(
        case_id=cid,
        primary_issue="unsupported_claim",
        case_status="no_action",
        confidence=0.8,
        affected_entities=entities,
        ranked_causes=[{"cause_code": "NO_BILLING_OR_DELIVERY_ISSUE", "rank": 1}],
        responsible_parties=[{"party_type": "customer", "party_id": order_data.get("customer_id")}],
        evidence_refs=used_refs,
        data_conflicts=data_conflicts,
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["CLOSE_AS_UNSUPPORTED", "NOTIFY_CUSTOMER"],
    )
    return finalize_with_verifier(draft)
