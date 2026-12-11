# Account role management

The users API checks both the current target role and the requested role.
Module permissions can further restrict access but cannot override these limits.

| Actor | Roles they can create/manage |
| --- | --- |
| ADMIN | ADMIN, STAFF, TEACHER, PARENT |
| STAFF | STAFF, TEACHER, PARENT within their branch |
| TEACHER | PARENT linked to students in their assigned classes |
| PARENT | Their own profile only; no role or activation changes |

Non-admins cannot manage accounts with Django `is_staff` or `is_superuser` flags,
and the ADMIN role cannot manage superuser accounts (API and admin web).
Existing query scopes still apply when editing accounts. Changes to role do not
automatically create a missing staff or guardian profile; configure the relevant
profile when changing between staff and parent roles.

## Login changes (email, status, staff type)

Changing someone's email lets the actor take the account over with
forgot-password, so these extra limits apply on top of the table above
(`apps/users/role_policy.py`):

- **Parents.** A non-admin may change a parent's email or active status only if
  every student linked to that parent is visible to them. A parent shared with
  another school or class can only be changed by an ADMIN. Linking an existing
  parent by email (`student_guardians[].user`) follows the same rule, and the
  email match ignores case.
- **Staff.** For another staff member's `email`, `staff_type`, `is_active` or
  role, a non-admin must be the active principal of that branch, and may not
  change another principal or appoint one. Nobody may change their own staff
  type, role or status; changing one's own email is allowed. This applies to
  both `/api/staffs/` and `/api/users/`.

## Manual payments

Only an ADMIN or the branch principal/officer may create a payment as
`completed`/`rejected`, verify or reject one, or change a payment that is
already completed or rejected. Other staff (including teachers) can record
submitted payments only.

## Creating users

`POST /api/users/` keeps the existing email, password, first_name, last_name, role
fields. Non-admin callers must also supply the account's scope:

- PARENT: `student_id`, belonging to a student visible to the caller. This creates
  a guardian and a student relation with relationship `other` and is_primary=false.
- STAFF or TEACHER: `staff_profile` with `branch`, `staff_type`, `hire_date`, and
  `qualification` (plus optional staff fields). The branch must be visible to the
  caller. Email and names come from the new account. `staff_type=teacher` requires
  role TEACHER; other staff types require role STAFF. Do not supply `user` inside
  the profile.

ADMIN can continue creating accounts without these optional profile fields.
Account and profile creation is atomic. The existing staff API can also create a
staff profile and its linked login account together.

TEACHER can also create a student and their PARENT login/guardian together with
`POST /api/students/`, using `student_guardians[].user` and a primary guardian.
`class_students` must include a class they teach; every supplied class must be
assigned to them. Apply migration `users.0009_teacher_student_creation` to enable
the student create permission. Student edit/delete permissions remain unchanged.

Deploy migration `users.0007_account_management_permissions` to enable users API
read/create/edit for STAFF and TEACHER, and read/edit only for PARENT. Non-admin
delete permission defaults to false. The role restrictions remain enforced if
module permissions are later changed.

## Password changes and JWT sessions

Access tokens expire after 10 minutes and carry Simple JWT's password hash claim.
Changing or resetting a password invalidates every previous access token. The
refresh endpoint also checks this claim, including for tokens absent from the
outstanding-token table.

`User.save()` blacklists the user's outstanding refresh tokens in the same
transaction as the password write. This covers the API, admin web, Django admin,
and management commands that use `set_password()` followed by `save()`. Do not
write passwords with `QuerySet.update()` or raw SQL: those bypass this hook.
Profile-only saves do not revoke sessions.

After a successful password change/reset, clients must clear their tokens and
log in again. Deploying this setting also rejects previously issued tokens that
lack the password claim, so existing users must log in again once. No new schema
migration is needed for password revocation.

## Authentication rate limits

Login, token refresh and password endpoints are rate limited
(`apps/users/throttling.py`, rates in `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`).
Refused requests get HTTP 429 with `Retry-After`.

| Endpoint | Limit |
| --- | --- |
| `auth/login/`, admin web login, Django admin login | 20/min per IP, 5/min per email |
| `auth/refresh/` | 30/min per IP |
| `auth/forgot-password/` | 10/hour per IP, 3/hour per email |
| `auth/reset-password/` | 20/hour per IP |
| `auth/change-password/` | 5/min per user |

Counters live in the default cache. Production requires `REDIS_URL` so every
gunicorn worker shares them. Client IPs come from `REMOTE_ADDR` unless
`TRUST_PROXY_HEADERS=True`; then the address appended by the trusted proxies in
`X-Forwarded-For` is used (`TRUSTED_PROXY_COUNT`, default 1). Behind a reverse
proxy, enable this, or every client shares the proxy's IP and one limit.

## JWT logout sessions

Each login issues a new signed `sid` claim, shared by its refresh token and all
access tokens derived from it. Logout revokes this session and blacklists the
submitted refresh token atomically. Other login sessions remain active.

Send the current session's access token in `Authorization: Bearer ...` and its
refresh token in the existing logout JSON body. Tokens from a different user or
login session are rejected without revoking either session. Access and refresh
requests both check session revocation, so access tokens issued before logout
are rejected immediately on subsequent requests.

Apply migration `users.0008_revokedtokensession` before starting the updated
backend. Tokens issued before this change lack `sid` and require login again.
Keep session revocation records: `expires_at` describes the tokens seen at logout
and is not a safe automatic cleanup bound if refresh rotation is later enabled.
