from django.urls import path

from . import views


app_name = "admin_web"


urlpatterns = [
    # Login page
    path(
        "login/",
        views.login_view,
        name="login",
    ),

    # Logout
    path(
        "logout/",
        views.logout_view,
        name="logout",
    ),

    # Admin dashboard/home
    path(
        "",
        views.dashboard,
        name="dashboard",
    ),

    path("activities/", views.activity_list, name="activity_list"),
    path("activities/add/", views.activity_form, name="activity_create"),
    path("activities/<int:pk>/", views.activity_detail, name="activity_detail"),
    path("activities/<int:pk>/edit/", views.activity_form, name="activity_edit"),
    path("activities/<int:pk>/delete/", views.activity_delete, name="activity_delete"),
    path("students/", views.student_list, name="student_list"),
    path("students/import/", views.student_import, name="student_import"),
    path("students/export/", views.student_export, name="student_export"),
    path("students/add/", views.student_form, name="student_create"),
    path("students/<int:pk>/", views.student_detail, name="student_detail"),
    path("students/<int:pk>/edit/", views.student_form, name="student_edit"),
    path("students/<int:pk>/delete/", views.student_delete, name="student_delete"),
    path("guardians/", views.guardian_list, name="guardian_list"),
    path("guardians/add/", views.guardian_form, name="guardian_create"),
    path("guardians/<int:pk>/", views.guardian_detail, name="guardian_detail"),
    path("guardians/<int:pk>/edit/", views.guardian_form, name="guardian_edit"),
    path("guardians/<int:pk>/delete/", views.guardian_delete, name="guardian_delete"),
    path("classes/<int:pk>/", views.class_detail, name="class_detail"),
    path("schools/<int:school_pk>/classes/add/", views.class_form, name="class_create"),
    path("schools/<int:school_pk>/classes/<int:pk>/edit/", views.class_form, name="class_edit"),
    path("schools/<int:school_pk>/classes/<int:pk>/delete/", views.class_delete, name="class_delete"),
    path("payments/", views.payment_list, name="payment_list"),
    path("payments/import/", views.payment_import, name="payment_import"),
    path("payments/export/", views.payment_export, name="payment_export"),
    path("payments/add/", views.payment_form, name="payment_create"),
    path("payments/<int:pk>/", views.payment_detail, name="payment_detail"),
    path("payments/<int:pk>/edit/", views.payment_form, name="payment_edit"),
    path("payments/<int:pk>/delete/", views.payment_delete, name="payment_delete"),
    path(
        "payments/<int:pk>/<str:action>/",
        views.payment_review,
        name="payment_review",
    ),
    path("subscriptions/", views.subscription_list, name="subscription_list"),
    path("subscriptions/<int:pk>/", views.subscription_detail, name="subscription_detail"),
    path("plans/", views.plan_list, name="plan_list"),
    path("plans/new/", views.plan_form, name="plan_create"),
    path("plans/<int:pk>/", views.plan_form, name="plan_edit"),
    path("plans/features/", views.feature_list, name="feature_list"),
    path("plans/features/new/", views.feature_form, name="feature_create"),
    path("plans/features/<int:pk>/", views.feature_form, name="feature_edit"),
    path("plans/addons/", views.addon_list, name="addon_list"),
    path("plans/addons/new/", views.addon_form, name="addon_create"),
    path("plans/addons/<int:pk>/", views.addon_form, name="addon_edit"),
    path("gateway-payments/", views.gateway_payment_list, name="gateway_payment_list"),
    path("gateway-payments/export/", views.gateway_payment_export, name="gateway_payment_export"),
    path("gateway-payments/<int:pk>/", views.gateway_payment_detail, name="gateway_payment_detail"),
    path("gateway-payments/<int:pk>/sync/", views.gateway_payment_sync, name="gateway_payment_sync"),
    path("gateway-payments/<int:pk>/cancel/", views.gateway_payment_cancel, name="gateway_payment_cancel"),
    path("gateway-payments/<int:pk>/refund/", views.gateway_payment_refund, name="gateway_payment_refund"),
    path("gateway-payments/<int:pk>/settle/", views.gateway_payment_settle, name="gateway_payment_settle"),
    path("settlements/", views.settlement_list, name="settlement_list"),
    path("settlements/preview/", views.settlement_preview, name="settlement_preview"),
    path("settlements/<int:pk>/", views.settlement_detail, name="settlement_detail"),
    path("settlements/<int:pk>/export/", views.settlement_export, name="settlement_export"),
    path("wallets/", views.wallet_list, name="wallet_list"),
    path("wallets/export/", views.wallet_export, name="wallet_export"),
    path("wallets/<int:branch_pk>/", views.wallet_detail, name="wallet_detail"),
    path("wallets/<int:branch_pk>/export/", views.wallet_ledger_export, name="wallet_ledger_export"),
    path("wallets/<int:branch_pk>/settle/", views.wallet_settle, name="wallet_settle"),
    path("withdrawals/", views.withdrawal_list, name="withdrawal_list"),
    path("withdrawals/export/", views.withdrawal_export, name="withdrawal_export"),
    path("withdrawals/<int:pk>/", views.withdrawal_detail, name="withdrawal_detail"),
    path("withdrawals/<int:pk>/sync/", views.withdrawal_sync, name="withdrawal_sync"),
    path("withdrawals/<int:pk>/resend/", views.withdrawal_resend, name="withdrawal_resend"),
    path("withdrawals/<int:pk>/mark-success/", views.withdrawal_resolve, {"succeeded": True}, name="withdrawal_mark_success"),
    path("withdrawals/<int:pk>/mark-failed/", views.withdrawal_resolve, {"succeeded": False}, name="withdrawal_mark_failed"),
    path("student-invoices/", views.student_invoice_list, name="student_invoice_list"),
    path("student-invoices/export/", views.student_invoice_export, name="student_invoice_export"),
    path("student-invoices/<int:pk>/", views.student_invoice_detail, name="student_invoice_detail"),
    path("settings/<slug:section>/", views.settings_list, name="settings_list"),
    path("settings/<slug:section>/add/", views.settings_form, name="settings_create"),
    path(
        "settings/<slug:section>/<int:pk>/",
        views.settings_detail,
        name="settings_detail",
    ),
    path(
        "settings/<slug:section>/<int:pk>/edit/",
        views.settings_form,
        name="settings_edit",
    ),
    path(
        "settings/<slug:section>/<int:pk>/delete/",
        views.settings_delete,
        name="settings_delete",
    ),

    # School pages
    path(
        "schools/",
        views.school_list,
        name="school_list",
    ),

    path(
        "schools/add/",
        views.school_form,
        name="school_create",
    ),

    path(
        "schools/<int:pk>/",
        views.school_detail,
        name="school_detail",
    ),
    path("users/<int:pk>/", views.user_detail, name="user_detail"),
    path("staff/<int:pk>/", views.staff_detail, name="staff_detail"),
    
    path(
        "schools/<int:pk>/edit/",
        views.school_form,
        name="school_edit",
    ),
    path("schools/<int:pk>/deactivate/", views.school_set_active, {"active": False}, name="school_deactivate"),
    path("schools/<int:pk>/activate/", views.school_set_active, {"active": True}, name="school_activate"),
    
    # Branches
    path("storage/", views.storage_overview, name="storage_overview"),
    path(
        "schools/<int:school_pk>/branches/add/",
        views.branch_create,
        name="branch_create",
    ),
    path(
        "schools/<int:school_pk>/branches/<int:pk>/",
        views.branch_detail,
        name="branch_detail",
    ),
    path(
        "schools/<int:school_pk>/branches/<int:pk>/edit/",
        views.branch_edit,
        name="branch_edit",
    ),

    path(
        "schools/<int:school_pk>/branches/<int:pk>/deactivate/",
        views.branch_set_active,
        name="branch_deactivate",
        kwargs={"active": False},
    ),
    path(
        "schools/<int:school_pk>/branches/<int:pk>/activate/",
        views.branch_set_active,
        name="branch_activate",
        kwargs={"active": True},
    ),
    path(
        "schools/<int:school_pk>/branches/<int:branch_pk>/payout-accounts/<int:pk>/edit/",
        views.payout_account_edit,
        name="payout_account_edit",
    ),
    path(
        "schools/<int:school_pk>/branches/<int:branch_pk>/payout-accounts/<int:pk>/delete/",
        views.payout_account_delete,
        name="payout_account_delete",
    ),
    
    # ---------------------------------------------------------
    # Admin Web Location API
    # ---------------------------------------------------------
    path(
        "locations/children/",
        views.location_children,
        name="location_children",
    ),
    
    # =========================================================
# Users
# =========================================================

path(
    "users/",
    views.user_list,
    name="user_list",
),

    path(
        "role-permissions/",
        views.role_permissions,
        name="role_permissions",
    ),

path(
    "users/add/",
    views.user_create,
    name="user_create",
),

path(
    "users/<int:pk>/edit/",
    views.user_edit,
    name="user_edit",
),

path(
    "users/<int:pk>/deactivate/",
    views.user_deactivate,
    name="user_deactivate",
),

path(
    "users/<int:pk>/activate/",
    views.user_activate,
    name="user_activate",
),

# Staff
path(
    "staff/",
    views.staff_list,
    name="staff_list",
),
path(
    "staff/add/",
    views.staff_create,
    name="staff_create",
),
path(
    "staff/<int:pk>/edit/",
    views.staff_edit,
    name="staff_edit",
),
path(
    "staff/<int:pk>/deactivate/",
    views.staff_deactivate,
    name="staff_deactivate",
),
path(
    "staff/<int:pk>/activate/",
    views.staff_activate,
    name="staff_activate",
),
]
