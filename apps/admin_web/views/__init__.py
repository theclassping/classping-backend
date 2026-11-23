"""Admin-web views grouped by business domain.

The legacy implementation remains behind a compatibility module while each
domain gets a stable import surface. URLs continue importing from this module,
so endpoint names and behavior remain unchanged during the migration.
"""

from .auth import dashboard, login_view, logout_view, platform_admin_required
from .activities import activity_delete, activity_detail, activity_form, activity_list
from .students import student_delete, student_detail, student_form, student_list, student_import, student_export
from .guardians import guardian_delete, guardian_detail, guardian_form, guardian_list
from .payments import (
    payment_delete, payment_detail, payment_export, payment_form, payment_import, payment_list, payment_review,
    student_invoice_detail, student_invoice_export, student_invoice_list,
)
from .gateway_payments import (
    gateway_payment_cancel, gateway_payment_detail, gateway_payment_export, gateway_payment_list, gateway_payment_refund,
    gateway_payment_settle, gateway_payment_sync,
)
from .settings import (
    role_permissions, settings_delete, settings_detail, settings_form, settings_list,
)
from .schools import (
    class_delete, class_detail, class_form,
    school_detail, school_form, school_list, school_set_active,
)
from .users import (
    location_children, user_activate, user_create, user_deactivate, user_detail,
    user_edit, user_list,
)
from .staff import staff_detail, staff_list
from .staff_mutations import staff_activate, staff_create, staff_deactivate, staff_edit
from .branches import branch_detail, branch_create, branch_edit, branch_deactivate, branch_set_active, storage_overview
from .payout_accounts import payout_account_delete, payout_account_edit
from .settlements import settlement_detail, settlement_export, settlement_list, settlement_preview
from .wallets import (
    wallet_detail, wallet_export, wallet_ledger_export, wallet_list, wallet_settle, withdrawal_export, withdrawal_detail, withdrawal_list, withdrawal_resend, withdrawal_resolve,
    withdrawal_sync,
)

__all__ = [name for name in globals() if not name.startswith("_")]
from .subscriptions import (
    addon_form, addon_list, feature_form, feature_list, plan_form, plan_list, subscription_detail,
    subscription_list,
)
