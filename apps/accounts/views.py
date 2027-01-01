from django.contrib import messages
from django.contrib.auth import login, logout
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import LoginForm, RegisterForm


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
