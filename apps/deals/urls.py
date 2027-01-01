from django.urls import path

from apps.deals import views

app_name = "deals"

urlpatterns = [
    path("baru/", views.deal_create, name="create"),
    path("undangan/", views.invite_open, name="invite_open"),
    path("undangan/<str:token>/", views.invite_detail, name="invite_detail"),
    path("<uuid:deal_id>/", views.deal_detail, name="detail"),
    path("<uuid:deal_id>/undangan/", views.deal_issue_invitation, name="issue_invitation"),
]