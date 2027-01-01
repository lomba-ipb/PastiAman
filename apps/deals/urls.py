from django.urls import path

from apps.deals import views

app_name = "deals"

urlpatterns = [
    path("baru/", views.deal_create, name="create"),
    path("undangan/", views.invite_open, name="invite_open"),
    path("undangan/<str:token>/", views.invite_detail, name="invite_detail"),
    path("<uuid:deal_id>/", views.deal_detail, name="detail"),
    path("<uuid:deal_id>/undangan/", views.deal_issue_invitation, name="issue_invitation"),
    path("<uuid:deal_id>/revisi/", views.deal_create_revision, name="create_revision"),
    path("<uuid:deal_id>/tanya/", views.deal_ask_question, name="ask_question"),
    path("<uuid:deal_id>/tanya/<int:question_id>/jawab/", views.deal_answer_question,name="answer_question"),
    path("<uuid:deal_id>/setujui/", views.deal_approve_revision, name="approve_revision"),
    path("<uuid:deal_id>/aksi/<str:action>/", views.deal_transition, name="transition"),
]