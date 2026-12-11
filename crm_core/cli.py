"""Management commands.

uv run python -m crm_core.cli seed                 # permissions + default roles
uv run python -m crm_core.cli create-admin --email admin@example.com --password secret123
uv run python -m crm_core.cli demo --contacts 50 --deals 30   # fake data (dev only)
uv run python -m crm_core.cli sync [--once] [--system odoo]    # send queued sync jobs
"""

import argparse
import getpass
import random
import sys
import time

from sqlalchemy import select

from crm_core.config import get_settings
from crm_core.db import get_session_factory, set_actor
from crm_core.modules import load_modules


def _modules():
    return load_modules(get_settings().enabled_modules_list)


def cmd_seed(_: argparse.Namespace) -> None:
    from crm_core.iam import service

    with get_session_factory()() as db:
        set_actor(db, None, "cli:seed")  # audit log: no user, made by this command
        service.seed(db, _modules())
    print("Permissions and default roles are up to date.")


def cmd_create_admin(args: argparse.Namespace) -> None:
    from crm_core.iam import service
    from crm_core.iam.models import Role

    password = args.password or getpass.getpass("Password: ")
    with get_session_factory()() as db:
        set_actor(db, None, "cli:create-admin")
        service.seed(db, _modules())
        admin_role = db.scalar(select(Role).where(Role.name == service.ADMIN_ROLE))
        try:
            user = service.create_user(
                db,
                email=args.email,
                full_name=args.name,
                password=password,
                roles=[admin_role] if admin_role else [],
                is_superuser=True,
            )
        except service.IamError as exc:
            sys.exit(f"Error: {exc}")
    print(f"Superuser created: {user.email}")


def cmd_demo(args: argparse.Namespace) -> None:
    if get_settings().environment not in {"dev", "test"}:
        sys.exit("Refusing to create demo data outside dev.")
    from faker import Faker

    from crm_core.contacts.models import Contact, ContactKind
    from crm_core.iam import service
    from crm_core.iam.models import Role, User
    from crm_core.pipeline.models import Deal, DealStageHistory, Pipeline
    from crm_core.pipeline.service import apply_stage_status

    fake = Faker(["fr_FR"])
    with get_session_factory()() as db:
        set_actor(db, None, "cli:demo")
        service.seed(db, _modules())
        agent_role = db.scalar(select(Role).where(Role.name == "agent"))
        agents = list(db.scalars(select(User).where(User.email.like("agent%@demo.example.com"))))
        for i in range(len(agents) + 1, 4):
            agents.append(
                service.create_user(
                    db,
                    email=f"agent{i}@demo.example.com",
                    full_name=fake.name(),
                    password="password123",
                    roles=[agent_role],
                )
            )
        companies = []
        for _ in range(max(1, args.contacts // 10)):
            company = Contact(
                kind=ContactKind.COMPANY,
                name=fake.company(),
                email=fake.company_email(),
                phone=fake.phone_number(),
                city=fake.city(),
                owner_id=random.choice(agents).id,
            )
            db.add(company)
            companies.append(company)
        db.flush()
        people = []
        for _ in range(args.contacts):
            first, last = fake.first_name(), fake.last_name()
            person = Contact(
                kind=ContactKind.PERSON,
                name=f"{first} {last}",
                first_name=first,
                last_name=last,
                email=fake.email(),
                mobile=fake.phone_number(),
                city=fake.city(),
                company_id=random.choice(companies).id if random.random() < 0.3 else None,
                owner_id=random.choice(agents).id,
            )
            db.add(person)
            people.append(person)
        db.flush()

        pipeline = db.scalar(
            select(Pipeline).where(Pipeline.is_default.is_(True), Pipeline.deleted_at.is_(None))
        )
        for _ in range(args.deals if pipeline and people else 0):
            contact = random.choice(people)
            stage = random.choice(pipeline.stages)
            deal = Deal(
                title=f"{fake.catch_phrase()} - {contact.name}",
                value=random.randrange(5_000, 500_000, 500),
                currency=get_settings().default_currency.upper(),
                contact_id=contact.id,
                pipeline_id=pipeline.id,
                stage_id=stage.id,
                owner_id=contact.owner_id,
                created_by_id=contact.owner_id,
                expected_close_date=fake.date_between("-30d", "+90d"),
            )
            apply_stage_status(deal, stage)
            db.add(deal)
            db.flush()
            db.add(DealStageHistory(deal_id=deal.id, to_stage_id=stage.id))
        db.commit()
    print("Demo data created. Agents: agent1..3@demo.example.com / password123")


def cmd_sync(args: argparse.Namespace) -> None:
    from crm_core.integrations import worker

    settings = get_settings()
    _modules()  # registers the sync adapters of the enabled modules
    adapters = worker.build_adapters(settings, args.system)
    if not adapters:
        print("No sync adapter is enabled" + (f" for '{args.system}'." if args.system else "."))
        return
    print(f"Syncing with {', '.join(sorted(adapters))}.")
    try:
        while True:
            summary = worker.run_once(get_session_factory(), adapters, settings, limit=args.limit)
            if summary.total or args.once:
                print(f"Sync: {summary}.", flush=True)
            if args.once:
                return
            if summary.total < args.limit:  # queue drained: wait for new jobs
                time.sleep(settings.sync_poll_seconds)
    except KeyboardInterrupt:
        print("Sync worker stopped.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="crm")
    sub = parser.add_subparsers(required=True)

    sub.add_parser("seed", help="Sync permissions and default roles").set_defaults(func=cmd_seed)

    admin = sub.add_parser("create-admin", help="Create a superuser")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", default="Administrator")
    admin.add_argument("--password", help="Prompted if omitted")
    admin.set_defaults(func=cmd_create_admin)

    demo = sub.add_parser("demo", help="Create fake agents, contacts and deals (dev only)")
    demo.add_argument("--contacts", type=int, default=50)
    demo.add_argument("--deals", type=int, default=30)
    demo.set_defaults(func=cmd_demo)

    sync = sub.add_parser("sync", help="Send queued changes to external systems (worker)")
    sync.add_argument("--once", action="store_true", help="Process due jobs once and exit")
    sync.add_argument("--system", help="Only this external system")
    sync.add_argument("--limit", type=int, default=100, help="Jobs per batch")
    sync.set_defaults(func=cmd_sync)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
