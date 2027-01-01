from django.conf import settings
from django.db import models


class Profile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    domicile = models.CharField(max_length=120, blank=True)
    whatsapp = models.CharField(max_length=30, blank=True)
    instagram = models.CharField(max_length=100, blank=True)
    facebook = models.CharField(max_length=100, blank=True)
    photo = models.ImageField(upload_to="profiles/%Y/%m/", blank=True)

    def __str__(self):
        return f"Profile for {self.user}"
