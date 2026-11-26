"""
Potential leads API: businesses similar to an enquirer, near it, that are
likely to need the same products (see potential.py).

  see the potential leads of an enquiry, all potential leads  leads.generate or leads.save
  search again, add a potential lead as a prospect             leads.generate
  dismiss / restore                                            leads.save
  CSV export                                                   leads.export
"""
from __future__ import annotations

import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.services.ai_client import ai_configured

from . import jobs, potential
from . import repository as repo
from .db import Row, jsonable, t
from .routes import ANALYSE, EXPORT, UPDATE, VIEW, _log_activity, _pool, _save_prospect, default_country
from .utils import normalize_company

router = APIRouter()


class PotentialStatusIn(BaseModel):
    status: str  # "new" | "dismissed"


def _run_out(run: Row | None) -> dict | None:
    if not run:
        return None
    stats = run.stats or {}
    return {
        "id": run.id,
        "status": run.status,
        "trigger": run.trigger,
        "method": run.method,
        "location": run.location,
        "buyer_profile": run.buyer_profile,
        "products": run.products or [],
        "queries": run.queries or [],
        "searched": stats.get("searched", 0),
        "new": stats.get("new", 0),
        "already_suggested": stats.get("already_suggested", 0),
        "skipped": stats.get("skipped", []),
        "error_message": run.error_message,
        "created_by": run.created_by,
        "created_at": jsonable(run.created_at),
        "finished_at": jsonable(run.finished_at),
    }


def _potential_out(p: Row) -> dict:
    return {
        "id": p.id,
        "company_name": p.company_name,
        "website": p.website,
        "email": p.email,
        "email_source": p.email_source,
        "phone": p.phone,
        "phone_source": p.phone_source,
        "city": p.city,
        "country": p.country,
        "location": ", ".join(x for x in (p.city, p.country) if x),
        "business_type": p.business_type,
        "status": p.status,
        "prospect_lead_id": p.prospect_lead_id,
        "match_reason": p.match_reason,
        "matched_products": p.matched_products or [],
        "fit": p.fit or "Low",
        "query": p.query,
        "source_lead_id": p.source_lead_id,
        "source_company_name": p.source_company_name,
        "source_product": p.source_product,
        "other_enquiries": max(0, int(p.other_enquiries or 0)),
        "found_at": jsonable(p.found_at),
    }


