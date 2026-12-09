from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.guardians.models import Guardian

from .models import User

PASSWORD = "StrongPassword123!"
LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCAL_CACHE)
class PhoneLoginApiTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email="phone@example.com", password=PASSWORD,
            role=User.Role.PARENT, phone_number="0812-3456-7890",
        )

    def login(self, **body):
        return self.client.post("/api/auth/login/", {"password": PASSWORD, **body}, format="json")

    def test_phone_number_is_stored_normalized(self):
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "6281234567890")

    def test_login_with_phone_number_in_any_format(self):
        for phone in ("081234567890", "+62 812 3456 7890", "6281234567890"):
            response = self.login(phone_number=phone)
            self.assertEqual(response.status_code, 200, phone)
            self.assertIn("access", response.data)
            self.assertEqual(response.data["user"]["phone_number"], "6281234567890")

    def test_email_login_still_works(self):
        self.assertEqual(self.login(email="phone@example.com").status_code, 200)

    def test_wrong_password_or_unknown_phone_is_rejected(self):
        self.assertEqual(self.login(phone_number="081234567890", password="WrongPassword1!").status_code, 401)
        self.assertEqual(self.login(phone_number="081299999999").status_code, 401)
        self.assertEqual(self.login(phone_number="not-a-phone").status_code, 401)

    def test_inactive_user_cannot_login_with_phone(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login(phone_number="081234567890").status_code, 401)

    def test_requires_exactly_one_identifier(self):
        self.assertEqual(self.login().status_code, 400)
        self.assertEqual(
            self.login(email="phone@example.com", phone_number="081234567890").status_code, 400
        )

    def test_phone_attempts_share_one_account_throttle(self):
        for _ in range(5):
            self.login(phone_number="081234567890", password="WrongPassword1!")
        self.assertEqual(self.login(phone_number="+62 812 3456 7890").status_code, 429)


class PhoneNumberUserApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email="admin@example.com", password=PASSWORD)
        self.client.force_authenticate(self.admin)

    def create(self, **body):
        return self.client.post("/api/users/", {
            "email": "new@example.com", "password": PASSWORD,
            "first_name": "New", "last_name": "User", "role": User.Role.ADMIN, **body,
        }, format="json")

    def test_create_normalizes_and_rejects_duplicates(self):
        response = self.create(phone_number="0812 1111 2222")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(User.objects.get(email="new@example.com").phone_number, "6281211112222")

        duplicate = self.create(email="other@example.com", phone_number="+6281211112222")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("phone_number", duplicate.data)

    def test_create_rejects_invalid_phone(self):
        response = self.create(phone_number="12")
        self.assertEqual(response.status_code, 400)
        self.assertIn("phone_number", response.data)

    def test_update_sets_clears_and_syncs_guardian(self):
        parent = User.objects.create_user(email="p@example.com", password=PASSWORD, role=User.Role.PARENT)
        guardian = Guardian.objects.create(user=parent, name="P", email=parent.email)

        response = self.client.patch(f"/api/users/{parent.pk}/", {"phone_number": "081233334444"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        guardian.refresh_from_db()
        self.assertEqual(guardian.phone_number, "6281233334444")

        response = self.client.patch(f"/api/users/{parent.pk}/", {"phone_number": ""}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        parent.refresh_from_db()
        self.assertIsNone(parent.phone_number)


@override_settings(CACHES=LOCAL_CACHE)
class PhoneLoginAdminWebTests(TestCase):
    def test_admin_web_login_accepts_phone_number(self):
        cache.clear()
        User.objects.create_superuser(email="root@example.com", password=PASSWORD, phone_number="081255556666")
        response = self.client.post(
            reverse("admin_web:login"), {"email": "081255556666", "password": PASSWORD}
        )
        self.assertRedirects(response, reverse("admin_web:dashboard"), fetch_redirect_response=False)


class BackfillPhoneNumberMigrationTests(TransactionTestCase):
    before = [
        ("users", "0014_alter_rolemodulepermission_module"),
        ("guardians", "0004_image_data_key_indexes"),
    ]
    after = [("users", "0015_user_phone_number")]

    def test_backfill_copies_only_unambiguous_phones(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        apps = executor.loader.project_state(self.before).apps
        OldUser = apps.get_model("users", "User")
        OldGuardian = apps.get_model("guardians", "Guardian")

        def guardian(email, phone):
            user = OldUser.objects.create(email=email, password="x", first_name="", last_name="")
            OldGuardian.objects.create(user=user, name=email, phone_number=phone)
            return user.pk

        unique = guardian("unique@example.com", "0812 7777 0000")
        shared_a = guardian("a@example.com", "081288880000")
        shared_b = guardian("b@example.com", "+6281288880000")
        invalid = guardian("bad@example.com", "12")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.after)
        phones = dict(User.objects.filter(
            pk__in=[unique, shared_a, shared_b, invalid]
        ).values_list("pk", "phone_number"))
        self.assertEqual(phones[unique], "6281277770000")
        self.assertIsNone(phones[shared_a])
        self.assertIsNone(phones[shared_b])
        self.assertIsNone(phones[invalid])

        # Return the schema to latest for the tests that follow.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
