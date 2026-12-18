from django.urls import path

from . import views, views_accounts as accounts, views_notifications, views_passkeys, views_push

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("dashboard/status/", views.dashboard_status, name="dashboard_status"),
    path("notifications/", views_notifications.notifications_feed, name="notifications_feed"),
    path("notifications/read/", views_notifications.notifications_mark_read, name="notifications_read"),
    path("search/", views.search, name="search"),

    path("boards/", views.board_list, name="board_list"),
    path("boards/new/", views.board_create, name="board_create"),
    path("boards/<int:pk>/", views.board_edit, name="board_edit"),
    path("boards/<int:pk>/delete/", views.board_delete, name="board_delete"),
    path("boards/<int:pk>/alert/", views.board_alert, name="board_alert"),
    path("alerts/", views.alert_history, name="alert_history"),
    path("settings/alert-email-test/", views.alert_email_test, name="alert_email_test"),
    path("settings/alert-sms-test/", views.alert_sms_test, name="alert_sms_test"),
    path("push/subscribe/", views_push.subscribe, name="push_subscribe"),
    path("push/unsubscribe/", views_push.unsubscribe, name="push_unsubscribe"),
    path("push/test/", views_push.test, name="push_test"),
    path("sw.js", views_push.service_worker, name="service_worker"),
    path("boards/<int:pk>/duplicate/", views.board_duplicate, name="board_duplicate"),
    path("boards/<int:pk>/screen-password/", views.board_screen_password, name="board_screen_password"),

    path("notice-sets/", views.playlist_list, name="playlist_list"),
    path("notice-sets/new/", views.playlist_create, name="playlist_create"),
    path("notice-sets/<int:pk>/", views.playlist_edit, name="playlist_edit"),
    path("notice-sets/<int:pk>/add/", views.playlist_add_items, name="playlist_add_items"),
    path("notice-sets/<int:pk>/delete/", views.playlist_delete, name="playlist_delete"),
    path("notice-sets/<int:pk>/duplicate/", views.playlist_duplicate, name="playlist_duplicate"),

    path("library/", views.library, name="library"),
    path("library/upload/", views.library_upload, name="library_upload"),
    path("library/new-text/", views.text_create, name="text_create"),
    path("library/<int:pk>/", views.asset_edit, name="asset_edit"),
    path("library/<int:pk>/delete/", views.asset_delete, name="asset_delete"),
    path("library/delete/", views.asset_bulk_delete, name="asset_bulk_delete"),

    path("settings/", views.org_settings, name="settings"),

    path("members/", accounts.member_list, name="member_list"),
    path("members/<int:pk>/", accounts.member_edit, name="member_edit"),
    path("members/<int:pk>/remove/", accounts.member_remove, name="member_remove"),
    path("registration-requests/", accounts.registration_list, name="registration_list"),
    path("registration-requests/<int:pk>/approve/", accounts.registration_approve, name="registration_approve"),
    path("registration-requests/<int:pk>/reject/", accounts.registration_reject, name="registration_reject"),
    path("organizations/", accounts.organization_list, name="organization_list"),
    path("organizations/new/", accounts.organization_create, name="organization_create"),
    path("organizations/<int:pk>/", accounts.organization_edit, name="organization_edit"),
    path("organizations/<int:pk>/delete/", accounts.organization_delete, name="organization_delete"),
    path("switch/", accounts.switch_organization, name="switch_organization"),
    path("no-organization/", accounts.no_organization, name="no_organization"),
    path("account/", accounts.account, name="account"),
    path("account/passkeys/", views_passkeys.passkey_add, name="passkey_add"),
    path("account/passkeys/<int:pk>/remove/", views_passkeys.passkey_remove, name="passkey_remove"),

    # The token routes come first: Django's <slug:slug> converter would also
# match a UUID, and the default link must keep working for screens already
# set up in a building.
    path("display/<uuid:token>/", views.display, name="display"),
    path("display/<uuid:token>/data/", views.display_data, name="display_data"),
    path("display/<slug:slug>/", views.display_slug, name="display_slug"),
    path("display/<slug:slug>/data/", views.display_data_slug, name="display_data_slug"),
]
