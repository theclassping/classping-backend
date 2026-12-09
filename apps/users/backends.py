from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from apps.core.phone import InvalidPhoneNumber, normalize_phone


class EmailOrPhoneBackend(ModelBackend):
    """Authenticate with users.email, or users.phone_number when the identifier has no "@".

    Covers every authenticate() caller: the API login, the admin web form and
    Django admin.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if username is None or password is None:
            return None
        username = str(username).strip()
        if "@" in username:
            return super().authenticate(request, username=username, password=password)

        user = None
        try:
            user = User._default_manager.filter(phone_number=normalize_phone(username)).first()
        except InvalidPhoneNumber:
            pass
        if user is None:
            # Hash anyway so an unknown phone takes as long as a wrong password.
            User().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
