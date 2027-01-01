from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("daftar/", views.register_view, name="register"),
    path("masuk/", views.login_view, name="login"),
    path("profil/", views.profile_view, name="profile"),
    path("profil/edit/", views.profile_edit_view, name="profile-edit"),
    path("profil/pengaturan/", views.profile_settings_view, name="profile-settings"),
    path("keluar/", views.logout_view, name="logout"),
]
