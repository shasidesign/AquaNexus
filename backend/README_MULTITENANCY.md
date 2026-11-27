# AquaSentinel multi-tenancy

This document describes the organization-scoped access model implemented in the AquaSentinel FastAPI backend.

## 1. Architecture

- Organizations provide tenant boundaries.
- Users can belong to multiple organizations.
- Organization memberships define admin or operator permissions.
- JWTs contain the active organization.
- Membership is revalidated against the database on authenticated requests.
- Farm, pond, reading, status, baseline, retrain and alert access is scoped to the active organization.
- Cross-organization resource IDs return 404.

## 2. Database changes

The implementation includes:

- `Organization` and `OrganizationMembership` models.
- Organization associations for farms and audit logs.
- An Alembic migration named `0001_multitenancy`.
- Existing users, farms and audit records are backfilled into `Default Organization`.
- The readings composite primary key `(pond_id, ts)` is preserved.
- Readings derive their organization through ponds and farms.
- PostgreSQL organization columns are hardened to NOT NULL after backfill.

SQLite test databases may retain physically nullable organization columns because SQLite cannot alter nullability in place. Application code supplies organization IDs.

## 3. Migration and deployment

Apply database schema changes using Alembic:

```bash
docker compose run --rm api alembic upgrade head
```

Run migrations after starting the database and before starting or updating the API.

Application startup does not create application tables implicitly. TimescaleDB extension and readings hypertable setup remain part of database initialization.

Always take a verified backup before applying migrations to an existing production database.

## 4. Initial administrator

For a production deployment, create the initial administrator interactively on the server:

```bash
docker compose run --rm -it api python -m app.cli create-admin
```

Keep this production setting:

```dotenv
ALLOW_BOOTSTRAP_ADMIN=false
```

Do not expose first-user bootstrap registration publicly in production.

## 5. API flow

- Login: `POST /auth/login`; response includes `active_organization` and `organizations`.
- List organizations: `GET /auth/organizations`.
- Switch organization: `POST /auth/select-organization/{organization_id}`; use the returned token.
- Create organization: `POST /organizations`; creator becomes its admin.
- Add a member: `POST /organizations/{active_organization_id}/members` with `{email, role, password?}`. Password is required only for a new global user.

Existing farm, pond, reading, status, baseline, retrain and alert endpoints use the active organization.

## 6. Authorization

- Admin permissions are based on the user's membership in the active organization.
- Operator permissions are restricted to permitted operational actions.
- The legacy global user role is not used as the authority for organization-scoped permissions.
- Membership is checked on each authenticated request.
- Access to another organization's resources is denied without revealing whether the resource exists.

## 7. Tests

The backend tests cover:

- Organization membership and roles.
- Tenant isolation.
- Cross-organization resource access.
- Authentication and JWT security.
- Existing API behavior.

Run the backend suite from the repository root:

```powershell
python -m pytest -q .\backend
```

## 8. Scope and limitations

This is a backend multi-tenancy implementation. It does not add a web frontend or real sensor integration.

The ML package and readings composite primary key remain intact. Advanced capabilities such as forecasting, digital twins, computer vision and autonomous control are outside the current v1 scope.
