-- Affiliate Bot schema for Supabase PostgreSQL.
-- Apply once in the Supabase SQL editor, then run:
--   python -m app.cli validate-db
--
-- The worker uses the service-role key only. RLS is enabled on every table and
-- no anon/authenticated policies are defined, so browser clients cannot read or
-- write this data even if the anon key leaks.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- Catalog and research
-- ---------------------------------------------------------------------------

create table if not exists public.products (
  external_id       text primary key,
  title             text not null,
  url               text not null,
  affiliate_url     text not null,
  image_urls        jsonb not null default '[]'::jsonb,
  price             numeric(12,2) not null check (price > 0),
  currency          text not null default 'INR',
  rating            numeric(3,2) check (rating is null or (rating >= 0 and rating <= 5)),
  review_count      integer check (review_count is null or review_count >= 0),
  category          text not null default 'general',
  tags              jsonb not null default '[]'::jsonb,
  description       text not null default '',
  available         boolean not null default true,
  demand_score      numeric(6,4) check (demand_score is null or (demand_score >= 0 and demand_score <= 1)),
  trend_score       numeric(6,4) check (trend_score is null or (trend_score >= 0 and trend_score <= 1)),
  competition_score numeric(6,4) check (competition_score is null or (competition_score >= 0 and competition_score <= 1)),
  commission_rate   numeric(6,4) check (commission_rate is null or (commission_rate >= 0 and commission_rate <= 1)),
  signal_sources    jsonb not null default '{}'::jsonb,
  observed_at       timestamptz,
  source            text not null default 'unknown',
  is_sample         boolean not null default false,
  content_hash      text not null default '',
  raw               jsonb not null default '{}'::jsonb,
  first_seen_at     timestamptz not null default now(),
  last_seen_at      timestamptz not null default now()
);

create index if not exists products_last_seen_idx on public.products (last_seen_at desc);
create index if not exists products_category_idx on public.products (category);

create table if not exists public.product_research (
  id          bigserial primary key,
  external_id text not null references public.products(external_id) on delete cascade,
  run_date    date not null,
  slot        text not null check (slot in ('morning','afternoon','evening')),
  score       numeric(6,2) not null default 0,
  eligible    boolean not null default false,
  components  jsonb not null default '{}'::jsonb,
  reasons     jsonb not null default '[]'::jsonb,
  warnings    jsonb not null default '[]'::jsonb,
  use_cases   jsonb not null default '{}'::jsonb,
  created_at  timestamptz not null default now()
);

create index if not exists product_research_run_idx
  on public.product_research (run_date desc, slot, score desc);
create index if not exists product_research_product_idx
  on public.product_research (external_id, created_at desc);

-- ---------------------------------------------------------------------------
-- Jobs
-- ---------------------------------------------------------------------------

create table if not exists public.jobs (
  id           uuid primary key default gen_random_uuid(),
  run_date     date not null,
  slot         text not null check (slot in ('morning','afternoon','evening','report')),
  status       text not null default 'queued'
               check (status in ('queued','running','succeeded','skipped','failed')),
  attempts     integer not null default 0 check (attempts >= 0),
  locked_by    text,
  locked_until timestamptz,
  retry_after  timestamptz,
  last_error   text not null default '',
  detail       jsonb not null default '{}'::jsonb,
  started_at   timestamptz,
  finished_at  timestamptz,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  unique (run_date, slot)
);

create index if not exists jobs_status_idx on public.jobs (status, run_date desc);

create table if not exists public.promotions (
  id             uuid primary key default gen_random_uuid(),
  job_id         uuid not null unique references public.jobs(id) on delete cascade,
  external_id    text not null references public.products(external_id) on delete restrict,
  run_date       date not null,
  slot           text not null check (slot in ('morning','afternoon','evening')),
  status         text not null default 'selected'
                 check (status in ('selected','rendered','published','partial','failed','dry_run','skipped')),
  score          numeric(6,2) not null default 0,
  category       text not null default '',
  script         text not null default '',
  script_variant text not null default '',
  caption        text not null default '',
  detail         jsonb not null default '{}'::jsonb,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now()
);

create index if not exists promotions_external_created_idx
  on public.promotions (external_id, created_at desc);
create index if not exists promotions_run_idx
  on public.promotions (run_date desc, slot);

