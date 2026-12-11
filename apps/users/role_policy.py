"""Hard limits on account management, independent of module permissions."""
from rest_framework.exceptions import PermissionDenied


MANAGED_ROLES = {
    "ADMIN": {"ADMIN", "STAFF", "TEACHER", "PARENT"},
    "STAFF": {"STAFF", "TEACHER", "PARENT"},
    "TEACHER": {"PARENT"},
    "PARENT": set(),
}

# Changing these on someone else's login lets the actor take the account over
# (email + forgot-password), lock its owner out, or change its powers.
SENSITIVE_STAFF_FIELDS = ("email", "staff_type", "is_active", "role")


def _is_admin(actor):
    return actor.is_superuser or str(actor.role).upper() == "ADMIN"


def check_account_management(actor, target=None, new_role=None):
    allowed = MANAGED_ROLES.get(str(actor.role).upper(), set())
    if target is not None:
        # Django's privileged flags must never be bypassed via an ordinary role.
        if str(actor.role).upper() != "ADMIN" and (
            target.is_superuser or target.is_staff
        ):
            raise PermissionDenied("Only ADMIN can manage privileged accounts.")
        # The ADMIN role sits below platform superusers.
        if target.is_superuser and not actor.is_superuser:
            raise PermissionDenied("Only a superuser can manage a superuser account.")
        if str(target.role).upper() not in allowed:
            raise PermissionDenied("You cannot manage this user's role.")
    if new_role is not None and str(new_role).upper() not in allowed:
        raise PermissionDenied("You cannot assign this role.")


def parent_within_scope(actor, target):
    """Whether every student linked to parent ``target`` is visible to ``actor``.

    A parent account can be shared by students of several schools; only an
    actor who can see all of them may change that account's login.
    """
    from apps.core.access import scope_queryset
    from apps.students.models import Student, StudentGuardian

    if _is_admin(actor):
        return True
    visible_students = scope_queryset(Student.objects.all(), actor).values("pk")
    return not StudentGuardian.objects.filter(
        guardian__user=target,
    ).exclude(student_id__in=visible_students).exists()


def check_parent_login_change(actor, target):
    """Refuse email/status changes to a parent the actor cannot fully see."""
    if str(target.role).upper() != "PARENT" or actor.pk == target.pk:
        return
    if not parent_within_scope(actor, target):
        raise PermissionDenied(
            "This parent account is linked to students outside your access. "
            "Ask a platform admin to change its email or status."
        )


def check_staff_account_change(actor, target_staff, changed_fields, new_staff_type=None):
    """Limit who may change a staff member's login, type or status.

    Non-admins: only the branch principal may change another staff member's
    sensitive fields, never another principal's, and nobody may promote,
    demote or deactivate themselves.
    """
    changed = set(changed_fields) & set(SENSITIVE_STAFF_FIELDS)
    if not changed or _is_admin(actor):
        return

    from apps.staffs.models import Staff

    actor_staff = getattr(actor, "staff", None)
    is_self = target_staff is not None and actor_staff is not None and actor_staff.pk == target_staff.pk

    if is_self:
        if changed - {"email"}:
            raise PermissionDenied("You cannot change your own staff type, role or status.")
        return

    is_principal = (
        actor_staff is not None
        and actor_staff.is_active
        and actor_staff.staff_type == Staff.StaffType.PRINCIPAL
    )
    if not is_principal:
        raise PermissionDenied(
            "Only the branch principal or an admin can change another staff "
            "member's email, type or status."
        )
    if target_staff is not None:
        if target_staff.branch_id != actor_staff.branch_id:
            raise PermissionDenied("You can only manage staff in your own branch.")
        if target_staff.staff_type == Staff.StaffType.PRINCIPAL:
            raise PermissionDenied("Only an admin can change another principal's account.")
    if new_staff_type == Staff.StaffType.PRINCIPAL:
        raise PermissionDenied("Only an admin can appoint a principal.")
