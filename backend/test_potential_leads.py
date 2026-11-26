"""
Potential leads from enquiries (backend/matchmaker/potential.py).

Logic tests run anywhere. The flow tests run the real FastAPI app against the
PostgreSQL in DATABASE_URL (throwaway schema), with web search, websites and
AI stubbed: website enquiry -> analysis -> similar companies found by
themselves -> duplicates removed -> add as prospect / dismiss / export.

    .\\venv\\Scripts\\python.exe -m unittest backend.test_potential_leads -v
"""
import asyncio
import os
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

import jwt

from backend.api.routes import access
from backend.main import app
from backend.matchmaker import potential
from backend.matchmaker.db import Row
from backend.test_matchmaker_flow import (
    API_KEY, SESSION_SECRET, WEBSITE_KEY, FakePortal, _db_reachable, catalogue_workbook, website_payload,
)

TEST_SCHEMA = "matchmaker_potential_test"


def seed(**overrides):
    base = {
        "company_name": "Acme Auto Services", "company_domain": "acmeauto.example", "industry": "Automotive",
        "business_type": "Car repair workshop", "summary": None, "activities": None,
        "products": ["Brake Cleaners"], "divisions": ["Automotive & Car Care"],
        "buyer_types": ["Automotive workshops", "Garages", "Fleet operators"], "application": None,
        "city": "Dubai", "country": "United Arab Emirates",
    }
    base.update(overrides)
    return base


def result(title, domain, snippet="", query="Garages in Dubai", path=""):
    return {"title": title, "url": f"https://www.{domain}{path}", "snippet": snippet, "query": query, "domain": domain}


