-- Lead Gen Agent: every table the app uses, for the Azure database Lead_Gen_DB.
--
-- Run it once, connected to Lead_Gen_DB (pgAdmin: right-click Lead_Gen_DB >
-- Query Tool, paste, F5). Safe to run again: every statement is IF NOT EXISTS,
-- and the sample rows are only added when their table is empty.
--
-- The app also creates these itself at startup (backend/services/database.py,
-- backend/matchmaker/db.py); this script is the same SQL, recorded from that code.
-- Schema "matchmaker" = Lead Matchmaker (MATCHMAKER_DB_SCHEMA, default matchmaker).

BEGIN;

-- ===== Lead Gen (schema public) =====

CREATE TABLE IF NOT EXISTS public.leads (
    id SERIAL PRIMARY KEY,
    name text,
    title text,
    company text,
    email text,
    phone text,
    website text,
    location text,
    linkedin text,
    segment text,
    priority text,
    channel text,
    division text NOT NULL DEFAULT 'Not Specified',
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    verified boolean DEFAULT true
);

ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS email_sent boolean DEFAULT false;

ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS email_sent_date timestamp without time zone;

ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS email_status varchar(50);

ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS email_error text;

CREATE TABLE IF NOT EXISTS public.product_services (
    id SERIAL PRIMARY KEY,
    category_type text,
    product_service_type text,
    product_service_name text
);

CREATE TABLE IF NOT EXISTS public.email_templates (
    id SERIAL PRIMARY KEY,
    template_name text NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);

