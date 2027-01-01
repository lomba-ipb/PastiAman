from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("daftar/", views.register_view, name="register"),
    path("masuk/", views.login_view, name="login"),
    path("profil/", views.profile_view, name="profile"),
    path("keluar/", views.logout_view, name="logout"),
]
