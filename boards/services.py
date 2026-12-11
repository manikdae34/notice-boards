"""Builds the JSON a display screen renders."""

from django.conf import settings
from django.utils import timezone

from .layouts import LAYOUTS, zone_names
from .models import payload_version


def _epoch_ms(value):
    return int(value.timestamp() * 1000) if value else None


def _item_payload(item, playlist, request):
    asset = item.asset
    data = {
        "id": item.pk,
        "kind": asset.kind,
        "duration": item.duration or playlist.default_duration,
        "caption": item.caption if playlist.show_captions else "",
    }
    if asset.kind == "text":
        data.update(text=asset.text, align=asset.text_align, size=asset.text_size)
    else:
        data["url"] = request.build_absolute_uri(asset.url)
    return data


def _playlist_payload(playlist, request, now):
    if playlist is None:
        return None
    items = list(playlist.live_items(now))
    if playlist.mode == playlist.Mode.SINGLE:
        items = items[:1]
    return {
        "name": playlist.name,
        "mode": playlist.mode,
        "transition": playlist.transition,
        "fit": playlist.fit,
        "scroll_speed": playlist.scroll_speed,
        "items": [_item_payload(i, playlist, request) for i in items],
    }


def build_display_payload(board, request, now=None):
    now = now or timezone.now()
    org = board.organization
    spec = LAYOUTS[board.layout]
    zones = board.ensure_zones()
    names = zone_names(board.layout)
    alert_status = board.alert_status(now)

    def media(field):
        return request.build_absolute_uri(field.url) if field else ""

    payload = {
        "org": {
            "name": board.title or org.name,
            "alt_name": org.alt_name,
            "logo": media(org.logo),
            "extra_logo": media(org.extra_logo),
            "colors": {
                "header_bg": org.header_bg, "header_fg": org.header_fg,
                "headline_bg": org.headline_bg, "headline_fg": org.headline_fg,
                "ticker_bg": org.ticker_bg, "ticker_fg": org.ticker_fg,
                "screen_bg": org.screen_bg, "screen_bg_light": org.screen_bg_light,
            },
        },
        "board": {
            "name": board.name,
            "orientation": board.orientation,
            "show_header": board.show_header,
            "headline": board.headline if board.show_headline else "",
            "ticker": [line.strip() for line in board.ticker_text.splitlines() if line.strip()]
            if board.show_ticker else [],
            "ticker_speed": board.ticker_speed,
            "show_clock": board.show_clock,
            "show_date": board.show_date,
            "locale": board.clock_locale,
            # "auto" is resolved on the screen with its own clock, so it keeps
            # switching even while offline.
            "theme": {
                "mode": board.screen_theme,
                "dark_from": board.dark_from.strftime("%H:%M"),
                "dark_until": board.dark_until.strftime("%H:%M"),
            },
            # What shows right now (older screen code reads only this)...
            "alert": board.alert_text if alert_status == "showing" else "",
            # ...and the window, so screens start and stop it on the second,
            # even between polls or offline.
            "alert_schedule": {
                "text": board.alert_text,
                "starts": _epoch_ms(board.alert_starts_at),
                "ends": _epoch_ms(board.alert_ends_at),
            } if alert_status in ("showing", "scheduled") else None,
            # Sent even with no alert, so a screen can say ahead of time that
            # the browser is blocking sound.
            "alert_sound": {
                "tone": board.alert_sound,
                "repeat": board.alert_sound_repeat,
                "volume": board.alert_volume,
            } if board.alert_sound != board.AlertSound.NONE else None,
            "active": board.is_active and org.is_active,
        },
        "layout": {
            "areas": spec["areas"],
            "columns": spec["columns"],
            "rows": spec["rows"],
        },
        "zones": [
            {"area": names[z.index], "playlist": _playlist_payload(z.playlist, request, now)}
            for z in zones
        ],
    }
    payload["version"] = payload_version(payload)
    payload["poll_seconds"] = settings.NOTICEBOARD_POLL_SECONDS
    # Not part of the version: lets screens correct a wrong device clock.
    payload["server_time"] = _epoch_ms(timezone.now())
    return payload
