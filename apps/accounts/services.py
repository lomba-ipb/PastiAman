from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .models import Profile


def send_login_notification(user):
    """Send a best-effort email after a successful login when enabled."""
    if not user.email:
        return False

    profile = Profile.objects.filter(user=user).first()
    if profile is not None and not profile.notify_new_login:
        return False

    login_time = timezone.localtime().strftime("%d-%m-%Y %H:%M %Z")
    return bool(send_mail(
        subject="Login berhasil ke akun PastiAman",
        message=(
            f"Halo {user.get_full_name().strip() or user.get_username()},\n\n"
            "Ada login berhasil ke akun PastiAman kamu. "
            f"Waktu login: {login_time}.\n\n"
            "Jika ini bukan kamu, segera ubah kata sandi akun."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=True,
    ))
