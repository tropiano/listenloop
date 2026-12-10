from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import Count, Exists, OuterRef, Q

from marketplace.models import Assignment

from .models import Author, Listener, User

SUCCESS = Q(assignments__status__in=Assignment.SUCCESS_STATUSES)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ("email",)
    list_display = ("email", "display_name", "role", "is_staff", "date_joined")
    list_filter = ("role", "is_staff", "is_active")
    search_fields = ("email", "display_name", "paypal_email")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("display_name", "role", "paypal_email")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email", "role", "password1", "password2")}),)


class AssignmentInline(admin.TabularInline):
    model = Assignment
    fk_name = "listener"
    extra = 0
    can_delete = False
    fields = ("audiobook", "status", "reward_amount", "assigned_at", "submitted_at", "completed_at", "paid_at", "confirmed_at")
    readonly_fields = fields
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Listener)
class ListenerAdmin(admin.ModelAdmin):
    """Listener profile for staff: how many listens each one finished."""

    list_display = ("email", "display_name", "role", "paypal_email", "completed", "in_progress", "cancelled", "date_joined")
    list_filter = ("role",)
    search_fields = ("email", "display_name", "paypal_email")
    readonly_fields = ("email", "date_joined", "last_login", "completed", "in_progress", "cancelled")
    fields = ("email", "display_name", "paypal_email", "is_active", "completed", "in_progress", "cancelled", "date_joined", "last_login")
    inlines = [AssignmentInline]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(Q(role=User.Role.LISTENER) | Exists(Assignment.objects.filter(listener=OuterRef("pk"))))
            .annotate(
                n_completed=Count("assignments", filter=SUCCESS),
                n_open=Count("assignments", filter=Q(assignments__status__in=Assignment.OPEN_STATUSES)),
                n_cancelled=Count("assignments", filter=Q(assignments__status=Assignment.Status.CANCELLED)),
            )
        )

    def has_add_permission(self, request):
        return False

    @admin.display(description="Completed", ordering="n_completed")
    def completed(self, obj):
        return obj.n_completed

    @admin.display(description="In progress", ordering="n_open")
    def in_progress(self, obj):
        return obj.n_open

    @admin.display(description="Cancelled", ordering="n_cancelled")
    def cancelled(self, obj):
        return obj.n_cancelled


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ("email", "display_name", "books", "date_joined")
    search_fields = ("email", "display_name")
    fields = ("email", "display_name", "is_active", "date_joined", "last_login")
    readonly_fields = ("email", "date_joined", "last_login")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(role=User.Role.AUTHOR).annotate(n_books=Count("audiobooks"))

    def has_add_permission(self, request):
        return False

    @admin.display(description="Books", ordering="n_books")
    def books(self, obj):
        return obj.n_books