-- Product/service dropdowns (read by the Lead Gen form; the app never creates them).
CREATE TABLE IF NOT EXISTS public.product_service_type (
    id SERIAL PRIMARY KEY,
    type text NOT NULL,
    category_type text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.product_service_name (
    id SERIAL PRIMARY KEY,
    name text NOT NULL,
    product_service_type_id int REFERENCES public.product_service_type(id) ON DELETE CASCADE,
    category_type text NOT NULL
);

-- ===== Lead Matchmaker (schema matchmaker) =====

CREATE SCHEMA IF NOT EXISTS matchmaker;

CREATE TABLE IF NOT EXISTS matchmaker.divisions (
    id text PRIMARY KEY,
    name text NOT NULL,
    name_normalized text NOT NULL UNIQUE,
    description text,
    target_countries text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS matchmaker.products (
    id text PRIMARY KEY,
    division_id text NOT NULL REFERENCES matchmaker.divisions(id),
    name text NOT NULL,
    name_normalized text NOT NULL,
    sku text,
    category text,
    description text,
    applications text,
    target_industries text,
    ideal_buyer_types text,
    specifications text,
    complementary_products text,
    service_area text,
    exclusions text,
    product_url text,
    image_url text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (division_id, name_normalized)
);

CREATE TABLE IF NOT EXISTS matchmaker.companies (
    id text PRIMARY KEY,
    name text NOT NULL,
    name_normalized text NOT NULL,
    website text,
    website_domain text,
    country text,
    city text,
    state text,
    industry text,
    sub_industry text,
    business_type text,
    description text,
    source text,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_mm_company_domain ON matchmaker.companies (website_domain);

CREATE INDEX IF NOT EXISTS ix_mm_company_name ON matchmaker.companies (name_normalized, country);

CREATE TABLE IF NOT EXISTS matchmaker.contacts (
    id text PRIMARY KEY,
    company_id text NOT NULL REFERENCES matchmaker.companies(id) ON DELETE CASCADE,
    contact_person text,
    designation text,
    email text,
    phone text,
    whatsapp text,
    is_verified boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS matchmaker.batches (
    id text PRIMARY KEY,
    filename text NOT NULL,
    status text NOT NULL DEFAULT 'preview',
    total_rows int NOT NULL DEFAULT 0,
    new_count int NOT NULL DEFAULT 0,
    existing_count int NOT NULL DEFAULT 0,
    duplicate_count int NOT NULL DEFAULT 0,
    invalid_count int NOT NULL DEFAULT 0,
    processed_count int NOT NULL DEFAULT 0,
    failed_count int NOT NULL DEFAULT 0,
    preview jsonb,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS matchmaker.leads (
    id text PRIMARY KEY,
    company_id text NOT NULL REFERENCES matchmaker.companies(id),
    lead_type text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    follow_up_status text NOT NULL DEFAULT 'new',
    source text,
    campaign text,
    interested_division text,
    interested_product text,
    quantity text,
    application text,
    technical_requirements text,
    timeline text,
    requirement_description text,
    additional_notes text,
    utm_source text,
    utm_medium text,
    utm_campaign text,
    utm_content text,
    utm_term text,
    landing_page text,
    referrer text,
    form_version text,
    external_reference text,
    submitted_company_name text,
    contact_person text,
    contact_email text,
    contact_phone text,
    batch_id text REFERENCES matchmaker.batches(id),
    created_by text,
    error_message text,
    attempts int NOT NULL DEFAULT 0,
    analysed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_lead_external_ref ON matchmaker.leads (external_reference) WHERE external_reference IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_mm_lead_type ON matchmaker.leads (lead_type, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_mm_lead_status ON matchmaker.leads (status);

CREATE INDEX IF NOT EXISTS ix_mm_lead_company ON matchmaker.leads (company_id);

CREATE TABLE IF NOT EXISTS matchmaker.research (
    id text PRIMARY KEY,
    company_id text NOT NULL REFERENCES matchmaker.companies(id) ON DELETE CASCADE,
    lead_id text REFERENCES matchmaker.leads(id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'completed',
    industry text,
    business_type text,
    products_manufactured text,
    services_offered text,
    business_activities text,
    facilities text,
    procurement_areas text,
    relevant_applications text,
    summary text,
    sources jsonb,
    website_read boolean NOT NULL DEFAULT false,
    method text,
    model_version text,
    researched_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_mm_research_company ON matchmaker.research (company_id, researched_at DESC);

CREATE TABLE IF NOT EXISTS matchmaker.recommendations (
    id text PRIMARY KEY,
    company_id text NOT NULL REFERENCES matchmaker.companies(id) ON DELETE CASCADE,
    lead_id text REFERENCES matchmaker.leads(id) ON DELETE CASCADE,
    product_id text NOT NULL REFERENCES matchmaker.products(id),
    recommendation_type text NOT NULL,
    relevance_score double precision NOT NULL DEFAULT 0,
    confidence text NOT NULL DEFAULT 'Low',
    reason text,
    activity text,
    evidence_summary text,
    evidence_url text,
    verification_status text,
    sales_verify text,
    model_version text,
    feedback text,
    feedback_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE matchmaker.recommendations ADD COLUMN IF NOT EXISTS rank int;

ALTER TABLE matchmaker.research ADD COLUMN IF NOT EXISTS found_website text;

CREATE INDEX IF NOT EXISTS ix_mm_rec_lead ON matchmaker.recommendations (lead_id);

CREATE TABLE IF NOT EXISTS matchmaker.potential_runs (
    id text PRIMARY KEY,
    lead_id text NOT NULL REFERENCES matchmaker.leads(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'pending',
    trigger text,
    method text,
    location text,
    buyer_profile text,
    products jsonb,
    queries jsonb,
    stats jsonb,
    error_message text,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);

CREATE INDEX IF NOT EXISTS ix_mm_potential_run_lead ON matchmaker.potential_runs (lead_id, created_at DESC);

CREATE TABLE IF NOT EXISTS matchmaker.potential_leads (
    id text PRIMARY KEY,
    company_name text NOT NULL,
    name_normalized text NOT NULL,
    website text NOT NULL,
    website_domain text NOT NULL UNIQUE,
    email text,
    email_source text,
    phone text,
    phone_source text,
    city text,
    country text,
    business_type text,
    status text NOT NULL DEFAULT 'new',
    prospect_lead_id text REFERENCES matchmaker.leads(id) ON DELETE SET NULL,
    status_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_mm_potential_status ON matchmaker.potential_leads (status, created_at DESC);

CREATE TABLE IF NOT EXISTS matchmaker.potential_lead_sources (
    potential_lead_id text NOT NULL REFERENCES matchmaker.potential_leads(id) ON DELETE CASCADE,
    lead_id text NOT NULL REFERENCES matchmaker.leads(id) ON DELETE CASCADE,
    run_id text REFERENCES matchmaker.potential_runs(id) ON DELETE SET NULL,
    match_reason text,
    matched_products jsonb,
    fit text,
    query text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (potential_lead_id, lead_id)
);

CREATE INDEX IF NOT EXISTS ix_mm_potential_source_lead ON matchmaker.potential_lead_sources (lead_id);

CREATE TABLE IF NOT EXISTS matchmaker.outreach_log (
    id text PRIMARY KEY,
    lead_id text REFERENCES matchmaker.leads(id) ON DELETE CASCADE,
    company_id text,
    channel text NOT NULL,
    recipient text,
    subject text,
    status text NOT NULL,
    error text,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- ===== Sample rows (only into empty tables; same as the app's own seed) =====

INSERT INTO public.product_services (category_type, product_service_type, product_service_name)
SELECT * FROM (VALUES
    ('PACKAGE', 'Software', 'Basic Package'),
    ('PACKAGE', 'Software', 'Pro Package'),
    ('SERVICE', 'Consulting', 'IT Strategy'),
    ('SERVICE', 'Consulting', 'Security Audit'),
    ('SERVICE', 'Maintenance', 'Server Maintenance')
) AS v(category_type, product_service_type, product_service_name)
WHERE NOT EXISTS (SELECT 1 FROM public.product_services);

INSERT INTO public.product_service_type (type, category_type)
SELECT * FROM (VALUES ('Software', 'PACKAGE'), ('Consulting', 'SERVICE'), ('Maintenance', 'SERVICE')) AS v(type, category_type)
WHERE NOT EXISTS (SELECT 1 FROM public.product_service_type);

INSERT INTO public.product_service_name (name, product_service_type_id, category_type)
SELECT v.name, t.id, v.category_type
FROM (VALUES
    ('Basic Package', 'Software', 'PACKAGE'),
    ('Pro Package', 'Software', 'PACKAGE'),
    ('IT Strategy', 'Consulting', 'SERVICE'),
    ('Security Audit', 'Consulting', 'SERVICE'),
    ('Server Maintenance', 'Maintenance', 'SERVICE')
) AS v(name, type, category_type)
JOIN public.product_service_type t ON t.type = v.type AND t.category_type = v.category_type
WHERE NOT EXISTS (SELECT 1 FROM public.product_service_name);

COMMIT;

-- Check: should list 17 tables.
SELECT table_schema, table_name FROM information_schema.tables
WHERE table_schema IN ('public', 'matchmaker') AND table_type = 'BASE TABLE'
ORDER BY 1, 2;
