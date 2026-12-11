import logging

from django.db import transaction
from django.contrib.auth import get_user_model

from rest_framework import serializers

from apps.classes.models import Class, ClassStudent
from apps.classes.serializers import ClassSerializer
from apps.guardians.models import Guardian
from apps.guardians.serializers import GuardianSerializer, GuardianInlineSerializer
from apps.locations.models import Location
from apps.locations.serializers import (
    LocationPreloadListSerializer,
    LocationSerializer,
    preloaded_location,
)
from apps.uploads.serializers import resolve_image_input
from apps.users.role_policy import (
    check_account_management,
    check_parent_login_change,
    parent_within_scope,
)
from .models import Student, StudentGuardian

logger = logging.getLogger(__name__)

User = get_user_model()


class StudentGuardianNestedSerializer(serializers.ModelSerializer):
    # Excludes "student_id" since it's assigned by the parent StudentSerializer.
    #
    # - Omit "id": create a new link (via "guardian_id" existing, or "user" to create a guardian).
    # - Include "id": update that existing link's relationship/is_primary/guardian_id in place.
    # - Include "id" + "_destroy": true: remove that existing link.
    id = serializers.IntegerField(required=False)

    guardian_id = serializers.PrimaryKeyRelatedField(
        source="guardian",
        queryset=Guardian.objects.all(),
        required=False,
    )

    user = GuardianInlineSerializer(
        required=False,
    )

    relationship = serializers.ChoiceField(
        choices=StudentGuardian.RELATIONSHIP_CHOICES,
        required=False,
    )

    _destroy = serializers.BooleanField(
        required=False,
        default=False,
        write_only=True,
    )

    class Meta:
        model = StudentGuardian
        fields = [
            "id",
            "guardian_id",
            "user",
            "relationship",
            "is_primary",
            "_destroy",
        ]

    def validate(self, attrs):
        if attrs.get("_destroy"):
            if not attrs.get("id"):
                raise serializers.ValidationError(
                    "'_destroy' requires an existing 'id'."
                )
            return attrs

        if not attrs.get("id"):
            if not attrs.get("guardian") and not attrs.get("user"):
                raise serializers.ValidationError(
                    "Provide either 'guardian_id' (existing guardian id) or 'user' (to create one)."
                )

            if not attrs.get("relationship"):
                raise serializers.ValidationError(
                    "'relationship' is required when creating a new link."
                )

        return attrs


class ClassStudentNestedSerializer(serializers.ModelSerializer):
    """
    Nested serializer for class_students.
    
    - Omit "id": create new assignment (class_id required).
    - Include "id": update is_current or other fields.
    - Include "id" + "_destroy": true: remove assignment.
    """

    id = serializers.IntegerField(required=False)

    class_id = serializers.PrimaryKeyRelatedField(
        source="class_obj",
        queryset=Class.objects.all(),
        required=False,
    )

    is_current = serializers.BooleanField(
        required=False,
        default=False,
    )

    _destroy = serializers.BooleanField(
        required=False,
        default=False,
        write_only=True,
    )

    class Meta:
        model = ClassStudent
        fields = [
            "id",
            "class_id",
            "is_current",
            "_destroy",
        ]

    def validate(self, attrs):
        if attrs.get("_destroy"):
            if not attrs.get("id"):
                raise serializers.ValidationError(
                    "'_destroy' requires an existing 'id'."
                )
            return attrs

        if not attrs.get("id"):
            if not attrs.get("class_obj"):
                raise serializers.ValidationError(
                    "'class_id' is required when creating a new class assignment."
                )

        return attrs


