import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .layouts import LAYOUTS, zone_count
from .models import (AlertEvent, Asset, Board, Membership, Organization, Playlist, PlaylistItem,
                     RegistrationRequest)

TMP_MEDIA = tempfile.mkdtemp()

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class NoticeBoardTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user("boss", "", "pw-12345-long")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")
        self.client.force_login(self.user)
        self.text = Asset.objects.create(organization=self.org, name="Hello", kind="text", text="নমস্কার")
        self.playlist = Playlist.objects.create(organization=self.org, name="Main")
        self.item = PlaylistItem.objects.create(playlist=self.playlist, asset=self.text, order=0)
        self.board = Board.objects.create(organization=self.org, name="Lobby", layout="cols2")
        zones = self.board.ensure_zones()
        zones[0].playlist = self.playlist
        zones[0].save()

    def test_login_required(self):
        self.client.logout()
        resp = self.client.get(reverse("dashboard"))
        self.assertRedirects(resp, reverse("login") + "?next=/")

    def test_every_admin_page_renders(self):
        urls = [
            reverse("dashboard"), reverse("board_list"), reverse("board_create"),
            reverse("board_edit", args=[self.board.pk]), reverse("playlist_list"),
            reverse("playlist_create"), reverse("playlist_edit", args=[self.playlist.pk]),
            reverse("library"), reverse("library") + "?kind=text&q=Hel&sort=name&unused=1",
            reverse("text_create"), reverse("asset_edit", args=[self.text.pk]), reverse("settings"),
            reverse("member_list"), reverse("member_edit", args=[self.user.memberships.get().pk]),
            reverse("account"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_pages_render_in_bangla(self):
        self.client.cookies["django_language"] = "bn"
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'lang="bn"')

    def test_layout_zone_counts(self):
        self.assertEqual(zone_count("full"), 1)
        self.assertEqual(zone_count("main_side2"), 3)
        self.assertEqual(zone_count("top_bottom2"), 3)
        self.assertEqual(zone_count("grid4"), 4)
        for key in LAYOUTS:
            self.assertLessEqual(zone_count(key), 4)

    def test_create_board_assigns_zones(self):
        resp = self.client.post(reverse("board_create"), {
            "name": "Hall", "layout": "main_side2", "orientation": "landscape", "is_active": "on",
            "ticker_speed": 80, "clock_locale": "bn-BD", "zone_0": self.playlist.pk, "zone_2": self.playlist.pk,
        })
        board = Board.objects.get(name="Hall")
        self.assertRedirects(resp, reverse("board_edit", args=[board.pk]))
        zones = list(board.zones.order_by("index"))
        self.assertEqual(len(zones), 3)
        self.assertEqual([z.playlist_id for z in zones], [self.playlist.pk, None, self.playlist.pk])

    def test_alert_needs_text(self):
        resp = self.client.post(reverse("board_edit", args=[self.board.pk]), {
            "name": "Lobby", "layout": "full", "orientation": "landscape", "ticker_speed": 80,
            "clock_locale": "en-GB", "alert_active": "on", "alert_text": " ",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Board.objects.get(pk=self.board.pk).alert_active)

    def test_alert_quick_toggle(self):
        self.board.alert_text = "Fire drill"
        self.board.save()
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        self.assertTrue(Board.objects.get(pk=self.board.pk).alert_active)
        data = self.client.get(reverse("display_data", args=[self.board.token])).json()
        self.assertEqual(data["board"]["alert"], "Fire drill")

    def test_display_payload_and_heartbeat(self):
        url = reverse("display_data", args=[self.board.token])
        data = self.client.get(url).json()
        self.assertEqual(len(data["zones"]), 2)
        self.assertEqual(data["zones"][0]["playlist"]["items"][0]["text"], "নমস্কার")
        self.assertIsNone(data["zones"][1]["playlist"])
        self.board.refresh_from_db()
        self.assertTrue(self.board.is_online)
        # Same version: the screen gets a tiny "unchanged" answer.
        again = self.client.get(url, {"v": data["version"]}).json()
        self.assertTrue(again["unchanged"])

    def test_preview_does_not_mark_online(self):
        self.client.get(reverse("display_data", args=[self.board.token]), {"preview": 1})
        self.board.refresh_from_db()
        self.assertIsNone(self.board.last_seen)

    def test_screen_theme_defaults_to_dark_in_payload(self):
        data = self.client.get(reverse("display_data", args=[self.board.token])).json()
        self.assertEqual(data["board"]["theme"], {"mode": "dark", "dark_from": "18:00", "dark_until": "06:00"})
        self.assertEqual(data["org"]["colors"]["screen_bg_light"], "#f1f5f9")

    def _board_post(self, **extra):
        data = {"name": "Lobby", "layout": "cols2", "orientation": "landscape", "ticker_speed": 80,
                "clock_locale": "en-GB", "is_active": "on"}
        data.update(extra)
        return self.client.post(reverse("board_edit", args=[self.board.pk]), data)

    def test_admin_sets_automatic_screen_theme(self):
        url = reverse("display_data", args=[self.board.token])
        before = self.client.get(url).json()["version"]
        resp = self._board_post(screen_theme="auto", dark_from="19:30", dark_until="05:45")
        self.assertEqual(resp.status_code, 302)
        data = self.client.get(url).json()
        self.assertEqual(data["board"]["theme"], {"mode": "auto", "dark_from": "19:30", "dark_until": "05:45"})
        self.assertNotEqual(data["version"], before)  # screens pick up the change

    def test_automatic_theme_needs_two_different_times(self):
        resp = self._board_post(screen_theme="auto", dark_from="18:00", dark_until="18:00")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Board.objects.get(pk=self.board.pk).screen_theme, "dark")

    def test_board_form_without_theme_fields_keeps_current_theme(self):
        self.board.screen_theme = "light"
        self.board.save()
        self.assertEqual(self._board_post().status_code, 302)
        self.assertEqual(Board.objects.get(pk=self.board.pk).screen_theme, "light")

    def test_branding_saves_light_screen_background(self):
        page = self.client.get(reverse("settings"))
        self.assertContains(page, 'name="screen_bg_light"')
        self.client.post(reverse("settings"), {
            "name": "Org A", "header_bg": "#14532d", "header_fg": "#ffffff", "headline_bg": "#166534",
            "headline_fg": "#ffffff", "ticker_bg": "#b91c1c", "ticker_fg": "#ffffff",
            "screen_bg": "#0f172a", "screen_bg_light": "#fffdf5"})
        self.org.refresh_from_db()
        self.assertEqual(self.org.screen_bg_light, "#fffdf5")

    # ---- alert scheduling
    def _local(self, when):
        """A datetime as a datetime-local form value in the site's time zone."""
        return timezone.localtime(when).strftime("%Y-%m-%dT%H:%M")

    def _arm_alert(self, starts=None, ends=None):
        self.board.alert_text = "Fire drill"
        self.board.alert_active = True
        self.board.alert_starts_at, self.board.alert_ends_at = starts, ends
        self.board.save()

    def test_alert_status(self):
        now = timezone.now()
        self.assertEqual(self.board.alert_status(now), "off")
        self._arm_alert()
        self.assertEqual(self.board.alert_status(now), "showing")
        self._arm_alert(starts=now + timedelta(hours=1), ends=now + timedelta(hours=2))
        self.assertEqual(self.board.alert_status(now), "scheduled")
        self.assertEqual(self.board.alert_status(now + timedelta(minutes=90)), "showing")
        self.assertEqual(self.board.alert_status(now + timedelta(hours=2)), "ended")
        self.board.alert_text = "  "
        self.assertEqual(self.board.alert_status(now + timedelta(minutes=90)), "off")

    def test_scheduled_alert_payload(self):
        url = reverse("display_data", args=[self.board.token])
        starts = timezone.now() + timedelta(hours=1)
        ends = starts + timedelta(minutes=30)
        self._arm_alert(starts=starts, ends=ends)
        data = self.client.get(url).json()
        self.assertEqual(data["board"]["alert"], "")  # not yet
        self.assertEqual(data["board"]["alert_schedule"], {
            "text": "Fire drill", "starts": int(starts.timestamp() * 1000), "ends": int(ends.timestamp() * 1000)})
        self.assertAlmostEqual(data["server_time"] / 1000, timezone.now().timestamp(), delta=5)
        # server_time is left out of the version, so an idle screen still gets "unchanged".
        again = self.client.get(url, {"v": data["version"]}).json()
        self.assertTrue(again["unchanged"])
        self.assertIn("server_time", again)

    def test_showing_and_ended_alert_payload(self):
        url = reverse("display_data", args=[self.board.token])
        now = timezone.now()
        self._arm_alert(starts=now - timedelta(minutes=5), ends=now + timedelta(minutes=5))
        data = self.client.get(url).json()
        self.assertEqual(data["board"]["alert"], "Fire drill")
        self.assertIsNotNone(data["board"]["alert_schedule"])
        self._arm_alert(starts=now - timedelta(minutes=10), ends=now - timedelta(minutes=1))
        data = self.client.get(url).json()
        self.assertEqual((data["board"]["alert"], data["board"]["alert_schedule"]), ("", None))

    def test_schedule_alert_from_board_form(self):
        starts = timezone.now() + timedelta(days=1)
        resp = self._board_post(alert_active="on", alert_text="Drill at 11",
                                alert_starts_at=self._local(starts), alert_ends_at=self._local(starts + timedelta(hours=1)))
        self.assertEqual(resp.status_code, 302)
        board = Board.objects.get(pk=self.board.pk)
        self.assertEqual(board.alert_status(), "scheduled")
        self.assertEqual(self._local(board.alert_starts_at), self._local(starts))
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "Emergency alert scheduled on")
        self.assertContains(page, "btn-scheduled")
        self.assertContains(self.client.get(reverse("board_list")), "Alert scheduled for")

    def test_alert_schedule_validation(self):
        soon = timezone.now() + timedelta(hours=2)
        resp = self._board_post(alert_active="on", alert_text="X",
                                alert_starts_at=self._local(soon), alert_ends_at=self._local(soon - timedelta(hours=1)))
        self.assertContains(resp, "Must be after the start time.")
        resp = self._board_post(alert_active="on", alert_text="X",
                                alert_ends_at=self._local(timezone.now() - timedelta(hours=1)))
        self.assertContains(resp, "This time has already passed.")
        self.assertEqual(Board.objects.get(pk=self.board.pk).alert_status(), "off")

    def test_ended_alert_does_not_block_saving_the_board(self):
        now = timezone.now()
        self._arm_alert(starts=now - timedelta(hours=2), ends=now - timedelta(hours=1))
        resp = self._board_post(name="Lobby 2", alert_active="on", alert_text="Fire drill",
                                alert_starts_at=self._local(self.board.alert_starts_at),
                                alert_ends_at=self._local(self.board.alert_ends_at))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Board.objects.get(pk=self.board.pk).name, "Lobby 2")

    def test_switching_alert_off_clears_schedule(self):
        soon = timezone.now() + timedelta(hours=1)
        self._arm_alert(starts=soon)
        self._board_post(alert_text="Fire drill", alert_starts_at=self._local(soon))
        board = Board.objects.get(pk=self.board.pk)
        self.assertEqual((board.alert_active, board.alert_starts_at, board.alert_ends_at), (False, None, None))

    def test_quick_toggle_cancels_scheduled_and_restarts_ended(self):
        now = timezone.now()
        self._arm_alert(starts=now + timedelta(hours=1))
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        board = Board.objects.get(pk=self.board.pk)
        self.assertEqual((board.alert_active, board.alert_starts_at), (False, None))
        self._arm_alert(starts=now - timedelta(hours=2), ends=now - timedelta(hours=1))
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        board = Board.objects.get(pk=self.board.pk)
        self.assertEqual(board.alert_status(), "showing")
        self.assertIsNone(board.alert_ends_at)

    # ---- alert history
    def test_quick_toggle_is_logged(self):
        self.board.alert_text = "Fire drill"
        self.board.save()
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        off, on = AlertEvent.objects.all()  # newest first
        self.assertEqual((on.action, on.source, on.text, on.user, on.board_name), ("started", "dashboard", "Fire drill", self.user, "Lobby"))
        self.assertEqual(off.action, "stopped")

    def test_board_form_changes_are_logged(self):
        starts = timezone.now() + timedelta(days=1)
        self._board_post(alert_active="on", alert_text="Drill", alert_starts_at=self._local(starts), alert_sound="siren")
        self._board_post(alert_active="on", alert_text="Drill moved", alert_starts_at=self._local(starts), alert_sound="siren")
        self._board_post(name="Lobby")  # switch it off before it starts
        self._board_post(name="Lobby renamed")  # nothing to do with alerts
        events = list(AlertEvent.objects.order_by("created_at", "pk"))
        self.assertEqual([e.action for e in events], ["scheduled", "changed", "cancelled"])
        self.assertEqual(events[0].source, "board_form")
        self.assertEqual(self._local(events[0].starts_at), self._local(starts))
        self.assertEqual((events[1].text, events[1].sound), ("Drill moved", "siren"))
        self.assertEqual(events[2].text, "Drill moved")  # what was cancelled

    def test_tidying_an_ended_alert_is_not_logged(self):
        now = timezone.now()
        self._arm_alert(starts=now - timedelta(hours=2), ends=now - timedelta(hours=1))
        self._board_post()  # switch off an alert that already ended
        self.assertFalse(AlertEvent.objects.exists())

    def test_history_survives_board_deletion(self):
        self.board.alert_text = "Fire drill"
        self.board.save()
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        self.client.post(reverse("board_delete", args=[self.board.pk]))
        event = AlertEvent.objects.get()
        self.assertIsNone(event.board)
        page = self.client.get(reverse("alert_history"))
        self.assertContains(page, "Lobby")
        self.assertContains(page, "board deleted")

    def test_history_page_filters_and_csv(self):
        other = Board.objects.create(organization=self.org, name="Hall")
        for board, text in [(self.board, "Fire drill"), (other, "আগুন! সিঁড়ি ব্যবহার করুন")]:
            board.alert_text = text
            board.save()
            self.client.post(reverse("board_alert", args=[board.pk]))
        self.client.post(reverse("board_alert", args=[other.pk]))  # switch Hall off
        url = reverse("alert_history")
        page = self.client.get(url, {"board": other.pk})
        self.assertEqual(len(page.context["page"].object_list), 2)
        page = self.client.get(url, {"action": "stopped"})
        self.assertEqual([e.board_name for e in page.context["page"].object_list], ["Hall"])
        csv_resp = self.client.get(url, {"board": other.pk, "format": "csv"})
        self.assertEqual(csv_resp["Content-Type"], "text/csv; charset=utf-8")
        body = csv_resp.content.decode("utf-8")
        self.assertTrue(body.startswith("﻿"))
        self.assertIn("আগুন! সিঁড়ি ব্যবহার করুন", body)
        self.assertNotIn("Fire drill", body)
        self.assertEqual(len(body.strip().splitlines()), 3)  # header + 2 rows

    def test_dashboard_lists_recent_alerts(self):
        self.assertContains(self.client.get(reverse("dashboard")), "No emergency alerts yet.")
        self.board.alert_text = "Fire drill"
        self.board.save()
        self.client.post(reverse("board_alert", args=[self.board.pk]))
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "Recent alerts")
        self.assertContains(page, "“Fire drill”")

    def test_duplicate_board_does_not_copy_a_live_alert(self):
        self._arm_alert()
        self.client.post(reverse("board_duplicate", args=[self.board.pk]))
        copy = Board.objects.exclude(pk=self.board.pk).get()
        self.assertEqual(copy.alert_status(), "off")

    # ---- alert sound
    def test_alert_sound_off_by_default(self):
        data = self.client.get(reverse("display_data", args=[self.board.token])).json()
        self.assertIsNone(data["board"]["alert_sound"])

    def test_alert_sound_saved_and_sent_to_screens(self):
        url = reverse("display_data", args=[self.board.token])
        before = self.client.get(url).json()["version"]
        resp = self._board_post(alert_sound="siren", alert_sound_repeat="minute", alert_volume=60)
        self.assertEqual(resp.status_code, 302)
        data = self.client.get(url).json()
        # Sent even while no alert is on, so screens can warn that sound is blocked.
        self.assertEqual(data["board"]["alert_sound"], {"tone": "siren", "repeat": "minute", "volume": 60})
        self.assertNotEqual(data["version"], before)
        page = self.client.get(reverse("board_edit", args=[self.board.pk]))
        self.assertContains(page, "alert-sound.js")
        self.assertContains(page, "data-sound-test")

    def test_alert_volume_limits(self):
        resp = self._board_post(alert_sound="beeps", alert_volume=150)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Board.objects.get(pk=self.board.pk).alert_sound, "none")

    def test_board_form_without_sound_fields_keeps_current_sound(self):
        Board.objects.filter(pk=self.board.pk).update(alert_sound="chime", alert_volume=40)
        self.assertEqual(self._board_post().status_code, 302)
        board = Board.objects.get(pk=self.board.pk)
        self.assertEqual((board.alert_sound, board.alert_volume), ("chime", 40))

    def test_display_page_loads_sound_player(self):
        page = self.client.get(reverse("display", args=[self.board.token]))
        self.assertContains(page, "alert-sound.js")
        self.assertContains(page, "d-sound-blocked")

    def test_display_needs_no_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("display", args=[self.board.token])).status_code, 200)
        self.assertEqual(self.client.get(reverse("display_data", args=[self.board.token])).status_code, 200)

    def test_scheduled_items_respect_window(self):
        now = timezone.now()
        later = Asset.objects.create(organization=self.org, name="Later", kind="text", text="later")
        old = Asset.objects.create(organization=self.org, name="Old", kind="text", text="old")
        PlaylistItem.objects.create(playlist=self.playlist, asset=later, order=1, starts_at=now + timedelta(hours=1))
        PlaylistItem.objects.create(playlist=self.playlist, asset=old, order=2, ends_at=now - timedelta(hours=1))
        live = [i.asset.name for i in self.playlist.live_items(now)]
        self.assertEqual(live, ["Hello"])
        self.assertEqual(len(list(self.playlist.live_items(now + timedelta(hours=2)))), 2)

    def test_upload_detects_kind_and_counts_storage(self):
        f = SimpleUploadedFile("Notice_one.png", PNG, content_type="image/png")
        resp = self.client.post(reverse("library_upload"), {"files": [f], "tags": "x"},
                                headers={"x-requested-with": "fetch"})
        self.assertEqual(resp.status_code, 200, resp.content)
        asset = Asset.objects.get(name="Notice one")
        self.assertEqual(asset.kind, "image")
        self.assertEqual(asset.file_size, len(PNG))
        self.assertGreaterEqual(self.org.storage_used_bytes(), len(PNG))
        self.assertTrue(asset.file.name.startswith(f"org_{self.org.pk}/library/"))

    def test_upload_rejects_unknown_types(self):
        f = SimpleUploadedFile("virus.exe", b"MZ", content_type="application/octet-stream")
        resp = self.client.post(reverse("library_upload"), {"files": [f]}, headers={"x-requested-with": "fetch"})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Asset.objects.filter(name="virus").exists())

    def test_upload_respects_quota(self):
        self.org.storage_quota_mb = 0
        self.org.save()
        f = SimpleUploadedFile("a.png", PNG, content_type="image/png")
        resp = self.client.post(reverse("library_upload"), {"files": [f]}, headers={"x-requested-with": "fetch"})
        self.assertEqual(resp.status_code, 400)

    def test_playlist_add_reorder_delete(self):
        second = Asset.objects.create(organization=self.org, name="Second", kind="text", text="2")
        self.client.post(reverse("playlist_add_items", args=[self.playlist.pk]), {"assets": [second.pk]})
        items = list(self.playlist.items.order_by("order"))
        self.assertEqual([i.asset.name for i in items], ["Hello", "Second"])

        # Swap order and delete the first item.
        data = {
            "name": "Main", "mode": "slideshow", "transition": "fade", "default_duration": 10,
            "scroll_speed": 40, "fit": "contain", "show_captions": "on",
            "items-TOTAL_FORMS": 2, "items-INITIAL_FORMS": 2, "items-MIN_NUM_FORMS": 0, "items-MAX_NUM_FORMS": 1000,
            "items-0-id": items[0].pk, "items-0-order": 1, "items-0-DELETE": "on",
            "items-1-id": items[1].pk, "items-1-order": 0, "items-1-duration": 5,
        }
        resp = self.client.post(reverse("playlist_edit", args=[self.playlist.pk]), data)
        self.assertRedirects(resp, reverse("playlist_edit", args=[self.playlist.pk]))
        remaining = list(self.playlist.items.all())
        self.assertEqual(len(remaining), 1)
        self.assertEqual((remaining[0].asset.name, remaining[0].order, remaining[0].duration), ("Second", 0, 5))

    def test_schedule_end_before_start_rejected(self):
        data = {
            "name": "Main", "mode": "slideshow", "transition": "fade", "default_duration": 10,
            "scroll_speed": 40, "fit": "contain",
            "items-TOTAL_FORMS": 1, "items-INITIAL_FORMS": 1, "items-MIN_NUM_FORMS": 0, "items-MAX_NUM_FORMS": 1000,
            "items-0-id": self.item.pk, "items-0-order": 0,
            "items-0-starts_at": "2030-01-02T10:00", "items-0-ends_at": "2030-01-01T10:00",
        }
        resp = self.client.post(reverse("playlist_edit", args=[self.playlist.pk]), data)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Must be after the start time")

    def test_duplicate_board_and_playlist(self):
        self.client.post(reverse("board_duplicate", args=[self.board.pk]))
        copy = Board.objects.exclude(pk=self.board.pk).get()
        self.assertEqual(copy.organization, self.org)
        self.assertNotEqual(copy.token, self.board.token)
        self.assertEqual(copy.zones.get(index=0).playlist, self.playlist)
        self.client.post(reverse("playlist_duplicate", args=[self.playlist.pk]))
        pcopy = Playlist.objects.exclude(pk=self.playlist.pk).get()
        self.assertEqual(pcopy.items.count(), 1)
        self.assertEqual(self.playlist.items.count(), 1)

    def test_deleting_asset_removes_it_from_sets(self):
        self.client.post(reverse("asset_delete", args=[self.text.pk]))
        self.assertFalse(PlaylistItem.objects.exists())

    def test_settings_save(self):
        resp = self.client.post(reverse("settings"), {
            "name": "DAE", "alt_name": "", "header_bg": "#000000", "header_fg": "#ffffff",
            "headline_bg": "#111111", "headline_fg": "#ffffff", "ticker_bg": "#222222", "ticker_fg": "#ffffff",
            "screen_bg": "#333333",
        })
        self.assertRedirects(resp, reverse("settings"))
        data = self.client.get(reverse("display_data", args=[self.board.token])).json()
        self.assertEqual(data["org"]["name"], "DAE")
        self.assertEqual(data["org"]["colors"]["screen_bg"], "#333333")


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class MultiOrganizationTests(TestCase):
    """Tenancy isolation, roles and member management."""

    def setUp(self):
        User = get_user_model()
        self.a = Organization.objects.create(name="Org A")
        self.b = Organization.objects.create(name="Org B", header_bg="#123456")
        self.admin = User.objects.create_user("alice", password="pw-alice-12345")
        self.editor = User.objects.create_user("eddie", password="pw-eddie-12345")
        self.b_admin = User.objects.create_user("bob", password="pw-bob-12345")
        Membership.objects.create(user=self.admin, organization=self.a, role="admin")
        Membership.objects.create(user=self.editor, organization=self.a, role="editor")
        Membership.objects.create(user=self.b_admin, organization=self.b, role="admin")
        self.a_asset = Asset.objects.create(organization=self.a, name="A note", kind="text", text="a")
        self.a_set = Playlist.objects.create(organization=self.a, name="A set")
        self.a_board = Board.objects.create(organization=self.a, name="A board", layout="cols2")
        self.b_asset = Asset.objects.create(organization=self.b, name="B secret", kind="text", text="b")
        self.b_set = Playlist.objects.create(organization=self.b, name="B set")
        self.b_board = Board.objects.create(organization=self.b, name="B board")

    def login(self, user):
        self.client.force_login(user)

    # ---- isolation
    def test_lists_only_show_own_organization(self):
        self.login(self.admin)
        for url, own, foreign in [
            (reverse("board_list"), "A board", "B board"),
            (reverse("playlist_list"), "A set", "B set"),
            (reverse("library"), "A note", "B secret"),
            (reverse("dashboard"), "A board", "B board"),
        ]:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertContains(resp, own)
                self.assertNotContains(resp, foreign)

    def test_cannot_open_or_change_other_organizations_objects(self):
        self.login(self.admin)
        for url in [reverse("board_edit", args=[self.b_board.pk]), reverse("playlist_edit", args=[self.b_set.pk]),
                    reverse("asset_edit", args=[self.b_asset.pk])]:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        for url in [reverse("board_delete", args=[self.b_board.pk]), reverse("board_alert", args=[self.b_board.pk]),
                    reverse("playlist_delete", args=[self.b_set.pk]), reverse("asset_delete", args=[self.b_asset.pk])]:
            self.assertEqual(self.client.post(url).status_code, 404, url)
        self.client.post(reverse("asset_bulk_delete"), {"assets": [self.b_asset.pk]})
        self.assertTrue(Asset.objects.filter(pk=self.b_asset.pk).exists())

    def test_cannot_put_other_organizations_content_in_own_set_or_board(self):
        self.login(self.admin)
        self.client.post(reverse("playlist_add_items", args=[self.a_set.pk]), {"assets": [self.b_asset.pk]})
        self.assertFalse(self.a_set.items.exists())
        resp = self.client.post(reverse("board_edit", args=[self.a_board.pk]), {
            "name": "A board", "layout": "full", "orientation": "landscape", "ticker_speed": 80,
            "clock_locale": "en-GB", "zone_0": self.b_set.pk})
        self.assertEqual(resp.status_code, 200)  # invalid choice
        self.assertIsNone(self.a_board.zones.get(index=0).playlist)

    def test_new_objects_belong_to_current_organization(self):
        self.login(self.admin)
        self.client.post(reverse("playlist_create"), {"name": "New", "mode": "slideshow", "transition": "fade",
                                                      "default_duration": 10, "scroll_speed": 40, "fit": "contain"})
        self.client.post(reverse("text_create"), {"name": "T", "text": "x", "text_align": "center",
                                                  "text_size": 100})
        self.client.post(reverse("board_create"), {"name": "NB", "layout": "full", "orientation": "landscape",
                                                   "ticker_speed": 80, "clock_locale": "en-GB"})
        self.assertEqual(Playlist.objects.get(name="New").organization, self.a)
        self.assertEqual(Asset.objects.get(name="T").organization, self.a)
        self.assertEqual(Board.objects.get(name="NB").organization, self.a)

    def test_display_uses_board_organization_branding(self):
        data = self.client.get(reverse("display_data", args=[self.b_board.token])).json()
        self.assertEqual(data["org"]["name"], "Org B")
        self.assertEqual(data["org"]["colors"]["header_bg"], "#123456")

    def test_inactive_organization(self):
        self.b.is_active = False
        self.b.save()
        data = self.client.get(reverse("display_data", args=[self.b_board.token])).json()
        self.assertFalse(data["board"]["active"])
        self.login(self.b_admin)
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("no_organization"))

    def test_user_without_organization(self):
        lonely = get_user_model().objects.create_user("lonely", password="pw-lonely-12345")
        self.login(lonely)
        self.assertRedirects(self.client.get(reverse("library")), reverse("no_organization"))

    # ---- switching
    def test_switch_between_organizations(self):
        Membership.objects.create(user=self.admin, organization=self.b, role="editor")
        self.login(self.admin)
        self.assertContains(self.client.get(reverse("board_list")), "A board")
        self.client.post(reverse("switch_organization"), {"organization": self.b.pk})
        resp = self.client.get(reverse("board_list"))
        self.assertContains(resp, "B board")
        self.assertNotContains(resp, "A board")
        # Role follows the organization: editor in B.
        self.assertEqual(self.client.get(reverse("settings")).status_code, 403)

    def test_cannot_switch_into_foreign_organization(self):
        self.login(self.editor)
        self.client.post(reverse("switch_organization"), {"organization": self.b.pk})
        self.assertNotContains(self.client.get(reverse("board_list")), "B board")

    def test_superuser_can_enter_any_organization_as_admin(self):
        root = get_user_model().objects.create_superuser("root", "", "pw-root-12345")
        self.login(root)
        self.client.post(reverse("switch_organization"), {"organization": self.b.pk})
        self.assertContains(self.client.get(reverse("board_list")), "B board")
        self.assertEqual(self.client.get(reverse("settings")).status_code, 200)

    # ---- editor role
    def test_editor_cannot_reach_admin_pages(self):
        self.login(self.editor)
        for url in [reverse("board_create"), reverse("settings"), reverse("member_list"),
                    reverse("organization_list")]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        for url in [reverse("board_delete", args=[self.a_board.pk]),
                    reverse("board_duplicate", args=[self.a_board.pk])]:
            self.assertEqual(self.client.post(url).status_code, 403, url)
        self.assertTrue(Board.objects.filter(pk=self.a_board.pk).exists())

    def test_editor_can_do_daily_work(self):
        self.login(self.editor)
        for url in [reverse("dashboard"), reverse("library"), reverse("playlist_list"),
                    reverse("board_edit", args=[self.a_board.pk])]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.post(reverse("playlist_add_items", args=[self.a_set.pk]), {"assets": [self.a_asset.pk]})
        self.assertEqual(self.a_set.items.count(), 1)

    def test_editor_board_form_only_changes_content_fields(self):
        self.login(self.editor)
        resp = self.client.post(reverse("board_edit", args=[self.a_board.pk]), {
            "name": "Hacked", "layout": "full", "is_active": "",
            "show_headline": "on", "headline": "Today", "ticker_speed": 80,
            "zone_0": self.a_set.pk, "zone_1": self.a_set.pk, "alert_text": "Fire", "alert_active": "on"})
        self.assertEqual(resp.status_code, 302)
        board = Board.objects.get(pk=self.a_board.pk)
        self.assertEqual((board.name, board.layout, board.is_active), ("A board", "cols2", True))
        self.assertEqual((board.headline, board.alert_active), ("Today", True))
        self.assertEqual([z.playlist_id for z in board.zones.order_by("index")], [self.a_set.pk, self.a_set.pk])
        page = self.client.get(reverse("board_edit", args=[self.a_board.pk]))
        self.assertNotContains(page, 'name="layout"')
        self.assertNotContains(page, "delete-form")
        self.assertNotContains(page, 'name="screen_theme"')

    def test_editor_can_schedule_alert(self):
        self.login(self.editor)
        starts = timezone.now() + timedelta(hours=3)
        resp = self.client.post(reverse("board_edit", args=[self.a_board.pk]), {
            "ticker_speed": 80, "alert_active": "on", "alert_text": "Drill",
            "alert_starts_at": timezone.localtime(starts).strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Board.objects.get(pk=self.a_board.pk).alert_status(), "scheduled")

    def test_alert_history_is_per_organization(self):
        self.a_board.alert_text = "A alert"
        self.a_board.save()
        self.login(self.editor)  # editors can read the history too
        self.client.post(reverse("board_alert", args=[self.a_board.pk]))
        page = self.client.get(reverse("alert_history"))
        self.assertContains(page, "A alert")
        self.assertEqual(AlertEvent.objects.get().organization, self.a)
        self.login(self.b_admin)
        page = self.client.get(reverse("alert_history"))
        self.assertNotContains(page, "A alert")
        self.assertNotContains(self.client.get(reverse("alert_history"), {"format": "csv"}), "A alert")

    def test_editor_can_set_alert_sound(self):
        self.login(self.editor)
        self.client.post(reverse("board_edit", args=[self.a_board.pk]), {
            "ticker_speed": 80, "alert_sound": "beeps", "alert_sound_repeat": "continuous", "alert_volume": 100})
        board = Board.objects.get(pk=self.a_board.pk)
        self.assertEqual((board.alert_sound, board.alert_sound_repeat, board.alert_volume), ("beeps", "continuous", 100))

    def test_editor_cannot_change_screen_theme(self):
        self.login(self.editor)
        self.client.post(reverse("board_edit", args=[self.a_board.pk]), {
            "ticker_speed": 80, "screen_theme": "light", "dark_from": "10:00", "dark_until": "11:00"})
        self.assertEqual(Board.objects.get(pk=self.a_board.pk).screen_theme, "dark")

    # ---- members
    def test_admin_adds_new_member(self):
        self.login(self.admin)
        resp = self.client.post(reverse("member_list"), {
            "username": "newbie", "first_name": "New Person", "password": "a-Strong-pass-123", "role": "editor"})
        self.assertRedirects(resp, reverse("member_list"))
        m = Membership.objects.get(user__username="newbie")
        self.assertEqual((m.organization, m.role), (self.a, "editor"))
        self.assertTrue(self.client.login(username="newbie", password="a-Strong-pass-123"))

    def test_admin_cannot_claim_account_from_other_organization(self):
        self.login(self.admin)
        resp = self.client.post(reverse("member_list"), {"username": "bob", "password": "x-Strong-123456",
                                                         "role": "admin"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Membership.objects.filter(user=self.b_admin, organization=self.a).exists())

    def test_superuser_can_attach_existing_account(self):
        root = get_user_model().objects.create_superuser("root", "", "pw-root-12345")
        Membership.objects.create(user=root, organization=self.a, role="admin")
        self.login(root)
        self.client.post(reverse("switch_organization"), {"organization": self.a.pk})
        self.client.post(reverse("member_list"), {"username": "bob", "role": "editor"})
        self.assertTrue(Membership.objects.filter(user=self.b_admin, organization=self.a, role="editor").exists())

    def test_change_role_and_cannot_change_own(self):
        self.login(self.admin)
        m = Membership.objects.get(user=self.editor)
        self.client.post(reverse("member_edit", args=[m.pk]), {"role": "admin", "save_role": "1"})
        self.assertEqual(Membership.objects.get(pk=m.pk).role, "admin")
        own = Membership.objects.get(user=self.admin)
        self.client.post(reverse("member_edit", args=[own.pk]), {"role": "editor", "save_role": "1"})
        self.assertEqual(Membership.objects.get(pk=own.pk).role, "admin")

    def test_password_reset_only_for_single_org_accounts(self):
        self.login(self.admin)
        m = Membership.objects.get(user=self.editor)
        data = {"new_password1": "Brand-new-pass-99", "new_password2": "Brand-new-pass-99", "save_password": "1"}
        self.client.post(reverse("member_edit", args=[m.pk]), data)
        self.editor.refresh_from_db()
        self.assertTrue(self.editor.check_password("Brand-new-pass-99"))
        # Once eddie also belongs to B, A's admin can no longer reset his password.
        Membership.objects.create(user=self.editor, organization=self.b, role="editor")
        data.update(new_password1="Another-pass-777", new_password2="Another-pass-777")
        self.client.post(reverse("member_edit", args=[m.pk]), data)
        self.editor.refresh_from_db()
        self.assertFalse(self.editor.check_password("Another-pass-777"))

    def test_remove_member(self):
        self.login(self.admin)
        own = Membership.objects.get(user=self.admin)
        self.client.post(reverse("member_remove", args=[own.pk]))
        self.assertTrue(Membership.objects.filter(pk=own.pk).exists())
        m = Membership.objects.get(user=self.editor)
        self.client.post(reverse("member_remove", args=[m.pk]))
        self.editor.refresh_from_db()
        self.assertFalse(self.editor.is_active)
        # Removed people can be added back; their account is switched on again.
        self.client.post(reverse("member_list"), {"username": "eddie", "role": "editor"})
        self.editor.refresh_from_db()
        self.assertTrue(self.editor.is_active)

    def test_cannot_manage_members_of_other_organization(self):
        self.login(self.admin)
        b_membership = Membership.objects.get(user=self.b_admin)
        self.assertEqual(self.client.get(reverse("member_edit", args=[b_membership.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("member_remove", args=[b_membership.pk])).status_code, 404)

    # ---- organizations
    def test_superuser_creates_and_deletes_organization(self):
        root = get_user_model().objects.create_superuser("root", "", "pw-root-12345")
        self.login(root)
        self.assertEqual(self.client.get(reverse("organization_list")).status_code, 200)
        resp = self.client.post(reverse("organization_create"), {"name": "Org C", "storage_quota_mb": 500,
                                                                  "is_active": "on"})
        self.assertRedirects(resp, reverse("member_list"))
        c = Organization.objects.get(name="Org C")
        self.client.post(reverse("organization_delete", args=[c.pk]), {"confirm_name": "wrong"})
        self.assertTrue(Organization.objects.filter(pk=c.pk).exists())
        self.client.post(reverse("organization_delete", args=[c.pk]), {"confirm_name": "Org C"})
        self.assertFalse(Organization.objects.filter(pk=c.pk).exists())

    def test_org_admin_cannot_manage_organizations(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("organization_list")).status_code, 403)
        self.assertEqual(self.client.post(reverse("organization_delete", args=[self.b.pk]),
                                         {"confirm_name": "Org B"}).status_code, 403)

    # ---- live dashboard and command palette
    def test_dashboard_status_is_scoped_to_own_organization(self):
        self.login(self.admin)
        data = self.client.get(reverse("dashboard_status")).json()
        self.assertEqual(data["total"], 1)
        self.assertEqual([b["id"] for b in data["boards"]], [self.a_board.pk])
        self.assertEqual(data["online_count"], 0)
        self.assertEqual(data["boards"][0]["state"], "offline")

    def test_dashboard_status_marks_recent_screens_online(self):
        self.a_board.last_seen = timezone.now()
        self.a_board.save(update_fields=["last_seen"])
        self.login(self.admin)
        data = self.client.get(reverse("dashboard_status")).json()
        self.assertEqual(data["online_count"], 1)
        self.assertEqual(data["boards"][0]["state"], "online")
        self.assertTrue(data["boards"][0]["dot"])

    def test_search_is_scoped_and_matches(self):
        self.login(self.admin)
        data = self.client.get(reverse("search"), {"q": "board"}).json()
        labels = [item["label"] for group in data["groups"] for item in group["items"]]
        self.assertIn("A board", labels)
        self.assertNotIn("B board", labels)
        self.assertIn("Notice boards", [group["label"] for group in data["groups"]])

    def test_search_returns_pages_and_actions(self):
        self.login(self.admin)
        data = self.client.get(reverse("search"), {"q": "new board"}).json()
        items = [item for group in data["groups"] for item in group["items"]]
        action = next(item for item in items if item["label"] == "New board")
        self.assertEqual(action["url"], reverse("board_create"))

        # With no query the palette lists pages, not every creation action.
        data = self.client.get(reverse("search")).json()
        labels = [item["label"] for group in data["groups"] for item in group["items"]]
        self.assertIn("Dashboard", labels)
        self.assertIn("Content library", labels)
        self.assertNotIn("New board", labels)

    def test_search_hides_admin_pages_from_editors(self):
        self.login(self.editor)
        data = self.client.get(reverse("search")).json()
        labels = [item["label"] for group in data["groups"] for item in group["items"]]
        for hidden in ("Members", "Branding", "Organizations"):
            self.assertNotIn(hidden, labels)
        self.assertIn("Content library", labels)

    def test_search_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("search"), {"q": "a"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    # ---- redirects stay on this site
    def test_alert_redirect_ignores_external_next(self):
        self.a_board.alert_text = "Fire"
        self.a_board.save(update_fields=["alert_text"])
        self.login(self.admin)
        response = self.client.post(reverse("board_alert", args=[self.a_board.pk]),
                                    {"next": "https://evil.example/steal"})
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        response = self.client.post(reverse("board_alert", args=[self.a_board.pk]),
                                    {"next": reverse("board_list")})
        self.assertRedirects(response, reverse("board_list"), fetch_redirect_response=False)

    def test_asset_delete_redirect_ignores_external_next(self):
        asset = Asset.objects.create(organization=self.a, name="Temp", kind="text", text="x")
        self.login(self.admin)
        response = self.client.post(reverse("asset_delete", args=[asset.pk]),
                                    {"next": "//evil.example/steal"})
        self.assertRedirects(response, reverse("library"), fetch_redirect_response=False)

    def test_seed_demo_runs(self):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        self.assertTrue(Membership.objects.filter(user__username="editor", role="editor").exists())


@override_settings(MEDIA_ROOT=TMP_MEDIA, PASSWORD_RESET_MAX_PER_EMAIL=3, PASSWORD_RESET_MAX_PER_IP=10)
class PasswordResetTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user("rina", "rina@example.com", "old-Password-123",
                                                         first_name="Rina")
        Membership.objects.create(user=self.user, organization=self.org, role="editor")

    def request_reset(self, email="rina@example.com", **extra):
        return self.client.post(reverse("password_reset"), {"email": email}, **extra)

    def reset_link(self, message):
        import re
        return re.search(r"https?://[^/]+(/password-reset/[^/\s]+/[^/\s]+/)", message.body).group(1)

    def test_login_page_links_to_reset(self):
        self.assertContains(self.client.get(reverse("login")), reverse("password_reset"))

    def test_full_reset_flow(self):
        from django.core import mail
        resp = self.request_reset("RINA@example.com")  # case-insensitive match
        self.assertRedirects(resp, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ["rina@example.com"])
        self.assertIn("rina", msg.body)  # username is in the email
        self.assertEqual(msg.alternatives[0][1], "text/html")

        link = self.reset_link(msg)
        resp = self.client.get(link, follow=True)  # Django swaps the token into the session
        self.assertContains(resp, "Choose a new password")
        resp = self.client.post(resp.redirect_chain[-1][0], {
            "new_password1": "brand-New-pass-456", "new_password2": "brand-New-pass-456"})
        self.assertRedirects(resp, reverse("password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("brand-New-pass-456"))

        # The link is single-use.
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "This link no longer works")

    def test_weak_password_rejected(self):
        from django.core import mail
        self.request_reset()
        resp = self.client.get(self.reset_link(mail.outbox[0]), follow=True)
        resp = self.client.post(resp.redirect_chain[-1][0], {"new_password1": "123", "new_password2": "123"})
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-Password-123"))

    def test_unknown_email_looks_the_same_but_sends_nothing(self):
        from django.core import mail
        resp = self.request_reset("nobody@example.com")
        self.assertRedirects(resp, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_inactive_account_gets_no_email(self):
        from django.core import mail
        self.user.is_active = False
        self.user.save()
        self.request_reset()
        self.assertEqual(len(mail.outbox), 0)

    def test_tampered_link_is_rejected(self):
        resp = self.client.get(reverse("password_reset_confirm", args=["MQ", "bad-token"]))
        self.assertContains(resp, "This link no longer works")

    def test_throttled_per_email(self):
        from django.core import mail
        for _ in range(5):
            resp = self.request_reset()
            self.assertRedirects(resp, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 3)

    @override_settings(PASSWORD_RESET_MAX_PER_IP=2)
    def test_throttled_per_ip(self):
        from django.core import mail
        for i in range(4):
            self.request_reset(f"someone{i}@example.com")
        self.request_reset()
        self.assertEqual(len(mail.outbox), 0)

    def test_email_in_bangla(self):
        from django.core import mail
        self.client.cookies["django_language"] = "bn"
        self.request_reset()
        self.assertIn("পাসওয়ার্ড", mail.outbox[0].subject)

    def test_account_page_sets_own_email_and_password(self):
        self.client.force_login(self.user)
        self.client.post(reverse("account"), {"first_name": "Rina K", "email": "new@example.com",
                                              "save_details": "1"})
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.email), ("Rina K", "new@example.com"))
        resp = self.client.post(reverse("account"), {
            "old_password": "old-Password-123", "new_password1": "Another-pass-789",
            "new_password2": "Another-pass-789", "save_password": "1"})
        self.assertRedirects(resp, reverse("account"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Another-pass-789"))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)  # still signed in

    def test_admin_sets_member_email_only_for_single_org_accounts(self):
        boss = get_user_model().objects.create_user("boss", password="pw-boss-12345")
        Membership.objects.create(user=boss, organization=self.org, role="admin")
        self.client.force_login(boss)
        m = self.user.memberships.get()
        self.client.post(reverse("member_edit", args=[m.pk]), {"first_name": "Rina", "email": "x@example.com",
                                                                "save_details": "1"})
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "x@example.com")
        # Once Rina also belongs elsewhere, this admin can no longer redirect her reset emails.
        other = Organization.objects.create(name="Org B")
        Membership.objects.create(user=self.user, organization=other, role="editor")
        self.client.post(reverse("member_edit", args=[m.pk]), {"first_name": "Rina", "email": "evil@example.com",
                                                                "save_details": "1"})
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "x@example.com")


class EmailLoginTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        User = get_user_model()
        self.user = User.objects.create_user("rina", "Rina.Khan@Example.com", "pw-Rina-12345")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")

    def login(self, who, password="pw-Rina-12345"):
        return self.client.post(reverse("login"), {"username": who, "password": password})

    def assert_signed_in(self, resp):
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_login_with_username(self):
        self.assert_signed_in(self.login("rina"))

    def test_login_with_email_any_case_and_spaces(self):
        self.assert_signed_in(self.login("  rina.khan@example.COM "))

    def test_wrong_password_with_email(self):
        resp = self.login("rina.khan@example.com", "nope")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "username or email and password")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_account_cannot_sign_in_with_email(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login("rina.khan@example.com").status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_shared_email_only_allows_username(self):
        get_user_model().objects.create_user("rina2", "rina.khan@example.com", "pw-Other-12345")
        self.assertEqual(self.login("rina.khan@example.com").status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assert_signed_in(self.login("rina"))

    def test_username_containing_at_sign_wins(self):
        other = get_user_model().objects.create_user("boss@office", "", "pw-Boss-12345")
        Membership.objects.create(user=other, organization=self.org, role="admin")
        resp = self.login("boss@office", "pw-Boss-12345")
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), other.pk)

    def test_long_email_fits_in_login_box(self):
        long_email = "a" * 160 + "@example.com"
        self.user.email = long_email
        self.user.save()
        self.assert_signed_in(self.login(long_email))
        self.client.logout()
        self.assertContains(self.client.get(reverse("login")), "Username or email")

    def test_duplicate_email_rejected_on_account_page(self):
        get_user_model().objects.create_user("sami", "sami@example.com", "pw-Sami-12345")
        self.client.force_login(self.user)
        resp = self.client.post(reverse("account"), {"first_name": "", "email": "SAMI@example.com",
                                                     "save_details": "1"})
        self.assertContains(resp, "Another account already uses this email address")
        # Keeping your own address (in another case) is fine.
        resp = self.client.post(reverse("account"), {"first_name": "", "email": "rina.khan@example.com",
                                                     "save_details": "1"})
        self.assertRedirects(resp, reverse("account"))

    def test_duplicate_email_rejected_for_new_member(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("member_list"), {
            "username": "newbie", "email": "rina.khan@example.com", "password": "a-Strong-pass-123",
            "role": "editor"})
        self.assertContains(resp, "Another account already uses this email address")
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())


class FailingEmailBackend:
    """A mail server that is down."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_messages(self, messages):
        raise ConnectionRefusedError("mail server unreachable")


@override_settings(MEDIA_ROOT=TMP_MEDIA, NOTICEBOARD_ALERT_EMAIL_ASYNC=False, NOTICEBOARD_SITE_URL="https://notice.example")
class AlertEmailTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Org A", alert_email_enabled=True)
        self.admin = User.objects.create_user("ana", "ana@example.com", "pw-ana-12345", first_name="Ana")
        self.admin2 = User.objects.create_user("abe", "", "pw-abe-12345")  # no email: skipped
        self.gone = User.objects.create_user("old", "old@example.com", "pw-old-12345", is_active=False)
        self.editor = User.objects.create_user("eve", "eve@example.com", "pw-eve-12345")
        for user, role in [(self.admin, "admin"), (self.admin2, "admin"), (self.gone, "admin"), (self.editor, "editor")]:
            Membership.objects.create(user=user, organization=self.org, role=role)
        self.board = Board.objects.create(organization=self.org, name="Lobby", location="Ground floor",
                                          alert_text="Fire drill: use the stairs")
        self.client.force_login(self.admin)

    def toggle(self):
        return self.client.post(reverse("board_alert", args=[self.board.pk]), follow=True)

    def edit(self, **extra):
        data = {"name": "Lobby", "layout": "full", "orientation": "landscape", "ticker_speed": 80,
                "clock_locale": "en-GB", "is_active": "on", "alert_text": "Fire drill: use the stairs"}
        data.update(extra)
        return self.client.post(reverse("board_edit", args=[self.board.pk]), data, follow=True)

    def local(self, when):
        return timezone.localtime(when).strftime("%Y-%m-%dT%H:%M")

    def poll(self):
        return self.client.get(reverse("display_data", args=[self.board.token]))

    def test_switching_on_emails_admins_once(self):
        from django.core import mail
        resp = self.toggle()
        self.assertEqual([m.to for m in mail.outbox], [["ana@example.com"]])
        msg = mail.outbox[0]
        self.assertIn("Lobby", msg.subject)
        self.assertIn("Org A", msg.subject)
        self.assertIn("Fire drill: use the stairs", msg.body)
        self.assertIn("Ground floor", msg.body)
        self.assertIn("Switched on by: Ana", msg.body)
        self.assertIn(f"/?org={self.org.pk}", msg.body)
        self.assertEqual(msg.extra_headers["X-Priority"], "1")
        self.assertIn("Fire drill: use the stairs", msg.alternatives[0][0])
        self.assertContains(resp, "An alert email is on its way to 1 person.")
        self.poll()
        self.client.get(reverse("dashboard"))
        self.assertEqual(len(mail.outbox), 1)  # not again for the same alert
        self.toggle()  # off
        self.toggle()  # on again: a new alert, a new email
        self.assertEqual(len(mail.outbox), 2)

    def test_recipients_members_and_extra_addresses(self):
        from django.core import mail
        from .notifications import alert_recipients
        self.org.alert_email_to = "members"
        self.org.alert_email_extra = "security@example.com\nANA@example.com"
        self.org.save()
        self.assertEqual(alert_recipients(self.org), ["ana@example.com", "eve@example.com", "security@example.com"])
        self.toggle()
        self.assertEqual(sorted(a for m in mail.outbox for a in m.to),
                         ["ana@example.com", "eve@example.com", "security@example.com"])
        self.assertTrue(all(len(m.to) == 1 for m in mail.outbox))  # nobody sees the others' addresses

    def test_no_email_when_switched_off_in_settings(self):
        from django.core import mail
        self.org.alert_email_enabled = False
        self.org.save()
        self.toggle()
        self.assertEqual(mail.outbox, [])
        self.board.refresh_from_db()
        self.assertIsNotNone(self.board.alert_notified_at)  # turning emails on later won't announce it

    def test_scheduled_alert_emails_when_it_starts(self):
        from django.core import mail
        starts = timezone.now() + timedelta(hours=1)
        resp = self.edit(alert_active="on", alert_starts_at=self.local(starts))
        self.assertContains(resp, "1 person will be emailed when the alert starts.")
        self.poll()
        self.assertEqual(mail.outbox, [])
        # The start time arrives.
        Board.objects.filter(pk=self.board.pk).update(alert_starts_at=timezone.now() - timedelta(seconds=5))
        self.poll()
        self.poll()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Scheduled by: Ana", mail.outbox[0].body)

    def test_rescheduling_a_started_alert_emails_again_when_it_restarts(self):
        from django.core import mail
        self.toggle()
        self.assertEqual(len(mail.outbox), 1)
        later = timezone.now() + timedelta(hours=2)
        self.edit(alert_active="on", alert_starts_at=self.local(later))
        self.board.refresh_from_db()
        self.assertIsNone(self.board.alert_notified_at)
        Board.objects.filter(pk=self.board.pk).update(alert_starts_at=timezone.now() - timedelta(seconds=5))
        self.poll()
        self.assertEqual(len(mail.outbox), 2)

    def test_editing_a_showing_alert_does_not_email_again(self):
        from django.core import mail
        self.toggle()
        self.edit(alert_active="on", alert_text="Fire drill moved to the west stairs")
        self.assertEqual(len(mail.outbox), 1)

    def test_dashboard_and_cron_pick_up_started_alerts(self):
        from django.core import mail
        def arm():
            Board.objects.filter(pk=self.board.pk).update(
                alert_active=True, alert_starts_at=timezone.now() - timedelta(minutes=1), alert_notified_at=None)
        arm()
        self.client.get(reverse("dashboard"))
        self.assertEqual(len(mail.outbox), 1)
        arm()
        call_command("send_alert_emails", stdout=open("/dev/null", "w"))
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("https://notice.example/?org=", mail.outbox[1].body)

    def test_email_in_bangla(self):
        from django.core import mail
        self.org.alert_email_language = "bn"
        self.org.save()
        self.toggle()
        self.assertIn("জরুরি সতর্কবার্তা", mail.outbox[0].subject)

    @override_settings(EMAIL_BACKEND="boards.tests.FailingEmailBackend")
    def test_mail_server_down_does_not_break_screens(self):
        Board.objects.filter(pk=self.board.pk).update(alert_active=True)
        with self.assertLogs("boards.notifications", "ERROR"):
            resp = self.poll()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["board"]["alert"], "Fire drill: use the stairs")

    def test_test_email(self):
        from django.core import mail
        resp = self.client.post(reverse("alert_email_test"), follow=True)
        self.assertContains(resp, "Test email sent to ana@example.com.")
        self.assertEqual(mail.outbox[0].to, ["ana@example.com"])
        self.assertTrue(mail.outbox[0].subject.startswith("[TEST]"))
        self.assertFalse(Board.objects.get(pk=self.board.pk).alert_active)  # nothing really switched on
        self.client.force_login(self.admin2)
        resp = self.client.post(reverse("alert_email_test"))
        self.assertRedirects(resp, reverse("account"))
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(reverse("alert_email_test")).status_code, 403)

    @override_settings(EMAIL_BACKEND="boards.tests.FailingEmailBackend")
    def test_test_email_reports_failure(self):
        resp = self.client.post(reverse("alert_email_test"), follow=True)
        self.assertContains(resp, "The test email could not be sent: mail server unreachable")

    def test_settings_form(self):
        url = reverse("settings")
        page = self.client.get(url)
        self.assertContains(page, "Right now this emails 1 address.")
        data = {"name": "Org A", "header_bg": "#14532d", "header_fg": "#ffffff", "headline_bg": "#166534",
                "headline_fg": "#ffffff", "ticker_bg": "#b91c1c", "ticker_fg": "#ffffff", "screen_bg": "#0f172a",
                "screen_bg_light": "#f1f5f9", "alert_email_enabled": "on", "alert_email_to": "members",
                "alert_email_language": "bn", "alert_email_extra": "desk@example.com, not-an-address"}
        self.assertContains(self.client.post(url, data), "These don&#x27;t look like email addresses: not-an-address")
        data["alert_email_extra"] = "desk@example.com,  guard@example.com"
        self.assertRedirects(self.client.post(url, data), url)
        self.org.refresh_from_db()
        self.assertEqual((self.org.alert_email_to, self.org.alert_email_language, self.org.alert_email_extra),
                         ("members", "bn", "desk@example.com\nguard@example.com"))

    def test_email_link_opens_the_right_organization(self):
        other = Organization.objects.create(name="Org B")
        Membership.objects.create(user=self.admin, organization=other, role="admin")
        stranger = Organization.objects.create(name="Org C")
        self.client.get(reverse("dashboard"), {"org": other.pk})
        self.assertEqual(self.client.session["nb_org_id"], other.pk)
        self.client.get(reverse("dashboard"), {"org": stranger.pk})  # not a member: ignored
        self.assertEqual(self.client.session["nb_org_id"], other.pk)


@override_settings(MEDIA_ROOT=TMP_MEDIA, NOTICEBOARD_ALERT_EMAIL_ASYNC=False, NOTICEBOARD_SITE_URL="https://notice.example",
                   SMS_BACKEND="locmem", SMS_DEFAULT_COUNTRY_CODE="880", SMS_MAX_PER_ALERT=50)
class AlertSmsTests(TestCase):
    def setUp(self):
        from . import sms
        from .models import Profile
        from django.core.cache import cache
        cache.clear()
        sms.outbox.clear()
        self.outbox = sms.outbox
        User = get_user_model()
        self.org = Organization.objects.create(name="Org A", alert_sms_enabled=True)
        self.admin = User.objects.create_user("ana", "ana@example.com", "pw-ana-12345", first_name="Ana")
        self.admin2 = User.objects.create_user("abe", "", "pw-abe-12345")  # no phone: skipped
        self.gone = User.objects.create_user("old", "", "pw-old-12345", is_active=False)
        self.editor = User.objects.create_user("eve", "", "pw-eve-12345")
        for user, role in [(self.admin, "admin"), (self.admin2, "admin"), (self.gone, "admin"), (self.editor, "editor")]:
            Membership.objects.create(user=user, organization=self.org, role=role)
        Profile.objects.create(user=self.admin, phone="+8801711000001")
        Profile.objects.create(user=self.gone, phone="+8801711000009")
        Profile.objects.create(user=self.editor, phone="+8801711000002")
        self.board = Board.objects.create(organization=self.org, name="Lobby", location="Ground floor",
                                          alert_text="Fire drill: use the stairs")
        self.client.force_login(self.admin)

    def toggle(self):
        return self.client.post(reverse("board_alert", args=[self.board.pk]), follow=True)

    def poll(self):
        return self.client.get(reverse("display_data", args=[self.board.token]))

    def test_normalize(self):
        from .sms import gateway_format, normalize, parts
        for raw, want in [("01711-223344", "+8801711223344"), ("+880 1711 223344", "+8801711223344"),
                          ("008801711223344", "+8801711223344"), ("8801711223344", "+8801711223344"),
                          ("1711223344", "+8801711223344"), ("(0171) 122.3344", "+8801711223344"),
                          ("+1 415 555 0100", "+14155550100"), ("", None), ("12345", None),
                          ("call me", None), ("+0123456789", None), ("+1234567890123456", None)]:
            self.assertEqual(normalize(raw), want, raw)
        self.assertEqual(gateway_format("+8801711223344", "digits"), "8801711223344")
        self.assertEqual(gateway_format("+8801711223344", "local"), "01711223344")
        self.assertEqual(gateway_format("+8801711223344", "e164"), "+8801711223344")
        self.assertEqual((parts("a" * 160), parts("a" * 161), parts("অ" * 70), parts("অ" * 71)), (1, 2, 1, 2))
        from .sms import plain
        self.assertEqual(plain("Drill — use the “stairs”…"), 'Drill - use the "stairs"...')

    def test_switching_on_texts_admins_once(self):
        resp = self.toggle()
        self.assertEqual([m["to"] for m in self.outbox], ["+8801711000001"])
        body = self.outbox[0]["body"]
        self.assertIn("EMERGENCY ALERT, Lobby (Ground floor), Org A:", body)
        self.assertIn("Fire drill: use the stairs", body)
        self.assertTrue(body.endswith(f"/?org={self.org.pk}"))
        self.assertContains(resp, "An alert text (SMS) is on its way to 1 number.")
        self.poll()
        self.client.get(reverse("dashboard"))
        self.assertEqual(len(self.outbox), 1)  # not again for the same alert
        self.toggle()
        self.toggle()
        self.assertEqual(len(self.outbox), 2)

    def test_email_and_sms_together(self):
        from django.core import mail
        self.org.alert_email_enabled = True
        self.org.save()
        resp = self.toggle()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(len(self.outbox), 1)
        self.assertContains(resp, "An alert email is on its way to 1 person.")
        self.assertContains(resp, "An alert text (SMS) is on its way to 1 number.")

    def test_no_text_when_off(self):
        self.org.alert_sms_enabled = False
        self.org.save()
        resp = self.toggle()
        self.assertEqual(self.outbox, [])
        self.assertNotContains(resp, "text (SMS)")

    def test_recipients_members_extra_and_cap(self):
        from .notifications import sms_recipients
        self.org.alert_sms_to = "members"
        self.org.alert_sms_extra = "01711-000003\n+8801711000001"
        self.org.save()
        self.assertEqual(sms_recipients(self.org), ["+8801711000001", "+8801711000002", "+8801711000003"])
        with self.settings(SMS_MAX_PER_ALERT=2), self.assertLogs("boards.notifications", "WARNING"):
            self.toggle()
        self.assertEqual([m["to"] for m in self.outbox], ["+8801711000001", "+8801711000002"])

    def test_nobody_to_text_warns(self):
        from .models import Profile
        Profile.objects.filter(user=self.admin).update(phone="")
        resp = self.toggle()
        self.assertContains(resp, "Alert texts are on, but nobody has a mobile number to text.")

    def test_scheduled_alert_texts_when_it_starts(self):
        Board.objects.filter(pk=self.board.pk).update(
            alert_active=True, alert_starts_at=timezone.now() + timedelta(hours=1), alert_notified_at=None)
        self.poll()
        self.assertEqual(self.outbox, [])
        Board.objects.filter(pk=self.board.pk).update(alert_starts_at=timezone.now() - timedelta(seconds=5),
                                                      alert_ends_at=timezone.now() + timedelta(hours=2))
        self.poll()
        self.poll()
        self.assertEqual(len(self.outbox), 1)
        self.assertIn("Until ", self.outbox[0]["body"])

    def test_cron_command_texts(self):
        Board.objects.filter(pk=self.board.pk).update(
            alert_active=True, alert_starts_at=timezone.now() - timedelta(minutes=1), alert_notified_at=None)
        from io import StringIO
        out = StringIO()
        call_command("send_alert_emails", stdout=out)
        self.assertEqual(len(self.outbox), 1)
        self.assertIn("0 alert email(s), 1 text(s) and 0 push notification(s) sent.", out.getvalue())
        self.assertIn("https://notice.example/?org=", self.outbox[0]["body"])

    def test_long_text_is_shortened_and_bangla(self):
        self.board.alert_text = "x" * 500
        self.board.save()
        with self.settings(SMS_MAX_TEXT=100):
            self.toggle()
        self.assertIn("x" * 99 + "...", self.outbox[0]["body"])
        self.assertNotIn("x" * 101, self.outbox[0]["body"])
        self.toggle()
        self.org.alert_sms_language = "bn"
        self.org.save()
        self.toggle()
        self.assertIn("জরুরি সতর্কবার্তা", self.outbox[-1]["body"])

    def test_gateway_failure_does_not_break_the_alert(self):
        from unittest import mock
        from . import sms
        with mock.patch.object(sms, "send", side_effect=sms.SmsError("gateway down")), \
                self.assertLogs("boards.sms", "ERROR"):
            resp = self.toggle()
        self.assertEqual(resp.status_code, 200)
        self.board.refresh_from_db()
        self.assertTrue(self.board.alert_active)
        self.assertEqual(self.poll().status_code, 200)

    @override_settings(SMS_BACKEND="http", SMS_HTTP_METHOD="GET", SMS_HTTP_NUMBER_FORMAT="digits",
                       SMS_HTTP_URL="https://gw.example/send?key=K&number={to}&message={message}",
                       SMS_HTTP_SUCCESS_TEXT="success")
    def test_http_gateway(self):
        from unittest import mock
        from . import sms
        calls = []

        class Resp:
            status = 200
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake(req, timeout):
            calls.append(req)
            return Resp(b'{"status":"success"}' if len(calls) == 1 else b'{"status":"error"}')
        with mock.patch("urllib.request.urlopen", fake):
            sms.send("+8801711223344", "Fire & smoke অ")
            self.assertEqual(calls[0].full_url, "https://gw.example/send?key=K&number=8801711223344"
                                                "&message=Fire+%26+smoke+%E0%A6%85")
            with self.assertRaises(sms.SmsError):
                sms.send("+8801711223344", "again")

    @override_settings(SMS_BACKEND="http", SMS_HTTP_METHOD="POST", SMS_HTTP_NUMBER_FORMAT="local",
                       SMS_HTTP_URL="https://gw.example/send", SMS_HTTP_BODY="number={to}&msg={message}")
    def test_http_gateway_post(self):
        from unittest import mock
        from . import sms
        seen = {}

        class Resp:
            status = 200
            def read(self): return b"ok"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake(req, timeout):
            seen["body"], seen["method"] = req.data, req.get_method()
            return Resp()
        with mock.patch("urllib.request.urlopen", fake):
            sms.send("+8801711223344", "hi there")
        self.assertEqual((seen["method"], seen["body"]), ("POST", b"number=01711223344&msg=hi+there"))

    def test_status(self):
        from . import sms
        with self.settings(SMS_BACKEND="twilio", SMS_TWILIO_ACCOUNT_SID="AC1", SMS_TWILIO_AUTH_TOKEN="",
                           SMS_TWILIO_FROM=""):
            state, why = sms.status()
            self.assertEqual(state, "incomplete")
            self.assertIn("SMS_TWILIO_AUTH_TOKEN", why)
            self.assertContains(self.client.get(reverse("settings")), "fully set up, so texts will fail. Missing in .env: SMS_TWILIO_AUTH_TOKEN, SMS_TWILIO_FROM.")
        with self.settings(SMS_BACKEND="http", SMS_HTTP_URL="https://gw.example/?to={to}"):
            self.assertEqual(sms.status()[0], "ready")
        with self.settings(SMS_BACKEND="console"):
            self.assertContains(self.client.get(reverse("settings")), "texts are only written to the server log")

    def test_test_sms(self):
        from .models import Profile
        url = reverse("alert_sms_test")
        resp = self.client.post(url, follow=True)
        self.assertContains(resp, "Test text sent to +8801711000001.")
        self.assertTrue(self.outbox[0]["body"].startswith("[TEST] EMERGENCY ALERT"))
        for _ in range(4):
            self.client.post(url)
        self.assertContains(self.client.post(url, follow=True), "enough test texts for now")
        self.assertEqual(len(self.outbox), 5)
        Profile.objects.filter(user=self.admin).update(phone="")
        self.assertRedirects(self.client.post(url), reverse("account"))
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_settings_form(self):
        url = reverse("settings")
        self.assertContains(self.client.get(url), "Right now this texts 1 number.")
        data = {"name": "Org A", "header_bg": "#14532d", "header_fg": "#ffffff", "headline_bg": "#166534",
                "headline_fg": "#ffffff", "ticker_bg": "#b91c1c", "ticker_fg": "#ffffff", "screen_bg": "#0f172a",
                "screen_bg_light": "#f1f5f9", "alert_sms_enabled": "on", "alert_sms_to": "members",
                "alert_sms_language": "bn", "alert_sms_extra": "01711-223344, not a number"}
        self.assertContains(self.client.post(url, data), "These don&#x27;t look like mobile numbers: not a number")
        data["alert_sms_extra"] = "01711-223344\n+880 1711 223344, +14155550100"
        self.assertRedirects(self.client.post(url, data), url)
        self.org.refresh_from_db()
        self.assertEqual((self.org.alert_sms_to, self.org.alert_sms_language, self.org.alert_sms_extra),
                         ("members", "bn", "+8801711223344\n+14155550100"))
        # An older form without the SMS fields keeps them.
        for key in ("alert_sms_enabled", "alert_sms_to", "alert_sms_language", "alert_sms_extra"):
            data.pop(key)
        data["alert_sms_enabled"] = "on"  # checkboxes can't be told apart from "off"; keep it on here
        self.client.post(url, data)
        self.org.refresh_from_db()
        self.assertEqual(self.org.alert_sms_extra, "+8801711223344\n+14155550100")

    def test_phone_on_account_and_members(self):
        from .models import Profile
        url = reverse("account")
        resp = self.client.post(url, {"save_details": "1", "first_name": "Ana", "email": "ana@example.com",
                                      "phone": "123"})
        self.assertContains(resp, "doesn&#x27;t look like a mobile number")
        self.client.post(url, {"save_details": "1", "first_name": "Ana", "email": "ana@example.com",
                               "phone": "01811 555666"})
        self.assertEqual(Profile.phone_of(self.admin), "+8801811555666")
        self.client.post(url, {"save_details": "1", "first_name": "Ana", "email": "ana@example.com"})
        self.assertEqual(Profile.phone_of(self.admin), "+8801811555666")  # older form: kept
        self.client.post(reverse("member_list"), {"username": "newbie", "password": "a-Long-pass-9271",
                                                  "role": "editor", "phone": "01911-000111"})
        self.assertEqual(Profile.phone_of(get_user_model().objects.get(username="newbie")), "+8801911000111")
        self.assertContains(self.client.get(reverse("member_list")), "+8801911000111")
        m = Membership.objects.get(user__username="newbie")
        self.client.post(reverse("member_edit", args=[m.pk]), {"save_details": "1", "first_name": "",
                                                                "email": "", "phone": ""})
        self.assertEqual(Profile.phone_of(m.user), "")


class RegistrationTests(TestCase):
    """Signing yourself up, and an admin deciding what you get to do."""

    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Org A")
        self.admin = User.objects.create_user("boss", "boss@example.com", "pw-boss-12345", first_name="Boss")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        self.org_admin = self.admin
        # Org B has an admin of its own, so it appears in the sign-up list.
        self.other_org = Organization.objects.create(name="Org B")
        self.stranger = User.objects.create_user("eve", "eve@example.com", "pw-eve-12345")
        Membership.objects.create(user=self.stranger, organization=self.other_org, role="admin")
        # Org C has nobody, so it cannot review anyone and is not offered.
        self.no_admin_org = Organization.objects.create(name="Org C")

    def register(self, username="newbie", org=None, role="editor", password="a-Strong-pass-123", **extra):
        data = {"username": username, "first_name": "New Person", "email": f"{username}@example.com",
                "phone": "", "organization": (org or self.org).pk, "requested_role": role,
                "password1": password, "password2": password}
        data.update(extra)
        return self.client.post(reverse("register"), data)

    # ---- the public form
    def test_register_page_is_open_and_links_from_login(self):
        self.assertContains(self.client.get(reverse("login")), reverse("register"))
        resp = self.client.get(reverse("register"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Org A")
        self.assertContains(resp, "Org B")
        # An organization with no admin cannot approve anyone, so it is not offered.
        self.assertNotContains(resp, "Org C")

    def test_registration_creates_account_and_pending_request(self):
        resp = self.register()
        self.assertRedirects(resp, reverse("registration_pending"))
        user = get_user_model().objects.get(username="newbie")
        self.assertTrue(user.check_password("a-Strong-pass-123"))
        self.assertTrue(user.is_active)
        reg = RegistrationRequest.objects.get(user=user)
        self.assertEqual((reg.organization, reg.requested_role, reg.status),
                         (self.org, "editor", RegistrationRequest.Status.PENDING))
        # No access yet: no membership was created.
        self.assertFalse(Membership.objects.filter(user=user).exists())

    def test_new_person_is_signed_in_after_registering(self):
        self.register()
        self.assertIn("_auth_user_id", self.client.session)

    def test_registration_needs_a_matching_password(self):
        resp = self.register(password2="something-else-99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    def test_registration_rejects_a_weak_password(self):
        resp = self.register(password="123")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    def test_registration_rejects_a_taken_username_or_email(self):
        get_user_model().objects.create_user("taken", "taken@example.com", "pw-taken-12345")
        resp = self.register(username="taken")
        self.assertContains(resp, "This username is taken")
        resp = self.register(email="taken@example.com")
        self.assertContains(resp, "Another account already uses this email address")

    def test_organization_must_be_offered(self):
        resp = self.register(org=self.no_admin_org)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(RegistrationRequest.objects.exists())
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    # ---- the pending state
    def test_pending_person_cannot_work_in_the_organization(self):
        self.register()
        for url in [reverse("dashboard"), reverse("library"), reverse("board_list")]:
            resp = self.client.get(url)
            self.assertRedirects(resp, reverse("registration_pending"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("member_list")).status_code, 302)

    def test_pending_page_shows_the_request(self):
        self.register(role="admin")
        page = self.client.get(reverse("registration_pending"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Org A")

    def test_signed_out_person_is_sent_to_sign_in_from_pending_page(self):
        """An anonymous visitor has no user id, so the page must not look one up."""
        resp = self.client.get(reverse("registration_pending"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp.url)

    def test_signed_in_person_is_sent_away_from_the_form(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("register")), reverse("dashboard"))

    # ---- the admin decides
    def test_admin_sees_the_request_in_the_list(self):
        self.register()
        self.client.force_login(self.admin)
        page = self.client.get(reverse("registration_list"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "newbie")
        self.assertContains(page, "New Person")

    def test_approving_gives_the_requested_role(self):
        self.register(role="editor")
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        self.assertRedirects(resp, reverse("registration_list"))
        reg.refresh_from_db()
        self.assertEqual(reg.status, RegistrationRequest.Status.APPROVED)
        self.assertEqual(reg.granted_role, "editor")
        self.assertEqual(reg.reviewed_by, self.admin)
        self.assertIsNotNone(reg.reviewed_at)
        m = Membership.objects.get(user=reg.user, organization=self.org)
        self.assertEqual(m.role, "editor")

    def test_admin_can_grant_a_different_role_than_asked_for(self):
        self.register(role="admin")
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        reg.refresh_from_db()
        self.assertEqual(reg.granted_role, "editor")
        self.assertEqual(Membership.objects.get(user=reg.user).role, "editor")

    def test_approved_person_now_works_with_that_role(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        # Now sign in as that person.
        self.client.logout()
        self.client.login(username="newbie", password="a-Strong-pass-123")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("member_list")).status_code, 403)  # editor
        self.assertEqual(self.client.get(reverse("registration_list")).status_code, 403)

    def test_approved_admin_can_manage_members(self):
        self.register(role="admin")
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "admin"})
        self.client.logout()
        self.client.login(username="newbie", password="a-Strong-pass-123")
        self.assertEqual(self.client.get(reverse("member_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("settings")).status_code, 200)

    def test_rejecting_gives_no_access(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("registration_reject", args=[reg.pk]), {"note": "Wrong office"})
        self.assertRedirects(resp, reverse("registration_list"))
        reg.refresh_from_db()
        self.assertEqual(reg.status, RegistrationRequest.Status.REJECTED)
        self.assertEqual(reg.note, "Wrong office")
        self.assertFalse(Membership.objects.filter(user=reg.user).exists())

    def test_rejected_person_lands_on_no_organization(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_reject", args=[reg.pk]), {})
        self.client.logout()
        self.client.login(username="newbie", password="a-Strong-pass-123")
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("no_organization"))

    def test_approving_twice_does_not_make_two_memberships(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "admin"})
        self.assertEqual(Membership.objects.filter(user=reg.user).count(), 1)
        self.assertEqual(Membership.objects.get(user=reg.user).role, "admin")

    # ---- only admins of that organization may review
    def test_editor_cannot_review_requests(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        editor = get_user_model().objects.create_user("eddie", "", "pw-eddie-12345")
        Membership.objects.create(user=editor, organization=self.org, role="editor")
        self.client.force_login(editor)
        self.assertEqual(self.client.get(reverse("registration_list")).status_code, 403)
        self.assertEqual(self.client.post(reverse("registration_approve", args=[reg.pk]),
                                          {"role": "admin"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("registration_reject", args=[reg.pk])).status_code, 403)
        self.assertFalse(Membership.objects.filter(user=reg.user).exists())

    def test_admin_of_another_organization_cannot_review(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.force_login(self.stranger)  # admin of Org B
        # They see their own organization's list, which is empty.
        page = self.client.get(reverse("registration_list"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "newbie")
        # But they cannot touch Org A's request.
        self.assertEqual(self.client.post(reverse("registration_approve", args=[reg.pk]),
                                          {"role": "admin"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("registration_reject", args=[reg.pk])).status_code, 404)
        self.assertFalse(Membership.objects.filter(user=reg.user).exists())

    def test_signed_out_people_cannot_review(self):
        self.register()
        reg = RegistrationRequest.objects.get()
        self.client.logout()
        self.assertEqual(self.client.get(reverse("registration_list")).status_code, 302)
        self.assertEqual(self.client.post(reverse("registration_approve", args=[reg.pk]),
                                          {"role": "admin"}).status_code, 302)

    # ---- the sidebar and the search palette
    def test_admin_sidebar_shows_sign_up_requests_with_a_count(self):
        self.register()
        self.client.force_login(self.admin)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, reverse("registration_list"))
        self.assertContains(page, 'class="nav-count"')

    def test_editor_sidebar_hides_sign_up_requests(self):
        editor = get_user_model().objects.create_user("eddie", "", "pw-eddie-12345")
        Membership.objects.create(user=editor, organization=self.org, role="editor")
        self.client.force_login(editor)
        page = self.client.get(reverse("dashboard"))
        self.assertNotContains(page, reverse("registration_list"))

    def test_search_palette_lists_the_page_for_admins_only(self):
        self.client.force_login(self.admin)
        data = self.client.get(reverse("search")).json()
        labels = [item["label"] for group in data["groups"] for item in group["items"]]
        self.assertIn("Sign-up requests", labels)

    def test_no_organization_page_offers_registration(self):
        lonely = get_user_model().objects.create_user("lonely", "", "pw-lonely-12345")
        self.client.force_login(lonely)
        self.assertContains(self.client.get(reverse("no_organization")), reverse("register"))


def _vapid_pair():
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return (b64(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
            b64(key.private_numbers().private_value.to_bytes(32, "big")))


def _browser_keys():
    """A real-looking subscription key pair, like a browser makes."""
    import base64, os
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return {"p256dh": b64(pub), "auth": b64(os.urandom(16))}


VAPID_PUBLIC, VAPID_PRIVATE = _vapid_pair()


@override_settings(MEDIA_ROOT=TMP_MEDIA, NOTICEBOARD_ALERT_EMAIL_ASYNC=False, PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
                   PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE, PUSH_VAPID_SUBJECT="mailto:ops@example.com")
class AlertPushTests(TestCase):
    def setUp(self):
        from unittest import mock
        User = get_user_model()
        self.org = Organization.objects.create(name="Org A", alert_push_enabled=True, alert_push_to="members")
        self.admin = User.objects.create_user("ana", "ana@example.com", "pw-ana-12345", first_name="Ana")
        self.editor = User.objects.create_user("eve", "", "pw-eve-12345")
        self.gone = User.objects.create_user("old", "", "pw-old-12345", is_active=False)
        for user, role in [(self.admin, "admin"), (self.editor, "editor"), (self.gone, "admin")]:
            Membership.objects.create(user=user, organization=self.org, role=role)
        self.board = Board.objects.create(organization=self.org, name="Lobby", location="Ground floor",
                                          alert_text="Fire drill: use the stairs")
        self.calls = []
        self.reply = None  # set to a status code to make the push service fail

        def fake_webpush(info, data, **kw):
            import json
            from pywebpush import WebPushException
            self.calls.append({"endpoint": info["endpoint"], "data": json.loads(data), **kw})
            if self.reply:
                raise WebPushException("refused", response=mock.Mock(status_code=self.reply))
        patcher = mock.patch("pywebpush.webpush", fake_webpush)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.admin)

    def subscribe(self, client=None, endpoint="https://fcm.googleapis.com/fcm/send/abc", **extra):
        import json
        body = {"endpoint": endpoint, "keys": _browser_keys(), **extra}
        return (client or self.client).post(reverse("push_subscribe"), json.dumps(body), content_type="application/json",
                                            HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 14) Chrome/140.0 Mobile")

    def toggle(self):
        return self.client.post(reverse("board_alert", args=[self.board.pk]), follow=True)

    def test_subscribe_and_unsubscribe(self):
        import json
        from .models import PushSubscription
        resp = self.subscribe()
        self.assertEqual(resp.json()["devices"], 1)
        sub = PushSubscription.objects.get()
        self.assertEqual((sub.user, sub.device, sub.language), (self.admin, "Chrome · Android", "en"))
        self.subscribe()  # same browser again: updated, not duplicated
        self.assertEqual(PushSubscription.objects.count(), 1)
        # Someone else signs in on the same browser: it is theirs now.
        other = self.client_class()
        other.force_login(self.editor)
        self.subscribe(other)
        self.assertEqual(PushSubscription.objects.get().user, self.editor)
        other.post(reverse("push_unsubscribe"), json.dumps({"endpoint": sub.endpoint}), content_type="application/json")
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_subscribe_rejects_unknown_services_and_bad_keys(self):
        for endpoint in ["https://evil.example/push", "http://fcm.googleapis.com/x", "https://fcm.googleapis.com.evil.io/x",
                         "https://169.254.169.254/latest", "javascript:alert(1)"]:
            self.assertEqual(self.subscribe(endpoint=endpoint).status_code, 400, endpoint)
        import json
        bad = {"endpoint": "https://updates.push.services.mozilla.com/wpush/v2/x", "keys": {"p256dh": "abc", "auth": "x"}}
        resp = self.client.post(reverse("push_subscribe"), json.dumps(bad), content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.subscribe(endpoint="https://wns2-par02p.notify.windows.com/w/?token=x").status_code, 200)
        self.assertEqual(self.subscribe(endpoint="https://web.push.apple.com/QGm").status_code, 200)

    def test_subscribe_needs_sign_in_and_setup(self):
        self.client.logout()
        self.assertEqual(self.subscribe().status_code, 302)
        self.client.force_login(self.admin)
        with self.settings(PUSH_VAPID_PRIVATE_KEY=""):
            self.assertEqual(self.subscribe().status_code, 503)

    def test_alert_notifies_every_device_once(self):
        self.subscribe(endpoint="https://fcm.googleapis.com/fcm/send/phone")
        self.subscribe(endpoint="https://updates.push.services.mozilla.com/wpush/v2/laptop")
        other = self.client_class()
        other.force_login(self.editor)
        self.subscribe(other, endpoint="https://fcm.googleapis.com/fcm/send/eve")
        resp = self.toggle()
        self.assertEqual(len(self.calls), 3)
        call = self.calls[0]
        self.assertEqual(call["data"]["title"], "Emergency alert: Lobby")
        self.assertIn("Fire drill: use the stairs", call["data"]["body"])
        self.assertIn("Ground floor · Org A", call["data"]["body"])
        self.assertEqual(call["data"]["url"], f"/?org={self.org.pk}")
        self.assertEqual(call["headers"], {"Urgency": "high", "Topic": f"alert-{self.board.pk}"})
        self.assertEqual(call["vapid_claims"]["sub"], "mailto:ops@example.com")
        self.assertContains(resp, "Push notifications are on their way to 3 devices.")
        self.client.get(reverse("display_data", args=[self.board.token]))
        self.client.get(reverse("dashboard"))
        self.assertEqual(len(self.calls), 3)  # not again

    def test_admins_only_and_off(self):
        self.subscribe()
        other = self.client_class()
        other.force_login(self.editor)
        self.subscribe(other, endpoint="https://fcm.googleapis.com/fcm/send/eve")
        self.org.alert_push_to = "admins"
        self.org.save()
        self.toggle()
        self.assertEqual([c["endpoint"] for c in self.calls], ["https://fcm.googleapis.com/fcm/send/abc"])
        self.toggle()
        self.org.alert_push_enabled = False
        self.org.save()
        resp = self.toggle()
        self.assertEqual(len(self.calls), 1)
        self.assertNotContains(resp, "push notification")

    def test_no_devices_warns(self):
        resp = self.toggle()
        self.assertContains(resp, "nobody has turned them on for a device yet")

    def test_expired_subscription_is_removed_and_failures_dont_break_alerts(self):
        from .models import PushSubscription
        self.subscribe()
        self.reply = 410
        self.toggle()
        self.assertEqual(PushSubscription.objects.count(), 0)
        self.subscribe()
        self.reply = 500
        self.toggle()  # off
        with self.assertLogs("boards.push", "ERROR"):
            resp = self.toggle()  # on: the push service fails
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(PushSubscription.objects.count(), 1)  # kept: may work next time

    def test_scheduled_alert_and_bangla_device(self):
        self.client.post(reverse("set_language"), {"language": "bn"})
        self.subscribe()
        Board.objects.filter(pk=self.board.pk).update(
            alert_active=True, alert_starts_at=timezone.now() - timedelta(seconds=5),
            alert_ends_at=timezone.now() + timedelta(hours=1), alert_notified_at=None)
        call_command("send_alert_emails", stdout=open("/dev/null", "w"), stderr=open("/dev/null", "w"))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0]["data"]["title"].startswith("জরুরি সতর্কবার্তা"))

    def test_test_push(self):
        url = reverse("push_test")
        resp = self.client.post(url, follow=True)
        self.assertContains(resp, "Turn on notifications for this device first")
        self.subscribe()
        resp = self.client.post(url, {"next": "https://evil.example/"})
        self.assertEqual(resp["Location"], "/account/#push")
        self.assertTrue(self.calls[-1]["data"]["title"].startswith("[TEST] "))
        self.assertEqual(self.calls[-1]["data"]["tag"], "alert-test")  # never replaces a real alert's notification
        self.reply = 500
        resp = self.client.post(url, follow=True)
        self.assertContains(resp, "The test notification could not be sent")

    def test_pages(self):
        from .models import PushSubscription
        sw = self.client.get("/sw.js")
        self.assertEqual(sw["Content-Type"], "application/javascript; charset=utf-8")
        self.assertEqual(sw["Service-Worker-Allowed"], "/")
        self.assertIn(b"showNotification", sw.content)
        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, f'<meta name="nb-push-key" content="{VAPID_PUBLIC}">')
        self.assertContains(dash, "Get emergency alerts on this device")
        self.subscribe()
        self.assertNotContains(self.client.get(reverse("dashboard")), "Get emergency alerts on this device")
        account = self.client.get(reverse("account"))
        self.assertContains(account, "Chrome · Android")
        settings_page = self.client.get(reverse("settings"))
        self.assertContains(settings_page, "Right now this notifies 1 device.")
        # Removing a device from the list; someone else's can't be removed.
        sub = PushSubscription.objects.get()
        other = self.client_class()
        other.force_login(self.editor)
        self.assertEqual(other.post(reverse("push_unsubscribe"), {"id": sub.pk}).status_code, 404)
        self.client.post(reverse("push_unsubscribe"), {"id": sub.pk})
        self.assertEqual(PushSubscription.objects.count(), 0)
        with self.settings(PUSH_VAPID_PRIVATE_KEY=""):
            page = self.client.get(reverse("settings"))
            self.assertContains(page, "generate_vapid_keys")
            self.assertNotContains(page, "nb-push-key")

    def test_settings_form_keeps_push_choice_from_older_forms(self):
        url = reverse("settings")
        data = {"name": "Org A", "header_bg": "#14532d", "header_fg": "#ffffff", "headline_bg": "#166534",
                "headline_fg": "#ffffff", "ticker_bg": "#b91c1c", "ticker_fg": "#ffffff", "screen_bg": "#0f172a",
                "screen_bg_light": "#f1f5f9", "alert_push_enabled": "on", "alert_push_to": "admins"}
        self.assertRedirects(self.client.post(url, data), url)
        self.org.refresh_from_db()
        self.assertEqual((self.org.alert_push_enabled, self.org.alert_push_to), (True, "admins"))
        data.pop("alert_push_to")
        self.client.post(url, data)
        self.org.refresh_from_db()
        self.assertEqual(self.org.alert_push_to, "admins")

    def test_generate_keys_command(self):
        from io import StringIO
        from py_vapid import Vapid02
        out = StringIO()
        call_command("generate_vapid_keys", stdout=out)
        lines = dict(line.split("=", 1) for line in out.getvalue().split())
        Vapid02.from_string(lines["PUSH_VAPID_PRIVATE_KEY"])  # loads
        self.assertEqual(len(lines["PUSH_VAPID_PUBLIC_KEY"]), 87)
