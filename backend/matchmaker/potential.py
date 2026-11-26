"""
Potential leads from enquiries: other businesses like the one that enquired,
in the same area, that are likely to need the same products.

  enquiry (products, location, company) + the company analysis + the catalogue
  lines it matched
    -> who to look for and what to search: AI (AI_PROVIDER), else rules from the
       enquirer's business type and the catalogue's target industries / buyer types
    -> Serper web search (Lead Gen's company discovery search)
    -> keep real local businesses that would use the products, each with the
       reason it matches: AI, else rules. Directories, listicles and our own
       competitors (suppliers/distributors of the products) are dropped.
    -> contact details from each business's own website (Lead Matchmaker's safe
       page reader); never guessed
    -> Lead Gen's lead validation, then duplicates removed: the enquirer itself,
       businesses already in Lead Matchmaker or in Lead Gen's leads. A business
       already suggested for another enquiry is linked to this one too, not repeated.

Only runs when sales click "Find similar companies" on an enquiry (never by
itself), in the background like the enquiry analysis (jobs.py). A run's status:
  pending -> running -> completed | failed (error_message says why)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from urllib.parse import unquote, urljoin, urlparse

from backend.database.connection import get_pool
from backend.services import company_discovery
from backend.services.ai_client import AIUnavailable, complete_json
from backend.services.lead_validator import validate_leads

from . import repository as repo
from . import research as research_mod
from .outreach import requested_items
from .utils import normalize_company, normalize_domain, tokenize

logger = logging.getLogger(__name__)

MAX_QUERIES = 5
MAX_CANDIDATES = 25   # search results considered per run (as in Lead Gen's extraction)
MAX_RESULTS = 15      # potential leads kept per run
CONTACT_CONCURRENCY = 5

FITS = ("High", "Medium", "Low")

# Hosts that list businesses rather than being one (on top of research.DIRECTORY_HOSTS).
EXTRA_DIRECTORIES = (
    "yelp.com", "hidubai.com", "cybo.com", "zoominfo.com", "dnb.com", "kompass.com", "made-in-china.com",
    "tradekey.com", "2gis.", "waze.com", "foursquare.com", "bayut.com", "propertyfinder.", "gulfnews.com",
    "khaleejtimes.com", "thenationalnews.com", "uaecontact", "dubaicityinfo", "yellowpages", "pinterest.",
    "reddit.com", "quora.com", "tiktok.com", "medium.com", "blogspot.", "wordpress.com", "gov.ae", "europages.",
)
LISTICLE = re.compile(r"\b(top|best)\s+\d+|\b\d+\s+best\b|\blist of\b|\bnear me\b|\bdirectory\b", re.I)
SUPPLIER_WORDS = ("supplier", "distributor", "wholesaler", "wholesale", "manufacturer")
RESELLER = re.compile(
    r"\b(suppliers?|distributors?|distribution|wholesal\w*|manufactur\w*|retail\w*|trading|resellers?|dealers?|shops?|stores?)\b",
    re.I,
)


class PotentialLeadsError(RuntimeError):
    """A run cannot go ahead (nothing to search for, search not configured)."""


def search_configured() -> bool:
    return bool(os.getenv("SERPER_API_KEY"))


# --- what to look for --------------------------------------------------------------

def _split(text: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"[,;/|\n]", text or "") if p.strip()]


def _unique(values, limit: int) -> list[str]:
    seen, out = set(), []
    for v in values:
        v = re.sub(r"\s+", " ", str(v or "")).strip()
        if len(v) >= 3 and v.lower() not in seen and v.lower() != "general b2b":
            seen.add(v.lower())
            out.append(v)
    return out[:limit]


def build_seed(lead, company, research, products: list) -> dict:
    """What the enquiry tells us: the products, the location, and what kind of business asked.

    `products` are the catalogue lines matched to the enquiry (repo.recommended_products)."""
    primary = [p for p in products if p.recommendation_type == "primary_requirement"]
    # Without a matched requested line, fall back to the best suggestions sales didn't reject.
    basis = primary or [p for p in products if p.feedback != "irrelevant"][:3]
    names = _unique(requested_items(lead) + [p.name for p in primary] or [p.name for p in basis], 8)
    individual = (company.name or "").endswith("(individual)")
    return {
        "company_name": None if individual else company.name,
        "company_domain": company.website_domain or normalize_domain(company.website),
        "industry": company.industry or (research.industry if research else None),
        "business_type": company.business_type or (research.business_type if research else None),
        "summary": (research.summary if research else None) or company.description,
        "activities": research.business_activities if research else None,
        "products": names,
        "divisions": _unique([lead.interested_division] + [p.division_name for p in basis], 4),
        "buyer_types": _unique(
            [t for p in basis for t in _split(p.ideal_buyer_types) + _split(p.target_industries)], 8
        ),
        "application": lead.application,
        "city": company.city,
        "country": company.country,
    }


def location_label(seed: dict) -> str:
    return ", ".join(p for p in (seed.get("city"), seed.get("country")) if p)


def _enquirer_resells(seed: dict) -> bool:
    """A distributor/retailer enquiring: similar resellers are then the right leads, not competitors."""
    text = f"{seed.get('business_type') or ''} {seed.get('industry') or ''}"
    # Whole words: a "workshop" is not a shop.
    return bool(RESELLER.search(text))


def rule_plan(seed: dict) -> dict:
    where = seed.get("city") or seed.get("country") or ""
    types = _unique(
        [seed.get("business_type")]
        + seed.get("buyer_types", [])
        + ([f"{seed['industry']} companies"] if seed.get("industry") else []),
        6,
    )
    if not types and seed.get("products"):
        types = [f"companies using {seed['products'][0]}"]
    queries = _unique([f"{t} in {where}".strip() for t in types], MAX_QUERIES)
    return {
        "buyer_profile": f"{', '.join(types[:3])} in {location_label(seed) or 'the same area'}" if types else "",
        "buyer_types": types,
        "queries": queries,
    }


PLAN_SYSTEM = (
    "You plan web searches that find B2B sales prospects. Use only the facts given. "
    "Return one JSON object only, no prose, no markdown."
)


async def ai_plan(seed: dict) -> dict | None:
    facts = {k: v for k, v in seed.items() if k != "company_domain" and v}
    prompt = (
        "Facts about a business that enquired with us, and the products it asked for:\n"
        + json.dumps(facts, ensure_ascii=False)
        + "\n\nWe want OTHER businesses in the same location that are likely to need the same products: "
        "businesses of the same kind as the enquirer, or other kinds of businesses that use these products. "
        "We sell these products, so we want their buyers and users, never their suppliers, distributors, "
        "wholesalers or manufacturers (unless the enquirer itself is a reseller: then similar resellers are buyers too).\n"
        'Return JSON: {"buyer_profile": "one sentence on the businesses to look for", '
        '"buyer_types": ["up to 6 short business types, e.g. car repair workshops"], '
        '"queries": ["up to 5 Google searches, each naming a business type and the city or country, '
        'e.g. car repair workshops in Dubai"]}. Plain words only: no quotes or search operators.'
    )
    try:
        data = await complete_json(PLAN_SYSTEM, prompt, max_tokens=1500)
    except AIUnavailable as exc:
        logger.info("AI search plan unavailable: %s", exc)
        return None
    if not isinstance(data, dict):
        return None
    queries = _unique([re.sub(r"[\"'():]|\b(site|OR|AND)\b", " ", str(q))[:120] for q in data.get("queries") or []], MAX_QUERIES)
    if not queries:
        return None
    return {
        "buyer_profile": str(data.get("buyer_profile") or "").strip()[:500],
        "buyer_types": _unique(data.get("buyer_types") or [], 6),
        "queries": queries,
    }


# --- searching ------------------------------------------------------------------------

def is_directory(domain: str) -> bool:
    for host in research_mod.DIRECTORY_HOSTS + EXTRA_DIRECTORIES:
        if re.search(r"\.[a-z]{2,}$", host):
            if domain == host or domain.endswith("." + host):
                return True
        elif host in domain:  # "yellowpages", "amazon.", "2gis."
            return True
    return False


async def search(queries: list[str]) -> list[dict]:
    """Serper results for every query, one per website domain, each tagged with the query that found it."""
    key = os.getenv("SERPER_API_KEY") or ""
    found = await asyncio.gather(*(company_discovery.serper_search(q, key) for q in queries))
    out, seen = [], set()
    for query, results in zip(queries, found):
        for res in results:
            domain = normalize_domain(res.get("url"))
            if not domain or domain in seen:
                continue
            seen.add(domain)
            out.append({**res, "query": query, "domain": domain})
    return out


def is_self(seed: dict, name: str | None, domain: str | None) -> bool:
    if domain and seed.get("company_domain") and domain == seed["company_domain"]:
        return True
    a, b = normalize_company(name), normalize_company(seed.get("company_name"))
    return bool(a and b and a.replace(" ", "") == b.replace(" ", ""))


def usable_results(results: list[dict], seed: dict) -> list[dict]:
    keep = []
    for r in results:
        title = r.get("title") or ""
        if is_directory(r["domain"]) or LISTICLE.search(title) or is_self(seed, name_from_title(title, r["domain"]), r["domain"]):
            continue
        keep.append(r)
    return keep[:MAX_CANDIDATES]


def name_from_title(title: str, domain: str) -> str:
    name = re.split(r"\s+[|\-–—:·]\s+|\s*\|\s*", title or "")[0].strip()
    if not name or len(name) > 80:
        name = domain.split(".")[0].replace("-", " ").title()
    return name


PHONE_IN_LISTING = re.compile(r"Phone:\s*([+\d][\d\s().-]{6,}\d)")


def _phone_from_listing(snippet: str) -> str | None:
    m = PHONE_IN_LISTING.search(snippet or "")
    return m.group(1).strip() if m else None


def _address_city(snippet: str, seed: dict) -> str | None:
    """The search area's city when a map listing's address names it."""
    m = re.search(r"Address:\s*([^.]+)", snippet or "")
    city = seed.get("city")
    return city if m and city and city.lower() in m.group(1).lower() else None


def rule_candidates(results: list[dict], seed: dict, plan: dict) -> list[dict]:
    """Without AI: every usable result is a candidate, scored by how well it matches the business types sought."""
    sought = tokenize(" ".join(plan.get("buyer_types", []) + [seed.get("industry") or "", seed.get("business_type") or ""]))
    resells = _enquirer_resells(seed)
    products = seed.get("products") or []
    like = f"like {seed['company_name']}" if seed.get("company_name") else "of the kind that enquired"
    out = []
    for r in results:
        title, snippet = r.get("title") or "", r.get("snippet") or ""
        if not resells and any(w in title.lower() for w in SUPPLIER_WORDS):
            continue  # sells what we sell: a competitor, not a buyer
        hits = sought & tokenize(f"{title} {snippet}")
        out.append({
            "company": name_from_title(title, r["domain"]),
            "website": f"https://{r['domain']}",
            "domain": r["domain"],
            "phone": _phone_from_listing(snippet),
            "phone_source": "search listing" if _phone_from_listing(snippet) else None,
            "city": _address_city(snippet, seed) or seed.get("city"),
            "country": seed.get("country"),
            "business_type": None,
            "fit": "Medium" if len(hits) >= 2 else "Low",
            "matched_products": products[:3],
            "match_reason": (
                f"Came up searching “{r['query']}”: a business {like} in {location_label(seed) or 'the same area'}, "
                f"so it may need {', '.join(products[:3]) or 'the same products'}. Check its website to confirm."
            ),
            "query": r["query"],
        })
    return out


QUALIFY_SYSTEM = (
    "You qualify B2B sales prospects from web search results. Use only what the results say: never invent "
    "businesses, websites, emails or phone numbers. Return one JSON object only, no prose, no markdown."
)


async def ai_candidates(results: list[dict], seed: dict, plan: dict) -> list[dict] | None:
    if not results:
        return []
    facts = {
        "enquiry": {k: seed.get(k) for k in ("industry", "business_type", "summary", "products", "divisions", "application")},
        "location": location_label(seed),
        "looking_for": plan.get("buyer_profile") or ", ".join(plan.get("buyer_types", [])),
        "enquirer_is_reseller": _enquirer_resells(seed),
        "results": [
            {"index": i, "title": r.get("title"), "url": r.get("url"), "snippet": (r.get("snippet") or "")[:400]}
            for i, r in enumerate(results)
        ],
    }
    prompt = (
        "Input:\n" + json.dumps(facts, ensure_ascii=False) + "\n\n"
        "A business enquired about the products in 'enquiry'. For each search result that is one real business, "
        "located in or serving the location, that is likely to need those products (a buyer or user of them), "
        "return an entry. Skip directories, lists of businesses ('top 10 ...'), marketplaces, news, job sites, "
        "government pages and anything outside the location; skip suppliers, distributors, wholesalers and "
        "manufacturers of the products unless enquirer_is_reseller is true.\n"
        'Return {"leads": [{"index": <result index>, "company": "business name", "business_type": "short type", '
        '"city": "city or null", "country": "country or null", "phone": "only if written in the result, else null", '
        '"email": "only if written in the result, else null", "fit": "High|Medium|Low", '
        '"matched_products": ["names from enquiry.products it likely needs"], '
        '"match_reason": "one or two plain sentences: what this business does and why it likely needs those products"}]}. '
        'Return {"leads": []} if none qualify.'
    )
    try:
        data = await complete_json(QUALIFY_SYSTEM, prompt, max_tokens=6000)
    except AIUnavailable as exc:
        logger.info("AI prospect qualification unavailable: %s", exc)
        return None
    items = data.get("leads") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    allowed = {p.lower(): p for p in seed.get("products") or []}
    out, used = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(results) or index in used:
            continue
        used.add(index)
        r = results[index]
        text = f"{r.get('title') or ''} {r.get('snippet') or ''}"
        # Contact details only when the search result really shows them.
        email = _str(item.get("email"))
        phone = _str(item.get("phone"))
        email = email if email and email.lower() in text.lower() else None
        phone = phone if phone and _digits(phone) and _digits(phone) in _digits(text) else _phone_from_listing(r.get("snippet"))
        out.append({
            "company": _str(item.get("company")) or name_from_title(r.get("title"), r["domain"]),
            "website": f"https://{r['domain']}",
            "domain": r["domain"],
            "email": email,
            "email_source": "search result" if email else None,
            "phone": phone,
            "phone_source": "search result" if phone else None,
            "city": _str(item.get("city")) or seed.get("city"),
            "country": _str(item.get("country")) or seed.get("country"),
            "business_type": _str(item.get("business_type")),
            "fit": item.get("fit") if item.get("fit") in FITS else "Medium",
            "matched_products": [allowed[p.lower()] for p in item.get("matched_products") or [] if isinstance(p, str) and p.lower() in allowed]
            or (seed.get("products") or [])[:3],
            "match_reason": (_str(item.get("match_reason")) or "")[:600] or None,
            "query": r["query"],
        })
    return out


def _str(value) -> str | None:
    if value in (None, "", "null", "None"):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def _digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


# --- contact details from the business's own website ---------------------------------

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_PATTERN = re.compile(r"(?:\+|00)\d[\d\s().-]{7,18}\d")
NOT_AN_EMAIL = ("example.", "sentry", "wixpress", "domain.com", "email.com", "yourname", "yourcompany",
                "@2x", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def contacts_from_page(text: str, links: list[str], domain: str) -> tuple[list[str], list[str]]:
    """(emails, phones) written on a page: mailto:/tel: links first, then the visible text.
    Emails at the business's own domain come first."""
    emails, phones = [], []
    for href in links or []:
        low = href.strip().lower()
        if low.startswith("mailto:"):
            emails.append(unquote(href.strip()[7:]).split("?")[0].strip())
        elif low.startswith("tel:"):
            phones.append(unquote(href.strip()[4:]).strip())
    emails += EMAIL_PATTERN.findall(text or "")
    phones += PHONE_PATTERN.findall(text or "")

    clean_emails, seen = [], set()
    for e in emails:
        e = e.strip(" .,;:").lower()
        if EMAIL_PATTERN.fullmatch(e) and not any(bad in e for bad in NOT_AN_EMAIL) and e not in seen:
            seen.add(e)
            clean_emails.append(e)
    clean_emails.sort(key=lambda e: 0 if e.split("@", 1)[1].removeprefix("www.").endswith(domain) else 1)

    clean_phones, seen = [], set()
    for p in phones:
        p = re.sub(r"\s+", " ", p).strip(" .-")
        d = _digits(p)
        if 8 <= len(d) <= 15 and d not in seen:
            seen.add(d)
            clean_phones.append(p)
    return clean_emails, clean_phones


