from django.contrib import admin

from apps.deals.models import (
    Approval,
    ConditionRevision,
    Deal,
    DealInvitation,
    DealQuestion,
)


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


@admin.register(DealInvitation)
class DealInvitationAdmin(admin.ModelAdmin):
    list_display = ("deal", "target_role", "created_by", "expires_at", "accepted_at")
    list_filter = ("target_role",)


@admin.register(DealQuestion)
class DealQuestionAdmin(admin.ModelAdmin):
    list_display = ("deal", "revision", "asked_by", "photo_label", "answered_at")