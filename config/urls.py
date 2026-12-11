from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from boards import views_auth, views_registration
from boards.auth import LoginForm

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("login/", auth_views.LoginView.as_view(template_name="boards/login.html", redirect_authenticated_user=True,
                                                authentication_form=LoginForm), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", views_registration.register, name="register"),
    path("registration-pending/", views_registration.registration_pending, name="registration_pending"),
    path("password-reset/", views_auth.ThrottledPasswordResetView.as_view(), name="password_reset"),
    path("password-reset/sent/", auth_views.PasswordResetDoneView.as_view(
        template_name="boards/password_reset_done.html"), name="password_reset_done"),
    path("password-reset/<uidb64>/<token>/", views_auth.PasswordResetConfirmView.as_view(),
         name="password_reset_confirm"),
    path("password-reset/complete/", auth_views.PasswordResetCompleteView.as_view(
        template_name="boards/password_reset_complete.html"), name="password_reset_complete"),
    path("", include("boards.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