def contact_pages(website: str, links: list[str]) -> list[str]:
    host = (urlparse(website).hostname or "").removeprefix("www.")
    pages = []
    for href in links or []:
        if "contact" in href.lower() or "reach-us" in href.lower():
            page = urljoin(website, href)
            if (urlparse(page).hostname or "").removeprefix("www.") == host and page not in pages:
                pages.append(page)
    return pages[:2]


def read_contacts(website: str, domain: str) -> dict:
    """Email and phone from the home and contact pages. Blocking (runs in a thread)."""
    text, links = research_mod.fetch_page(website)
    emails, phones = contacts_from_page(text, links, domain)
    if not (emails and phones):
        for page in contact_pages(website, links):
            more_e, more_p = contacts_from_page(*research_mod.fetch_page(page), domain)
            emails += [e for e in more_e if e not in emails]
            phones += [p for p in more_p if p not in phones]
            if emails and phones:
                break
    return {"email": emails[0] if emails else None, "phone": phones[0] if phones else None, "read": bool(text)}


async def add_contacts(candidates: list[dict]) -> None:
    sem = asyncio.Semaphore(CONTACT_CONCURRENCY)

    async def one(c: dict) -> None:
        if c.get("email") and c.get("phone"):
            return
        async with sem:
            found = await asyncio.to_thread(read_contacts, c["website"], c["domain"])
        if not c.get("email") and found["email"]:
            c["email"], c["email_source"] = found["email"], "website"
        if not c.get("phone") and found["phone"]:
            c["phone"], c["phone_source"] = found["phone"], "website"

    await asyncio.gather(*(one(c) for c in candidates))