class StudentSerializer(serializers.ModelSerializer):

    location = serializers.SerializerMethodField()
    
    image_url = serializers.SerializerMethodField()

    # Nested student guardians (write-only - input only for create/update)
    student_guardians = StudentGuardianNestedSerializer(
        many=True,
        required=False,
        write_only=True,
    )

    # Nested class_students (write-only - input only for create/update)
    class_students = ClassStudentNestedSerializer(
        many=True,
        required=False,
        write_only=True,
    )

    class Meta:
        model = Student
        fields = [
            "id",
            "first_name",
            "middle_name",
            "last_name",
            "nickname",
            "date_of_birth",
            "image_data",
            "image_url",
            "gender",
            "address",
            "location_id",
            "location",
            "status",
            "student_guardians",
            "class_students",
            "enroll_date",
            "created_at",
            "updated_at",
        ]

        read_only_fields = [
            "id",
            "image_url",
            "created_at",
            "updated_at",
        ]
        list_serializer_class = LocationPreloadListSerializer

    def get_image_url(self, obj):
        """Get the full URL for the student's image if metadata exists."""
        return obj.image_url

    @staticmethod
    def _related_rows(instance, relation, *select):
        """Use rows prefetched by the view (see apps.students.selectors), else query."""
        manager = getattr(instance, relation)
        if relation in getattr(instance, "_prefetched_objects_cache", {}):
            return manager.all()
        return manager.select_related(*select).all()

    def to_representation(self, instance):
        """
        Customize response serialization to include class_students and student_guardians.
        Since nested serializers are write_only, they don't appear in response.
        This method manually adds them back for the response.
        """
        # Call parent which won't include write_only fields
        data = super().to_representation(instance)
        # Add student_guardians as simple nested data (read response)
        if instance and instance.pk:
            student_guardians_data = []
            for sg in self._related_rows(instance, "student_guardians", "guardian"):
                student_guardians_data.append({
                    "id": sg.id,
                    "guardian_id": sg.guardian.id,
                    "guardian_name": sg.guardian.name,
                    "guardian_phone_number": sg.guardian.phone_number,
                    "guardian_email": sg.guardian.email,
                    "relationship": sg.relationship,
                    "is_primary": sg.is_primary,
                })
            data["student_guardians"] = student_guardians_data
            
            # Add class_students as simple nested data (read response)
            class_students_data = []
            for cs in self._related_rows(instance, "class_students", "class_obj"):
                class_students_data.append({
                    "id": cs.id,
                    "class_id": cs.class_obj.id,
                    "class_name": cs.class_obj.name,
                    "is_current": cs.is_current,
                })
            data["class_students"] = class_students_data
        else:
            data["student_guardians"] = []
            data["class_students"] = []
        
        return data

    # ========================================================
    # LOCATION
    # ========================================================

    def get_location(self, obj):
        if not obj.location_id:
            return None

        preloaded, payload = preloaded_location(self, obj.location_id)
        if preloaded:
            return payload

        location = Location.objects.filter(pk=obj.location_id).first()

        if not location:
            return None

        return LocationSerializer(location).data

    # ========================================================
    # VALIDATION
    # ========================================================

    def validate(self, attrs):
        """
        Validate student data:
        - Location exists if provided
        - Enrollment date is valid
        - Image data is valid and processable
        """

        location_id = attrs.get(
            "location_id",
            getattr(self.instance, "location_id", None),
        )

        # A student must be created with a primary guardian. Updates may
        # omit guardians and preserve the existing relationships.
        if self.instance is None:
            request = self.context.get("request")
            actor = getattr(request, "user", None)
            if actor and str(actor.role).upper() == "TEACHER":
                from apps.core.access import scope_queryset

                assignments = attrs.get("class_students") or []
                visible_classes = scope_queryset(Class.objects.all(), actor)
                if not assignments or any(
                    item.get("id") or item.get("_destroy")
                    or not item.get("class_obj")
                    or not visible_classes.filter(pk=item["class_obj"].pk).exists()
                    for item in assignments
                ):
                    raise serializers.ValidationError({
                        "class_students": "Assign the new student to classes you teach."
                    })
            guardians = attrs.get("student_guardians") or []
            if not guardians:
                raise serializers.ValidationError({
                    "student_guardians": "At least one primary guardian is required."
                })
            if not any(item.get("is_primary") and not item.get("_destroy") for item in guardians):
                raise serializers.ValidationError({
                    "student_guardians": "At least one primary guardian is required."
                })

        if location_id:
            if not Location.objects.filter(pk=location_id).exists():
                raise serializers.ValidationError({
                    "location_id": "Location does not exist."
                })

        if attrs.get('image_data'):
            attrs['image_data'] = resolve_image_input(self, attrs['image_data'])

        return attrs

    # ========================================================
    # CREATE
    # ========================================================

    @transaction.atomic
    def create(self, validated_data):
        """
        Create a new student with nested guardians and class assignments.
        
        First class in class_students will be marked as is_current=true.
        """

        # Remove custom fields before Student.objects.create()
        student_guardians_data = validated_data.pop(
            "student_guardians",
            [],
        )

        class_students_data = validated_data.pop(
            "class_students",
            [],
        )

        # Create Student
        student = Student.objects.create(**validated_data)

        # Sync student guardians (create/update/delete)
        self._sync_student_guardians(
            student,
            student_guardians_data,
        )

        # Sync class assignments (create with is_current logic)
        self._sync_class_students(
            student,
            class_students_data,
        )

        return student

    # ========================================================
    # UPDATE
    # ========================================================

    @transaction.atomic
    def update(self, instance, validated_data):
        """
        Update student with optional nested guardians and class assignments.

        If student_guardians is provided: sync (create/update/delete).
        If student_guardians is omitted: keep existing.

        If class_students is provided: sync (create/update/delete with is_current).
        If class_students is omitted: keep existing.
        """

        # student_guardians:
        # If provided: process nested create/update/delete.
        # If not provided: keep existing guardians.
        student_guardians_data = validated_data.pop(
            "student_guardians",
            None,
        )

        # class_students:
        # If provided: replace/sync class assignments with is_current handling.
        # If not provided: keep existing classes.
        class_students_data = validated_data.pop(
            "class_students",
            None,
        )

        # ------------------------------------------------
        # Update Student fields
        # ------------------------------------------------

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        # ------------------------------------------------
        # Sync student guardians
        # ------------------------------------------------

        if student_guardians_data is not None:
            self._sync_student_guardians(
                instance,
                student_guardians_data,
            )

        # ------------------------------------------------
        # Sync class assignments
        # ------------------------------------------------

        if class_students_data is not None:
            self._sync_class_students(
                instance,
                class_students_data,
            )

        return instance

    # ========================================================
    # SYNC STUDENT GUARDIANS
    # ========================================================

    def _sync_student_guardians(self, student, student_guardians_data):
        """
        Rails-like accepts_nested_attributes_for behavior.

        Example:

        {
            "student_guardians": [
                {
                    "id": 10,
                    "relationship": "mother",
                    "is_primary": true
                },
                {
                    "id": 11,
                    "_destroy": true
                },
                {
                    "guardian_id": 5,
                    "relationship": "father"
                },
                {
                    "user": {
                        "email": "newguardian@example.com",
                        "password": "SecurePassword123!",
                        "first_name": "Jane",
                        "last_name": "Smith"
                    },
                    "relationship": "mother"
                }
            ]
        }

        Result:

        ID 10 -> UPDATE
        ID 11 -> DELETE
        guardian_id 5 -> CREATE (link student to existing guardian)
        "user" -> CREATE (new User, new Guardian, new StudentGuardian link)
        """

        for item in student_guardians_data:

            # Get existing link ID.
            # None means this is a new link.
            guardian_link_id = item.pop("id", None)

            # Get destroy flag.
            # Default is False.
            destroy = item.pop("_destroy", False)

            # Get inline guardian data (to create new guardian).
            new_guardian_data = item.pop("user", None)

            # Get guardian object (existing guardian).
            guardian = item.pop("guardian", None)

            # ------------------------------------------------
            # UPDATE OR DELETE EXISTING LINK
            # ------------------------------------------------

            if guardian_link_id:

                # Fetch existing link scoped to this student.
                link = student.student_guardians.filter(
                    pk=guardian_link_id
                ).first()

                if not link:
                    raise serializers.ValidationError({
                        "student_guardians": (
                            f"No existing link with "
                            f"id {guardian_link_id} "
                            f"for this student."
                        )
                    })

                # DELETE existing link
                if destroy:
                    link.delete()
                    continue

                # UPDATE existing link
                if guardian:
                    link.guardian = guardian

                if new_guardian_data is not None:
                    self._update_guardian(link.guardian, new_guardian_data)

                for attr, value in item.items():
                    setattr(link, attr, value)

                link.save()
                continue

            # ------------------------------------------------
            # CREATE NEW LINK
            # ------------------------------------------------

            # Create new guardian if inline data provided.
            if new_guardian_data:
                email = new_guardian_data.get("email")

                # Check if User with this email already exists
                existing_user = (
                    User.objects.filter(email__iexact=email).first()
                    if email else None
                )

                if existing_user:
                    if str(existing_user.role).lower() != User.Role.PARENT.lower():
                        raise serializers.ValidationError({
                            "student_guardians": (
                                f"The user with email {email} must have the PARENT role "
                                "to be linked as a guardian."
                            )
                        })

                    # Linking by email must not pull in a parent who belongs
                    # to students the caller cannot see (another school or
                    # class); that would expose the account and let the
                    # caller change its login.
                    request = self.context.get("request")
                    if request is not None and not parent_within_scope(
                        request.user, existing_user
                    ):
                        raise serializers.ValidationError({
                            "student_guardians": (
                                "A parent account with this email is already linked to "
                                "students outside your access. Ask a platform admin to "
                                "link it."
                            )
                        })

                    # User exists, get or create Guardian for this User
                    guardian, _ = Guardian.objects.get_or_create(
                        user=existing_user,
                        defaults={
                            "name": f"{new_guardian_data.get('first_name', '')} {new_guardian_data.get('last_name', '')}".strip(),
                            "phone_number": new_guardian_data.get("phone_number"),
                            "image_data": new_guardian_data.get("image_data"),
                        }
                    )
                else:
                    # User doesn't exist, create User and Guardian
                    guardian = GuardianInlineSerializer().create(
                        new_guardian_data
                    )

            StudentGuardian.objects.create(
                student=student,
                guardian=guardian,
                **item,
            )

    def _update_guardian(self, guardian, data):
        user = guardian.user
        request = self.context.get("request")
        if request is not None and not (
            request.user.pk == user.pk and request.user.role == User.Role.PARENT
        ):
            check_account_management(request.user, user)
            if "email" in data:
                check_parent_login_change(request.user, user)
        if "email" in data:
            if not data["email"]:
                raise serializers.ValidationError({
                    "student_guardians": {
                        "user": {"email": "Email cannot be empty."}
                    }
                })
            email = User.objects.normalize_email(data["email"])
            if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
                raise serializers.ValidationError({
                    "student_guardians": {
                        "user": {"email": "A user with this email already exists."}
                    }
                })
            user.email = email
            guardian.email = email

        for field in ("first_name", "last_name"):
            if field in data:
                setattr(user, field, data[field])
        if "first_name" in data or "last_name" in data:
            guardian.name = f"{user.first_name} {user.last_name}".strip()
        for field in ("phone_number", "image_data"):
            if field in data:
                setattr(guardian, field, data[field])
        user.save()
        guardian.save()

    # ========================================================
    # SYNC CLASS STUDENTS
    # ========================================================

    def _sync_class_students(self, student, class_students_data):
        """
        Rails-like nested class_students handling with is_current logic.

        When creating: first class is marked as is_current=true.
        When updating: handle create/update/delete with flexible is_current.

        Example:

        {
            "class_students": [
                {
                    "class_id": 1,
                    "is_current": true
                },
                {
                    "class_id": 2,
                    "is_current": false
                },
                {
                    "id": 5,
                    "is_current": true
                },
                {
                    "id": 6,
                    "_destroy": true
                }
            ]
        }

        Result:
        - Create new assignments for classes 1, 2
        - Update is_current for existing ID 5
        - Delete assignment ID 6
        """

        existing_assignments = {
            cs.id: cs
            for cs in student.class_students.all()
        }

        for index, item in enumerate(class_students_data):

            # Get existing assignment ID.
            # None means this is a new assignment.
            assignment_id = item.pop("id", None)

            # Get destroy flag.
            destroy = item.pop("_destroy", False)

            # Get is_current value.
            is_current = item.pop("is_current", False)

            # Get class object.
            class_obj = item.pop("class_obj", None)

            # ------------------------------------------------
            # CREATE NEW ASSIGNMENT
            # ------------------------------------------------

            if assignment_id is None:

                if not class_obj:
                    raise serializers.ValidationError({
                        "class_students": (
                            f"'class_id' is required for new class assignment."
                        )
                    })

                # On creation, mark first class as is_current
                if index == 0 and not self.instance:
                    is_current = True

                assignment = ClassStudent(
                    student=student,
                    class_obj=class_obj,
                    is_current=is_current,
                )
                assignment.save()

                continue

            # ------------------------------------------------
            # UPDATE OR DELETE EXISTING ASSIGNMENT
            # ------------------------------------------------

            assignment = existing_assignments.get(assignment_id)

            if not assignment:
                raise serializers.ValidationError({
                    "class_students": (
                        f"No existing assignment with "
                        f"id {assignment_id} "
                        f"for this student."
                    )
                })

            # DELETE existing assignment
            if destroy:
                assignment.delete()
                continue

            # UPDATE existing assignment
            assignment.is_current = is_current
            assignment.save()

        ClassStudent.ensure_current_for_student(student)



