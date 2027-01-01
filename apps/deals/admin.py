from django.contrib import admin

from apps.deals.models import Approval, ConditionRevision, Deal


@admin.register(Deal)
class DealAdmin(admin.ModelAdmin):
    list_display = ("id", "status", "seller", "buyer", "created_at", "updated_at")
    list_filter = ("status",)


@admin.register(ConditionRevision)
class ConditionRevisionAdmin(admin.ModelAdmin):
    list_display = ("deal", "version", "item_name", "price", "created_by", "created_at")


@admin.register(Approval)
class ApprovalAdmin(admin.ModelAdmin):
    list_display = ("revision", "role", "user", "acknowledged_limitations", "approved_at")
    list_filter = ("role",)