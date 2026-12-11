import logging

from django.contrib.auth import get_user_model
from rest_framework import serializers

from apps.uploads.serializers import resolve_image_input
from apps.students.models import Student, StudentGuardian
from apps.core.access import scope_queryset
from apps.users.managers import generate_temporary_password
from apps.users.role_policy import check_account_management, check_parent_login_change
from .models import Guardian

logger = logging.getLogger(__name__)

User = get_user_model()


class GuardianStudentRelationSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    student_id = serializers.PrimaryKeyRelatedField(
        source="student",
        queryset=Student.objects.all(),
    )

    class Meta:
        model = StudentGuardian
        fields = ["id", "student_id", "relationship", "is_primary"]


class GuardianSerializer(serializers.ModelSerializer):
    user_id = serializers.PrimaryKeyRelatedField(
        source="user",
        queryset=User.objects.all(),
    )
    
    image_url = serializers.SerializerMethodField()
    student_guardians = GuardianStudentRelationSerializer(many=True, required=False)

    class Meta:
        model = Guardian

        fields = [
            "id",
            "user_id",
            "name",
            "phone_number",
            "email",
            "image_data",
            "image_url",
            "student_guardians",
            "created_at",
            "updated_at",
        ]

        read_only_fields = [
            "id",
            "image_url",
            "created_at",
            "updated_at",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user and user.is_authenticated and str(user.role).upper() == "PARENT":
            own_student_ids = set(
                instance.student_guardians.filter(
                    student__student_guardians__guardian__user_id=user.pk
                ).values_list("student_id", flat=True)
            )
            data["student_guardians"] = [
                relation
                for relation in data.get("student_guardians", [])
                if relation.get("student_id") in own_student_ids
            ]
        return data
    
    def get_image_url(self, obj):
        """Get the full URL for the guardian's image if metadata exists."""
        return obj.image_url
    
    def validate(self, attrs):
        """Process image_data if provided."""
        user = attrs.get("user", getattr(self.instance, "user", None))
        if user and str(user.role).lower() != User.Role.PARENT.lower():
            raise serializers.ValidationError({
                "user_id": "A guardian must be linked to a user with the PARENT role."
            })

        if attrs.get('image_data'):
            attrs['image_data'] = resolve_image_input(self, attrs['image_data'])
        
        return attrs

    def create(self, validated_data):
        relations = validated_data.pop("student_guardians", [])
        guardian = super().create(validated_data)
        self._sync_student_guardians(guardian, relations)
        return guardian

    def update(self, instance, validated_data):
        relations = validated_data.pop("student_guardians", None)
        if "email" in validated_data:
            validated_data["email"] = self._change_login_email(
                instance, validated_data["email"]
            )
        guardian = super().update(instance, validated_data)
        if relations is not None:
            self._sync_student_guardians(guardian, relations)
        return guardian

    def _change_login_email(self, guardian, email):
        """Apply a new email to the guardian's login, with the same limits as
        the users API: the caller must manage this parent and see all of
        their students, and the address must be unused."""
        user = guardian.user
        if not email:
            raise serializers.ValidationError({"email": "Email cannot be empty."})
        email = User.objects.normalize_email(email)
        if user is None or email == user.email:
            return email
        request = self.context.get("request")
        if request is not None and request.user.pk != user.pk:
            check_account_management(request.user, user)
            check_parent_login_change(request.user, user)
        if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
            raise serializers.ValidationError({"email": "A user with this email already exists."})
        user.email = email
        user.save(update_fields=["email", "updated_at"])
        return email

    def _sync_student_guardians(self, guardian, relations):
        request = self.context.get("request")
        visible_students = (
            scope_queryset(Student.objects.all(), request.user)
            if request is not None else None
        )
        for relation_data in relations:
            relation_id = relation_data.pop("id", None)
            student = relation_data.pop("student")
            relation = guardian.student_guardians.filter(
                pk=relation_id
            ).first() if relation_id else guardian.student_guardians.filter(
                student=student
            ).first()

            # A guardian can also be linked to students of another school;
            # those links are not the caller's to move or edit.
            if (
                relation
                and visible_students is not None
                and not visible_students.filter(pk=relation.student_id).exists()
            ):
                raise serializers.ValidationError({
                    "student_guardians": f"No existing link with id {relation_id} for this guardian."
                })

            if relation:
                relation.student = student
                for field, value in relation_data.items():
                    setattr(relation, field, value)
                relation.save()
            else:
                StudentGuardian.objects.create(
                    guardian=guardian,
                    student=student,
                    **relation_data,
                )


class GuardianInlineSerializer(serializers.ModelSerializer):
    # Creates the login User account together with the Guardian record.
    # If user with email already exists, it's handled in StudentSerializer._sync_student_guardians()
    password = serializers.CharField(write_only=True, min_length=8, required=False, allow_blank=True)
    first_name = serializers.CharField(write_only=True, required=True)
    last_name = serializers.CharField(write_only=True, required=True)

    class Meta:
        model = Guardian
        fields = [
            "email",
            "password",
            "first_name",
            "last_name",
            "phone_number",
            "image_data",
        ]

    def validate(self, attrs):
        """Process image_data if provided."""
        if attrs.get('image_data'):
            attrs['image_data'] = resolve_image_input(self, attrs['image_data'])
        
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password", None)
        first_name = validated_data.pop("first_name")
        last_name = validated_data.pop("last_name")

        temporary_password = (
            generate_temporary_password() if not password else None
        )
        
        user = User.objects.create_user(
            email=validated_data["email"],
            password=password,
            temporary_password=temporary_password,
            first_name=first_name,
            last_name=last_name,
            role=User.Role.PARENT,
        )

        # Combine first_name and last_name for Guardian.name field
        name = f"{first_name} {last_name}"

        return Guardian.objects.create(user=user, name=name, **validated_data)
