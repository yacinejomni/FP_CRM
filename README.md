# CRM Core — backend

Reusable CRM backend: a generic **core** (users, permissions, contacts, …) plus pluggable
**business modules** (`modules/real_estate`, …). A new CRM project = same core + a different
`ENABLED_MODULES` list. Stack: FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL · uv · Docker.

## Quick start (Docker — recommended, works the same on Windows)

```bash
cp .env.example .env            # Windows PowerShell: copy .env.example .env
docker compose up --build       # API + Postgres, migrations and seed run automatically
```

Then, in a second terminal:

```bash
docker compose exec api python -m crm_core.cli create-admin --email admin@example.com
docker compose exec api python -m crm_core.cli demo --contacts 50 --deals 30   # fake data
docker compose exec api pytest
```

- Swagger UI: http://localhost:8000/api/docs (click **Authorize**, log in with your admin)
- OpenAPI spec: http://localhost:8000/api/openapi.json
- Demo agents: `agent1@demo.example.com` … `agent3@demo.example.com` / `password123`

**Windows notes**
- Use Docker Desktop with the WSL 2 backend. Hot reload works through polling
  (`WATCHFILES_FORCE_POLLING` is already set in `docker-compose.yml`).
- Port 5432 already taken (a local Postgres)? Change the `db` port mapping to `"5433:5432"`.
- `.gitattributes` forces LF line endings, so files edited on Windows still run in Linux.

## Running without Docker for the API (optional)

```bash
docker compose up -d db
uv sync
uv run alembic upgrade head
uv run python -m crm_core.cli seed   # done at startup in Docker; by hand here
uv run uvicorn crm_core.main:app --reload
uv run pytest
```

## Project structure

```
crm_core/                  # THE CORE — generic, never imports from modules/
  config.py                # settings from env / .env
  db.py                    # engine, Base (naming conventions), DbSession dependency
  mixins.py                # UUIDPrimaryKey, Timestamped, SoftDelete, Owned, CreatedBy, CustomData
  events.py                # in-process event bus (contact.created, ...)
  modules.py               # CRMModule + loader (dependencies, permissions, roles, record types)
  main.py                  # create_app(): loads modules, mounts their routers under /api
  cli.py                   # seed, create-admin, demo
  common/pagination.py     # Page[T], PageParams, paginate()
  iam/                     # users, JWT auth, roles, permissions, record scoping
  custom_fields/           # admin-defined fields per record type, validates custom_data
  audit/                   # audit log: every change to Audited models, same transaction
  integrations/            # external ids, sync outbox + worker, adapter interface
  tags/                    # tags on any record type, ?tag= filters
  records.py               # record access registry: "can this user see that record?"
  activities/              # notes, tasks, calls, meetings; my tasks; record timeline
  attachments/             # files on any record or activity; FileStorage (local folder)
  contacts/                # people + companies  <-- REFERENCE PATTERN for new features
  pipeline/                # pipelines, stages, deals, stage history, kanban
modules/
  real_estate/             # business module (placeholder until client requirements)
migrations/                # Alembic
tests/                     # pytest, real Postgres, each test rolled back
```

## The rules

1. **`crm_core` never imports from `modules/`.** Enforced by `uv run lint-imports` (and CI).
   If the core needs to "tell" a module something, it emits an event.
2. **Never add client-specific columns to core tables.** Options, in order:
   module-owned table linked by FK → `custom_data` JSONB → (if every client needs it) a real
   core column, added properly.
3. **Business logic goes in `service.py`**, not in routers. Routers only map HTTP ↔ service.
4. **Every route is protected with `require("<permission>")`** and every permission is
   declared in a `CRMModule`. A test fails if a router uses an undeclared permission.
5. **One feature = one package** with `models.py → schemas.py → service.py → router.py`
   and a `module = CRMModule(...)` in `__init__.py`. Copy `crm_core/contacts/`.
