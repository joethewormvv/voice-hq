-- Voice HQ PostgreSQL schema additions.
-- The core application tables already exist in the Supabase project.
-- This table stores the public browser-receptionist token for each business.
CREATE TABLE IF NOT EXISTS public.widget_keys (
    user_id bigint PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
    widget_id text NOT NULL UNIQUE
);

ALTER TABLE public.widget_keys ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.widget_keys FROM anon, authenticated;