# --- one run ----------------------------------------------------------------------------

def _rank(c: dict) -> tuple:
    return (FITS.index(c.get("fit") or "Low"), not c.get("email"), not c.get("phone"))


async def find_potential_leads(seed: dict) -> dict:
    """Search, qualify and contact-check. No database access: returns
    {method, buyer_profile, queries, searched, candidates: [...validated, best first]}."""
    if not seed.get("products"):
        raise PotentialLeadsError(
            "The enquiry names no product and none was matched to the catalogue: add the requirement, re-analyse, then search again."
        )
    if not search_configured():
        raise PotentialLeadsError("Web search is not configured on this server (SERPER_API_KEY).")
    plan = await ai_plan(seed)
    plan_method = "ai" if plan else "rules"
    plan = plan or rule_plan(seed)
    if not plan["queries"]:
        raise PotentialLeadsError("Not enough is known about the enquirer's business to search for similar companies.")

    results = usable_results(await search(plan["queries"]), seed)
    candidates = await ai_candidates(results, seed, plan)
    qualify_method = "ai" if candidates is not None else "rules"
    if candidates is None:
        candidates = rule_candidates(results, seed, plan)
    candidates = sorted(candidates, key=_rank)[: MAX_RESULTS * 2]

    await add_contacts(candidates)
    # Lead Gen's own checks: placeholder names/websites/contacts, invalid domains, repeats in this batch.
    for c in candidates:
        c["linkedIn"] = ""
    valid = validate_leads(candidates)
    return {
        "method": "ai" if "ai" in (plan_method, qualify_method) else "rules",
        "buyer_profile": plan.get("buyer_profile"),
        "queries": plan["queries"],
        "searched": len(results),
        "candidates": sorted(valid, key=_rank),
    }