6. **Model change ⇒ migration in the same PR.** CI runs `alembic check`.
7. **`custom_data` is always validated.** A feature with `CustomData` declares its record
   type (`CRMModule.record_types`) and calls `clean_custom_data()` on create and update.
8. **Never call an external system from a request or an event handler.** Write an adapter
   and let the outbox + `sync` worker send the changes (see Integrations).
9. **A record type others can point to declares its access.** The owning module sets
   `record_access` so tags, activities and attachments can check visibility without
   importing it (see Record access).

## Permissions model

- Permission codes: `<resource>.<action>` — `contacts.read`, `contacts.update`, …
- `<resource>.view_all`: without it, users only see records they **own** (`owner_id`).
  Apply it with `scope_to_owner(stmt, Model, principal, "x.view_all")`.
- Default roles (`admin`, `manager`, `agent`) and their grants are declared by modules
  (`default_roles`, wildcards allowed) and created by `seed`, which runs at every container
  start, right after `alembic upgrade head`. Seeding only **adds** grants; it never removes
  what an admin changed.
- `admin` role always gets every permission. `is_superuser` bypasses all checks.

## Adding a feature or module

Core feature (useful to every CRM, e.g. `pipeline`):
1. Create `crm_core/pipeline/` following the contacts pattern.
2. Add `"crm_core.pipeline"` to `CORE_MODULE_PATHS` in `crm_core/modules.py`.
3. `uv run alembic revision --autogenerate -m "pipeline"` → review the file.
4. Restart the API container (`docker compose restart api`): it applies the migration and runs
   `seed` (new permissions, default grants, `on_seed` data). Hot reload alone does neither.

Business module (client-specific, e.g. `real_estate`):
1. Work in `modules/real_estate/`, prefix tables with `re_`.
2. Enable it with `ENABLED_MODULES=real_estate`.
3. Same migration step, then restart the API container.

> Migrations: there is one migration history for now. Tables of a module stay in the DB
> even if a deployment disables it (autogenerate is configured to never drop them).
> We'll move to per-module migration branches if/when that becomes a problem.

## Pipeline

- `GET /api/pipelines` lists pipelines with their ordered stages; `seed` creates a default
  "Sales" pipeline (New → Qualified → Proposal → Negotiation → Won / Lost) on an empty DB.
- A deal's `status` (`open` / `won` / `lost`), `closed_at` and `lost_reason` follow its
  stage's `is_won` / `is_lost` flags. Change the stage only with `POST /api/deals/{id}/move`
  (`{"stage_id": ..., "lost_reason": ...}`): it records `GET /api/deals/{id}/history` and
  emits `deal.stage_changed`. `PATCH /api/deals/{id}` rejects `stage_id`.
- `GET /api/pipelines/{id}/kanban?deals_per_stage=50` returns one column per stage with
  `count` and per-currency `totals` over every visible deal, and the first deals.
- Deals without a `currency` use the `DEFAULT_CURRENCY` setting. Money values are strings
  in JSON (`"1500.00"`), so the frontend never loses precision.

## Custom fields

Admins (`custom_fields.manage`, admin role only) define extra fields per **record type**:
`key`, `label`, `field_type` (`text`, `number`, `boolean`, `date` as `YYYY-MM-DD`, `choice`),
`required`, `options` (choice: `[{"value", "label"}]`), position and `is_active`. Values are
stored in the record's `custom_data`.

- Record types are declared by the modules that own them:
  `CRMModule(..., record_types={"property": "Property"})`. `GET /api/custom-fields/record-types`
  lists them; custom_fields never imports those modules.
- **Forms:** `GET /api/custom-fields/forms/{record_type}` returns the active fields in order
  (`custom_fields.read`, granted to managers and agents).
- **Validation:** types, required fields, choice values and unknown keys are checked on create
  and update. Errors are a 422 in FastAPI's format, e.g.
  `{"detail": [{"loc": ["body", "custom_data", "budget"], "msg": "Must be a number",
  "type": "custom_field.number", "input": "abc"}]}`, all errors at once.