-- One promotion per product per day, unless the earlier attempt never reached a
-- platform. Dry runs do not consume the cooldown or the day's slot.
drop index if exists public.promotions_product_day_unique;
create unique index if not exists promotions_product_day_unique
  on public.promotions (external_id, run_date)
  where status not in ('failed','skipped','dry_run');

-- ---------------------------------------------------------------------------
-- Media and publishing
-- ---------------------------------------------------------------------------

create table if not exists public.videos (
  id           uuid primary key default gen_random_uuid(),
  job_id       uuid not null unique references public.jobs(id) on delete cascade,
  storage_path text not null,
  public_url   text not null default '',
  duration     numeric(6,3) not null check (duration > 0),
  width        integer not null check (width > 0),
  height       integer not null check (height > 0),
  fps          numeric(6,2) not null check (fps > 0),
  size_bytes   bigint not null check (size_bytes > 0),
  checksum     text not null default '',
  created_at   timestamptz not null default now()
);

create table if not exists public.publications (
  id            uuid primary key default gen_random_uuid(),
  job_id        uuid not null references public.jobs(id) on delete cascade,
  platform      text not null check (platform in ('youtube','instagram')),
  status        text not null default 'pending'
                check (status in ('pending','published','failed','skipped','dry_run')),
  post_id       text not null default '',
  permalink     text not null default '',
  error         text not null default '',
  attempt_count integer not null default 0 check (attempt_count >= 0),
  published_at  timestamptz,
  raw           jsonb not null default '{}'::jsonb,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  unique (job_id, platform)
);

create index if not exists publications_platform_idx
  on public.publications (platform, status, updated_at desc);

create table if not exists public.metrics (
  id             bigserial primary key,
  publication_id uuid not null references public.publications(id) on delete cascade,
  collected_on   date not null,
  views          bigint check (views is null or views >= 0),
  likes          bigint check (likes is null or likes >= 0),
  comments       bigint check (comments is null or comments >= 0),
  shares         bigint check (shares is null or shares >= 0),
  saves          bigint check (saves is null or saves >= 0),
  raw            jsonb not null default '{}'::jsonb,
  created_at     timestamptz not null default now(),
  unique (publication_id, collected_on)
);

-- ---------------------------------------------------------------------------
-- Audit and reporting
-- ---------------------------------------------------------------------------

