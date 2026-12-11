"""Regression tests for the account-takeover holes closed on fix/security."""
from datetime import date
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.academic_years.models import AcademicYear
from apps.classes.models import Class, ClassStudent, ClassTeacher
from apps.guardians.models import Guardian
from apps.locations.models import Location
from apps.schools.models import Branch, School
from apps.staffs.models import Staff
from apps.students.models import Student, StudentGuardian
from apps.students.serializers import StudentSerializer
from .models import User

PASSWORD = "StrongPassword123!"


def make_staff(branch, email, staff_type, role=None):
    role = role or (User.Role.TEACHER if staff_type == "teacher" else User.Role.STAFF)
    user = User.objects.create_user(email=email, password=PASSWORD, role=role)
    Staff.objects.create(
        user=user, branch=branch, email=email, first_name=staff_type.title(),
        staff_type=staff_type, hire_date=date(2026, 1, 1), qualification="Education",
    )
    return user


def make_student(branch, name):
    return Student.objects.create(
        branch=branch, first_name=name, last_name="Student", date_of_birth=date(2018, 1, 1),
        gender="male", enroll_date=date(2026, 1, 1),
    )


def make_parent(email, *students):
    user = User.objects.create_user(email=email, password=PASSWORD, role=User.Role.PARENT)
    guardian = Guardian.objects.create(user=user, name="Parent", email=email)
    for student in students:
        StudentGuardian.objects.create(student=student, guardian=guardian, relationship="mother")
    return user, guardian


