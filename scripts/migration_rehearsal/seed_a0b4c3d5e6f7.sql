-- Representative data for a DISPOSABLE database at the live revision a0b4c3d5e6f7.
-- psql -v n=<rows> -f seed_a0b4c3d5e6f7.sql
-- "Hot" tables (written on every request / login / agent step) get n rows; the
-- rest scale from it. Every table touched by a pending migration is populated,
-- including rows that pending UPDATE backfills match.
\set ON_ERROR_STOP on
select set_config('seed.n', :'n', false);
begin;
create temp table k as select greatest((:n)::int, 100) as n;

insert into users (username, password_hash, is_active, role)
select 'seed_user_'||g, '!seed', true, case when g % 50 = 0 then 'admin' else 'user' end
from generate_series(1, (select n/100 from k) + 10) g;

insert into workspaces (owner_id, name)
select id, 'ws '||id from users;
insert into projects (workspace_id, owner_id, name)
select w.id, w.owner_id, 'proj '||w.id||'-'||p from workspaces w, generate_series(1,2) p;
insert into project_members (project_id, user_id, role) select id, owner_id, 'owner' from projects;
insert into workspace_members (workspace_id, user_id, role) select id, owner_id, 'owner' from workspaces;

insert into conversations (user_id, title, project_id)
select p.owner_id, 'conv '||g, p.id
from generate_series(1, (select n/10 from k)) g
join projects p on p.id = 1 + (g % (select count(*) from projects));
insert into messages (conversation_id, role, content, status)
select c.id, case when r = 1 then 'user' else 'assistant' end, repeat('lorem ipsum ', 20), 'completed'
from conversations c, generate_series(1, 2) r
limit (select n from k);
insert into executions (id, conversation_id, user_id, status, selected_agent_id, selected_model)
select id, id, user_id, 'completed', 'general', 'test/model' from conversations;

insert into refresh_tokens (user_id, token_hash, token_family_id, expires_at, rotated_at, revoked_at)
select 1 + (g % (select count(*) from users)), md5('rt'||g)||md5('x'||g), md5('fam'||(g/5)),
       now() + interval '30 days', case when g % 3 = 0 then now() end, case when g % 7 = 0 then now() end
from generate_series(1, (select n from k)) g;

insert into audit_logs (actor_user_id, action, resource_type, resource_id, outcome, request_id, ip_address, details)
select 1 + (g % (select count(*) from users)), 'auth.login', 'user', g::text,
       (array['success','failure','denied'])[1 + g % 3], md5(g::text), '10.0.0.1', jsonb_build_object('g', g)
from generate_series(1, (select n from k)) g;

insert into memories (user_id, project_id, kind, source, content, content_hash)
select p.owner_id, case when g % 2 = 0 then p.id end, (array['fact','preference','note','summary'])[1 + g % 4],
       case when g % 3 = 0 then 'agent' else 'user' end, 'memory '||g||' about topic '||(g % 97),
       md5('m'||g)
from generate_series(1, (select n from k)) g
join projects p on p.id = 1 + (g % (select count(*) from projects));

insert into project_files (project_id, user_id, filename, content_type, size_bytes, sha256, storage_key, status, extracted_text)
select p.id, p.owner_id, 'f'||g||'.txt', 'text/plain', 1000, md5('f'||g)||md5('g'||g),
       substr(md5('k'||g),1,2)||'/'||substr(md5('k'||g),3,2)||'/'||md5('k'||g), 'ready', repeat('text ', 50)
from generate_series(1, (select n/10 from k)) g
join projects p on p.id = 1 + (g % (select count(*) from projects));

insert into workflows (owner_id, project_id, name, description, definition, is_enabled)
select p.owner_id, p.id, 'wf '||g, '', '{"steps":[]}'::jsonb, true
from generate_series(1, (select n/100 from k) + 5) g
join projects p on p.id = 1 + (g % (select count(*) from projects));
insert into workflow_runs (workflow_id, user_id, status, trigger, input, definition)
select w.id, w.owner_id, (array['queued','running','completed','failed','cancelled'])[1 + g % 5],
       (array['manual','schedule'])[1 + g % 2], 'in', '{"steps":[]}'::jsonb
from generate_series(1, (select n/10 from k)) g
join workflows w on w.id = (select min(id) from workflows) + (g % (select count(*) from workflows));

insert into tool_approvals (execution_id, user_id, tool_id, risk_level, arguments, status, expires_at)
select e.id, e.user_id, 'web_search', 'high', '{}'::jsonb, (array['pending','approved','rejected','expired'])[1 + g % 4],
       now() + interval '1 hour'
from generate_series(1, (select n/10 from k)) g
join executions e on e.id = (select min(id) from executions) + (g % (select count(*) from executions));

insert into sandboxes (project_id, user_id, status, runtime, command)
select p.id, p.owner_id, (array['completed','failed','timed_out','terminated'])[1 + g % 4],
       (array['python','node'])[1 + g % 2], 'print(1)'
from generate_series(1, (select n/10 from k)) g
join projects p on p.id = 1 + (g % (select count(*) from projects));
commit;
analyze;
