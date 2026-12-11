from allauth.account.views import LoginView as AllauthLoginView
from allauth.account.views import SignupView as AllauthSignupView
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from boards import views_activation, views_auth, views_registration

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("login/", AllauthLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", AllauthSignupView.as_view(), name="register"),
    path("registration-pending/", views_registration.registration_pending, name="registration_pending"),
    path("activate/", views_activation.activate_page, name="activate"),
    path("activate/sent/", views_activation.activation_sent, name="activation_sent"),
    path("activate/resend/", views_activation.activation_resend, name="activation_resend"),
    path("activate/link/<str:token>/", views_activation.activate_link, name="activate_link"),
    path("activate/done/", views_activation.activation_done, name="activation_done"),
    path("password-reset/", views_auth.ThrottledPasswordResetView.as_view(), name="password_reset"),
    path("password-reset/sent/", auth_views.PasswordResetDoneView.as_view(
        template_name="boards/password_reset_done.html"), name="password_reset_done"),
    path("password-reset/<uidb64>/<token>/", views_auth.PasswordResetConfirmView.as_view(),
         name="password_reset_confirm"),
    path("password-reset/complete/", auth_views.PasswordResetCompleteView.as_view(
        template_name="boards/password_reset_complete.html"), name="password_reset_complete"),
    # allauth's own pages live under /accounts/ so they cannot collide with
    # the app's own /login/, /register/ or /password-reset/.
    path("accounts/", include("allauth.urls")),
    path("", include("boards.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