class PotentialLogicTests(unittest.TestCase):
    def test_contacts_come_from_links_and_text_own_domain_first(self):
        emails, phones = potential.contacts_from_page(
            "Write to info@gmail.com or sales@speedy.example. Logo logo@2x.png. Call +971 4 555 1234.",
            ["mailto:Hello@Speedy.example?subject=Hi", "tel:+971501112222", "/contact"],
            "speedy.example",
        )
        self.assertEqual(emails[:2], ["hello@speedy.example", "sales@speedy.example"])
        self.assertIn("info@gmail.com", emails)
        self.assertNotIn("logo@2x.png", emails)
        self.assertEqual(phones, ["+971501112222", "+971 4 555 1234"])

    def test_directories_are_recognised_without_false_matches(self):
        for d in ("yellowpages.ae", "maps.google.com", "x.com", "uae.dubizzle.com", "dubai.gov.ae", "linkedin.com"):
            self.assertTrue(potential.is_directory(d), d)
        for d in ("fedex.com", "speedyauto.ae", "boxpark.com"):
            self.assertFalse(potential.is_directory(d), d)

    def test_rule_plan_searches_buyer_types_in_the_city(self):
        plan = potential.rule_plan(seed())
        self.assertEqual(plan["queries"][0], "Car repair workshop in Dubai")
        self.assertIn("Garages in Dubai", plan["queries"])
        self.assertLessEqual(len(plan["queries"]), potential.MAX_QUERIES)
        self.assertIn("Dubai, United Arab Emirates", plan["buyer_profile"])

    def test_listicles_directories_and_the_enquirer_itself_are_dropped(self):
        kept = potential.usable_results([
            result("Top 10 garages in Dubai", "bestof.example"),
            result("Garages - Yellow Pages UAE", "yellowpages.ae"),
            result("Acme Auto Services | Dubai", "acmeauto.example"),
            result("ACME Auto Services LLC", "acme-other.example"),
            result("Speedy Auto Repair | Dubai", "speedyauto.example"),
        ], seed())
        self.assertEqual([r["domain"] for r in kept], ["speedyauto.example"])

    def test_suppliers_are_competitors_unless_the_enquirer_resells(self):
        results = [result("Brake Parts Distributor UAE", "brakeparts.example"),
                   result("Gulf Garage LLC", "gulfgarage.example", "Address: Al Quoz, Dubai. Phone: 04 333 2211. Rating: 4.5.")]
        names = [c["company"] for c in potential.rule_candidates(results, seed(), potential.rule_plan(seed()))]
        self.assertEqual(names, ["Gulf Garage LLC"])
        gulf = potential.rule_candidates(results, seed(), potential.rule_plan(seed()))[0]
        self.assertEqual((gulf["phone"], gulf["phone_source"], gulf["city"]), ("04 333 2211", "search listing", "Dubai"))
        self.assertIn("Brake Cleaners", gulf["match_reason"])
        reseller = seed(business_type="Auto parts distributor")
        self.assertEqual(len(potential.rule_candidates(results, reseller, potential.rule_plan(reseller))), 2)

    def test_ai_candidates_keep_only_contacts_shown_in_the_results(self):
        results = [result("Speedy Auto Repair", "speedyauto.example", "Call +971 4 555 1234"),
                   result("Gulf Garage", "gulfgarage.example", "Family garage in Al Quoz")]
        answer = {"leads": [
            {"index": 0, "company": "Speedy Auto Repair", "phone": "+971 4 555 1234", "email": "info@speedyauto.example",
             "fit": "High", "matched_products": ["brake cleaners", "Engine Oil"], "match_reason": "A repair workshop."},
            {"index": 0, "company": "Repeat"},
            {"index": 9, "company": "Invented"},
            {"index": 1, "company": "Gulf Garage", "fit": "Excellent"},
        ]}
        with patch("backend.matchmaker.potential.complete_json", AsyncMock(return_value=answer)):
            out = asyncio.run(potential.ai_candidates(results, seed(), potential.rule_plan(seed())))
        self.assertEqual([c["company"] for c in out], ["Speedy Auto Repair", "Gulf Garage"])
        speedy, gulf = out
        self.assertIsNone(speedy["email"])  # not in the search result: never taken from the AI
        self.assertEqual(speedy["phone"], "+971 4 555 1234")
        self.assertEqual(speedy["matched_products"], ["Brake Cleaners"])
        self.assertEqual(speedy["website"], "https://speedyauto.example")
        self.assertEqual(gulf["fit"], "Medium")

    def test_seed_uses_requested_items_matched_lines_and_catalogue_buyer_types(self):
        lead = Row(requirement_description="Product: Stegron Brake Clean (SKU X1)\nMessage: hi", interested_product="Brake cleaner",
                   interested_division="Automotive & Car Care", application="Workshop")
        company = Row(name="Acme Auto Services", website="https://acmeauto.example", website_domain="acmeauto.example",
                      city="Dubai", country="United Arab Emirates", industry=None, business_type=None)
        research = Row(industry="Automotive", business_type="Car repair workshop", summary="Workshop.", business_activities="repair")
        products = [Row(name="Brake Cleaners", recommendation_type="primary_requirement", division_name="Automotive & Car Care",
                        target_industries="Automotive workshops, Garages", ideal_buyer_types="Fleet operators", feedback=None)]
        s = potential.build_seed(lead, company, research, products)
        self.assertEqual(s["products"], ["Stegron Brake Clean", "Brake Cleaners"])
        self.assertEqual(s["buyer_types"], ["Fleet operators", "Automotive workshops", "Garages"])
        self.assertEqual((s["industry"], s["business_type"], s["company_domain"]), ("Automotive", "Car repair workshop", "acmeauto.example"))
        individual = potential.build_seed(lead, Row(name="Jane (individual)", city="Dubai"), None, products)
        self.assertIsNone(individual["company_name"])


# --- end to end -------------------------------------------------------------------------

SITES = {
    "speedyauto.example/contact-us": ("Contact Speedy Auto Repair: sales@speedyauto.example, +971 4 555 1234", []),
    "speedyauto.example": ("Speedy Auto Repair: brakes, tyres and servicing in Al Quoz, Dubai.", ["/contact-us", "/about"]),
    "acmeauto.example": ("Acme Auto Services is a multi-brand car repair workshop in Dubai with brake service.", []),
}


def fake_fetch(url, timeout=8.0, transport=None):
    for key, page in SITES.items():  # most specific first
        if key in url:
            return page
    return "", []


