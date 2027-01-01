from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import (
    LoginForm,
    NotificationPreferencesForm,
    ProfileAccountForm,
    ProfilePasswordChangeForm,
    ProfileForm,
    RegisterForm,
)
from .models import Profile
from .services import send_login_notification

User = get_user_model()


def _login_redirect(request):
    target = request.POST.get("next", request.GET.get("next", "")).strip()
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return HttpResponseRedirect(target)
    return redirect("homepage")


def login_view(request):
    if request.user.is_authenticated:
        return _login_redirect(request)

    form = LoginForm(request=request)

    if request.method == "POST":
        form = LoginForm(request=request, data=request.POST)

        if form.is_valid():
            login(request, form.user)

            if form.cleaned_data.get("remember_me"):
                request.session.set_expiry(60 * 60 * 24 * 14)
            else:
                request.session.set_expiry(0)

            send_login_notification(form.user)
            return _login_redirect(request)

    return render(request, "accounts/login.html", {"form": form})

def register_view(request):
    if request.user.is_authenticated:
        return redirect("homepage")

    form = RegisterForm()

    if request.method == "POST":
        form = RegisterForm(request.POST)

        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, "Akun kamu berhasil dibuat.")
            return redirect("homepage")

    return render(request, "accounts/register.html", {"form": form})

def logout_view(request):
    if request.method == "POST":
        logout(request)

    return redirect("landing")


def _profile_context(user, profile):
    display_name = user.get_full_name().strip() or user.get_username()
    month_names = (
        "Januari", "Februari", "Maret", "April", "Mei", "Juni",
        "Juli", "Agustus", "September", "Oktober", "November", "Desember",
    )
    joined = user.date_joined
    return {
        "display_name": display_name,
        "profile": profile,
        "joined_label": f"{month_names[joined.month - 1]} {joined.year}",
    }


@login_required
def profile_view(request):
    profile = Profile.objects.filter(user=request.user).first()
    if profile is None:
        profile = Profile(user=request.user)
    return render(
        request,
        "accounts/profile.html",
        _profile_context(request.user, profile),
    )


@login_required
def profile_edit_view(request):
    if request.method == "POST":
        with transaction.atomic():
            profile, profile_created = Profile.objects.get_or_create(
                user=request.user
            )
            user_instance = User.objects.get(pk=request.user.pk)
            user_form = ProfileAccountForm(request.POST, instance=user_instance)
            profile_form = ProfileForm(
                request.POST,
                request.FILES,
                instance=profile,
            )

            user_valid = user_form.is_valid()
            profile_valid = profile_form.is_valid()
            if user_valid and profile_valid:
                user_form.save()
                profile_form.save()
                messages.success(request, "Perubahan profil berhasil disimpan.")
                return redirect("accounts:profile")

            if profile_created:
                profile.delete()
                display_profile = Profile(user=request.user)
            else:
                display_profile = Profile.objects.get(pk=profile.pk)
    else:
        display_profile = Profile.objects.filter(user=request.user).first()
        if display_profile is None:
            display_profile = Profile(user=request.user)
        user_form = ProfileAccountForm(instance=request.user)
        profile_form = ProfileForm(instance=display_profile)

    context = _profile_context(request.user, display_profile)
    context.update({"user_form": user_form, "profile_form": profile_form})
    return render(request, "accounts/profile_edit.html", context)


@login_required
def profile_settings_view(request):
    if request.method == "POST":
        with transaction.atomic():
            profile, profile_created = Profile.objects.get_or_create(
                user=request.user
            )
            display_profile = Profile.objects.get(pk=profile.pk)
            notification_form = NotificationPreferencesForm(instance=profile)
            password_form = ProfilePasswordChangeForm(user=request.user)

            if request.POST.get("action") == "notifications":
                notification_form = NotificationPreferencesForm(
                    request.POST, instance=profile
                )
                if notification_form.is_valid():
                    notification_form.save()
                    messages.success(request, "Pengaturan notifikasi berhasil disimpan.")
                    return redirect("accounts:profile-settings")
            elif request.POST.get("action") == "password":
                password_form = ProfilePasswordChangeForm(
                    user=request.user, data=request.POST
                )
                if password_form.is_valid():
                    user = password_form.save()
                    update_session_auth_hash(request, user)
                    messages.success(request, "Kata sandi berhasil diperbarui.")
                    return redirect("accounts:profile-settings")
            if profile_created:
                profile.delete()
                display_profile = Profile(user=request.user)
    else:
        display_profile = Profile.objects.filter(user=request.user).first()
        if display_profile is None:
            display_profile = Profile(user=request.user)
        notification_form = NotificationPreferencesForm(instance=display_profile)
        password_form = ProfilePasswordChangeForm(user=request.user)

    context = _profile_context(request.user, display_profile)
    context.update({
        "active_page": "settings",
        "notification_form": notification_form,
        "password_form": password_form,
    })
    return render(request, "accounts/profile_settings.html", context)