class StudentGuardianDetailSerializer(serializers.ModelSerializer):
    guardian = GuardianSerializer(read_only=True)

    class Meta:
        model = StudentGuardian
        fields = [
            "id",
            "guardian",
            "relationship",
            "is_primary",
        ]


class StudentDetailSerializer(StudentSerializer):
    """
    Detail response serializer for Student.
    Shows full nested data for guardians and classes.
    """
    student_guardians = StudentGuardianDetailSerializer(
        many=True,
        read_only=True,
    )

    class Meta(StudentSerializer.Meta):
        fields = StudentSerializer.Meta.fields
        read_only_fields = StudentSerializer.Meta.read_only_fields

    def to_representation(self, instance):
        """
        Detail response includes full class serializer data.
        """
        data = super().to_representation(instance)
        
        # Override class_students with full ClassSerializer data
        class_students_list = self._related_rows(
            instance,
            "class_students",
            "class_obj__branch",
            "class_obj__academic_year",
        )
        
        class_students_data = []
        for cs in class_students_list:
            class_students_data.append({
                "id": cs.id,
                "class_id": cs.class_obj.id,
                "is_current": cs.is_current,
                "class": ClassSerializer(cs.class_obj).data,
            })
        
        data["class_students"] = class_students_data
        return data


class StudentGuardianSerializer(serializers.ModelSerializer):
    student_id = serializers.PrimaryKeyRelatedField(
        source="student",
        queryset=Student.objects.all(),
    )

    guardian_id = serializers.PrimaryKeyRelatedField(
        source="guardian",
        queryset=Guardian.objects.all(),
    )

    class Meta:
        model = StudentGuardian

        fields = [
            "id",
            "student_id",
            "guardian_id",
            "relationship",
            "is_primary",
        ]

        read_only_fields = [
            "id",
        ]
