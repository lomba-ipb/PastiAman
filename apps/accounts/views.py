from django.contrib import messages
from django.contrib.auth import login, logout
from django.shortcuts import redirect, render

from .forms import LoginForm, RegisterForm


def login_view(request):
    if request.user.is_authenticated:
        return redirect("homepage")

    form = LoginForm(request=request)

    if request.method == "POST":
        form = LoginForm(request=request, data=request.POST)

        if form.is_valid():
            login(request, form.user)

            if form.cleaned_data.get("remember_me"):
                request.session.set_expiry(60 * 60 * 24 * 14)
            else:
                request.session.set_expiry(0)

            return redirect("homepage")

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