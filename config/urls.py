"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from apps.payments.views import pay
from apps.core.views import homepage, landing
from apps.inspections.video import upload_video, video_file, video_status
from apps.inspections.views import demo

urlpatterns = [
    path('', landing, name='landing'),
    path('beranda/', homepage, name='homepage'),
    path("akun/", include("apps.accounts.urls")),
    path('admin/', admin.site.urls),
    path('demo/', demo, name = 'demo'),
    path('demo/video/', upload_video, name='upload_video'),
    path('demo/video/status/', video_status, name='video_status'),
    path('demo/video/file/', video_file, name='video_file'),
    path('payments/', pay, name='pay'),
]
