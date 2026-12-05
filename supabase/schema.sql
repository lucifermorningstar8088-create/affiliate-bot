create extension if not exists pgcrypto;

create table if not exists public.product_posts (
  id uuid primary key default gen_random_uuid(),
  external_id text not null,
  slot text not null check (slot in ('morning','noon','evening')),
  score numeric not null default 0,
  status text not null default 'queued',
  video_path text not null default '',
  affiliate_url text not null default '',
  detail text not null default '',
  created_at timestamptz not null default now()
);

create index if not exists product_posts_external_created_idx
  on public.product_posts (external_id, created_at desc);
create index if not exists product_posts_created_idx
  on public.product_posts (created_at desc);

alter table public.product_posts enable row level security;
-- Service-role key is server-only. Never expose it in client apps.

-- Public video URLs are needed by Meta's Reel publishing API.
-- Keep uploads limited to the server-side service role.
insert into storage.buckets (id, name, public)
values ('affiliate-videos', 'affiliate-videos', true)
on conflict (id) do update set public = true;
