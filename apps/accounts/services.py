import logging
import smtplib

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone

from .models import Profile

logger = logging.getLogger(__name__)


def send_login_notification(user):
    """Send a best-effort email after a successful login when enabled."""
    if not user.email:
        return False

    profile = Profile.objects.filter(user=user).first()
    if profile is not None and not profile.notify_new_login:
        return False

    login_time = timezone.localtime().strftime("%d-%m-%Y %H:%M %Z")
    message = EmailMessage(
        subject="Login berhasil ke akun PastiAman",
        body=(
            f"Halo {user.get_full_name().strip() or user.get_username()},\n\n"
            "Ada login berhasil ke akun PastiAman kamu. "
            f"Waktu login: {login_time}.\n\n"
            "Jika ini bukan kamu, segera ubah kata sandi akun."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    try:
        return bool(message.send(using="default"))
    except (OSError, smtplib.SMTPException) as error:
        logger.warning(
            "Login notification email could not be sent (%s).",
            type(error).__name__,
        )
        return False