- **PATCH merges `custom_data`:** keys sent are set, keys left out are kept, `null` removes a
  value; required fields are checked on the merged result.
- **Existing values are never erased by a definition change:** values of a deactivated or
  deleted field stay on the record (kept on update, removable with `null`, not changeable);
  a newly required field is enforced on the next write to `custom_data`; a removed choice
  option is accepted while the value does not change. `field_type` and `key` are immutable,
  and a deleted field's key is never reused.

## Audit log

Every create, update and delete of a model using the `Audited` mixin is written to
`audit_log`: record type and id, action, who (`actor_id` + `source`), when, and the changed
fields with old and new values (`custom_data` key by key, many-to-many collections as
added/removed ids).

- **Same transaction, never lost:** session hooks (`crm_core/audit/listeners.py`) add the
  entries during the flush, so they commit or roll back with the change. The after-commit
  event bus is not involved.
- **New models:** add `Audited` (and `__audit_type__ = "property"`); nothing to change in
  `crm_core/audit`. Use the ORM: bulk `update()`/`delete()`/`insert()` on audited models
  would skip the hooks, so they raise `AuditError`.
- **Secrets:** list columns in `__audit_exclude__` (`User` excludes `hashed_password`);
  names containing password/secret/token/api_key are excluded anyway. A change is
  recorded as `{"redacted": true}`, never with values.
- **Who:** the authenticated user for API calls (`source="api"`), no user for the CLI
  (`cli:seed`, `cli:demo`, `cli:create-admin`) and other code (`system`).
- **Values:** Decimal → `"1500.00"`, dates and datetimes → ISO strings, UUID → string,
  enums → their value. An unsupported value refuses the whole change with a clear error
  (HTTP 500 "The change was not saved…") instead of saving it without its entry.
- **Read (`audit.read`, managers and admins):** `GET /api/audit` (filters: `record_type`,
  `record_id`, `actor_id`, `action`, `source`, `since`, `until`), `GET
  /api/audit/{record_type}/{record_id}`, `GET /api/audit/record-types`. Newest first,
  paginated. There are no write routes, and the ORM refuses to modify or delete entries.

## Record access

Tags, activities and attachments point to records of any type (`record_type` +
`record_id`). They must not import contacts or pipeline, yet must hide records the user
cannot see. The module owning a record type declares who can see its records, as a
`SELECT` of visible ids:

```python
def visible_ids(principal: Principal) -> Select:  # crm_core/contacts/service.py
    if not principal.has("contacts.read"):
        return select(Contact.id).where(false())
    return _visible(principal).with_only_columns(Contact.id)  # live + owner scoping


module = CRMModule(..., record_access={"contact": service.visible_ids})
```