async def _enquiry(conn, lead_id: str) -> Row:
    lead = await repo.get_lead(conn, lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    if lead.lead_type != "inbound":
        raise HTTPException(status_code=400, detail="Potential leads are found from enquiries (inbound leads).")
    return lead


@router.get("/api/matchmaker/leads/{lead_id}/potential-leads")
async def potential_for_lead(lead_id: str, user: str = Depends(VIEW)):
    pool = await _pool()
    async with pool.acquire() as conn:
        await _enquiry(conn, lead_id)
        run = await repo.latest_potential_run(conn, lead_id)
        items = await repo.potential_leads_for_lead(conn, lead_id)
    return {
        "run": _run_out(run),
        "running": potential.is_running(lead_id),
        "items": [_potential_out(p) for p in items],
        "search_configured": potential.search_configured(),
        "ai_configured": ai_configured(),
    }


@router.post("/api/matchmaker/leads/{lead_id}/potential-leads")
async def search_potential(lead_id: str, request: Request, user: str = Depends(ANALYSE)):
    if not potential.search_configured():
        raise HTTPException(status_code=503, detail="Web search is not configured on this server (SERPER_API_KEY).")
    pool = await _pool()
    async with pool.acquire() as conn:
        lead = await _enquiry(conn, lead_id)
        if lead.status in {"pending", "researching"} or jobs.is_queued(lead_id):
            raise HTTPException(status_code=409, detail="Wait for the enquiry's analysis to finish, then search.")
    run, started = await potential.start(lead_id, "manual", user)
    if started:
        _log_activity(request, "matchmaker.potential_search_started", entity_type="matchmaker_lead", entity_id=lead_id)
    return {
        "run": _run_out(run),
        "running": True,
        "message": "Looking for similar companies. This takes about a minute." if started else "The search is already running.",
    }


@router.get("/api/matchmaker/potential-leads")
async def list_potential(
    status: Optional[str] = Query(None, pattern="^(new|added|dismissed)$"),
    q: Optional[str] = Query(None, max_length=200),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: str = Depends(VIEW),
):
    pool = await _pool()
    async with pool.acquire() as conn:
        items, total = await repo.list_potential_leads(conn, status, q, page, page_size)
    return {"items": [_potential_out(p) for p in items], "total": total, "page": page, "page_size": page_size}


@router.post("/api/matchmaker/potential-leads/{potential_id}/prospect")
async def add_as_prospect(potential_id: str, request: Request, user: str = Depends(ANALYSE)):
    """Make a potential lead an outbound prospect: it is then researched and matched like any other."""
    pool = await _pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            p = await repo.get_potential_lead(conn, potential_id)
            if not p:
                raise HTTPException(status_code=404, detail="Potential lead not found")
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"mm-prospect:{normalize_company(p.company_name)}")
            p = await repo.get_potential_lead(conn, potential_id)  # re-read under the lock
            if p.status == "added" and p.prospect_lead_id:
                return {"lead_id": p.prospect_lead_id, "duplicate": True, "message": "Already added as a prospect."}
            sources = await conn.fetch(
                f"SELECT lead_id, match_reason FROM {t('potential_lead_sources')} WHERE potential_lead_id = $1 ORDER BY updated_at DESC",
                p.id,
            )
            note = "Potential lead found from enquir" + ("ies " if len(sources) > 1 else "y ") + ", ".join(s["lead_id"] for s in sources)
            reason = sources[0]["match_reason"] if sources else None
            lead, outcome = await _save_prospect(conn, {
                "company_name": p.company_name,
                "website": p.website,
                "email": p.email,
                "phone": p.phone,
                "city": p.city,
                "country": p.country or default_country(),
                "industry": p.business_type,
                "description": reason,
                "notes": f"{note}." + (f" {reason}" if reason else ""),
                "source": "potential_lead",
            }, user)
            await repo.set_potential_status(conn, p.id, "added", user, lead.id)
    duplicate = outcome == "existing_prospect"
    if not duplicate:
        jobs.enqueue(lead.id)
    _log_activity(request, "matchmaker.potential_lead_added", entity_type="matchmaker_lead", entity_id=lead.id,
                  metadata={"potentialLead": potential_id})
    return {
        "lead_id": lead.id,
        "duplicate": duplicate,
        "message": "This company was already a prospect." if duplicate else "Added as a prospect. Its analysis is running.",
    }


@router.patch("/api/matchmaker/potential-leads/{potential_id}")
async def set_status(potential_id: str, payload: PotentialStatusIn, request: Request, user: str = Depends(UPDATE)):
    if payload.status not in {"new", "dismissed"}:
        raise HTTPException(status_code=400, detail="Status must be new or dismissed")
    pool = await _pool()
    async with pool.acquire() as conn:
        p = await repo.get_potential_lead(conn, potential_id)
        if not p:
            raise HTTPException(status_code=404, detail="Potential lead not found")
        if p.status == "added":
            raise HTTPException(status_code=409, detail="This company is already a prospect.")
        await repo.set_potential_status(conn, potential_id, payload.status, user)
    _log_activity(request, f"matchmaker.potential_lead_{'dismissed' if payload.status == 'dismissed' else 'restored'}",
                  entity_type="matchmaker_potential_lead", entity_id=potential_id)
    return {"id": potential_id, "status": payload.status}


@router.get("/api/matchmaker/export/potential-leads.csv")
async def export_potential(
    status: Optional[str] = Query(None, pattern="^(new|added|dismissed)$"),
    lead_id: Optional[str] = Query(None, pattern="^LED-[A-Z0-9]{1,24}$"),
    user: str = Depends(EXPORT),
):
    pool = await _pool()
    async with pool.acquire() as conn:
        if lead_id:
            items = [p for p in await repo.potential_leads_for_lead(conn, lead_id) if not status or p.status == status]
        else:
            items, _ = await repo.list_potential_leads(conn, status, None, 1, 100000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Company", "Website", "Email", "Phone", "City", "Country", "Business type", "Fit",
                     "Why it matches", "Products", "Status", "Found from enquiry", "Prospect lead"])
    for p in items:
        values = [p.company_name, p.website, p.email, p.phone, p.city, p.country, p.business_type, p.fit,
                  p.match_reason, "; ".join(p.matched_products or []), p.status, p.source_lead_id, p.prospect_lead_id]
        # Neutralise spreadsheet formulas in text that came from the web.
        writer.writerow([("'" + v) if isinstance(v, str) and v[:1] in "=+-@" else (v or "") for v in values])
    name = f"potential_leads_{lead_id}.csv" if lead_id else "potential_leads.csv"
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={name}"},
    )