SEARCH_RESULTS = [
    {"title": "Top 10 car workshops in Dubai", "url": "https://bestof.example/workshops", "snippet": ""},
    {"title": "Garages in Dubai - Yellow Pages", "url": "https://www.yellowpages.ae/garages", "snippet": ""},
    {"title": "Acme Auto Services | Dubai", "url": "https://acmeauto.example", "snippet": "Car repair"},
    {"title": "Bright Garage Services", "url": "https://brightgarage.example", "snippet": "Garage in Dubai"},
    {"title": "Brake Parts Distributor UAE", "url": "https://brakeparts.example", "snippet": "Wholesale brake parts"},
    {"title": "Known Prospect Motors", "url": "https://knownmotors.example", "snippet": "Workshop"},
    {"title": "LeadGen Existing Co", "url": "https://leadgenexisting.example", "snippet": "Garage"},
    {"title": "Speedy Auto Repair | Dubai", "url": "https://www.speedyauto.example/", "snippet": "Brakes and tyres in Al Quoz"},
    {"title": "Speedy Auto Repair services", "url": "https://speedyauto.example/services", "snippet": "Repeat of the same site"},
    {"title": "Gulf Garage LLC", "url": "https://gulfgarage.example", "snippet": "Address: Al Quoz, Dubai. Phone: 04 333 2211. Rating: 4.5."},
]


async def fake_serper(query, api_key):
    return [dict(r) for r in SEARCH_RESULTS]


async def fake_lead_gen(conn, company, domain):
    return 7 if domain == "leadgenexisting.example" else None


async def _drop_schema():
    import asyncpg

    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    finally:
        await conn.close()


