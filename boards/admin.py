from django.contrib import admin

from .models import (AlertEvent, Asset, Board, Membership, Organization, Playlist, PlaylistItem,
                     RegistrationRequest, Zone)


class ZoneInline(admin.TabularInline):
    model = Zone
    extra = 0


class PlaylistItemInline(admin.TabularInline):
    model = PlaylistItem
    extra = 0
    autocomplete_fields = ["asset"]


@admin.register(Board)
class BoardAdmin(admin.ModelAdmin):
    list_display = ["name", "organization", "location", "layout", "is_active", "last_seen"]
    list_filter = ["organization"]
    inlines = [ZoneInline]


@admin.register(Playlist)
class PlaylistAdmin(admin.ModelAdmin):
    list_display = ["name", "organization", "mode", "updated_at"]
    list_filter = ["organization"]
    inlines = [PlaylistItemInline]


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = ["name", "organization", "kind", "file_size", "created_at"]
    list_filter = ["organization", "kind"]
    search_fields = ["name", "tags", "text"]


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    autocomplete_fields = ["user"]


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ["name", "is_active", "storage_quota_mb", "created_at"]
    search_fields = ["name"]
    inlines = [MembershipInline]


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "organization", "role"]
    list_filter = ["organization", "role"]


@admin.register(RegistrationRequest)
class RegistrationRequestAdmin(admin.ModelAdmin):
    """Sign-up requests. The app decides the role; this list is for looking at them."""

    list_display = ["user", "organization", "status", "requested_role", "granted_role", "created_at"]
    list_filter = ["status", "organization", "requested_role"]
    search_fields = ["user__username", "user__email", "user__first_name"]
    readonly_fields = ["created_at", "reviewed_at", "reviewed_by"]


@admin.register(AlertEvent)
class AlertEventAdmin(admin.ModelAdmin):
    """Read-only: an audit trail shouldn't be edited after the fact."""

    list_display = ["created_at", "organization", "board_name", "action", "user_name", "source"]
    list_filter = ["action", "source", "organization"]
    search_fields = ["board_name", "text", "user_name"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
