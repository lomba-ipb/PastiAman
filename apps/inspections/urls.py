from django.urls import path

from . import views

app_name = "inspections"
urlpatterns = [
    path("pratinjau/", views.preview, name="preview"),
    path("pratinjau/progres/", views.preview_progress, name="progress"),
    path("pratinjau/foto/<str:name>/", views.preview_photo, name="photo"),
]
