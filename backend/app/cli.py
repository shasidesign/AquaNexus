import getpass
import sys

from pydantic import ValidationError
from sqlalchemy import select

from .db import SessionLocal
from .models import Organization, OrganizationMembership, User
from .schemas import UserCreate
from .security import hash_password
from .services.audit import audit


def create_admin() -> None:
    print("\nAquaSentinel — Initial Administrator Setup")
    print("------------------------------------------")

    email = input("Admin email: ").strip().lower()
    password = getpass.getpass("Admin password: ")
    confirmation = getpass.getpass("Confirm password: ")

    if password != confirmation:
        raise ValueError("Passwords do not match.")

    validated = UserCreate(
        email=email,
        password=password,
        role="admin",
    )

    with SessionLocal() as db:
        with db.begin():
            existing_user = db.scalar(select(User.id).limit(1))
            if existing_user is not None:
                raise ValueError(
                    "Users already exist. Initial admin creation is disabled."
                )

            existing_org = db.scalar(select(Organization.id).limit(1))
            if existing_org is not None:
                raise ValueError(
                    "An organization already exists. "
                    "Refusing to create another initial organization."
                )

            organization = Organization(name="Default Organization")
            db.add(organization)
            db.flush()

            user = User(
                email=validated.email,
                password_hash=hash_password(validated.password),
                role="admin",
            )
            db.add(user)
            db.flush()

            membership = OrganizationMembership(
                organization_id=organization.id,
                user_id=user.id,
                role="admin",
            )
            db.add(membership)

            audit(
                db,
                user,
                action="initial_admin_created",
                detail="Initial administrator provisioned through CLI",
                organization_id=organization.id,
            )

            organization_id = organization.id
            user_id = user.id

    print("\nInitial administrator created successfully.")
    print(f"User ID: {user_id}")
    print(f"Organization ID: {organization_id}")
    print(f"Email: {validated.email}")
    print("Organization: Default Organization")
    print("Role: admin")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] != "create-admin":
        print("Usage: python -m app.cli create-admin")
        raise SystemExit(2)

    try:
        create_admin()
    except (ValueError, ValidationError) as exc:
        print(f"\nSetup failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        print("\nSetup cancelled.", file=sys.stderr)
        raise SystemExit(130)


if __name__ == "__main__":
    main()
