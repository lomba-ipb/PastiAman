from django.urls import path

from apps.evidence import views

app_name = "evidence"

urlpatterns = [
    path("transaksi/<uuid:deal_id>/unggah/siapkan/", views.prepare_upload, name="prepare_upload"),
    path("transaksi/<uuid:deal_id>/unggah/<uuid:upload_id>/selesai/", views.finalize_upload_view, name="finalize_upload"),
    path("transaksi/<uuid:deal_id>/foto/<uuid:photo_id>/hapus/", views.remove_presell_photo_view, name="remove_presell_photo"),
    path("transaksi/<uuid:deal_id>/foto/<uuid:photo_id>/", views.photo_read, name="photo_read"),
    path("local/upload/<str:token>/", views.local_upload, name="local_upload"),
    path("local/read/<str:token>/", views.local_read, name="local_read"),
]