create table if not exists public.job_events (
  id         bigserial primary key,
  job_id     uuid not null references public.jobs(id) on delete cascade,
  level      text not null default 'info' check (level in ('info','warning','error')),
  event      text not null,
  message    text not null default '',
  data       jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists job_events_job_idx on public.job_events (job_id, created_at);
create index if not exists job_events_created_idx on public.job_events (created_at desc);

create table if not exists public.feed_imports (
  id             bigserial primary key,
  source         text not null,
  fetched_at     timestamptz not null default now(),
  item_count     integer not null default 0,
  accepted_count integer not null default 0,
  rejected_count integer not null default 0,
  errors         jsonb not null default '[]'::jsonb
);

create table if not exists public.daily_reports (
  run_date   date primary key,
  payload    jsonb not null default '{}'::jsonb,
  sent_at    timestamptz,
  created_at timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Atomic functions
-- ---------------------------------------------------------------------------

create or replace function public.claim_job(
  p_run_date date,
  p_slot text,
  p_worker text,
  p_lock_seconds integer,
  p_max_attempts integer
) returns setof public.jobs
language plpgsql
security definer
set search_path = public
as $$
declare
  v_job public.jobs;
begin
  insert into public.jobs (run_date, slot)
  values (p_run_date, p_slot)
  on conflict (run_date, slot) do nothing;

  select * into v_job
  from public.jobs
  where run_date = p_run_date and slot = p_slot
  for update;

  if v_job.status in ('succeeded','skipped') then
    return;
  end if;

  if v_job.status = 'running'
     and v_job.locked_until is not null
     and v_job.locked_until > now() then
    return;
  end if;

  if v_job.attempts >= p_max_attempts then
    return;
  end if;

  if v_job.retry_after is not null and v_job.retry_after > now() then
    return;
  end if;

  update public.jobs
  set status = 'running',
      attempts = v_job.attempts + 1,
      locked_by = p_worker,
      locked_until = now() + make_interval(secs => p_lock_seconds),
      retry_after = null,
      started_at = coalesce(started_at, now()),
      finished_at = null,
      updated_at = now()
  where id = v_job.id
  returning * into v_job;

  return next v_job;
end;
$$;

create or replace function public.heartbeat_job(
  p_job_id uuid,
  p_worker text,
  p_lock_seconds integer
) returns boolean
language plpgsql
security definer
set search_path = public
as $$
begin
  update public.jobs
  set locked_until = now() + make_interval(secs => p_lock_seconds),
      updated_at = now()
  where id = p_job_id
    and locked_by = p_worker
    and status = 'running';
  return found;
end;
$$;

create or replace function public.finish_job(
  p_job_id uuid,
  p_status text,
  p_detail jsonb default '{}'::jsonb
) returns public.jobs
language plpgsql
security definer
set search_path = public
as $$
declare
  v_job public.jobs;
begin
  if p_status not in ('succeeded','skipped','failed') then
    raise exception 'INVALID_FINAL_STATUS';
  end if;

  update public.jobs
  set status = p_status,
      detail = coalesce(detail, '{}'::jsonb) || coalesce(p_detail, '{}'::jsonb),
      locked_by = null,
      locked_until = null,
      retry_after = null,
      last_error = case when p_status = 'succeeded' then '' else last_error end,
      finished_at = now(),
      updated_at = now()
  where id = p_job_id
  returning * into v_job;

  if v_job.id is null then
    raise exception 'JOB_NOT_FOUND';
  end if;
  return v_job;
end;
$$;

create or replace function public.fail_job(
  p_job_id uuid,
  p_error text,
  p_retry_seconds integer
) returns public.jobs
language plpgsql
security definer
set search_path = public
as $$
declare
  v_job public.jobs;
begin
  update public.jobs
  set status = 'failed',
      last_error = left(coalesce(p_error, 'unknown error'), 2000),
      retry_after = now() + make_interval(secs => greatest(p_retry_seconds, 0)),
      locked_by = null,
      locked_until = null,
      finished_at = now(),
      updated_at = now()
  where id = p_job_id
  returning * into v_job;

  if v_job.id is null then
    raise exception 'JOB_NOT_FOUND';
  end if;
  return v_job;
end;
$$;

create or replace function public.start_promotion(
  p_job_id uuid,
  p_external_id text,
  p_slot text,
  p_run_date date,
  p_score numeric,
  p_category text,
  p_cooldown_days integer
) returns public.promotions
language plpgsql
security definer
set search_path = public
as $$
declare
  v_promo public.promotions;
  v_last timestamptz;
begin
  select * into v_promo from public.promotions where job_id = p_job_id;
  if found then
    update public.promotions
    set status = 'selected',
        updated_at = now()
    where id = v_promo.id
    returning * into v_promo;
    return v_promo;
  end if;

  perform pg_advisory_xact_lock(hashtextextended(p_external_id, 0));

  select max(created_at) into v_last
  from public.promotions
  where external_id = p_external_id
    and status not in ('failed','skipped','dry_run')
    and created_at > now() - make_interval(days => p_cooldown_days);

  if v_last is not null then
    raise exception 'COOLDOWN_ACTIVE';
  end if;

  if exists (
    select 1 from public.promotions
    where external_id = p_external_id
      and run_date = p_run_date
      and status not in ('failed','skipped','dry_run')
  ) then
    raise exception 'ALREADY_TODAY';
  end if;

  insert into public.promotions (
    job_id, external_id, run_date, slot, status, score, category
  ) values (
    p_job_id, p_external_id, p_run_date, p_slot, 'selected', p_score, coalesce(p_category, '')
  )
  returning * into v_promo;

  return v_promo;
end;
$$;

create or replace function public.begin_publication(
  p_job_id uuid,
  p_platform text
) returns public.publications
language plpgsql
security definer
set search_path = public
as $$
declare
  v_pub public.publications;
begin
  if p_platform not in ('youtube','instagram') then
    raise exception 'INVALID_PLATFORM';
  end if;

  insert into public.publications (job_id, platform, status, attempt_count)
  values (p_job_id, p_platform, 'pending', 1)
  on conflict (job_id, platform) do update
    set attempt_count = public.publications.attempt_count + 1,
        status = case
                   when public.publications.status = 'published' then 'published'
                   else 'pending'
                 end,
        error = '',
        updated_at = now()
  returning * into v_pub;

  return v_pub;
end;
$$;

create or replace function public.finish_publication(
  p_job_id uuid,
  p_platform text,
  p_status text,
  p_post_id text default '',
  p_permalink text default '',
  p_error text default '',
  p_raw jsonb default '{}'::jsonb
) returns public.publications
language plpgsql
security definer
set search_path = public
as $$
declare
  v_pub public.publications;
begin
  if p_status not in ('published','failed','skipped','dry_run') then
    raise exception 'INVALID_PUBLICATION_STATUS';
  end if;

  update public.publications
  set status = case when status = 'published' then 'published' else p_status end,
      post_id = case when status = 'published' then post_id else coalesce(p_post_id, '') end,
      permalink = case when status = 'published' then permalink else coalesce(p_permalink, '') end,
      error = case when status = 'published' then '' else left(coalesce(p_error, ''), 2000) end,
      published_at = case
                       when status = 'published' then published_at
                       when p_status = 'published' then now()
                       else published_at
                     end,
      raw = case when status = 'published' then raw else coalesce(p_raw, '{}'::jsonb) end,
      updated_at = now()
  where job_id = p_job_id and platform = p_platform
  returning * into v_pub;

  if v_pub.id is null then
    raise exception 'PUBLICATION_NOT_FOUND';
  end if;
  return v_pub;
end;
$$;

create or replace function public.schema_status()
returns jsonb
language sql
security definer
set search_path = public
as $$
  select jsonb_build_object(
    'tables', (
      select jsonb_object_agg(name, to_regclass('public.' || name) is not null)
      from unnest(array[
        'products','product_research','jobs','promotions','videos',
        'publications','metrics','job_events','feed_imports','daily_reports'
      ]) as name
    ),
    'functions', (
      select jsonb_object_agg(name, to_regprocedure('public.' || signature) is not null)
      from (values
        ('claim_job', 'claim_job(date,text,text,integer,integer)'),
        ('heartbeat_job', 'heartbeat_job(uuid,text,integer)'),
        ('finish_job', 'finish_job(uuid,text,jsonb)'),
        ('fail_job', 'fail_job(uuid,text,integer)'),
        ('start_promotion', 'start_promotion(uuid,text,text,date,numeric,text,integer)'),
        ('begin_publication', 'begin_publication(uuid,text)'),
        ('finish_publication', 'finish_publication(uuid,text,text,text,text,text,jsonb)'),
        ('schema_status', 'schema_status()')
      ) as f(name, signature)
    )
  );
$$;

-- ---------------------------------------------------------------------------
-- Access control
-- ---------------------------------------------------------------------------

alter table public.products enable row level security;
alter table public.product_research enable row level security;
alter table public.jobs enable row level security;
alter table public.promotions enable row level security;
alter table public.videos enable row level security;
alter table public.publications enable row level security;
alter table public.metrics enable row level security;
alter table public.job_events enable row level security;
alter table public.feed_imports enable row level security;
alter table public.daily_reports enable row level security;

revoke all on function public.claim_job(date,text,text,integer,integer) from public, anon, authenticated;
revoke all on function public.heartbeat_job(uuid,text,integer) from public, anon, authenticated;
revoke all on function public.finish_job(uuid,text,jsonb) from public, anon, authenticated;
revoke all on function public.fail_job(uuid,text,integer) from public, anon, authenticated;
revoke all on function public.start_promotion(uuid,text,text,date,numeric,text,integer) from public, anon, authenticated;
revoke all on function public.begin_publication(uuid,text) from public, anon, authenticated;
revoke all on function public.finish_publication(uuid,text,text,text,text,text,jsonb) from public, anon, authenticated;
revoke all on function public.schema_status() from public, anon, authenticated;

grant execute on function public.claim_job(date,text,text,integer,integer) to service_role;
grant execute on function public.heartbeat_job(uuid,text,integer) to service_role;
grant execute on function public.finish_job(uuid,text,jsonb) to service_role;
grant execute on function public.fail_job(uuid,text,integer) to service_role;
grant execute on function public.start_promotion(uuid,text,text,date,numeric,text,integer) to service_role;
grant execute on function public.begin_publication(uuid,text) to service_role;
grant execute on function public.finish_publication(uuid,text,text,text,text,text,jsonb) to service_role;
grant execute on function public.schema_status() to service_role;

-- Public read is required so Instagram can fetch the MP4 during Reel processing.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'affiliate-videos',
  'affiliate-videos',
  true,
  104857600,
  array['video/mp4']
)
on conflict (id) do update
set public = true,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;