async def execute_run(run_id: str) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        run = await repo.get_potential_run(conn, run_id)
        if not run:
            return {"run_id": run_id, "status": "missing"}
        lead = await repo.get_lead(conn, run.lead_id)
        if not lead:
            await repo.update_potential_run(conn, run_id, status="failed", error_message="The enquiry no longer exists.")
            return {"run_id": run_id, "status": "failed"}
        company = await repo.get_company(conn, lead.company_id)
        research = await repo.latest_research(conn, company.id)
        products = await repo.recommended_products(conn, lead.id)
        seed = build_seed(lead, company, research, products)
        await repo.update_potential_run(conn, run_id, status="running", location=location_label(seed) or None, products=seed["products"])

    try:
        found = await find_potential_leads(seed)
        saved, linked, skipped = 0, 0, []
        async with pool.acquire() as conn:
            for c in found["candidates"]:
                if saved + linked >= MAX_RESULTS:
                    break
                if is_self(seed, c["company"], c["domain"]):
                    continue
                known = await repo.potential_lead_by_domain(conn, c["domain"])
                if not known:
                    # Already a customer or prospect here, or already one of Lead Gen's leads: not a new lead.
                    existing, _how = await repo.find_company(conn, c["company"], c["website"], c.get("email"), c.get("city"), c.get("country"))
                    if existing and existing.id != company.id:
                        skipped.append({"company": c["company"], "website": c["website"], "why": "Already in Lead Matchmaker"})
                        continue
                    if existing:
                        continue
                    if await repo.lead_gen_lead_id(conn, c["company"], c["domain"]):
                        skipped.append({"company": c["company"], "website": c["website"], "why": "Already in Lead Gen leads"})
                        continue
                async with conn.transaction():
                    _potential, created = await repo.save_potential_lead(conn, c, lead.id, run_id)
                saved += created
                linked += not created
            stats = {"searched": found["searched"], "qualified": len(found["candidates"]), "new": saved,
                     "already_suggested": linked, "skipped": skipped[:30]}
            await repo.update_potential_run(
                conn, run_id, status="completed", method=found["method"], buyer_profile=found["buyer_profile"],
                queries=found["queries"], stats=stats, error_message=None,
            )
        return {"run_id": run_id, "status": "completed", **stats}
    except Exception as exc:
        message = str(exc) if isinstance(exc, PotentialLeadsError) else f"The search failed: {type(exc).__name__}: {exc}"
        async with pool.acquire() as conn:
            await repo.update_potential_run(conn, run_id, status="failed", error_message=message[:500])
        if not isinstance(exc, PotentialLeadsError):
            raise
        return {"run_id": run_id, "status": "failed", "error": message}


