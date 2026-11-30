"""
API views for media upload operations.
"""
import errno
import logging
import os
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from apps.users.permissions import RoleBasedAccessPermission
from rest_framework.views import APIView
from django.conf import settings

from apps.branch_subscriptions.offers import storage_offers
from apps.uploads.paths import UploadTargetNotFound, resolve_upload_location
from apps.uploads.services.media import (
    MediaInputError,
    MediaService,
    StorageFullError,
    StorageLockedError,
    UploadStoreUnavailable,
    remove_partial_file,
)
from apps.uploads.serializers import (
    PresignUrlSerializer,
    PresignUrlResponseSerializer,
)
from apps.uploads.storage import get_storage, is_valid_upload_token, read_upload_token, validate_file_key
from apps.core.access import user_can_access_media

logger = logging.getLogger(__name__)


class HasValidUploadToken(BasePermission):
    """Allow a PUT carrying the signed token issued by LocalStorage presign."""

    def has_permission(self, request, view):
        return is_valid_upload_token(
            request.query_params.get("token"),
            view.kwargs.get("file_key", ""),
        )


class PresignUrlView(APIView):
    """
    POST /api/media/presign
    
    Request body:
    {
        "filename": "logo-1.png",
        "content_type": "image/png",   # jpeg, png, webp, gif, heic, heif;
                                       # or video/mp4, video/quicktime, video/webm
                                       # (videos only for activity/assessment)
        "size": 70389,                 # exact bytes; the upload must match
                                       # (max MAX_UPLOAD_BYTES for images,
                                       # MAX_VIDEO_UPLOAD_BYTES for videos)
        "expires_in": 3600,
        "purpose": "activity",         # activity|assessment|payment|student|guardian|general
        "class_id": 12,                # required for activity, assessment, payment
        "branch_id": 3                 # optional for student, guardian, general
    }

    The key is built under the branch the upload belongs to:
    branch_{id}/class_{id}/{category}/... or branch_{id}/{category}/...
    For student/guardian/general, the branch is branch_id if sent, else the
    uploader's staff branch, else the only branch they can see.

    The client must PUT the file to presigned_url with exactly this
    Content-Type header and byte size, or the upload is rejected.

    If the file would take the branch past its storage capacity, the response
    is 403 with {"code": "storage_full", "used_bytes", "capacity_bytes", ...}.
    
    Response:
    {
        "file_key": "branch_3/class_12/activities/abc123def456.png",
        "presigned_url": "https://...",
        "expires_in": 3600,
        "content_type": "image/png"
    }
    """
    permission_classes = [RoleBasedAccessPermission]
    
    def post(self, request):
        serializer = PresignUrlSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        data = serializer.validated_data
        try:
            location = resolve_upload_location(
                request.user,
                data['purpose'],
                class_id=data.get('class_id'),
                branch_id=data.get('branch_id'),
            )
        except UploadTargetNotFound as error:
            return Response({'error': str(error)}, status=status.HTTP_404_NOT_FOUND)
        except MediaInputError as error:
            return Response({'error': str(error)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = MediaService.generate_presign_url(
                filename=data['filename'],
                content_type=data['content_type'],
                size=data['size'],
                user_id=request.user.pk,
                location=location,
                expires_in=data.get('expires_in', 3600),
            )
            
            response_serializer = PresignUrlResponseSerializer(result)
            return Response(response_serializer.data, status=status.HTTP_200_OK)
        except StorageFullError as error:
            return Response(
                {
                    'error': str(error),
                    'code': error.code,
                    'branch_id': error.branch_id,
                    'used_bytes': error.used_bytes,
                    'capacity_bytes': error.capacity_bytes,
                    'requested_bytes': error.incoming_bytes,
                    # What the branch can buy right away (add-on or bigger plan).
                    **storage_offers(),
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        except StorageLockedError as error:
            return Response(
                {'error': str(error), 'code': error.code, 'branch_id': error.branch_id, 'feature': 'storage_bytes'},
                status=status.HTTP_403_FORBIDDEN,
            )
        except MediaInputError as error:
            return Response({'error': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        except UploadStoreUnavailable:
            return Response(
                {'error': 'Upload service is temporarily unavailable. Please try again shortly.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception:
            logger.exception("Failed to generate presigned upload URL")
            return Response(
                {'error': 'Failed to generate upload URL.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class UploadView(APIView):
    """
    PUT /api/media/upload/{file_key}
    
    Upload binary file data to local storage.
    
    Request:
    - Method: PUT
    - Content-Type: image/jpeg (or appropriate MIME type)
    - Body: Binary file data
    
    Response:
    - 204 No Content (file saved successfully)
    """
    # LocalStorage returns a presigned-style URL that is uploaded directly by
    # the browser and therefore does not include the user's JWT header. The
    # signed, expiring token in that URL is the only upload capability: it
    # names one key and, like R2's signed headers, its type and size.
    permission_classes = [HasValidUploadToken]

    CHUNK_BYTES = 1024 * 1024

    def put(self, request, file_key):
        """Handle file upload via PUT request."""
        payload = read_upload_token(request.query_params.get("token"), file_key) or {}
        content_type = request.META.get("CONTENT_TYPE", "").split(";")[0].strip()
        if "ct" in payload and content_type != payload["ct"]:
            return Response(
                {'error': 'Content-Type does not match the upload URL.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        expected_len = payload.get("len")
        size_mismatch = Response(
            {'error': 'File size does not match the upload URL.'},
            status=status.HTTP_403_FORBIDDEN,
        )
        declared_len = request.META.get("CONTENT_LENGTH") or ""
        if expected_len is not None and declared_len.isdigit() and int(declared_len) != expected_len:
            return size_mismatch

        try:
            safe_file_key = validate_file_key(file_key)
            media_root = os.path.abspath(settings.MEDIA_ROOT)
            os.makedirs(media_root, exist_ok=True)

            file_path = os.path.abspath(os.path.join(media_root, safe_file_key))
            if os.path.commonpath([media_root, file_path]) != media_root:
                return Response(
                    {'error': 'Invalid file path.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            os.makedirs(os.path.dirname(file_path), exist_ok=True)

            # Stream to disk instead of request.body: videos can be hundreds
            # of MB, and request.body is capped by DATA_UPLOAD_MAX_MEMORY_SIZE.
            written = 0
            try:
                with open(file_path, 'wb') as f:
                    while True:
                        chunk = request._request.read(self.CHUNK_BYTES)
                        if not chunk:
                            break
                        written += len(chunk)
                        if expected_len is not None and written > expected_len:
                            break
                        f.write(chunk)
            except OSError as exc:
                remove_partial_file(file_path)
                if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    logger.error("Media disk is full; rejected upload %s", safe_file_key)
                    return Response(
                        {'error': 'Server storage is full. Please try again later.', 'code': 'server_storage_full'},
                        status=status.HTTP_507_INSUFFICIENT_STORAGE,
                    )
                raise

            if expected_len is not None and written != expected_len:
                remove_partial_file(file_path)
                return size_mismatch

            return Response(status=status.HTTP_204_NO_CONTENT)

        except ValueError as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            logger.exception("Failed to save uploaded file")
            return Response(
                {'error': 'File upload failed.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

class MediaDownloadUrlView(APIView):
    permission_classes = [RoleBasedAccessPermission]

    def get(self, request):
        file_key = request.query_params.get("file_key")

        if not file_key:
            return Response(
                {"error": "file_key is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            safe_file_key = validate_file_key(file_key)
            storage = get_storage()

            if not storage.verify_object_exists(safe_file_key):
                return Response(
                    {"error": "File not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            if not user_can_access_media(request.user, safe_file_key):
                return Response(
                    {"error": "File not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            url = storage.generate_presigned_download_url(
                file_key=safe_file_key,
                expires_in=3600,
            )

            return Response(
                {
                    "url": url,
                    "expires_in": 3600,
                },
                status=status.HTTP_200_OK,
            )

        except Exception:
            logger.exception("Failed to generate presigned download URL")
            return Response(
                {"error": "Failed to generate download URL."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