@unittest.skipUnless(_db_reachable(), "PostgreSQL (DATABASE_URL) is not reachable")
class PotentialLeadsFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        cls.portal = ThreadingHTTPServer(("127.0.0.1", 0), FakePortal)
        threading.Thread(target=cls.portal.serve_forever, daemon=True).start()
        cls.env = patch.dict(os.environ, {
            "MATCHMAKER_DB_SCHEMA": TEST_SCHEMA,
            "STAFF_PORTAL_URL": f"http://127.0.0.1:{cls.portal.server_port}",
            "ACTIVITY_LOG_API_KEY": API_KEY,
            "SESSION_SECRET": SESSION_SECRET,
            "MATCHMAKER_ENQUIRY_SECRET": WEBSITE_KEY,
            "SERPER_API_KEY": "test-serper-key",
            "SMTP_USER": "",
            "SMTP_PASSWORD": "",
        })
        cls.env.start()
        asyncio.run(_drop_schema())
        cls.patches = [
            patch("backend.matchmaker.research.fetch_page", side_effect=fake_fetch),
            patch("backend.matchmaker.research.find_website", AsyncMock(return_value=(None, []))),
            patch("backend.services.ai_client.ai_configured", return_value=False),
            patch("backend.services.company_discovery.serper_search", side_effect=fake_serper),
            patch("backend.matchmaker.repository.lead_gen_lead_id", side_effect=fake_lead_gen),
        ]
        for p in cls.patches:
            p.start()
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.setup_data()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        for p in cls.patches:
            p.stop()
        asyncio.run(_drop_schema())
        cls.env.stop()
        cls.portal.shutdown()

    def setUp(self):
        access._cache.clear()
        self.client.cookies.clear()

    @classmethod
    def as_user(cls, username):
        claims = {"sub": username, "name": "Sara Khan", "role": "staff", "exp": datetime.now(timezone.utc) + timedelta(hours=1)}
        cls.client.cookies.set("lga_session", jwt.encode(claims, SESSION_SECRET, algorithm="HS256"))

    @classmethod
    def wait(cls, path, done, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            body = cls.client.get(path).json()
            if done(body):
                return body
            time.sleep(0.2)
        raise AssertionError(f"{path} did not finish in {timeout}s: {body}")

    @classmethod
    def wait_lead(cls, lead_id):
        return cls.wait(f"/api/matchmaker/leads/{lead_id}", lambda d: d["lead"]["status"] in ("analysed", "failed") and not d["queued"])

    @classmethod
    def wait_search(cls, lead_id):
        return cls.wait(
            f"/api/matchmaker/leads/{lead_id}/potential-leads",
            lambda d: d["run"] and d["run"]["status"] in ("completed", "failed") and not d["running"],
        )

    @classmethod
    def enquiry(cls, ref, **overrides):
        headers = {"X-LeadMatch-Key": WEBSITE_KEY, "X-LeadMatch-Client-IP": "203.0.113.9"}
        body = website_payload(
            interested_division="Automotive & Car Care", product_service="Brake Cleaners",
            requirement_description="Product: Stegron Brake Clean\nMessage: For our workshop", external_reference=ref,
            **overrides,
        )
        res = cls.client.post("/api/public/enquiry", json=body, headers=headers)
        assert res.status_code == 201, res.text
        return res.json()["lead_id"]

    @classmethod
    def setup_data(cls):
        cls.as_user("admin")
        res = cls.client.post("/api/matchmaker/catalogue/import", files={"file": ("c.xlsx", catalogue_workbook(), "application/octet-stream")})
        assert res.status_code == 200, res.text
        cls.as_user("sales")
        known = cls.client.post("/api/matchmaker/outbound", json={"company_name": "Known Prospect Motors", "website": "knownmotors.example"})
        cls.wait_lead(known.json()["lead_id"])
        # A website enquiry is analysed; similar companies are only searched for when sales ask.
        cls.first = cls.enquiry("VVS-POT-1")
        cls.wait_lead(cls.first)
        cls.before_click = cls.client.get(f"/api/matchmaker/leads/{cls.first}/potential-leads").json()
        cls.found = cls.search(cls.first)

    @classmethod
    def search(cls, lead_id):
        res = cls.client.post(f"/api/matchmaker/leads/{lead_id}/potential-leads")
        assert res.status_code == 200, res.text
        return cls.wait_search(lead_id)

    def test_00_nothing_is_searched_until_sales_click_search(self):
        self.assertIsNone(self.before_click["run"])
        self.assertFalse(self.before_click["running"])
        self.assertEqual(self.before_click["items"], [])

    def test_01_searching_an_enquiry_finds_similar_companies(self):
        found = self.found
        run = found["run"]
        self.assertEqual((run["status"], run["trigger"], run["method"]), ("completed", "manual", "rules"), run)
        self.assertTrue(all(q.endswith("in Dubai") for q in run["queries"]), run["queries"])
        self.assertTrue(any("Brake Clean" in p for p in run["products"]), run["products"])
        by_domain = {p["website"]: p for p in found["items"]}
        # Directories, lists, the enquirer, a competitor and known leads are not potential leads; one row per site.
        self.assertEqual(set(by_domain), {"https://brightgarage.example", "https://speedyauto.example", "https://gulfgarage.example"})
        speedy = by_domain["https://speedyauto.example"]
        self.assertEqual((speedy["email"], speedy["email_source"]), ("sales@speedyauto.example", "website"))
        self.assertEqual((speedy["phone"], speedy["phone_source"]), ("+971 4 555 1234", "website"))
        self.assertEqual(speedy["location"], "Dubai, United Arab Emirates")
        self.assertIn("Brake Clean", speedy["match_reason"])
        gulf = by_domain["https://gulfgarage.example"]
        self.assertEqual((gulf["phone"], gulf["phone_source"], gulf["email"]), ("04 333 2211", "search listing", None))
        skipped = {s["company"]: s["why"] for s in run["skipped"]}
        self.assertEqual(skipped, {"Known Prospect Motors": "Already in Lead Matchmaker", "LeadGen Existing Co": "Already in Lead Gen leads"})
        self.assertEqual(run["new"], 3)

    def test_02_searching_again_does_not_duplicate(self):
        self.as_user("sales")
        again = self.search(self.first)
        self.assertEqual((again["run"]["new"], again["run"]["already_suggested"]), (0, 3))
        self.assertEqual(len(again["items"]), 3)

    def test_03_a_company_found_for_two_enquiries_is_one_potential_lead(self):
        self.as_user("sales")
        second = self.enquiry("VVS-POT-2", company_name="Bright Garage Services", business_email="ops@brightgarage.example",
                              company_website="brightgarage.example", phone_number="050 999 8877")
        self.wait_lead(second)
        self.assertIsNone(self.client.get(f"/api/matchmaker/leads/{second}/potential-leads").json()["run"])
        found = self.search(second)
        websites = {p["website"] for p in found["items"]}
        # Bright Garage is the enquirer now; Acme (the first enquirer) is already a customer.
        self.assertEqual(websites, {"https://speedyauto.example", "https://gulfgarage.example"})
        skipped = {s["company"]: s["why"] for s in found["run"]["skipped"]}
        self.assertEqual(skipped.get("Acme Auto Services"), "Already in Lead Matchmaker")
        self.assertTrue(all(p["other_enquiries"] == 1 for p in found["items"]))
        listed = self.client.get("/api/matchmaker/potential-leads").json()
        self.assertEqual(sorted(p["website"] for p in listed["items"]).count("https://speedyauto.example"), 1)

    def test_04_add_as_prospect_dismiss_and_export(self):
        self.as_user("sales")
        items = {p["website"]: p for p in self.client.get(f"/api/matchmaker/leads/{self.first}/potential-leads").json()["items"]}
        speedy, gulf = items["https://speedyauto.example"], items["https://gulfgarage.example"]

        added = self.client.post(f"/api/matchmaker/potential-leads/{speedy['id']}/prospect").json()
        self.assertTrue(added["lead_id"].startswith("LED-"))
        self.assertFalse(added["duplicate"])
        again = self.client.post(f"/api/matchmaker/potential-leads/{speedy['id']}/prospect").json()
        self.assertEqual((again["lead_id"], again["duplicate"]), (added["lead_id"], True))
        prospect = self.wait_lead(added["lead_id"])
        self.assertEqual(prospect["lead"]["lead_type"], "outbound")
        self.assertEqual(prospect["lead"]["contact_email"], "sales@speedyauto.example")
        self.assertIn(self.first, prospect["lead"]["additional_notes"])

        self.assertEqual(self.client.patch(f"/api/matchmaker/potential-leads/{speedy['id']}", json={"status": "dismissed"}).status_code, 409)
        self.assertEqual(self.client.patch(f"/api/matchmaker/potential-leads/{gulf['id']}", json={"status": "dismissed"}).status_code, 200)
        statuses = {p["website"]: p["status"] for p in self.client.get(f"/api/matchmaker/leads/{self.first}/potential-leads").json()["items"]}
        self.assertEqual(statuses["https://speedyauto.example"], "added")
        self.assertEqual(statuses["https://gulfgarage.example"], "dismissed")
        self.assertEqual(self.client.get("/api/matchmaker/potential-leads", params={"status": "added"}).json()["total"], 1)

        csv_text = self.client.get("/api/matchmaker/export/potential-leads.csv", params={"lead_id": self.first}).text
        self.assertIn("Company,Website,Email,Phone", csv_text.splitlines()[0])
        self.assertIn("sales@speedyauto.example", csv_text)

    def test_05_permissions_and_limits(self):
        self.as_user("viewer")  # leads.save: may look and dismiss, not search or export
        self.assertEqual(self.client.get(f"/api/matchmaker/leads/{self.first}/potential-leads").status_code, 200)
        self.assertEqual(self.client.post(f"/api/matchmaker/leads/{self.first}/potential-leads").status_code, 403)
        self.assertEqual(self.client.get("/api/matchmaker/export/potential-leads.csv").status_code, 403)
        self.as_user("outsider")
        self.assertEqual(self.client.get("/api/matchmaker/potential-leads").status_code, 403)
        self.as_user("sales")
        prospects = self.client.get("/api/matchmaker/leads", params={"type": "outbound"}).json()["items"]
        self.assertEqual(self.client.post(f"/api/matchmaker/leads/{prospects[0]['id']}/potential-leads").status_code, 400)
        with patch.dict(os.environ, {"SERPER_API_KEY": ""}):
            self.assertEqual(self.client.post(f"/api/matchmaker/leads/{self.first}/potential-leads").status_code, 503)

    def test_06_a_failed_search_is_recorded(self):
        self.as_user("sales")
        with patch("backend.services.company_discovery.serper_search", AsyncMock(side_effect=RuntimeError("search down"))):
            self.client.post(f"/api/matchmaker/leads/{self.first}/potential-leads")
            failed = self.wait_search(self.first)
        self.assertEqual(failed["run"]["status"], "failed")
        self.assertIn("search down", failed["run"]["error_message"])
        self.assertEqual(len(failed["items"]), 3)  # earlier results are kept


if __name__ == "__main__":
    unittest.main()
