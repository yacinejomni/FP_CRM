# CRM Core backend

Reusable CRM backend for the company: a generic **core** (`crm_core/`) plus pluggable
**business modules** (`modules/`). First client: a real estate company whose requirements are
NOT known yet. Build only what every CRM needs; nothing real-estate-specific goes in the core.
A Next.js frontend (separate repo) consumes this API; an Odoo integration may come later.

Stack: Python 3.13, FastAPI, SQLAlchemy 2 (sync, `Mapped[]` style), Alembic, PostgreSQL 16,
Pydantic v2, uv, Docker Compose. Two developers (brothers) work on it; the dev machine is Windows.

## Commands

Run inside Docker (`docker compose exec api <cmd>`) or locally with `uv run <cmd>`:

```bash
pytest                                        # tests (real Postgres: TEST_DATABASE_URL)
ruff check . && ruff format .                 # lint + format
lint-imports                                  # core must not import modules/
alembic revision --autogenerate -m "message"  # after any model change, then REVIEW the file
alembic upgrade head
alembic check                                 # fails if models and migrations differ
python -m crm_core.cli seed                   # sync permissions + default roles
python -m crm_core.cli demo --contacts 50 --deals 30  # fake data (dev only)
```

Before saying a task is done, run: `ruff check . && ruff format --check . && lint-imports && pytest && alembic check`.

## Architecture

- `crm_core/modules.py` — `CRMModule` (name, depends, routers, permissions, default_roles,
  record_types, on_load, on_seed) + `load_modules()`. `on_seed(db)` hooks run at `seed`, in
  dependency order, and must be idempotent (e.g. the default pipeline). Core features are
  listed in `CORE_MODULE_PATHS`; business modules are loaded from `ENABLED_MODULES`.
- `crm_core/main.py` — `create_app(settings)` mounts every module's routers under `/api`.
- `crm_core/db.py` — `Base` (naming convention), `get_db`, `DbSession` dependency.
- `crm_core/mixins.py` — `UUIDPrimaryKey`, `Timestamped`, `SoftDelete`, `Owned` (owner_id),
  `CreatedBy`, `CustomData` (JSONB). Compose them on models.
- `crm_core/events.py` — `bus.emit("contact.created", id=..., by=...)` after commit;
  `bus.subscribe("contact.*", handler)`. Handler errors are logged, never raised.
- `crm_core/iam/` — users, JWT login, roles, permissions. `require("x.read")` dependency
  returns a `Principal`; `scope_to_owner(stmt, Model, principal, "x.view_all")` = record rule.
- `crm_core/custom_fields/` — admin-defined fields per record type (text, number, boolean,
  date, choice). `clean_custom_data(db, record_type, changes, current=...)` validates and
  merges `custom_data`; routers turn `CustomDataInvalid` into a 422 (FastAPI error format).
  Never imports the features that use it (lint-imports contract).
- `crm_core/contacts/` — **the reference pattern. Copy it for every new feature.**
- `crm_core/pipeline/` — pipelines, stages, deals, stage history, kanban. Deal status /
  closed_at / lost_reason are derived from stage flags by `apply_stage_status()`; stage
  changes only through `move_deal()`.
- `crm_core/common/pagination.py` — `Page[T]`, `PageParams`, `paginate()`.

## Rules (non-negotiable)

1. `crm_core` never imports from `modules/` (enforced by `lint-imports`). Core → module
   communication goes through events.
2. No client-specific columns in core tables. Use a module-owned table linked by FK, or
   `custom_data`.
3. One feature = one package: `models.py` → `schemas.py` → `service.py` → `router.py`, and
   `module = CRMModule(...)` in `__init__.py`. Business logic in `service.py`; routers only map
   HTTP ↔ service and service exceptions → HTTP errors.
4. Every route uses `require("<resource>.<action>")`, and every permission is declared in its
   `CRMModule.permissions`. A test fails on undeclared permissions. Add sensible
   `default_roles` grants (manager / agent).
5. Records owned by users use `Owned`; list/get queries go through `scope_to_owner` with a
   `<resource>.view_all` permission. Someone else's record returns 404, not 403.
6. Soft delete (`SoftDelete`) for business records; queries filter `deleted_at IS NULL`.
7. Emit events after commit for create/update/delete (`<entity>.created`, etc.).
8. Model change ⇒ Alembic migration in the same change, reviewed by hand.
9. Tests for every feature: happy path, permission/scoping rules, at least one error case.
   Tests use the fixtures in `tests/conftest.py` (`client`, `db`, `make_user`, `auth`).
10. Tables of business modules are prefixed (`re_` for real_estate).
11. Use `native_enum=False` for enums (VARCHAR), UUID primary keys, timezone-aware datetimes.
12. Every model using `CustomData` declares its record type in `CRMModule.record_types`
    (`{"deal": "Deal"}`) and its service calls `clean_custom_data()` on create and update
    (PATCH: merge semantics, pass `current=record.custom_data`); its router maps
    `CustomDataInvalid` to 422. Never write `custom_data` without validating it.

## Status and next steps

Done: foundation, IAM (users, roles, permissions, owner scoping), module system, event bus,
contacts, pipeline, custom fields. 62 tests passing.

To build next (in this order unless told otherwise):

1. ✅ **Pipeline** (`crm_core/pipeline/`): `Pipeline` (name, is_default), `Stage` (pipeline,
   name, position, probability, is_won/is_lost flags), `Deal` (title, value, currency,
   contact_id, owner, stage, status open/won/lost derived from stage, expected_close_date,
   custom_data), `DealStageHistory` (deal, from/to stage, changed_by, changed_at). Endpoints:
   CRUD, move deal to stage (`deal.stage_changed` event), reorder stages, kanban endpoint
   (deals grouped by stage with counts and value totals). Seed a default pipeline.
2. **Tags**: `Tag` + polymorphic `Tagging(entity_type, entity_id)`; filter lists by tag.
3. **Activities**: notes, tasks (due date, assignee, done), calls, attachments — polymorphic
   (`entity_type`, `entity_id`); "my tasks" endpoint. Validate that the target entity exists
   and is visible to the user.
4. ✅ **Custom fields**: field definitions per entity type (text, number, boolean, date,
   choice); validate `custom_data` on create/update.
5. **Audit log**: subscribe to events; store who/what/when/changed fields; read per record.
6. **Integrations**: `ExternalRef(entity_type, entity_id, system, external_id, synced_at)` +
   an adapter `Protocol`. No real Odoo calls yet (Odoo 19+ external API is JSON-2).

For each: plan first, then implement following the contacts pattern, add the migration,
add tests, update the README roadmap.

## Gotchas

- Windows: Docker Desktop (WSL 2). Hot reload relies on `WATCHFILES_FORCE_POLLING`.
  Keep LF line endings (`.gitattributes`).
- Emails: `EmailStr` on input schemas only; test emails use `@example.com`
  (`.local` is rejected by the validator).
- `Page` uses PEP 695 generics: `class Page[T](BaseModel)`.
- Alembic autogenerate never drops tables missing from the models (`include_object` in
  `migrations/env.py`), so disabled modules keep their tables.
