from django.shortcuts import render

# Create your views here.
import os
import uuid

import httpx
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect


@login_required
def pay(request):
    auth = (os.environ["MIDTRANS_SERVER_KEY"], "")
    if "order_id" in request.GET:
        url = f"https://api.sandbox.midtrans.com/v2/{request.session['order_id']}/status"
        return HttpResponse(httpx.get(url, auth=auth).json().get("transaction_status", "belum dibayar"))
    request.session["order_id"] = order_id = uuid.uuid4().hex
    data = httpx.post("https://app.sandbox.midtrans.com/snap/v1/transactions", auth=auth, json={
        "transaction_details": {"order_id": order_id, "gross_amount": 10000},
        "callbacks": {"finish": request.build_absolute_uri()},
    }).json()
    return redirect(data["redirect_url"])