# --- background runs (same pattern as jobs.py) -----------------------------------------

_semaphore: asyncio.Semaphore | None = None
_tasks: set[asyncio.Task] = set()
_running_leads: set[str] = set()


def _sem() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(max(1, int(os.getenv("MATCHMAKER_POTENTIAL_CONCURRENCY", "2") or 2)))
    return _semaphore


def is_running(lead_id: str) -> bool:
    return lead_id in _running_leads


def _spawn(run_id: str, lead_id: str) -> None:
    """Run `run_id` in the background. The caller has already put lead_id in _running_leads."""

    async def _run() -> None:
        try:
            async with _sem():
                await execute_run(run_id)
        except Exception:  # noqa: BLE001 -- execute_run records the failure on the run
            logger.exception("Potential-lead search %s failed", run_id)
        finally:
            _running_leads.discard(lead_id)

    task = asyncio.get_running_loop().create_task(_run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def wait_idle(timeout: float = 120.0) -> None:
    if _tasks:
        await asyncio.wait(list(_tasks), timeout=timeout)


async def start(lead_id: str, trigger: str, user: str | None) -> tuple[object, bool]:
    """Create and queue a run for an enquiry. Returns (run, started); not started if one is already running."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        if is_running(lead_id):
            return await repo.latest_potential_run(conn, lead_id), False
        # Reserve before the first await, so a double click can't start two runs.
        _running_leads.add(lead_id)
        try:
            run = await repo.create_potential_run(conn, lead_id, trigger, user)
        except BaseException:
            _running_leads.discard(lead_id)
            raise
    _spawn(run.id, lead_id)
    return run, True


async def fail_interrupted() -> None:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            n = await repo.fail_interrupted_potential_runs(conn)
        if n:
            logger.info("Marked %d interrupted potential-lead searches as failed", n)
    except Exception as exc:  # noqa: BLE001 -- never block startup
        logger.error("Could not check for interrupted potential-lead searches: %s", type(exc).__name__)
