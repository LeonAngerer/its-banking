from django.contrib import admin

from .models import StandingOrder


@admin.register(StandingOrder)
class StandingOrderAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "srcAcc",
        "targetContentType",
        "targetObjectId",
        "amount",
        "frequency",
        "firstExecDate",
        "nextExecDate",
        "isActive",
    )
    list_filter = ("isActive", "frequency")
    search_fields = ("id", "srcAcc__iban", "srcAcc__accountNumber")
    readonly_fields = (
        "id",
        "srcAcc",
        "targetContentType",
        "targetObjectId",
        "amount",
        "frequency",
        "firstExecDate",
        "nextExecDate",
        "endDate",
        "isActive",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