`crm_core/records.py` uses it: `ensure_visible(db, principal, "contact", id)` raises
`RecordNotFound` (→ 404, same answer for missing, deleted or someone else's records), and
`visible_clause()` filters whole lists in SQL. A new record type (e.g. `property` in
`modules/real_estate`) only adds `record_access` to its module.

## Tags

Tags (`crm_core/tags/`) have a name (unique ignoring case) and a colour, and can be put on
any record type with declared access.

- **Permissions:** `tags.manage` (managers: create, rename, recolour, delete),
  `tags.apply` and `tags.read` (agents too, on records they can see).
- **Endpoints:** `GET/POST /api/tags`, `PATCH/DELETE /api/tags/{id}`;
  `GET/PUT /api/tags/records/{record_type}/{record_id}` (PUT replaces the set),
  `POST/DELETE /api/tags/records/{record_type}/{record_id}/{tag_id}`.
- **Filters:** `?tag=<id>` (repeatable: records having all of them) on contacts, deals and
  the kanban. Features call `tags.service.filter_by_tags()`.
- **In responses:** contacts and deals have `tags`, a read-only relationship declared with
  `tagged_relationship("contact", "Contact")` and loaded with `selectinload` in lists
  (one query per page, not per record).
- **Deleting a tag** removes it from every record (database cascade) and emits
  `tag.deleted` with the number of records untagged. Tags are audited; taggings are not
  (they keep who and when, and emit `record.tagged` / `record.untagged`).

## Activities

Notes, tasks, calls and meetings (`crm_core/activities/`), in one table with a `type`.

- **Fields:** subject (required except for notes, which need a body), body, linked record
  (`record_type` + `record_id`, required except for tasks), assignee (tasks and meetings
  default to you; assigning someone else needs `activities.assign`). Tasks and meetings
  have `due_at` / `done_at`; calls have direction, outcome and duration. A field that
  doesn't belong to the type is a 422. The type and the linked record never change.
- **Who sees an activity:** `activities.view_all`, or anyone who can see its record, is its
  assignee, or created it.
- **Endpoints (`activities.*`):** `GET/POST /api/activities` (filters `type`, `record_type`,
  `record_id`, `assignee_id`, `open`), `GET/PATCH/DELETE /api/activities/{id}`,
  `POST /api/activities/{id}/complete` and `/reopen` (tasks and meetings),
  `GET /api/activities/my-tasks?tz=Africa/Tunis` (your open tasks: `overdue`, `today`,
  `upcoming`, `no_due_date`; default timezone `DEFAULT_TIMEZONE`),
  `GET /api/activities/timeline/{record_type}/{record_id}` (newest first).
- **Events:** `activity.created/updated/deleted`, `task.completed/reopened`,
  `meeting.completed/reopened`. Activities are audited. Reminders come later.

## Attachments

Files on any record type with declared access, activities included
(`crm_core/attachments/`).

- **Endpoints:** `POST /api/attachments/records/{record_type}/{record_id}` (multipart field
  `file`), `GET` the same path (list), `GET /api/attachments/{id}/download`,
  `DELETE /api/attachments/{id}` (soft delete: the file is kept). Same visibility as the
  record: someone else's file is a 404. Permissions `attachments.read/create/delete`.
- **Limits:** `ATTACHMENT_MAX_BYTES` (default 10 MB, 413 above) and
  `ATTACHMENT_ALLOWED_TYPES` (extensions; default includes iPhone photos `heic`/`heif`;
  415 otherwise). HTML, SVG and scripts are refused even if listed. The stored content type
  comes from the extension, never from the browser, and downloads are always sent as
  `attachment` with `nosniff`. Uploads are received in full before the size check: in
  production also cap the request body at the reverse proxy (e.g. nginx
  `client_max_body_size`).
- **Storage:** `FileStorage` interface (`save`, `open`, `delete`); `LocalFileStorage` writes
  under `STORAGE_LOCAL_PATH`, the `attachments` Docker volume. An S3-compatible storage can
  be added behind the same interface.

### Backups: database and attachments together

The database holds each attachment's row (name, size, checksum, storage key); the
`attachments` volume holds the bytes. **Back them up together, at the same moment, and
restore them together.** Restoring one without the other breaks attachments: rows whose
file is gone (downloads answer 404 "The file is missing from storage" and log an error),
or files no row points to (wasted space, invisible in the app). Each row's `sha256` lets
you check a restored file.

## Integrations (external systems)

`crm_core/integrations/` links core records to their ids in external systems (Odoo later)
and sends changes reliably. No system is built in: a business module provides an adapter.

```python
class OdooAdapter:  # implements crm_core.integrations.adapters.SyncAdapter
    system = "odoo"
    record_types = frozenset({"contact", "deal"})

    def __init__(self, settings): ...
    def push(self, ctx, record) -> str: ...  # create (ctx.external_id None) or update
    def delete(self, ctx) -> None: ...


module = CRMModule(name="odoo", ..., sync_adapters=[OdooAdapter])
```

- **Outbox, same transaction:** a flush hook queues a `sync_outbox` job for every change to
  an `Audited` record of a handled record type, so a committed change is never lost. Edits
  made before the next sync are merged into the record's `pending` job.
- **Worker:** `python -m crm_core.cli sync` (`--once`, `--system odoo`). Jobs are processed
  oldest first. A job is claimed (`processing`, committed) before the adapter call, so a
  change made meanwhile gets a new job; a job stuck in `processing` after a crash is claimed
  again after `SYNC_CLAIM_TIMEOUT_SECONDS`. No Docker service yet: it comes with the first
  real adapter.
- **At least once, current state:** the adapter receives the record as it is when the job
  runs (a deleted record → `delete`), so a job sent twice is harmless. `push` must be
  idempotent: store `ctx.link_id` on the external record and look it up before creating.
- **Errors:** `SyncError` → retried after 30s, 60s, 120s… (max 1h, `SYNC_*` settings), up
  to `SYNC_MAX_ATTEMPTS`; `PermanentSyncError` → fails now. A failed job marks the link
  `error` and emits `integration.sync_failed`.
- **Dependencies:** a deal needs its contact's external id: use
  `ctx.require_external_id("contact", deal.contact_id)`, which raises `SyncError` until the
  contact is synced, so the deal's job is retried.
- **Read (`integrations.read`, admins only):** `GET /api/integrations/status` (queue counts
  per system), `GET /api/integrations/refs/{record_type}/{record_id}` (a record's links),
  `GET /api/integrations/outbox` (filters: `status`, `system`, `record_type`, `record_id`).

## Events

```python
from crm_core.events import bus


def notify_owner(event):  # event.name, event.payload
    ...


module = CRMModule(..., on_load=lambda: bus.subscribe("contact.created", notify_owner))
```

Handlers run after the commit, synchronously; a failing handler is logged and never breaks
the request, so a handler can miss events: never use them to sync with an external system
(see Integrations).

## Frontend (Next.js) client

Generate typed API code from the OpenAPI spec instead of writing types by hand:

```bash
npx openapi-typescript http://localhost:8000/api/openapi.json -o src/lib/api/schema.d.ts
# or a full client with hooks: npx orval (input: the same URL)
```

Operation ids are clean (`contacts_list_contacts`, `auth_login`, …). Use `GET /api/modules`
to build the menu from the modules enabled in the deployment.

## Roadmap (core)

| Status | Item |
|---|---|
| ✅ | Project setup, Docker, config, DB, mixins, Alembic, CI |
| ✅ | IAM: JWT auth, users, roles, permissions, owner scoping |
| ✅ | Module system + event bus |
| ✅ | Contacts (people/companies, search, pagination, soft delete) |
| ✅ | Pipeline: pipelines, stages, deals, stage history, kanban, default pipeline seed |
| ✅ | Custom fields: definitions per record type, `custom_data` validation (contacts, deals) |
| ✅ | Tags: case-insensitive names, colours, on any record type, `?tag=` filters |
| ✅ | Activities: notes, tasks, calls, meetings; my tasks; record timeline |
| ✅ | Attachments: files on any record or activity, size/type limits, local storage |
| ⬜ | Reminders and notifications for tasks and meetings |
| ⬜ | S3-compatible attachment storage; purge of soft-deleted files |
| ✅ | Audit log: same-transaction entries for `Audited` models, old/new values, read API |
| ✅ | Integrations: `external_refs`, adapter interface, sync outbox + worker with retries |
| ⬜ | Odoo adapter (`modules/odoo`, JSON-2 API) + `sync` worker service in Docker |
| ⬜ | Refresh tokens / httpOnly cookie auth for Next.js |
| ⬜ | Production Dockerfile (`uv sync --no-dev`, non-root user) |

## Useful commands

```bash
uv run pytest                          # tests
uv run ruff check . && uv run ruff format .
uv run lint-imports                    # core/module boundary
uv run alembic revision --autogenerate -m "message"
uv run alembic upgrade head
uv run python -m crm_core.cli seed
```
