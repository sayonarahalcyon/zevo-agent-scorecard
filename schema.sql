-- ZEVO Agent Scorecard: run once in Supabase (SQL Editor > New query > Run).

create table if not exists public.agents (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  team        text,
  team_lead   text,
  active      boolean not null default true,
  created_at  timestamptz not null default now(),
  qa_agent_id text,   -- id of this agent in the QA app's agents table
  qa_aliases  text    -- comma-separated older names used in QA audits
);

create table if not exists public.scores (
  agent_id    uuid not null references public.agents(id) on delete cascade,
  month       text not null check (month ~ '^\d{4}-(0[1-9]|1[0-2])$'),  -- e.g. 2026-11
  qa          numeric(5,2) check (qa between 0 and 100),
  csat        numeric(5,2) check (csat between 0 and 100),
  tht         numeric(5,2) check (tht between 0 and 100),
  sched       numeric(5,2) check (sched between 0 and 100),
  slack       numeric(5,2) check (slack between 0 and 100),
  weights     jsonb,          -- weights used when the entry was saved
  notes       text,
  updated_at  timestamptz not null default now(),
  primary key (agent_id, month)
);

-- Lock the tables down. The app connects with the service_role key, which
-- stays on the Streamlit server and bypasses RLS. The public anon key gets
-- no access because no policies are defined.
alter table public.agents enable row level security;
alter table public.scores enable row level security;

-- Let the server-side service_role key reach the tables through the API.
grant usage on schema public to service_role;
grant select, insert, update, delete on public.agents, public.scores to service_role;

-- Starting roster
insert into public.agents (name, team, team_lead)
values ('Aga', 'Garron''s Angels', 'Kristine Lariosa');
