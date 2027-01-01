from django.urls import path

from apps.deals import views

app_name = "deals"

urlpatterns = [
    path("baru/", views.deal_create, name="create"),
    path("<uuid:deal_id>/", views.deal_detail, name="detail"),
]