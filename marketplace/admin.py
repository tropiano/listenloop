from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .models import Assignment, Audiobook, PromoCode


class PromoCodeInline(admin.TabularInline):
    model = PromoCode
    extra = 0
    fields = ("code", "is_void", "created_at")
    readonly_fields = ("created_at",)


@admin.register(Audiobook)
class AudiobookAdmin(admin.ModelAdmin):
    list_display = ("title", "author", "reward_amount", "monthly_limit", "is_active", "free_codes", "month_pickups")
    list_filter = ("is_active", ("deleted_at", admin.EmptyFieldListFilter))
    search_fields = ("title", "byline", "author__email")
    inlines = [PromoCodeInline]

    def get_queryset(self, request):
        return super().get_queryset(request).with_stats()

    @admin.display(description="Free codes", ordering="free_codes")
    def free_codes(self, obj):
        return obj.free_codes

    @admin.display(description="Pick-ups this month", ordering="month_pickups")
    def month_pickups(self, obj):
        return obj.month_pickups


@admin.register(Assignment)
class AssignmentAdmin(admin.ModelAdmin):
    list_display = ("reference", "audiobook", "listener", "status", "reward_amount", "assigned_at", "submitted_at")
    list_filter = ("status",)
    search_fields = ("audiobook__title", "listener__email", "promo_code__code", "paypal_email")
    raw_id_fields = ("audiobook", "promo_code", "listener")
    readonly_fields = ("proof",)

    @admin.display(description="Screenshot")
    def proof(self, obj):
        if not obj.screenshot:
            return "—"
        url = reverse("proof_image", args=[obj.pk])
        return format_html('<a href="{}" target="_blank"><img src="{}" style="max-height:300px"></a>', url, url)