class SecurityFixtureMixin:
    def setUp(self):
        import_module("apps.users.migrations.0007_account_management_permissions").update_permissions(apps, None)
        self.client = APIClient()
        location = Location.objects.create(name="Province", code="SEC", location_type="PROVINCE")
        school_a = School.objects.create(name="School A", register_number="SEC-A")
        school_b = School.objects.create(name="School B", register_number="SEC-B")
        self.branch_a = Branch.objects.create(school=school_a, location=location, name="A", code="A")
        self.branch_b = Branch.objects.create(school=school_b, location=location, name="B", code="B")

        self.principal = make_staff(self.branch_a, "principal@a.test", "principal")
        self.officer = make_staff(self.branch_a, "officer@a.test", "officer")
        self.officer2 = make_staff(self.branch_a, "officer2@a.test", "officer")
        self.teacher = make_staff(self.branch_a, "teacher@a.test", "teacher")

        year = AcademicYear.objects.create(
            branch=self.branch_a, name="2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.classroom = Class.objects.create(branch=self.branch_a, academic_year=year, name="One")
        ClassTeacher.objects.create(class_obj=self.classroom, staff=self.teacher.staff)

        self.student_a = make_student(self.branch_a, "Alpha")
        ClassStudent.objects.create(class_obj=self.classroom, student=self.student_a)
        self.student_b = make_student(self.branch_b, "Bravo")


class AdminWebLoginRequiredTests(SecurityFixtureMixin, TestCase):
    def test_anonymous_staff_and_branch_pages_redirect_to_login(self):
        login_url = reverse("admin_web:login")
        anonymous = self.client_class()
        urls = [
            reverse("admin_web:staff_list"),
            reverse("admin_web:staff_create"),
            reverse("admin_web:staff_edit", args=[self.officer.staff.pk]),
            reverse("admin_web:branch_create", args=[self.branch_a.school_id]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = anonymous.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response["Location"].startswith(login_url), response["Location"])

    def test_anonymous_post_cannot_change_staff_email(self):
        anonymous = self.client_class()
        response = anonymous.post(
            reverse("admin_web:staff_edit", args=[self.officer.staff.pk]),
            {"email": "attacker@evil.test"},
        )
        self.assertEqual(response.status_code, 302)
        self.officer.refresh_from_db()
        self.assertEqual(self.officer.email, "officer@a.test")

    def test_anonymous_post_cannot_create_staff(self):
        anonymous = self.client_class()
        before = Staff.objects.count()
        anonymous.post(reverse("admin_web:staff_create"), {
            "email": "attacker@evil.test", "first_name": "Evil", "branch": self.branch_a.pk,
            "staff_type": "officer", "hire_date": "2026-01-01", "qualification": "x",
        })
        self.assertEqual(Staff.objects.count(), before)
        self.assertFalse(User.objects.filter(email="attacker@evil.test").exists())


class CrossSchoolParentTests(SecurityFixtureMixin, TestCase):
    def _link_by_email(self, actor, email):
        serializer = StudentSerializer(context={"request": SimpleNamespace(user=actor)})
        serializer._sync_student_guardians(self.student_a, [{
            "user": {"email": email, "first_name": "X", "last_name": "Y"},
            "relationship": "mother",
        }])

    def test_cannot_link_parent_of_another_school_by_email(self):
        victim, _ = make_parent("victim@b.test", self.student_b)
        for actor in (self.officer, self.teacher):
            for email in ("victim@b.test", "VICTIM@b.test"):
                with self.subTest(actor=actor.email, email=email):
                    with self.assertRaisesMessage(Exception, "outside your access"):
                        self._link_by_email(actor, email)
        self.assertFalse(StudentGuardian.objects.filter(student=self.student_a, guardian__user=victim).exists())

    def test_can_still_link_parent_already_within_scope(self):
        sibling = make_student(self.branch_a, "Sibling")
        parent, _ = make_parent("parent@a.test", sibling)
        self._link_by_email(self.officer, "parent@a.test")
        self.assertTrue(StudentGuardian.objects.filter(student=self.student_a, guardian__user=parent).exists())

    def test_cannot_change_email_of_parent_shared_with_another_school(self):
        victim, guardian = make_parent("shared@b.test", self.student_a, self.student_b)

        self.client.force_authenticate(self.teacher)
        response = self.client.patch(f"/api/users/{victim.pk}/", {"email": "attacker@evil.test"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)

        self.client.force_authenticate(self.officer)
        response = self.client.patch(f"/api/users/{victim.pk}/", {"email": "attacker@evil.test"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        response = self.client.patch(f"/api/users/{victim.pk}/", {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        response = self.client.patch(f"/api/guardians/{guardian.pk}/", {"email": "attacker@evil.test"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)

        serializer = StudentSerializer(context={"request": SimpleNamespace(user=self.officer)})
        with self.assertRaises(PermissionDenied):
            serializer._update_guardian(guardian, {"email": "attacker@evil.test"})

        victim.refresh_from_db()
        self.assertEqual(victim.email, "shared@b.test")
        self.assertTrue(victim.is_active)

    def test_can_change_email_of_parent_fully_within_scope(self):
        parent, guardian = make_parent("own@a.test", self.student_a)
        self.client.force_authenticate(self.officer)
        response = self.client.patch(f"/api/guardians/{guardian.pk}/", {"email": "new@a.test"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        parent.refresh_from_db()
        self.assertEqual(parent.email, "new@a.test")

    def test_guardian_email_must_be_unique(self):
        make_parent("taken@a.test", self.student_a)
        _, guardian = make_parent("own@a.test", self.student_a)
        self.client.force_authenticate(self.officer)
        response = self.client.patch(f"/api/guardians/{guardian.pk}/", {"email": "TAKEN@a.test"}, format="json")
        self.assertEqual(response.status_code, 400, response.data)

    def test_cannot_move_another_schools_guardian_link(self):
        _, guardian = make_parent("shared2@b.test", self.student_a, self.student_b)
        foreign_link = StudentGuardian.objects.get(guardian=guardian, student=self.student_b)
        self.client.force_authenticate(self.officer)
        response = self.client.patch(f"/api/guardians/{guardian.pk}/", {
            "student_guardians": [{"id": foreign_link.pk, "student_id": self.student_a.pk, "relationship": "father"}],
        }, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        foreign_link.refresh_from_db()
        self.assertEqual(foreign_link.student_id, self.student_b.pk)


class SuperuserProtectionTests(SecurityFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="admin@platform.test", password=PASSWORD, role=User.Role.ADMIN)
        self.root = User.objects.create_superuser(email="root@platform.test", password=PASSWORD)

    def test_admin_role_cannot_edit_superuser_in_admin_web(self):
        client = self.client_class()
        client.force_login(self.admin)
        for name in ("user_edit", "user_deactivate", "user_activate"):
            with self.subTest(view=name):
                response = client.post(reverse(f"admin_web:{name}", args=[self.root.pk]), {
                    "email": "attacker@evil.test", "password1": "NewPassword123!", "password2": "NewPassword123!",
                })
                self.assertEqual(response.status_code, 403)
        self.root.refresh_from_db()
        self.assertEqual(self.root.email, "root@platform.test")
        self.assertTrue(self.root.check_password(PASSWORD))
        self.assertTrue(self.root.is_active)

    def test_admin_role_cannot_edit_superuser_via_api(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(f"/api/users/{self.root.pk}/", {"email": "attacker@evil.test"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)

    def test_superuser_can_still_edit_admin(self):
        client = self.client_class()
        client.force_login(self.root)
        response = client.get(reverse("admin_web:user_edit", args=[self.admin.pk]))
        self.assertEqual(response.status_code, 200)


class StaffColleagueTests(SecurityFixtureMixin, TestCase):
    def patch_staff(self, actor, target, data):
        self.client.force_authenticate(actor)
        return self.client.patch(f"/api/staffs/{target.staff.pk}/", data, format="json")

    def test_officer_cannot_take_over_principal_or_colleague(self):
        for target in (self.principal, self.officer2, self.teacher):
            with self.subTest(target=target.email):
                response = self.patch_staff(self.officer, target, {"email": "attacker@evil.test"})
                self.assertEqual(response.status_code, 403, response.data)
                response = self.patch_staff(self.officer, target, {"is_active": False})
                self.assertEqual(response.status_code, 403, response.data)
        self.principal.refresh_from_db()
        self.assertEqual(self.principal.email, "principal@a.test")
        self.assertTrue(self.principal.is_active)

    def test_officer_cannot_change_colleague_via_users_api(self):
        self.client.force_authenticate(self.officer)
        response = self.client.patch(f"/api/users/{self.principal.pk}/", {"email": "attacker@evil.test"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)

    def test_officer_cannot_promote_self(self):
        response = self.patch_staff(self.officer, self.officer, {"staff_type": "principal"})
        self.assertEqual(response.status_code, 403, response.data)
        self.officer.staff.refresh_from_db()
        self.assertEqual(self.officer.staff.staff_type, "officer")

    def test_officer_cannot_create_principal(self):
        self.client.force_authenticate(self.officer)
        response = self.client.post("/api/staffs/", {
            "branch": self.branch_a.pk, "first_name": "New", "email": "newprincipal@a.test",
            "staff_type": "principal", "hire_date": "2026-01-01", "qualification": "x",
        }, format="json")
        self.assertEqual(response.status_code, 403, response.data)

    def test_officer_can_edit_own_email_and_colleague_name(self):
        response = self.patch_staff(self.officer, self.officer, {"email": "officer-new@a.test"})
        self.assertEqual(response.status_code, 200, response.data)
        response = self.patch_staff(self.officer, self.officer2, {"phone": "0800"})
        self.assertEqual(response.status_code, 200, response.data)

    def test_principal_can_manage_officer_but_not_appoint_principal(self):
        response = self.patch_staff(self.principal, self.officer2, {"email": "officer2-new@a.test"})
        self.assertEqual(response.status_code, 200, response.data)
        self.officer2.refresh_from_db()
        self.assertEqual(self.officer2.email, "officer2-new@a.test")
        response = self.patch_staff(self.principal, self.officer2, {"staff_type": "principal"})
        self.assertEqual(response.status_code, 403, response.data)
