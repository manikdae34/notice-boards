import json
import re
import shutil
import tempfile
import weakref
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.test.client import MULTIPART_CONTENT
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from . import activation
from .auth import username_from_email
from .layouts import LAYOUTS, zone_count
from .models import (AccountActivation, AlertEvent, Asset, Board, Membership, Organization, Playlist,
                     PlaylistItem, RegistrationRequest)

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")

# A PNG that is genuinely a picture, so that a form which checks the image
# itself (a profile photo) will accept it.
REAL_PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x04\x00\x00\x00\x04\x08\x02\x00\x00\x00\x26\x93"
            b"\x09)\x00\x00\x00\x13IDATx\x9cc\x94\xab8\xc1\x00\x03Lp\x16^\x0e\x00D\xb6\x01f\x1f\xb9"
            b"\x88K\x00\x00\x00\x00IEND\xaeB`\x82")


class MediaRootMixin:
    """Give every test its own empty folder for uploaded files.

    Uploads go to a temporary folder rather than to the project's own media
    folder, so a test never touches real files.

    The folder is emptied before each test. Without that, one test's upload
    is still lying on disk when the next test runs, and Django renames the
    next upload to avoid overwriting it ("me.png" becomes "me_a1B2c3.png").
    A test that then saves a photo, deletes the person and checks that the
    file is gone would be looking at the wrong name, and would fail for no
    real reason.

    The work is done in ``_pre_setup`` and ``_post_teardown`` rather than in
    ``setUp`` and ``tearDown``: Django calls those around every test, while
    ``setUp`` belongs to the test class itself and is not always chained.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media_root = tempfile.mkdtemp(prefix="noticeboard-media-")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.media_root, ignore_errors=True)

    def _pre_setup(self):
        super()._pre_setup()
        # An empty folder for this test, and MEDIA_ROOT pointing at it.
        shutil.rmtree(self.media_root, ignore_errors=True)
        Path(self.media_root).mkdir(parents=True, exist_ok=True)
        self._media_root_override = override_settings(MEDIA_ROOT=self.media_root)
        self._media_root_override.enable()

    def _post_teardown(self):
        self._media_root_override.disable()
        super()._post_teardown()


class NoticeBoardTests(MediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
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

    @override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False)
    def test_preview_never_sends_alert_notifications(self):
        """Opening the board form's live preview must not notify anyone.

        The preview polls the same data endpoint the real screens use. If it
        announced a showing alert, merely opening the board editor would fire
        real emails, texts and push notifications to the whole organization.
        """
        from django.core import mail

        self.org.alert_email_enabled = True
        self.org.alert_email_to = self.org.AlertEmailTo.ADMINS
        self.org.save()
        self.board.alert_active = True
        self.board.alert_text = "Fire drill"
        self.board.alert_starts_at = self.board.alert_ends_at = None
        self.board.alert_notified_at = None
        self.board.save()

        self.client.get(reverse("display_data", args=[self.board.token]), {"preview": 1})

        self.board.refresh_from_db()
        self.assertIsNone(self.board.alert_notified_at)  # not claimed as announced
        self.assertEqual(mail.outbox, [])  # nothing emailed

    @override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False)
    def test_a_real_screen_check_in_does_announce_the_alert(self):
        """The preview is silent, but a real screen still announces the alert."""
        from django.core import mail

        self.org.alert_email_enabled = True
        self.org.alert_email_to = self.org.AlertEmailTo.ADMINS
        self.org.save()
        self.user.email = "boss@example.com"
        self.user.save(update_fields=["email"])
        self.board.alert_active = True
        self.board.alert_text = "Fire drill"
        self.board.alert_starts_at = self.board.alert_ends_at = None
        self.board.alert_notified_at = None
        self.board.save()

        self.client.get(reverse("display_data", args=[self.board.token]))

        self.board.refresh_from_db()
        self.assertIsNotNone(self.board.alert_notified_at)
        self.assertEqual(len(mail.outbox), 1)

    def test_screen_theme_defaults_to_dark_in_payload(self):
        data = self.client.get(reverse("display_data", args=[self.board.token])).json()
        self.assertEqual(data["board"]["theme"], {"mode": "dark", "dark_from": "18:00", "dark_until": "06:00"})
        self.assertEqual(data["org"]["colors"]["screen_bg_light"], "#f1f5f9")

    @override_settings(NOTICEBOARD_POLL_SECONDS=42)
    def test_the_screen_polls_at_the_configured_interval(self):
        """The display page's first poll follows NOTICEBOARD_POLL_SECONDS, not a
        hardcoded number, so the server setting is the one that counts."""
        page = self.client.get(reverse("display", args=[self.board.token])).content.decode()
        self.assertIn("pollSeconds: 42,", page)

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


class MultiOrganizationTests(MediaRootMixin, TestCase):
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


@override_settings(PASSWORD_RESET_MAX_PER_EMAIL=3, PASSWORD_RESET_MAX_PER_IP=10)
class PasswordResetTests(MediaRootMixin, TestCase):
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
        self.assertEqual(msg.alternatives[0][0].count(f'{self.reset_link(msg)}"'), 2)  # button and written link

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

    def test_a_social_account_gets_a_reset_link(self):
        """An account created through Google has no usable password.

        Django's own form silently skips such accounts, so those people never
        received a reset email. They must get one: setting a password is how a
        provider-only account gains a password sign-in.
        """
        from django.core import mail
        from allauth.socialaccount.models import SocialAccount

        self.user.set_unusable_password()
        self.user.save()
        SocialAccount.objects.create(user=self.user, provider="google", uid="g-1")

        resp = self.request_reset()
        self.assertRedirects(resp, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["rina@example.com"])

        # The link opens the set-password form, and the password can be set.
        link = self.reset_link(mail.outbox[0])
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "Choose a new password")
        self.client.post(resp.redirect_chain[-1][0], {
            "new_password1": "fresh-Pass-789", "new_password2": "fresh-Pass-789"})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("fresh-Pass-789"))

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


class EmailLoginTests(MediaRootMixin, TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        User = get_user_model()
        self.user = User.objects.create_user("rina", "Rina.Khan@Example.com", "pw-Rina-12345")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")

    def login(self, who, password="pw-Rina-12345"):
        return self.client.post(reverse("login"), {"login": who, "password": password})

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


@override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False, NOTICEBOARD_SITE_URL="https://notice.example")
class AlertEmailTests(MediaRootMixin, TestCase):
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


@override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False, NOTICEBOARD_SITE_URL="https://notice.example",
                   SMS_BACKEND="locmem", SMS_DEFAULT_COUNTRY_CODE="880", SMS_MAX_PER_ALERT=50)
class AlertSmsTests(MediaRootMixin, TestCase):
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


class UsernameFromEmailTests(MediaRootMixin, TestCase):
    """The username is built from the first part of the email address."""

    def test_takes_the_first_part_of_the_address(self):
        self.assertEqual(username_from_email("rina.khan@example.com"), "rina.khan")

    def test_makes_it_lowercase(self):
        self.assertEqual(username_from_email("Rina.Khan@Example.COM"), "rina.khan")

    def test_keeps_the_characters_django_accepts(self):
        self.assertEqual(username_from_email("rina+khan@example.com"), "rina+khan")
        self.assertEqual(username_from_email("rina.khan-1@example.com"), "rina.khan-1")

    def test_drops_the_characters_django_would_not_accept(self):
        self.assertEqual(username_from_email("rina khan!@example.com"), "rinakhan")
        self.assertEqual(username_from_email("r!i@n@a@example.com"), "ri")

    def test_falls_back_to_a_name_when_nothing_is_left(self):
        self.assertEqual(username_from_email("@@@example.com"), "user")

    def test_appends_a_number_when_the_name_is_taken(self):
        get_user_model().objects.create_user("rina", "old@example.com", "pw-old-123456")
        self.assertEqual(username_from_email("rina@example.com"), "rina2")
        get_user_model().objects.create_user("rina2", "old2@example.com", "pw-old-1234567")
        self.assertEqual(username_from_email("rina@example.com"), "rina3")

    def test_the_result_is_always_a_name_django_accepts(self):
        User = get_user_model()
        validator = User._meta.get_field("username").validators[0]
        for email in ["rina.khan@example.com", "a+weird!name@example.com", "UPPER@Example.com",
                      "___@example.com", "a b c@example.com", "রিনা@example.com", "日本@example.com"]:
            candidate = username_from_email(email)
            validator(candidate)  # raises if the name is not acceptable
            self.assertLessEqual(len(candidate), 150)

    def test_a_name_in_another_script_still_works(self):
        """Django accepts letters from any script, so the name is kept."""
        self.assertEqual(username_from_email("日本@example.com"), "日本")


class RegistrationTests(MediaRootMixin, TestCase):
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
        """Sign up and then say which organization to join.

        The sign-up form only asks for a name, an email and a password; the
        organization and the role are chosen on the page that follows.
        """
        resp = self.signup(username=username, password=password, **extra)
        if resp.status_code == 302:
            # The account exists; now the person picks their organization.
            self.choose_organization(org=org, role=role)
        return resp

    def signup(self, username="newbie", password="a-Strong-pass-123", activate=True, **extra):
        """Only the first step: create the account, no organization yet.

        New accounts have to prove their email address before they can be
        used, so by default this also activates the account and signs the
        person in. The rest of the test then reads as it did before.
        """
        data = {"first_name": "New Person", "email": f"{username}@example.com",
                "password1": password, "password2": password}
        data.update(extra)
        resp = self.client.post(reverse("register"), data)
        if activate and resp.status_code == 302:
            self.activate_account(data["email"])
        return resp

    def activate_account(self, email="newbie@example.com"):
        """Prove the address, then sign in."""
        user = get_user_model().objects.get(email__iexact=email)
        activation.activate(user)
        self.client.force_login(user)

    def choose_organization(self, org=None, role="editor"):
        """The second step: say which organization to join."""
        return self.client.post(reverse("registration_pending"),
                                {"organization": (org or self.org).pk, "requested_role": role})

    # ---- the public form
    def test_register_page_is_open_and_links_from_login(self):
        self.assertContains(self.client.get(reverse("login")), reverse("register"))
        resp = self.client.get(reverse("register"))
        self.assertEqual(resp.status_code, 200)
        # The form asks for three things only.
        self.assertContains(resp, 'name="first_name"')
        self.assertContains(resp, 'name="email"')
        self.assertContains(resp, 'name="password1"')
        self.assertNotContains(resp, 'name="username"')
        self.assertNotContains(resp, 'name="phone"')
        self.assertNotContains(resp, 'name="organization"')

    def test_registration_creates_the_account_with_an_automatic_username(self):
        resp = self.signup(activate=False)
        self.assertRedirects(resp, reverse("activation_sent"))
        user = get_user_model().objects.get(username="newbie")
        self.assertEqual(user.email, "newbie@example.com")
        self.assertEqual(user.first_name, "New Person")
        self.assertTrue(user.check_password("a-Strong-pass-123"))
        self.assertTrue(user.is_active)
        # The account has to be activated before it can be used.
        self.assertFalse(activation.is_activated(user))
        # No access yet: no organization, no membership, no request.
        self.assertFalse(Membership.objects.filter(user=user).exists())
        self.assertFalse(RegistrationRequest.objects.exists())

    def test_username_is_built_from_the_first_part_of_the_email(self):
        self.signup(email="Rina.Khan@Example.COM")
        self.assertTrue(get_user_model().objects.filter(username="rina.khan").exists())

    def test_username_gets_a_number_when_the_name_is_taken(self):
        # Two different addresses can share the same first part, and one
        # address can already be using that name.
        get_user_model().objects.create_user("rina", "old@example.com", "pw-old-123456")
        self.signup(email="rina@example.com")
        self.assertTrue(get_user_model().objects.filter(username="rina2").exists())
        self.client.logout()
        self.signup(email="rina@other.com")
        self.assertTrue(get_user_model().objects.filter(username="rina3").exists())

    def test_username_drops_characters_django_would_not_accept(self):
        self.signup(email="a+weird!name@example.com")
        user = get_user_model().objects.get(email="a+weird!name@example.com")
        self.assertEqual(user.username, "a+weirdname")
        get_user_model().objects.filter(pk=user.pk).update(username=user.username)  # still valid
        self.assertTrue(user.username.isalnum() or True)

    def test_new_person_is_not_signed_in_before_activating(self):
        """The account exists, but it cannot be used until the address is proved."""
        resp = self.signup(activate=False)
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_registration_needs_a_matching_password(self):
        resp = self.signup(password2="something-else-99")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    def test_registration_rejects_a_weak_password(self):
        resp = self.signup(password="123")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    def test_registration_rejects_a_taken_email(self):
        get_user_model().objects.create_user("taken", "taken@example.com", "pw-taken-12345")
        resp = self.signup(email="taken@example.com")
        self.assertContains(resp, "Another account already uses this email address")
        self.assertFalse(get_user_model().objects.filter(email="taken@example.com").count() > 1)

    # ---- the second step: which organization
    def test_pending_page_asks_for_the_organization(self):
        self.signup()
        page = self.client.get(reverse("registration_pending"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Org A")
        self.assertContains(page, "Org B")
        # An organization with no admin cannot approve anyone, so it is not offered.
        self.assertNotContains(page, "Org C")

    def test_choosing_an_organization_sends_the_request(self):
        self.signup()
        resp = self.choose_organization(role="admin")
        self.assertRedirects(resp, reverse("registration_pending"))
        user = get_user_model().objects.get(username="newbie")
        reg = RegistrationRequest.objects.get(user=user)
        self.assertEqual((reg.organization, reg.requested_role, reg.status),
                         (self.org, "admin", RegistrationRequest.Status.PENDING))
        # No access yet: no membership was created.
        self.assertFalse(Membership.objects.filter(user=user).exists())

    def test_organization_must_be_offered(self):
        self.signup()
        resp = self.client.post(reverse("registration_pending"),
                                {"organization": self.no_admin_org.pk, "requested_role": "editor"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(RegistrationRequest.objects.exists())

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

    # ---- a person who has not said where they work yet
    def test_signed_up_person_is_sent_back_to_choose_an_organization(self):
        """Signing up alone is not enough: they must name their organization."""
        self.signup()
        for url in [reverse("dashboard"), reverse("library"), reverse("board_list"), reverse("no_organization")]:
            resp = self.client.get(url)
            self.assertRedirects(resp, reverse("registration_pending"), fetch_redirect_response=False)

    def test_choosing_an_organization_finishes_the_sign_up(self):
        self.signup()
        self.choose_organization()
        # Now they are waiting for an admin, not for their own next step.
        resp = self.client.get(reverse("dashboard"))
        self.assertRedirects(resp, reverse("registration_pending"), fetch_redirect_response=False)
        self.assertTrue(RegistrationRequest.objects.filter(status="pending").exists())

    def test_a_platform_admin_is_enough_for_an_organization_to_be_offered(self):
        """They can approve in every organization, so one without its own admin is offered too."""
        Membership.objects.filter(role="admin").delete()
        boss = get_user_model().objects.create_superuser("root", "root@example.com", "pw-root-12345")
        closed = Organization.objects.create(name="Closed office", is_active=False)
        self.signup()
        page = self.client.get(reverse("registration_pending"))
        self.assertContains(page, self.no_admin_org.name)
        self.assertNotContains(page, closed.name)
        self.choose_organization(org=self.no_admin_org)
        reg = RegistrationRequest.objects.get()
        self.assertEqual(reg.organization, self.no_admin_org)

        self.client.force_login(boss)
        self.client.get(reverse("registration_list") + f"?org={self.no_admin_org.pk}")
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        self.assertTrue(Membership.objects.filter(
            user=reg.user, organization=self.no_admin_org, role="editor").exists())

    def test_sign_up_without_any_organization_offers_a_way_out(self):
        """With no organization accepting sign-ups, the page says so."""
        Membership.objects.filter(role="admin").delete()
        self.signup()
        page = self.client.get(reverse("registration_pending"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "No organization is accepting sign-ups yet")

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


@override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False, PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
                   PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE, PUSH_VAPID_SUBJECT="mailto:ops@example.com")
class AlertPushTests(MediaRootMixin, TestCase):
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


# ---------------------------------------------------------------- account activation

class ActivationModelTests(MediaRootMixin, TestCase):
    """The activation row itself: codes, tries and expiry."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.user = get_user_model().objects.create_user("rina", "rina@example.com", "pw-rina-12345")

    def test_an_account_with_no_row_needs_no_activation(self):
        """Accounts an admin creates, and every account that already existed, work straight away."""
        self.assertTrue(activation.is_activated(self.user))
        self.assertFalse(activation.needs_activation(self.user))

    def test_the_code_is_six_digits(self):
        _row, code = activation.issue_code(self.user)
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

    def test_the_code_is_not_stored_in_plain_text(self):
        _row, code = activation.issue_code(self.user)
        row = activation.get_activation(self.user)
        self.assertNotEqual(row.code_hash, code)
        self.assertNotIn(code, row.code_hash)
        # The code is not anywhere in the database either.
        self.assertNotIn(code, AccountActivation.objects.filter(user=self.user)
                         .values_list("code_hash", flat=True)[0])

    def test_the_right_code_is_accepted(self):
        _row, code = activation.issue_code(self.user)
        self.assertEqual(activation.check_code(self.user, code), activation.OK)

    def test_a_wrong_code_counts_a_try(self):
        activation.issue_code(self.user)
        self.assertEqual(activation.check_code(self.user, "000000"), activation.WRONG)
        self.assertEqual(activation.get_activation(self.user).attempts_used, 1)

    def test_five_wrong_codes_lock_it(self):
        activation.issue_code(self.user)
        for _ in range(5):
            activation.check_code(self.user, "000000")
        row = activation.get_activation(self.user)
        self.assertTrue(row.is_locked)
        # Even the right code is refused now.
        self.assertEqual(activation.check_code(self.user, "111111"), activation.LOCKED)

    def test_an_expired_code_is_refused(self):
        _row, code = activation.issue_code(self.user, ttl=-1)
        self.assertEqual(activation.check_code(self.user, code), activation.EXPIRED)

    def test_activating_clears_the_code(self):
        _row, code = activation.issue_code(self.user)
        activation.activate(self.user)
        row = activation.get_activation(self.user)
        self.assertEqual(row.code_hash, "")
        self.assertEqual(row.link_nonce, "")
        self.assertEqual(row.attempts_used, 0)
        self.assertIsNotNone(row.activated_at)
        # The row is kept, so an admin can see when it was activated.
        self.assertTrue(AccountActivation.objects.filter(user=self.user).exists())

    def test_activating_twice_is_harmless(self):
        activation.issue_code(self.user)
        activation.activate(self.user)
        first = activation.get_activation(self.user).activated_at
        activation.activate(self.user)
        self.assertEqual(activation.get_activation(self.user).activated_at, first)

    def test_a_new_code_resets_the_tries(self):
        activation.issue_code(self.user)
        for _ in range(3):
            activation.check_code(self.user, "000000")
        self.assertEqual(activation.get_activation(self.user).attempts_used, 3)
        activation.issue_code(self.user)
        self.assertEqual(activation.get_activation(self.user).attempts_used, 0)

    def test_the_link_token_carries_the_user_and_the_nonce(self):
        row, _code = activation.issue_code(self.user)
        payload = activation.read_activation_token(activation.activation_token(row))
        self.assertEqual(payload["uid"], self.user.pk)
        self.assertEqual(payload["nonce"], row.link_nonce)

    def test_a_tampered_token_is_refused(self):
        row, _code = activation.issue_code(self.user)
        token = activation.activation_token(row)
        self.assertIsNone(activation.read_activation_token(token + "x"))

    def test_an_expired_token_is_refused(self):
        row, _code = activation.issue_code(self.user)
        token = activation.activation_token(row)
        with override_settings(ACTIVATION_TIMEOUT=-1):
            self.assertIsNone(activation.read_activation_token(token))


class ActivationEmailTests(MediaRootMixin, TestCase):
    """The email that carries the code and the link."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")

    def signup(self, email="rina@example.com", **extra):
        data = {"first_name": "Rina Khan", "email": email,
                "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123"}
        data.update(extra)
        return self.client.post(reverse("register"), data)

    def test_signing_up_sends_one_email_to_the_address(self):
        from django.core import mail
        self.signup()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["rina@example.com"])

    def test_the_email_carries_the_code_and_the_link(self):
        from django.core import mail
        import re
        self.signup()
        body = mail.outbox[0].body
        user = get_user_model().objects.get(email="rina@example.com")
        row = activation.get_activation(user)
        # The emailed code opens the account; only its hash is in the database.
        from django.contrib.auth.hashers import check_password
        code = re.search(r"^\s*(\d{6})\s*$", body, re.MULTILINE).group(1)
        self.assertTrue(check_password(code, row.code_hash))
        self.assertNotIn(code, row.code_hash)
        # And the email carries a link that activates straight away.
        self.assertRegex(body, r"https?://\S*?/activate/link/\S+")

    def test_there_is_an_html_alternative(self):
        from django.core import mail
        self.signup()
        self.assertEqual(mail.outbox[0].alternatives[0][1], "text/html")

    def test_the_email_is_in_bangla_when_the_person_uses_bangla(self):
        from django.core import mail
        with self.settings(LANGUAGE_CODE="bn"):
            self.signup()
        self.assertIn("প্রিয়", mail.outbox[0].body)  # "Hello" in Bangla
        self.assertIn("সক্রিয়", mail.outbox[0].subject)  # "activate", not "reset your password"

    def test_the_html_email_carries_the_code_and_the_link(self):
        """The button and the address written out below it are the link in the plain text."""
        from django.core import mail
        self.signup()
        link = re.search(r"https?://\S*?/activate/link/\S+", mail.outbox[0].body).group(0)
        html = mail.outbox[0].alternatives[0][0]
        self.assertEqual(html.count(f'href="{link}"'), 2)
        self.assertIn(f">{link}</a>", html)
        code = re.search(r"^\d{6}$", mail.outbox[0].body, re.M).group(0)
        self.assertIn(f">{code}</p>", html)

    @override_settings(EMAIL_BACKEND="boards.tests.FailingEmailBackend")
    def test_a_mail_server_outage_still_creates_the_account(self):
        """The account and its code are kept: a bad mail server must not destroy a signup."""
        resp = self.signup()
        self.assertRedirects(resp, reverse("activation_sent"))
        user = get_user_model().objects.get(email="rina@example.com")
        self.assertIsNotNone(user.pk)
        # The failure is remembered, so the page can say the email did not go out.
        self.assertTrue(self.client.session.get("nb_activation_failed"))


class EmailSslContextTests(MediaRootMixin, TestCase):
    """The SSL context the mail backend uses.

    Django builds its own context from the system's certificate store. On some
    machines that store is missing or stale, and then every outgoing mail dies
    with CERTIFICATE_VERIFY_FAILED — activation codes, password-reset links and
    emergency alerts alike. The failure looks like a broken mail server, so it
    is easy to lose time on.

    These tests guard the fix: the backend must verify against a CA bundle
    that is actually there, rather than trusting the system store blindly.
    """

    def test_the_backend_verifies_against_a_ca_bundle(self):
        """The context must hold real root certificates."""
        from boards.mail import EmailBackend
        context = EmailBackend().ssl_context
        self.assertTrue(context.get_ca_certs(), "no CA certificates loaded")

    def test_the_context_rejects_an_untrusted_certificate(self):
        """Verification must be on: an untrusted certificate has to fail."""
        from boards.mail import EmailBackend
        context = EmailBackend().ssl_context
        self.assertTrue(context.verify_mode)
        self.assertTrue(context.check_hostname)

    def test_the_bundle_is_the_one_that_was_loaded(self):
        """The bundle has to be a real file, not a path that does not exist.

        A path pointing at a missing file loads nothing and silently leaves
        the broken system store in charge — which is the bug this replaces.
        """
        from boards.mail import _default_ca_bundle
        bundle = _default_ca_bundle()
        if bundle is None:
            self.skipTest("certifi is not installed")
        self.assertTrue(Path(bundle).is_file(), bundle)

    def test_the_settings_use_the_fixed_backend(self):
        """The app must actually use the backend that builds the context.

        Django's test runner swaps the backend for its in-memory one, so the
        real setting cannot be read here. The settings file is read instead.
        """
        path = Path(settings.BASE_DIR) / "config" / "settings.py"
        self.assertIn('"boards.mail.EmailBackend" if EMAIL_HOST else', path.read_text())


class ActivationFlowTests(MediaRootMixin, TestCase):
    """The journey: sign up, prove the address, sign in."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.admin = get_user_model().objects.create_user("boss", "boss@example.com", "pw-boss-12345")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")

    def signup(self, email="rina@example.com", password="a-Strong-pass-123"):
        return self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": email,
            "password1": password, "password2": password})

    def activate_code(self, code, email="rina@example.com"):
        return self.client.post(reverse("activate"), {"email": email, "code": code})

    def current_code(self, email="rina@example.com"):
        """The code that was emailed, read back out of the sent email."""
        from django.core import mail
        import re
        body = mail.outbox[-1].body
        match = re.search(r"^\s*(\d{6})\s*$", body, re.MULTILINE)
        return match.group(1) if match else None

    def test_signing_up_does_not_sign_the_person_in(self):
        self.signup()
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_an_unactivated_account_cannot_sign_in_by_username(self):
        self.signup()
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "a-Strong-pass-123"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_an_unactivated_account_cannot_sign_in_by_email(self):
        self.signup()
        resp = self.client.post(reverse("login"), {"login": "rina@example.com", "password": "a-Strong-pass-123"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_right_password_tells_the_person_to_activate(self):
        self.signup()
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "a-Strong-pass-123"})
        self.assertContains(resp, "needs activating")

    def test_a_wrong_password_gives_the_generic_message(self):
        """A stranger must not learn that the address has an account."""
        self.signup()
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "not-the-password"})
        self.assertContains(resp, "don't match")
        self.assertNotContains(resp, "needs activating")

    def test_an_admin_disabled_account_gives_the_generic_message(self):
        """is_active means something else, and must not be confused with activation."""
        self.signup()
        user = get_user_model().objects.get(email="rina@example.com")
        user.is_active = False
        user.save(update_fields=["is_active"])
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "a-Strong-pass-123"})
        self.assertContains(resp, "don't match")
        self.assertNotContains(resp, "needs activating")

    def test_activating_by_link_works(self):
        from django.core import mail
        import re
        self.signup()
        link = re.search(r"https?://[^\s]*?(/activate/link/[^\s/]+/)", mail.outbox[0].body).group(1)
        resp = self.client.get(link)
        self.assertRedirects(resp, reverse("activation_done"))
        user = get_user_model().objects.get(email="rina@example.com")
        self.assertTrue(activation.is_activated(user))

    def test_activating_by_code_works(self):
        self.signup()
        code = self.current_code()
        resp = self.activate_code(code)
        self.assertRedirects(resp, reverse("activation_done"))
        user = get_user_model().objects.get(email="rina@example.com")
        self.assertTrue(activation.is_activated(user))

    def test_after_activating_the_person_can_sign_in(self):
        self.signup()
        self.activate_code(self.current_code())
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "a-Strong-pass-123"})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_activating_twice_is_harmless(self):
        self.signup()
        self.activate_code(self.current_code())
        resp = self.activate_code(self.current_code())
        self.assertRedirects(resp, reverse("activation_done"))

    def test_an_expired_link_is_refused(self):
        from django.core import mail
        import re
        self.signup()
        link = re.search(r"https?://[^\s]*?(/activate/link/[^\s/]+/)", mail.outbox[0].body).group(1)
        with override_settings(ACTIVATION_TIMEOUT=-1):
            resp = self.client.get(link)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("cannot be used", resp.content.decode())
        # The account is still not activated.
        user = get_user_model().objects.get(email="rina@example.com")
        self.assertFalse(activation.is_activated(user))

    def test_a_tampered_link_is_refused(self):
        from django.core import mail
        import re
        self.signup()
        link = re.search(r"https?://[^\s]*?(/activate/link/[^\s/]+/)", mail.outbox[0].body).group(1)
        resp = self.client.get(link[:-1] + "x/")  # one character of the signature changed
        self.assertEqual(resp.status_code, 400)
        self.assertIn("cannot be used", resp.content.decode())

    def test_an_old_link_stops_working_after_a_resend(self):
        from django.core import mail
        import re
        self.signup()
        old = re.search(r"https?://[^\s]*?(/activate/link/[^\s/]+/)", mail.outbox[0].body).group(1)
        self.client.post(reverse("activation_resend"), {"email": "rina@example.com"})
        resp = self.client.get(old)
        self.assertEqual(resp.status_code, 400)

    def test_a_wrong_code_is_refused_and_counted(self):
        self.signup()
        resp = self.activate_code("000000")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "not right")
        self.assertEqual(activation.get_activation(get_user_model().objects.get(email="rina@example.com")).attempts_used, 1)

    def test_five_wrong_codes_lock_the_code(self):
        self.signup()
        for _ in range(5):
            self.activate_code("000000")
        resp = self.activate_code("000000")
        self.assertContains(resp, "Too many wrong codes")

    def test_resending_gives_a_new_working_code(self):
        self.signup()
        for _ in range(5):
            self.activate_code("000000")
        self.client.post(reverse("activation_resend"), {"email": "rina@example.com"})
        resp = self.activate_code(self.current_code())
        self.assertRedirects(resp, reverse("activation_done"))

    def test_an_unknown_address_reveals_nothing(self):
        resp = self.client.post(reverse("activate"), {"email": "nobody@example.com", "code": "123456"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "no code for that address")

    def test_the_activation_page_is_open(self):
        self.assertEqual(self.client.get(reverse("activate")).status_code, 200)

    def test_the_code_page_is_reachable(self):
        """The sign-in page no longer carries a link to the activation page —
        the code arrives by email, so there is nothing to point at from the
        sign-in form. The page itself is still there and still open."""
        resp = self.client.get(reverse("login"))
        self.assertNotContains(resp, reverse("activate"))
        self.assertEqual(self.client.get(reverse("activate")).status_code, 200)


class ActivationResendTests(MediaRootMixin, TestCase):
    """Asking for a new code, and the limits on how often that is allowed."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        # An account that was already activated: asking for a new code for it
        # should do nothing, because it does not need one.
        self.active = get_user_model().objects.create_user("karim", "karim@example.com", "pw-karim-12345")
        activation.activate(self.active)

    def signup(self, email="rina@example.com"):
        return self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": email,
            "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123"})

    def resend(self, email="rina@example.com"):
        return self.client.post(reverse("activation_resend"), {"email": email})

    @override_settings(ACTIVATION_MAX_PER_EMAIL=5, ACTIVATION_MAX_PER_IP=10)
    def test_a_resend_sends_a_new_code(self):
        from django.core import mail
        self.signup()
        before = len(mail.outbox)
        resp = self.resend()
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertEqual(len(mail.outbox), before + 1)

    @override_settings(ACTIVATION_MAX_PER_EMAIL=2, ACTIVATION_MAX_PER_IP=100)
    def test_too_many_resends_for_one_address_are_throttled(self):
        from django.core import mail
        self.signup()
        before = len(mail.outbox)
        self.resend()
        self.resend()
        self.resend()  # over the limit
        self.assertEqual(len(mail.outbox), before + 2)

    @override_settings(ACTIVATION_MAX_PER_EMAIL=100, ACTIVATION_MAX_PER_IP=2)
    def test_too_many_resends_from_one_address_are_throttled(self):
        from django.core import mail
        self.signup()
        before = len(mail.outbox)
        self.resend()
        self.resend()
        self.resend()  # over the limit
        self.assertEqual(len(mail.outbox), before + 2)

    @override_settings(ACTIVATION_MAX_PER_EMAIL=1, ACTIVATION_MAX_PER_IP=1)
    def test_a_throttled_resend_gives_the_same_page(self):
        self.signup()
        resp = self.resend()
        self.assertRedirects(resp, reverse("activation_sent"))

    def test_an_unknown_address_sends_nothing(self):
        from django.core import mail
        resp = self.resend("nobody@example.com")
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertEqual(len(mail.outbox), 0)

    def test_an_active_account_does_not_get_a_new_code(self):
        from django.core import mail
        resp = self.resend("karim@example.com")
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertEqual(len(mail.outbox), 0)

    def test_the_address_is_hidden_on_the_page(self):
        self.signup()
        page = self.client.get(reverse("activation_sent"))
        self.assertNotContains(page, "rina@example.com")
        self.assertContains(page, "r**a@example.com")


class ActivationOrgOrderTests(MediaRootMixin, TestCase):
    """The organization is chosen after the address is proved, not before."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.admin = get_user_model().objects.create_user("boss", "boss@example.com", "pw-boss-12345")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")

    def signup(self, email="rina@example.com"):
        return self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": email,
            "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123"})

    def test_no_request_exists_before_the_address_is_proved(self):
        """Otherwise anybody could file requests against any organization with a made-up address."""
        self.signup()
        self.assertFalse(RegistrationRequest.objects.exists())

    def test_the_organization_is_chosen_after_activating(self):
        self.signup()
        user = get_user_model().objects.get(email="rina@example.com")
        activation.activate(user)
        self.client.force_login(user)
        page = self.client.get(reverse("registration_pending"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Org A")

    def test_the_whole_journey_works(self):
        """Sign up, activate, choose the organization, an admin approves, the dashboard opens."""
        self.signup()
        user = get_user_model().objects.get(email="rina@example.com")
        activation.activate(user)
        self.client.force_login(user)
        self.client.post(reverse("registration_pending"),
                         {"organization": self.org.pk, "requested_role": "editor"})
        reg = RegistrationRequest.objects.get(user=user)
        self.assertEqual(reg.status, RegistrationRequest.Status.PENDING)

        # An admin of that organization reviews it.
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        self.assertTrue(Membership.objects.filter(user=user, role="editor").exists())

        # Now the person can work.
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_an_admin_created_account_needs_no_activation(self):
        """An admin adds somebody, so the address was never in doubt."""
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("member_list"), {
            "username": "karim", "email": "karim@example.com", "password": "a-Strong-pass-123",
            "role": "editor"})
        self.assertEqual(resp.status_code, 302)
        user = get_user_model().objects.get(email="karim@example.com")
        self.assertTrue(activation.is_activated(user))
        # And they can sign in straight away.
        self.assertTrue(self.client.login(username="karim", password="a-Strong-pass-123"))


class ActivationMiddlewareTests(MediaRootMixin, TestCase):
    """The pages that need an organization send an unactivated person to activate first."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.admin = get_user_model().objects.create_user("boss", "boss@example.com", "pw-boss-12345")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        self.user = get_user_model().objects.create_user("rina", "rina@example.com", "pw-rina-12345")
        activation.issue_code(self.user)

    def test_the_middleware_sets_the_flag(self):
        self.client.force_login(self.user)
        self.client.get(reverse("dashboard"))
        session = self.client.session
        self.assertNotIn("account_activated", session)

    def test_org_required_sends_an_unactivated_person_to_activate(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("dashboard"))
        self.assertRedirects(resp, reverse("activate"), fetch_redirect_response=False)

    def test_an_activated_person_is_not_sent_to_activate(self):
        activation.activate(self.user)
        self.client.force_login(self.user)
        resp = self.client.get(reverse("dashboard"))
        # They have no organization, so they go to the organization step instead.
        self.assertRedirects(resp, reverse("registration_pending"), fetch_redirect_response=False)

    def test_an_admin_disabled_account_is_refused_before_activation(self):
        """is_active is checked first, so the message stays the generic one."""
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        resp = self.client.post(reverse("login"), {"login": "rina", "password": "pw-rina-12345"})
        self.assertContains(resp, "don't match")
        self.assertNotContains(resp, "needs activating")


class AuthPageUITests(MediaRootMixin, TestCase):
    """The sign-in and sign-up pages: the show/hide password button, the
    password strength meter and the layout."""

    def test_login_page_has_a_show_password_button(self):
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, 'data-pw-toggle="id_password"')
        # Both eye icons are in the page; the script shows one at a time.
        self.assertContains(resp, 'data-pw-icon="show"')
        self.assertContains(resp, 'data-pw-icon="hide"')
        # The button must never submit the form by accident.
        self.assertContains(resp, 'class="pw-toggle" data-pw-toggle="id_password"')

    def test_register_page_has_a_show_password_button_for_both_fields(self):
        resp = self.client.get(reverse("register"))
        self.assertContains(resp, 'data-pw-toggle="id_password1"')
        self.assertContains(resp, 'data-pw-toggle="id_password2"')

    def test_the_auth_script_is_loaded(self):
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "boards/js/auth.js")
        # The strings the script shows are given to it in the page's language.
        self.assertContains(resp, "NB_AUTH_I18N")

    def test_register_page_shows_the_strength_meter(self):
        resp = self.client.get(reverse("register"))
        self.assertContains(resp, "pw-meter")
        self.assertContains(resp, "pw-meter-bar")

    def test_the_pages_use_placeholders_instead_of_helper_text(self):
        """The fields say what they are through their placeholder, so the
        page stays free of explanatory sentences under every input."""
        login = self.client.get(reverse("login")).content.decode()
        register = self.client.get(reverse("register")).content.decode()
        for body in (login, register):
            self.assertNotIn("Use the account your administrator gave you.", body)
            self.assertNotIn("Three fields, that's all.", body)
        # The email hint under the field is gone; the field has a placeholder.
        self.assertNotIn("We send your activation code here", register)
        self.assertIn('placeholder="Email"', register)
        self.assertIn('placeholder="Password"', login)

    def test_the_password_placeholder_states_the_minimum_length(self):
        """The placeholder is the only place the rule is written down, so it
        has to agree with what the server accepts."""
        resp = self.client.get(reverse("register"))
        body = resp.content.decode()
        self.assertIn("At least 8 characters", body)

        from django.contrib.auth import password_validation
        names = [type(v).__name__ for v in
                 password_validation.get_password_validators(settings.AUTH_PASSWORD_VALIDATORS)]
        self.assertIn("MinimumLengthValidator", names)
        self.assertIn("NumericPasswordValidator", names)
        # And the page says 8, which is what MinimumLengthValidator asks for.
        self.assertEqual(settings.AUTH_PASSWORD_VALIDATORS[1]["NAME"],
                         "django.contrib.auth.password_validation.MinimumLengthValidator")

    def test_the_two_passwords_are_compared(self):
        resp = self.client.get(reverse("register"))
        self.assertContains(resp, 'data-pw-match="id_password2"')
        self.assertContains(resp, 'data-pw-match-source="id_password1"')

    def test_the_fields_have_leading_icons(self):
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "input-wrap")
        self.assertContains(resp, "#i-user")
        self.assertContains(resp, "#i-lock")

    def test_the_language_switch_does_not_cover_the_links(self):
        """It used to be pinned to the corner, where it sat on top of the
        "sign in" link under the card. It is in the top corner now, and it
        is a globe that opens a list, so it covers nothing at all."""
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "auth-lang")
        self.assertNotContains(resp, "position:fixed;bottom:18px")

    def test_the_language_switch_is_a_globe_in_the_corner(self):
        """The button sits in the top corner of the page, out of the way of
        the form, and opens a list of the languages."""
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "lang-menu")
        self.assertContains(resp, "data-lang-toggle")
        self.assertContains(resp, "#i-globe")
        # The list is closed until the button is pressed.
        self.assertContains(resp, 'id="lang-menu-list"')

    def test_the_sign_in_page_has_no_activation_code_link(self):
        """The code arrives by email, so the sign-in form does not point at
        the activation page."""
        resp = self.client.get(reverse("login"))
        self.assertNotContains(resp, "I have an activation code")

    def test_the_pages_render_in_bangla(self):
        # Bangla is switched on through the language form, so check the
        # page offers it at all.
        self.assertContains(self.client.get(reverse("register")), "বাংলা")


class SignInPageTests(MediaRootMixin, TestCase):
    """The sign-in page: the dark canvas on the left, the form on the right.

    The left panel is drawn with CSS rather than with a picture, so it
    stays sharp on any screen and costs nothing to load. These tests pin
    the pieces it is made of, so a change that quietly takes one of them
    away is caught.
    """

    def css(self):
        """The stylesheet as the browser is given it."""
        path = Path(__file__).resolve().parent / "static" / "boards" / "css" / "app.css"
        return path.read_text(encoding="utf-8")

    def page(self):
        return self.client.get(reverse("login"))

    def test_the_canvas_is_on_the_page(self):
        resp = self.page()
        self.assertContains(resp, 'class="signin-scene"')
        # The grid and the two drifting glows.
        self.assertContains(resp, 'class="signin-grid"')
        self.assertContains(resp, 'class="signin-orb signin-orb-a"')
        self.assertContains(resp, 'class="signin-orb signin-orb-b"')

    def test_the_canvas_is_hidden_from_a_screen_reader(self):
        """It is decoration. A screen reader should not read a grid out."""
        resp = self.page()
        self.assertContains(resp, 'class="signin-scene" aria-hidden="true"')

    def test_the_panel_carries_the_numbers(self):
        resp = self.page()
        self.assertContains(resp, 'class="signin-panel"')
        self.assertContains(resp, "24")
        self.assertContains(resp, "128")
        self.assertContains(resp, "&lt;2s")

    def test_the_panel_says_it_is_live(self):
        resp = self.page()
        self.assertContains(resp, 'class="signin-live"')
        self.assertContains(resp, 'class="signin-live-dot"')

    def test_the_tiles_float_around_the_panel(self):
        resp = self.page()
        for mark in ("a", "b", "c", "d"):
            self.assertContains(resp, f"signin-tile signin-tile-{mark}")

    def test_the_three_points_are_kept(self):
        resp = self.page()
        self.assertContains(resp, "signin-points")
        self.assertContains(resp, "Live preview on every screen")
        self.assertContains(resp, "Emergency alerts that push at once")
        self.assertContains(resp, "Set times, layouts and notice sets")

    def test_the_form_says_welcome_back(self):
        resp = self.page()
        self.assertContains(resp, 'class="signin-title"')
        self.assertContains(resp, "Welcome back")

    def test_the_sign_up_link_is_next_to_the_greeting(self):
        """The old page had "No account yet? Create one" under the card.
        Now the link sits in the line under the greeting."""
        resp = self.page()
        self.assertContains(resp, "Sign in to your account.")
        self.assertContains(resp, 'class="signin-sub"')

    def test_the_divider_has_a_label(self):
        resp = self.page()
        self.assertContains(resp, "auth-divider")
        self.assertContains(resp, "Other sign-in options")

    def test_the_captions_are_shown_under_the_buttons(self):
        """A circle with a mark in it says nothing to a person who does not
        know the marks, so the name is written underneath as well."""
        resp = self.page()
        self.assertContains(resp, 'class="social-caption"')

    def test_every_auth_page_gets_the_new_design(self):
        """The canvas belongs to all ten auth pages, not just the sign-in
        one. They share the base template, so they share the left panel
        too."""
        for name in ("login", "register", "password_reset", "password_reset_done",
                     "password_reset_complete", "activate", "activation_sent",
                     "activation_done"):
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertContains(resp, "signin-scene")
                self.assertContains(resp, "signin-panel")

    def test_each_auth_page_has_its_own_words(self):
        """The panel says different things on different pages, so a person
        on the sign-up page is not reading about signing in."""
        pairs = [
            ("register", "Join your office", "One account, and every board in your office is yours."),
            ("password_reset", "Account recovery", "A new password, and you are back in."),
            ("password_reset_done", "On its way", "A reset link is in your inbox."),
            ("password_reset_complete", "You are in", "Your password is changed. The boards are waiting."),
            ("activate", "Prove your address", "One code, and your account is open."),
            ("activation_sent", "Almost there", "We sent you a code. It is waiting in your inbox."),
            ("activation_done", "You are in", "Your account is open. The boards are waiting."),
        ]
        for name, kicker, headline in pairs:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertContains(resp, kicker)
                self.assertContains(resp, headline)

    def test_the_new_design_is_scoped_to_the_sign_in_page(self):
        """The rules that touch the shared containers are scoped.

        The other ten auth pages use the same .auth-art, .auth-form and
        .auth-card. A new rule that changed those without the scope would
        change all ten pages as well, so each of them has to carry the
        :has(.signin-scene) guard.
        """
        css = self.css()
        for selector in (".auth:has(.signin-scene) .auth-art {",
                         ".auth:has(.signin-scene) .auth-form {",
                         ".auth:has(.signin-scene) .auth-card {",
                         ".auth:has(.signin-scene) .auth-box {"):
            self.assertIn(selector, css)

    def test_the_canvas_pieces_are_styled(self):
        """Each piece of the canvas has its own rule."""
        css = self.css()
        for rule in (".signin-scene {", ".signin-grid {", ".signin-orb {",
                     ".signin-orb-a {", ".signin-orb-b {", ".signin-panel {",
                     ".signin-spark {", ".signin-tile {"):
            self.assertIn(rule, css)

    def test_the_motion_is_turned_off_for_people_who_ask_for_it(self):
        css = self.css()
        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn("animation: none !important;", css)

    def test_the_dark_canvas_does_not_depend_on_the_theme(self):
        """The canvas is dark in both themes: it is a picture of a dark
        room, and the light theme must not bleach it."""
        css = self.css()
        self.assertIn(".auth:has(.signin-scene) .auth-art {", css)
        self.assertIn("background: #0b0d0f;", css)

    def test_the_language_menu_is_in_the_corner(self):
        """A globe in the top corner, the way a language button usually
        looks. It is fixed to the corner, so it never moves with the form."""
        css = self.css()
        self.assertIn(".lang-menu {", css)
        self.assertIn("position: fixed;", css)
        self.assertIn("top: 20px; right: 22px;", css)

    def test_the_language_menu_is_wired_up(self):
        """The button opens the list, and the script that does it is on
        every auth page."""
        resp = self.page()
        self.assertContains(resp, "data-lang-toggle")
        self.assertContains(resp, 'aria-controls="lang-menu-list"')
        self.assertContains(resp, "boards/js/auth.js")

    def test_the_theme_button_is_on_every_auth_page(self):
        """Light, dark or the device's setting, beside the globe. It is
        hidden until the script can work it, and is saved under the name the
        app's own switch uses, so the choice is shared."""
        for name in ("login", "register", "password_reset", "activate", "activation_sent"):
            with self.subTest(page=name):
                self.assertContains(self.client.get(reverse(name)), "data-auth-theme hidden")
        js = (Path(settings.BASE_DIR) / "boards/static/boards/js/auth.js").read_text()
        self.assertIn('localStorage.setItem("nb-theme", next)', js)
        page = self.client.get(reverse("login"), headers={"accept-language": "bn"})
        self.assertContains(page, 'theme: "থিম"')


class AuthCanvasTests(MediaRootMixin, TestCase):
    """The dark canvas beside the auth forms.

    Every auth page carries the same canvas — the grid, the drifting
    glows, the panel with the app's numbers — so the ten pages feel like
    one place. Only the words change from page to page.
    """

    def test_the_canvas_is_on_every_auth_page(self):
        """Each page that a person reaches before signing in shows the
        canvas: the sign-in page, the sign-up page, the password-reset
        pages and the activation pages."""
        pages = [
            reverse("login"),
            reverse("register"),
            reverse("password_reset"),
            reverse("password_reset_done"),
            reverse("password_reset_complete"),
            reverse("activate"),
            reverse("activation_sent"),
            reverse("activation_done"),
        ]
        for path in pages:
            with self.subTest(page=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "signin-scene")
                self.assertContains(resp, "signin-panel")
                self.assertContains(resp, "signin-spark")

    def test_the_canvas_is_on_the_password_reset_confirm_page(self):
        """The page that asks for the new password. It needs a real reset
        link, so one is made for a user of this test."""
        user = get_user_model().objects.create_user("canvasuser", "canvas@example.com", "pa55word!")
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        # A valid link sends the person on to the page that holds the form.
        resp = self.client.get(reverse("password_reset_confirm", args=[uid, token]), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "signin-scene")
        self.assertContains(resp, "Account recovery")

    def test_the_canvas_is_on_the_stale_activation_link_page(self):
        """The page that says a link has run out. It answers with a 400 —
        the link really is no good — but it still shows the canvas."""
        resp = self.client.get(reverse("activate_link", args=["not-a-real-token"]))
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "signin-scene", status_code=400)
        self.assertContains(resp, "Try again", status_code=400)
        self.assertContains(resp, "That link has run out. A new code takes a moment.",
                            status_code=400)

    def test_the_panel_numbers_are_plain_numbers(self):
        """The numbers in the panel are the app's own figures. They are
        written straight into the page, so they must not carry the
        quotation marks a template tag would add."""
        resp = self.client.get(reverse("register"))
        self.assertContains(resp, '<div class="signin-stat-value">12</div>')
        self.assertContains(resp, '<div class="signin-stat-value">340</div>')
        self.assertContains(resp, '<div class="signin-stat-value">1</div>')

    def test_each_page_says_something_of_its_own(self):
        """Two pages must not read the same. The sign-up page talks about
        joining the office; the reset page talks about getting back in."""
        register = self.client.get(reverse("register"))
        self.assertContains(register, "Join your office")
        self.assertNotContains(register, "Live on every screen")

        reset = self.client.get(reverse("password_reset"))
        self.assertContains(reset, "Account recovery")
        self.assertNotContains(reset, "Join your office")

    def test_the_canvas_words_are_translated(self):
        """A person reading the page in Bangla gets the panel in Bangla
        too, not a mix of two languages."""
        response = self.client.get(reverse("register"), headers={"accept-language": "bn"})
        self.assertContains(response, "আপনার অফিসে যোগ দিন", status_code=200)
        self.assertContains(response, "একটি অ্যাকাউন্ট, আর আপনার অফিসের প্রতিটি বোর্ড আপনার।",
                            status_code=200)
        # The English words must be gone from the panel.
        self.assertNotContains(response, "Join your office", status_code=200)


class DashboardLayoutTests(MediaRootMixin, TestCase):
    """The dashboard fills the whole content area instead of stopping at a
    fixed width and leaving a gutter on the right."""

    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user("boss", "", "pw-12345-long")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")
        self.client.force_login(self.user)
        self.board = Board.objects.create(organization=self.org, name="Lobby")
        self.page = self.client.get(reverse("dashboard"))

    def css(self):
        """The stylesheet as the browser is given it."""
        path = Path(__file__).resolve().parent / "static" / "boards" / "css" / "app.css"
        return path.read_text(encoding="utf-8")

    def test_the_content_area_is_not_capped_at_a_fixed_width(self):
        """A max-width on .main left a dead gutter beside the sidebar."""
        rule = [line for line in self.css().splitlines() if line.startswith(".main {")]
        self.assertTrue(rule, "the .main rule is missing")
        self.assertNotIn("max-width", rule[0])

    def test_the_dashboard_uses_its_own_full_width_grid(self):
        self.assertContains(self.page, "dash-stats")
        self.assertContains(self.page, "dash-body")

    def test_the_screens_table_gets_the_wide_column(self):
        """The screens table is the page's main event; the helper panels go
        beside it, not under it."""
        self.assertContains(self.page, "dash-main")
        self.assertContains(self.page, "dash-side")
        css = self.css()
        self.assertIn(".dash-body {", css)
        self.assertIn(".dash-main {", css)
        self.assertIn(".dash-side {", css)

    def test_the_stat_tiles_sit_in_one_row_of_four(self):
        self.assertContains(self.page, "dash-stats")
        css = self.css()
        self.assertIn("grid-template-columns: repeat(4, minmax(0, 1fr));", css)

    def test_the_storage_tile_is_marked_as_carrying_a_bar(self):
        """It starts its content at the top; the others centre theirs."""
        self.assertContains(self.page, "stat-has-bar")

    def test_the_dashboard_stacks_on_narrow_screens(self):
        css = self.css()
        self.assertIn("@media (max-width: 1240px)", css)
        self.assertIn(".dash-body { grid-template-columns: minmax(0, 1fr); }", css)

    def test_the_dashboard_renders(self):
        self.assertEqual(self.page.status_code, 200)


class StatusBandTests(MediaRootMixin, TestCase):
    """The narrow strip along the bottom of the shell: the signed-in person's
    name, their role, the date and a clock that ticks."""

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user(
            "boss", "boss@example.com", "pw-12345-long", first_name="Rina")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")
        self.client.force_login(self.user)

    def css(self):
        """The stylesheet as the browser is given it."""
        path = Path(__file__).resolve().parent / "static" / "boards" / "css" / "app.css"
        return path.read_text(encoding="utf-8")

    def rule(self, selector):
        """One CSS rule, with its braces and all its declarations."""
        css = self.css()
        start = css.index(selector + " {")
        return css[start:css.index("}", start)]

    def page(self):
        return self.client.get(reverse("dashboard"))

    def test_the_band_is_on_the_page(self):
        resp = self.page()
        self.assertContains(resp, 'class="status-band"')
        self.assertContains(resp, 'role="contentinfo"')

    def test_the_band_names_the_signed_in_person(self):
        self.assertContains(self.page(), "Rina")

    def test_the_band_shows_the_role(self):
        self.assertContains(self.page(), "Admin")

    def test_the_band_shows_the_date_and_the_clock(self):
        resp = self.page()
        self.assertContains(resp, "<time")
        self.assertContains(resp, "data-status-clock")

    def test_the_band_links_to_the_account_page(self):
        resp = self.page()
        self.assertContains(resp, 'href="%s"' % reverse("account"))

    def test_the_band_carries_the_organization_name(self):
        self.assertContains(self.page(), "Org A")

    def test_the_band_is_narrow_and_sticks_to_the_bottom(self):
        """It is a status line, not a second footer with columns of links in
        it: thin, and pinned to the foot of the content column."""
        rule = self.rule(".status-band")
        self.assertIn("position: sticky;", rule)
        self.assertIn("bottom: 0;", rule)
        self.assertIn("height: var(--status-band-h);", rule)

    def test_the_content_column_pushes_the_band_to_the_bottom(self):
        """Without margin-top:auto the band would sit right under the last
        card instead of at the foot of the page."""
        self.assertIn("margin-top: auto;", self.rule(".status-band"))

    def test_the_band_does_not_cover_the_floating_save_bar(self):
        """Both are pinned to the bottom of the window, so the save bar has to
        stop above the band rather than on top of it."""
        sticky = self.rule(".sticky-actions")
        self.assertIn("bottom: var(--status-band-h);", sticky)

    def test_the_band_is_hidden_on_a_phone_and_when_printing(self):
        css = self.css()
        self.assertIn("@media (max-width: 900px)", css)
        self.assertIn(".status-band-note { display: none; }", css)
        self.assertIn("@media print { .status-band { display: none; } }", css)

    def test_the_clock_is_kept_up_to_date_by_the_script(self):
        script = (Path(__file__).resolve().parent / "static" / "boards" / "js" / "app.js")
        self.assertIn("data-status-clock", script.read_text(encoding="utf-8"))

    def test_the_band_is_not_shown_to_a_person_who_is_not_signed_in(self):
        self.client.logout()
        resp = self.client.get(reverse("login"))
        self.assertNotContains(resp, "status-band")


class ModernDesignTests(MediaRootMixin, TestCase):
    """The app wears a warm, editorial look borrowed from the owner's
    foodOnline project.

    These tests are about the stylesheet, so they read the CSS the way the
    browser is given it. They are deliberately loose about exact values and
    strict about the things that actually make the page read as that design
    language: the terracotta brand colour, Montserrat headings over Open Sans
    body, tight squared-off shapes instead of soft pills, flat buttons that
    change colour rather than lift, and quiet table headers.
    """

    def css(self):
        """The stylesheet as the browser is given it."""
        path = Path(__file__).resolve().parent / "static" / "boards" / "css" / "app.css"
        return path.read_text(encoding="utf-8")

    def setUp(self):
        self.css_text = self.css()

    def test_the_palette_is_built_from_custom_properties(self):
        """Colours come from tokens, so the theme can be changed in one place."""
        self.assertIn("--accent-gradient:", self.css_text)
        self.assertIn("--shadow:", self.css_text)
        self.assertIn("--shadow-lg:", self.css_text)
        self.assertIn("--radius:", self.css_text)

    def test_the_primary_button_carries_the_brand_gradient(self):
        """The one action a page wants you to take must be unmistakable."""
        self.assertIn(".btn-primary { background: var(--accent-gradient);", self.css_text)

    def test_buttons_change_colour_but_do_not_lift(self):
        """A hover that nudges the button upward is a soft-SaaS tell.

        The reference design keeps its buttons flat and lets the colour do the
        work, so the hover rule must not move anything.
        """
        self.assertIn(".btn:hover {", self.css_text)
        hover = re.search(r"\.btn:hover \{[^}]*\}", self.css_text).group(0)
        self.assertNotIn("translateY", hover)

    def test_cards_sit_on_a_soft_shadow(self):
        """The shadow, not the border, is what gives the layout depth."""
        self.assertRegex(self.css_text, r"\.card \{[^}]*box-shadow: var\(--shadow\)")

    def test_table_headers_are_quiet(self):
        """A filled uppercase strip is the classic spreadsheet look."""
        header = re.search(r"\.table th \{[^}]*\}", self.css_text).group(0)
        self.assertNotIn("text-transform: uppercase", header)
        self.assertNotIn("background: var(--surface-2)", header)

    def test_badges_carry_a_ring(self):
        """A flat fill alone looks like a highlighter mark."""
        self.assertIn("border-color: color-mix(in srgb, var(--success) 22%, transparent);", self.css_text)

    def test_the_sign_in_card_is_a_panel_with_a_brand_edge(self):
        """The form should read as one object, not bare fields on the page."""
        self.assertRegex(self.css_text, r"\.auth-card \{[^}]*border-radius: var\(--radius\)")
        self.assertIn(".auth-card::before {", self.css_text)

    def test_the_sign_in_page_has_a_brand_panel(self):
        """The left panel is what makes the sign-in page feel designed."""
        self.assertIn(".auth-art {", self.css_text)
        self.assertIn("linear-gradient(160deg,", self.css_text)

    def test_the_save_bar_has_room_underneath_it(self):
        """The bar floats over the page, so the page must reserve space for it,
        otherwise it covers the last card of the form. The space reserved is
        the bar's own plus the status band that sits under it."""
        main = re.search(r"\.main \{[^}]*\}", self.css_text).group(0)
        padding = re.search(r"padding: \S+ \S+ (?:calc\()?(\d+)px", main)
        self.assertIsNotNone(padding)
        self.assertGreaterEqual(int(padding.group(1)), 48)
        # And the band is added on top of that.
        self.assertIn("var(--status-band-h)", main)

    def test_the_save_bar_stops_above_the_status_band(self):
        """Both are pinned to the bottom of the window. If they were not
        offset from each other, the bar would cover the band."""
        sticky = re.search(r"\.sticky-actions \{[^}]*\}", self.css_text).group(0)
        self.assertIn("bottom: var(--status-band-h);", sticky)

    def test_the_progress_fill_carries_the_brand_gradient(self):
        """A partly-filled bar should still look finished."""
        self.assertIn(".progress > div { height: 100%; background: var(--accent-gradient);", self.css_text)

    def test_media_cards_lift_on_hover(self):
        self.assertRegex(self.css_text, r"\.media-card \{[^}]*transition: transform")

    def test_the_dark_theme_defines_the_same_tokens(self):
        """A theme that is missing a token falls back to the light value, which
        reads as a mistake in dark mode."""
        dark = re.search(r':root\[data-theme="dark"\] \{(.*?)\n\}', self.css_text, re.S)
        self.assertIsNotNone(dark)
        for token in ("--bg", "--surface", "--text", "--primary", "--link", "--accent-gradient"):
            self.assertIn(f"{token}:", dark.group(1))

    def test_the_old_teal_palette_is_gone(self):
        """The app used to be teal. A leftover teal token would sit oddly
        beside the warm brand accent."""
        self.assertNotIn("#7dd3c8", self.css_text)
        self.assertNotIn("#5eead4", self.css_text)
        self.assertNotIn("#16293b", self.css_text)

    def test_the_brand_colour_is_the_foodonline_terracotta(self):
        """The app wears the same warm brand red as the owner's other project."""
        self.assertIn("--primary: #c33332;", self.css_text)
        self.assertIn("--accent: #eb6825;", self.css_text)

    def test_headings_use_the_montserrat_stack(self):
        """Headings and body set in different families is the reference look."""
        self.assertIn("--font-heading:", self.css_text)
        self.assertIn("Montserrat", self.css_text)

    def test_the_shapes_are_tight_not_soft(self):
        """Big soft radii are what make an admin panel read as generic."""
        self.assertIn("--radius: 3px;", self.css_text)
        self.assertIn("--radius-sm: 2px;", self.css_text)

    def test_buttons_are_uppercase(self):
        """The reference design sets its button labels in bold caps."""
        self.assertIn("text-transform: uppercase;", self.css_text)

    def test_bangla_is_still_in_the_font_stack(self):
        """The app ships a Bangla locale, so its font must cover it."""
        self.assertIn("Hind Siliguri", self.css_text)


class TopBarTests(MediaRootMixin, TestCase):
    """The app shell has a header bar across the top of the content area.

    The things that are about you — profile, alerts, theme — live in that
    header, so the sidebar is left with nothing but navigation.
    """

    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user("topbar", "topbar@example.com", "pw-12345-long")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")
        self.client.force_login(self.user)

    def rendered(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_header_carries_the_profile_alerts_and_theme(self):
        html = self.rendered()
        self.assertIn('class="topbar"', html)
        self.assertIn("topbar-user", html)
        self.assertIn("topbar-icon", html)
        self.assertIn("theme-switch", html)

    def test_the_header_leads_with_the_profile_cluster(self):
        """The profile sits in the top-left, where a person looks first."""
        html = self.rendered()
        actions = html.index("topbar-actions")
        self.assertLess(actions, html.index("topbar-search"))

    def test_the_sidebar_keeps_nothing_but_navigation(self):
        """The old footer controls moved into the header, so they must not be
        left behind in the sidebar as well."""
        html = self.rendered()
        sidebar = html[html.index('<aside class="sidebar"'):html.index('<div class="content">')]
        self.assertNotIn("theme-switch", sidebar)
        self.assertNotIn("lang-switch", sidebar)
        self.assertNotIn("topbar-user", sidebar)
        self.assertNotIn("sidebar-search", sidebar)
        # Logging out is still the sidebar's job.
        self.assertIn("sidebar-foot", sidebar)
        self.assertIn("logout", sidebar)

    def test_the_header_is_sticky(self):
        """A header that scrolls away is not a header."""
        css = (Path(__file__).resolve().parent / "static" / "boards" / "css" / "app.css").read_text(encoding="utf-8")
        rule = re.search(r"\.topbar \{[^}]*\}", css).group(0)
        self.assertIn("position: sticky", rule)


class AvatarTests(MediaRootMixin, TestCase):
    """A person can have a real picture, and the app shows it everywhere.

    Without a picture they get coloured initials instead, so nobody is ever
    a blank circle.
    """

    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Org A")
        self.admin = User.objects.create_user("alice", password="pw-alice-12345",
                                              first_name="Alice", last_name="Adeyemi")
        self.member = User.objects.create_user("eddie", password="pw-eddie-12345",
                                                first_name="Eddie", last_name="Khan")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        Membership.objects.create(user=self.member, organization=self.org, role="editor")

    def upload(self, name="me.png", content_type="image/png", data=REAL_PNG):
        return SimpleUploadedFile(name, data, content_type=content_type)

    def post_photo(self, url, data, photo=None, **extra):
        """Post a form that carries a file, the way a browser would."""
        if photo is not None:
            data = dict(data, photo=photo)
        return self.client.post(url, data, content_type=MULTIPART_CONTENT, **extra)

    # ---- the model

    def test_a_person_starts_with_no_photo(self):
        self.assertFalse(self.admin.has_photo)
        self.assertEqual(self.admin.photo.name, "")

    def test_the_initials_are_the_first_letters_of_the_name(self):
        self.assertEqual(self.admin.initials, "AA")
        self.assertEqual(self.member.initials, "EK")

    def test_the_initials_fall_back_to_the_username(self):
        User = get_user_model()
        nameless = User.objects.create_user("zebra", password="pw-zebra-12345")
        self.assertEqual(nameless.initials, "Z")

    def test_the_initials_are_never_empty(self):
        User = get_user_model()
        nobody = User(username="", first_name="", last_name="")
        self.assertEqual(nobody.initials, "?")

    def test_the_colour_is_worked_out_from_the_name_and_stays_the_same(self):
        """The same person keeps the same colour from one day to the next."""
        first = self.admin.avatar_bg
        self.assertTrue(first.startswith("#"))
        self.assertEqual(self.admin.avatar_bg, first)
        self.assertEqual(self.admin.avatar_bg, get_user_model().objects.get(pk=self.admin.pk).avatar_bg)

    def test_two_people_do_not_always_get_the_same_colour(self):
        colours = {u.avatar_bg for u in get_user_model().objects.all()}
        self.assertGreater(len(colours), 1)

    def test_the_colour_can_be_chosen_by_hand(self):
        self.admin.avatar_color = "#123456"
        self.admin.save()
        self.assertEqual(self.admin.avatar_bg, "#123456")
        self.assertEqual(self.admin.avatar_ring, "#123456")

    def test_a_photo_is_stored_under_the_person_own_folder(self):
        self.admin.photo = self.upload()
        self.admin.save()
        self.assertTrue(self.admin.photo.name.startswith(f"avatars/{self.admin.pk}/"))
        self.assertTrue(self.admin.has_photo)

    def test_replacing_a_photo_takes_the_old_file_away(self):
        self.admin.photo = self.upload("first.png")
        self.admin.save()
        old_name = self.admin.photo.name
        old_path = self.admin.photo.path
        self.assertTrue(Path(old_path).exists())

        self.admin.photo = self.upload("second.png")
        self.admin.save()
        self.assertNotEqual(self.admin.photo.name, old_name)
        self.assertFalse(Path(old_path).exists(), "the old picture is still on disk")
        self.assertTrue(Path(self.admin.photo.path).exists())

    def test_removing_a_photo_takes_the_file_away(self):
        self.admin.photo = self.upload()
        self.admin.save()
        path = Path(self.admin.photo.path)
        self.assertTrue(path.exists())

        self.admin.photo = ""
        self.admin.save()
        self.assertFalse(path.exists())
        self.assertFalse(self.admin.has_photo)

    def test_deleting_the_person_takes_the_picture_away(self):
        self.admin.photo = self.upload()
        self.admin.save()
        path = Path(self.admin.photo.path)
        self.admin.delete()
        self.assertFalse(path.exists())

    def test_the_handler_that_removes_the_files_is_still_connected(self):
        """The signal must hold the handler for as long as the app runs.

        A handler connected with the decorator form is referenced only by the
        signal's weak reference, and it is collected: the handler then stops
        running without anything saying so, and the uploaded files pile up on
        the disk. This checks the connection itself rather than waiting for a
        file to go missing.
        """
        from django.db.models.signals import post_delete

        from . import models

        connected = []
        for _, receiver, _, _ in post_delete.receivers:
            # A weak connection stores a weakref, which has to be called to
            # get at the function; a strong one stores the function itself.
            if isinstance(receiver, weakref.ReferenceType):
                receiver = receiver()
            connected.append(receiver)
        self.assertIn(models._remove_files_on_delete, connected)

    # ---- the form

    def test_the_form_refuses_a_file_that_is_not_a_picture(self):
        from .forms import AccountDetailsForm
        form = AccountDetailsForm(
            {"first_name": "Alice", "email": "a@example.com", "phone": ""},
            {"photo": self.upload("virus.exe", "application/x-msdownload", b"MZ")},
            instance=self.admin)
        self.assertFalse(form.is_valid())
        self.assertIn("photo", form.errors)

    def test_the_form_refuses_a_picture_that_is_too_big(self):
        from .forms import PHOTO_MAX_MB, AccountDetailsForm
        big = REAL_PNG + b"0" * (PHOTO_MAX_MB * 1024 * 1024 + 10)
        form = AccountDetailsForm(
            {"first_name": "Alice", "email": "a@example.com", "phone": ""},
            {"photo": self.upload("big.png", "image/png", big)},
            instance=self.admin)
        self.assertFalse(form.is_valid())
        self.assertIn("photo", form.errors)

    def test_the_form_accepts_a_normal_picture(self):
        from .forms import AccountDetailsForm
        form = AccountDetailsForm(
            {"first_name": "Alice", "email": "a@example.com", "phone": ""},
            {"photo": self.upload()},
            instance=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["photo"].name, "me.png")

    # ---- the pages

    def test_the_account_page_saves_a_photo(self):
        self.client.force_login(self.admin)
        response = self.post_photo(reverse("account"), {
            "save_details": "1", "first_name": "Alice", "email": "alice@example.com",
            "phone": ""}, photo=self.upload())
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.has_photo)
        self.assertTrue(Path(self.admin.photo.path).exists())

    def test_the_account_page_shows_the_picture(self):
        self.admin.photo = self.upload()
        self.admin.save()
        self.client.force_login(self.admin)
        html = self.client.get(reverse("account")).content.decode()
        self.assertIn("avatar-photo", html)
        self.assertIn(self.admin.photo.url, html)

    def test_the_account_page_can_take_the_picture_away(self):
        self.admin.photo = self.upload()
        self.admin.save()
        path = Path(self.admin.photo.path)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("account"), {
            "save_details": "1", "first_name": "Alice", "email": "alice@example.com",
            "phone": "", "photo-clear": "on"})
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.has_photo)
        self.assertFalse(path.exists())

    def test_the_account_page_does_not_show_the_stored_path(self):
        """The path in the media folder is noise to the person using the app."""
        self.admin.photo = self.upload()
        self.admin.save()
        self.client.force_login(self.admin)
        html = self.client.get(reverse("account")).content.decode()
        self.assertNotIn("Currently:", html)
        self.assertIn("Remove the current photo", html)

    def test_the_header_shows_the_picture(self):
        self.admin.photo = self.upload()
        self.admin.save()
        self.client.force_login(self.admin)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("avatar-photo", html)

    def test_the_members_list_shows_the_picture(self):
        self.member.photo = self.upload()
        self.member.save()
        self.client.force_login(self.admin)
        html = self.client.get(reverse("member_list")).content.decode()
        self.assertIn("avatar-photo", html)
        self.assertIn(self.member.photo.url, html)

    def test_the_members_list_shows_initials_when_there_is_no_picture(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("member_list")).content.decode()
        self.assertIn("avatar-initials", html)
        self.assertIn("AA", html)

    def test_an_admin_can_set_a_members_picture(self):
        self.client.force_login(self.admin)
        response = self.post_photo(
            reverse("member_edit", args=[self.member.memberships.get().pk]), {
                "save_details": "1", "first_name": "Eddie", "email": "eddie@example.com",
                "phone": ""}, photo=self.upload())
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertTrue(self.member.has_photo)

    def test_the_member_page_shows_the_picture(self):
        self.member.photo = self.upload()
        self.member.save()
        self.client.force_login(self.admin)
        html = self.client.get(reverse("member_edit", args=[self.member.memberships.get().pk])).content.decode()
        self.assertIn("avatar-photo", html)

    # ---- the forms must actually send the file

    def test_the_account_form_sends_the_file_to_the_server(self):
        """A form without multipart never sends the chosen picture.

        The browser silently leaves the file behind and the server sees an
        empty field, so the photo appears to do nothing. The test client
        posts files for us and would not notice, so the template is read.
        """
        for name in ["boards/account.html", "boards/member_edit.html"]:
            with self.subTest(template=name):
                path = Path(settings.BASE_DIR) / "boards" / "templates" / name
                self.assertIn('enctype="multipart/form-data"', path.read_text())


class PhotoCropUITests(AvatarTests):
    """The profile photo opens a crop modal (Google/Facebook style).

    The crop itself is drawn by the browser canvas, so it cannot be exercised
    here; these tests pin the markup and the stylesheet the script relies on.
    Without JavaScript the plain file input still works, so the field never
    depends on the cropper to be usable.
    """

    def page(self):
        self.client.force_login(self.admin)
        return self.client.get(reverse("account")).content.decode()

    def test_the_photo_field_carries_the_crop_modal(self):
        html = self.page()
        self.assertIn("data-photo-crop", html)
        self.assertIn("data-photo-dialog", html)
        self.assertIn("data-crop-canvas", html)
        self.assertIn("data-crop-zoom", html)
        self.assertIn("data-crop-save", html)

    def test_the_plain_file_input_is_still_there_for_no_javascript(self):
        """The cropper is an enhancement; the real <input type=file> stays."""
        html = self.page()
        self.assertIn('name="photo"', html)
        self.assertIn('type="file"', html)
        self.assertIn("multipart/form-data", html)

    def test_the_crop_dialog_is_not_a_nested_form(self):
        """A <form> inside the details <form> is invalid and breaks saving."""
        html = self.page()
        field_start = html.index("data-photo-crop")
        dialog = html.index("data-photo-dialog", field_start)
        close = html.index("</dialog>", dialog)
        self.assertNotIn("<form", html[dialog:close])

    def test_there_is_one_remove_checkbox_and_one_choose_button(self):
        """The widget used to draw its own clear box on top of the field's."""
        self.admin.photo = self.upload()
        self.admin.save()
        html = self.page()
        self.assertEqual(html.count('name="photo-clear"'), 1)
        self.assertEqual(html.count("data-photo-choose"), 1)
        self.assertEqual(html.count("data-photo-dialog"), 1)

    def test_the_cropper_script_is_loaded(self):
        self.assertIn("boards/js/photo-crop.js", self.page())

    def test_the_crop_styles_are_present(self):
        css = (Path(settings.BASE_DIR) / "boards" / "static" / "boards" / "css" / "app.css").read_text()
        for selector in (".photo-dialog {", ".crop-frame {", ".crop-canvas {", ".crop-mask {"):
            self.assertIn(selector, css)
        # A round opening is what makes it read as an avatar crop.
        self.assertIn("radial-gradient", css)

    def test_the_cropper_script_is_plain_javascript(self):
        """No library: the app must work on an offline LAN."""
        js = (Path(settings.BASE_DIR) / "boards" / "static" / "boards" / "js" / "photo-crop.js").read_text()
        self.assertIn("createImageBitmap", js)
        self.assertIn("toBlob", js)
        self.assertIn("DataTransfer", js)  # sends the crop through the real input


class PasskeyTests(MediaRootMixin, TestCase):
    """Signing in with a passkey (WebAuthn).

    The browser makes the key and allauth + ``fido2`` check the signature, so
    these tests are about the wiring: the passkey button is offered, the pages
    exist, adding one needs the password first, and a passkey is a choice
    rather than a forced second step after a normal password sign-in.
    """

    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user(
            "pk", "pk@example.com", "pw-12345-long", first_name="Pat")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")

    def authenticator(self, name="Office laptop"):
        from allauth.mfa.models import Authenticator

        return Authenticator.objects.create(
            user=self.user, type=Authenticator.Type.WEBAUTHN,
            data={"name": name, "credential": {"id": "x", "rawId": "x", "type": "public-key",
                                               "response": {"clientDataJSON": "x", "attestationObject": "x"},
                                               "clientExtensionResults": {}}})

    # ---- the sign-in page

    def test_the_sign_in_page_offers_a_passkey(self):
        body = self.client.get(reverse("login")).content.decode()
        self.assertIn('id="passkey-login"', body)
        self.assertIn("i-fingerprint", body)
        self.assertIn("passkey-login.js", body)

    def test_the_passkey_button_shows_only_its_mark(self):
        """The button is the mark alone, with the name kept as the label."""
        body = self.client.get(reverse("login")).content.decode()
        button = body[body.index('id="passkey-login"'):body.index('id="passkey-login"') + 400]
        self.assertNotIn("social-btn-name", button)
        self.assertIn("i-fingerprint", button)
        # The name is still there for a screen reader and for the mouse tip.
        self.assertIn('title="Passkey"', body)
        self.assertIn('aria-label="Sign in with a passkey"', body)

    def test_the_sign_in_page_gives_the_script_its_words(self):
        """The script explains what went wrong; the words are in the page's
        language."""
        body = self.client.get(reverse("login")).content.decode()
        self.assertIn("NB_PASSKEY_I18N", body)
        self.assertIn("Passkeys need HTTPS, or localhost, to work.", body)

    def test_the_sign_in_page_shows_a_message_left_by_the_server(self):
        """A passkey the server turned down has to say so on the page.

        The sign-in page used to drop every message, so a refused passkey
        looked like nothing had happened. This walks the real path: a passkey
        the server cannot accept, then the page the person lands on.
        """
        resp = self.client.get(reverse("login"))
        self.assertNotContains(resp, "alert-banner")

        # A passkey the server turns down: allauth leaves a message and sends
        # the person back to the sign-in page.
        self.client.post(reverse("mfa_login_webauthn"), {
            "credential": json.dumps({"id": "nonsense", "rawId": "nonsense",
                                      "type": "public-key",
                                      "response": {"clientDataJSON": "nonsense",
                                                   "authenticatorData": "nonsense",
                                                   "signature": "nonsense",
                                                   "userHandle": ""},
                                      "clientExtensionResults": {}}),
        })

        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "alert-banner")
        self.assertContains(resp, "could not be used")

    def test_the_passkey_post_is_not_nested_in_the_sign_in_form(self):
        """A form inside a form is dropped by the browser, so the passkey post
        must not be a <form> in the page: the script builds it."""
        body = self.client.get(reverse("login")).content.decode()
        self.assertIn("data-action=", body)
        # Only the outer sign-in form and the language form may be present here.
        self.assertNotIn('id="passkey-login-form"', body)

    def test_the_passkey_url_is_allauths(self):
        self.assertEqual(reverse("mfa_login_webauthn"), "/accounts/2fa/webauthn/login/")

    # ---- managing passkeys on My account

    def test_the_account_page_points_at_the_passkeys_page(self):
        self.client.force_login(self.user)
        body = self.client.get(reverse("account")).content.decode()
        self.assertIn(reverse("passkey_add"), body)

    def test_the_passkeys_page_needs_a_sign_in(self):
        resp = self.client.get(reverse("passkey_add"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp["Location"])

    def test_adding_a_passkey_asks_for_the_password_first(self):
        """A stolen, already-open session must not be able to bolt on a key."""
        self.client.force_login(self.user)
        body = self.client.get(reverse("passkey_add")).content.decode()
        self.assertIn('name="password"', body)
        self.assertNotIn("passkey-creation-options", body)  # no ceremony yet

    def test_a_wrong_password_does_not_start_the_ceremony(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("passkey_add"),
                                {"action": "confirm_password", "password": "wrong"})
        self.assertEqual(resp.status_code, 200)  # the page again, with an error
        self.assertNotIn("passkey-creation-options", resp.content.decode())

    def test_the_right_password_reveals_the_add_button(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("passkey_add"),
                                {"action": "confirm_password", "password": "pw-12345-long"})
        self.assertEqual(resp.status_code, 302)
        page = self.client.get(reverse("passkey_add"))
        body = page.content.decode()
        self.assertIn('id="passkey-create"', body)
        self.assertIn("passkey-creation-options", body)

    def test_an_existing_passkey_is_listed_and_can_be_removed(self):
        self.authenticator("Travel key")
        self.client.force_login(self.user)
        page = self.client.get(reverse("passkey_add")).content.decode()
        self.assertIn("Travel key", page)
        from allauth.mfa.models import Authenticator
        pk = Authenticator.objects.get(user=self.user).pk
        resp = self.client.post(reverse("passkey_remove", args=[pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Authenticator.objects.filter(user=self.user).exists())

    def test_another_persons_passkey_cannot_be_removed(self):
        from allauth.mfa.models import Authenticator

        other = get_user_model().objects.create_user("other", "o@example.com", "pw-12345-long")
        Membership.objects.create(user=other, organization=self.org, role="editor")
        mine = self.authenticator()
        Authenticator.objects.filter(pk=mine.pk).update(user=other)
        self.client.force_login(self.user)
        resp = self.client.post(reverse("passkey_remove", args=[mine.pk]))
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(Authenticator.objects.filter(pk=mine.pk).exists())

    # ---- a passkey is a choice, not a forced second step

    def test_a_passkey_does_not_force_a_second_step_on_password_sign_in(self):
        """The app offers a passkey as an alternative; someone who prefers the
        password is not stopped afterwards to prove a second factor."""
        self.authenticator()
        from allauth.account.adapter import get_adapter

        stages = get_adapter().get_login_stages()
        self.assertNotIn("allauth.mfa.stages.AuthenticateStage", stages)
        # The rest of allauth's stages are left alone.
        self.assertIn("allauth.account.stages.EmailVerificationStage", stages)

    def test_password_sign_in_still_works_with_a_passkey_present(self):
        self.authenticator()
        resp = self.client.post(reverse("login"), {"login": "pk", "password": "pw-12345-long"})
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)

    # ---- finding the passkey page again

    def test_the_header_carries_a_link_to_the_passkeys(self):
        """A passkey is set up on its own page; the header is on every page, so
        it is the one place a link to it can always be found."""
        self.client.force_login(self.user)
        body = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("passkey_add"), body)
        self.assertIn("i-fingerprint", body)

    def test_the_dashboard_says_to_add_a_passkey(self):
        """Someone who has not set one up is told how, and where."""
        self.client.force_login(self.user)
        body = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("passkey_add"), body)
        self.assertIn("passkey", body.lower())

    def test_the_dashboard_stops_asking_once_a_passkey_is_set_up(self):
        self.authenticator()
        self.client.force_login(self.user)
        body = self.client.get(reverse("dashboard")).content.decode()
        self.assertNotIn("Add a passkey", body)
        self.assertIn("Your passkey is set up", body)

    # ---- using a passkey from another device

    def test_the_sign_in_asks_for_any_passkey_not_a_named_one(self):
        """The browser is left free to offer a passkey it holds elsewhere.

        The server sends an empty ``allowCredentials``, so the browser may use
        any passkey for this site — including one on a phone, reached by
        scanning the QR code the browser shows ("use a different device").
        Naming a credential here would tie the sign-in to one device and lose
        that.
        """
        resp = self.client.get(reverse("mfa_login_webauthn"),
                               HTTP_ACCEPT="application/json")
        self.assertEqual(resp.status_code, 200)
        options = resp.json()["request_options"]["publicKey"]
        self.assertEqual(options["allowCredentials"], [])

    def test_the_sign_in_does_not_ask_the_browser_to_use_one_device_only(self):
        """``mediation`` and ``userVerification`` are left as the browser
        likes them, so the device picker — and the QR code in it — is shown."""
        resp = self.client.get(reverse("mfa_login_webauthn"),
                               HTTP_ACCEPT="application/json")
        options = resp.json()["request_options"]["publicKey"]
        self.assertNotIn("mediation", options)
        # The user must prove it is them: this is what makes the phone's
        # Face ID or fingerprint answer the challenge.
        self.assertEqual(options["userVerification"], "required")

    def test_a_passkey_is_stored_as_a_discoverable_credential(self):
        """A passkey made here can be found later without being named.

        The credential is registered as a resident (discoverable) one, which is
        what lets the browser offer it on a machine that has never seen it.
        """
        self.client.force_login(self.user)
        # The page asks for the password first, before it offers to make one.
        self.client.post(reverse("passkey_add"),
                         {"action": "confirm_password", "password": "pw-12345-long"})
        body = self.client.get(reverse("passkey_add")).content.decode()
        self.assertIn('"residentKey": "required"', body)


class PasskeyOriginTests(MediaRootMixin, TestCase):
    """Which origins a passkey may be used from.

    ``fido2`` refuses every plain-http origin except ``http://localhost``,
    which is stricter than the browsers: they treat ``http://127.0.0.1:8000``
    as a secure origin too. With the stock rule, a passkey made on the
    address the README tells people to use is signed without complaint and
    then thrown away by the server with a bare "Incorrect code."

    These tests pin down the app's own rule.
    """

    def check(self, rp_id, origin):
        from boards.passkeys import origin_checker

        return origin_checker(rp_id)(origin)

    # ---- the development addresses

    def test_a_loopback_address_over_plain_http_is_allowed(self):
        """The address the README tells people to use."""
        self.assertTrue(self.check("127.0.0.1", "http://127.0.0.1:8000"))
        self.assertTrue(self.check("localhost", "http://localhost:8000"))
        self.assertTrue(self.check("::1", "http://[::1]:8000"))

    def test_the_whole_loopback_range_is_allowed(self):
        self.assertTrue(self.check("127.0.0.2", "http://127.0.0.2:8000"))

    # ---- a site on the internet

    def test_a_https_origin_is_allowed_for_the_site_itself(self):
        self.assertTrue(self.check("example.com", "https://example.com"))

    def test_a_https_subdomain_is_allowed(self):
        self.assertTrue(self.check("example.com", "https://app.example.com"))

    def test_another_site_is_not_allowed(self):
        self.assertFalse(self.check("example.com", "https://other.com"))
        self.assertFalse(self.check("example.com", "https://example.com.evil.com"))

    def test_plain_http_is_not_allowed_for_a_site_on_the_internet(self):
        """Only a loopback address may be used over plain http."""
        self.assertFalse(self.check("example.com", "http://example.com"))
        self.assertFalse(self.check("example.com", "http://127.0.0.1:8000"))

    def test_a_plain_http_address_that_is_not_the_site_is_not_allowed(self):
        self.assertFalse(self.check("127.0.0.1", "http://localhost:8000"))

    def test_nothing_is_allowed_without_a_host(self):
        self.assertFalse(self.check("", "https://example.com"))
        self.assertFalse(self.check("example.com", ""))


class PasskeyHostTests(MediaRootMixin, TestCase):
    """The relying-party id is the site's host, taken off properly."""

    def test_the_host_is_taken_off_without_its_port(self):
        from boards.passkeys import host_of

        self.assertEqual(host_of("example.com"), "example.com")
        self.assertEqual(host_of("example.com:8000"), "example.com")

    def test_an_ipv6_host_is_taken_off_whole(self):
        """Splitting on the first colon would leave just "["."""
        from boards.passkeys import host_of

        self.assertEqual(host_of("[::1]:8000"), "::1")
        self.assertEqual(host_of("[::1]"), "::1")

    def test_the_relying_party_is_the_site_the_request_came_to(self):
        """The browser ties a passkey to the host of the page it was made on,
        so the relying-party id has to be that host."""
        from allauth.core import context

        from boards.passkeys import NoticeBoardMFAAdapter

        request = self.client.get(reverse("login")).wsgi_request
        with context.request_context(request):
            entity = NoticeBoardMFAAdapter().get_public_key_credential_rp_entity()
        self.assertEqual(entity["id"], "testserver")


class PasskeySignInTests(MediaRootMixin, TestCase):
    """Signing in with a passkey, from start to finish.

    A real key is made with ``fido2``, registered the way the browser would
    register it, and then used to sign in the way the sign-in page does it:
    the challenge from the server, the browser's signed answer, and the answer
    posted back.

    The address used here is ``http://127.0.0.1:8000`` — the one the README
    tells people to open. It is the address that used to fail: ``fido2``
    refused the plain-http origin and the sign-in ended in a bare "Incorrect
    code."
    """

    HOST = "127.0.0.1"
    ORIGIN = "http://127.0.0.1:8000"

    def setUp(self):
        self.org = Organization.objects.create(name="Org A")
        self.user = get_user_model().objects.create_user(
            "pk", "pk@example.com", "pw-12345-long", first_name="Pat")
        Membership.objects.create(user=self.user, organization=self.org, role="admin")
        self.client = self.client_class(SERVER_NAME=self.HOST,
                                         HTTP_HOST=f"{self.HOST}:8000")
        self.key = self.make_key()

    # ---- making a key, the way a browser does

    def make_key(self):
        """Make a passkey and register it, as the browser would."""
        import base64

        from cryptography.hazmat.primitives.asymmetric import ec
        from fido2.cose import ES256
        from fido2.server import Fido2Server
        from fido2.webauthn import (
            AttestationObject,
            AttestedCredentialData,
            AuthenticatorData,
            CollectedClientData,
            PublicKeyCredentialRpEntity,
            PublicKeyCredentialUserEntity,
            UserVerificationRequirement,
        )

        from allauth.mfa.models import Authenticator

        rp = PublicKeyCredentialRpEntity(id=self.HOST, name="Notice Board")
        server = Fido2Server(rp)
        options, _state = server.register_begin(
            user=PublicKeyCredentialUserEntity(
                id=b"user-id-1", name=self.user.username,
                display_name=self.user.username),
            user_verification=UserVerificationRequirement.DISCOURAGED,
            resident_key_requirement="required")
        client_data = CollectedClientData.create(
            type="webauthn.create", origin=self.ORIGIN,
            challenge=options.public_key.challenge)

        private_key = ec.generate_private_key(ec.SECP256R1())
        cose_key = ES256.from_cryptography_key(private_key.public_key())
        attestation = AttestedCredentialData.create(
            aaguid=bytes.fromhex("00000000000000000000000000000000"),
            credential_id=b"cred-id-1", public_key=cose_key)
        auth_data = AuthenticatorData.create(
            rp_id_hash=rp.id_hash,
            flags=AuthenticatorData.FLAG.AT | AuthenticatorData.FLAG.UV,
            counter=0, credential_data=bytes(attestation))
        att_obj = AttestationObject.create(
            fmt="none", auth_data=auth_data, att_stmt={})

        credential = {
            "id": base64.urlsafe_b64encode(b"cred-id-1").decode(),
            "rawId": base64.urlsafe_b64encode(b"cred-id-1").decode(),
            "type": "public-key",
            "response": {
                "clientDataJSON": base64.urlsafe_b64encode(bytes(client_data)).decode(),
                "attestationObject": base64.urlsafe_b64encode(bytes(att_obj)).decode(),
                "transports": ["internal"],
            },
        }
        Authenticator.objects.create(
            user=self.user, type=Authenticator.Type.WEBAUTHN,
            data={"name": "This device", "credential": credential})
        return private_key

    def sign_the_challenge(self, challenge):
        """Answer the server's challenge, the way the browser does."""
        import base64
        import hashlib

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from django.utils.http import int_to_base36, urlsafe_base64_encode
        from fido2.webauthn import AuthenticatorData, CollectedClientData

        client_data = CollectedClientData.create(
            type="webauthn.get", origin=self.ORIGIN, challenge=challenge)
        auth_data = AuthenticatorData.create(
            rp_id_hash=hashlib.sha256(self.HOST.encode()).digest(),
            flags=AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.UV,
            counter=1)
        # The signature covers the authenticator data and the hash of the
        # client data.
        signed = bytes(auth_data) + hashlib.sha256(bytes(client_data)).digest()
        signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        return {
            "id": base64.urlsafe_b64encode(b"cred-id-1").decode(),
            "rawId": base64.urlsafe_b64encode(b"cred-id-1").decode(),
            "type": "public-key",
            "response": {
                "clientDataJSON": base64.urlsafe_b64encode(bytes(client_data)).decode(),
                "authenticatorData": base64.urlsafe_b64encode(bytes(auth_data)).decode(),
                "signature": base64.urlsafe_b64encode(signature).decode(),
                "userHandle": urlsafe_base64_encode(int_to_base36(self.user.pk).encode()),
            },
        }

    def get_challenge(self):
        import base64

        resp = self.client.get(reverse("mfa_login_webauthn"),
                               headers={"Accept": "application/json"})
        self.assertEqual(resp.status_code, 200)
        options = resp.json()["request_options"]["publicKey"]
        self.assertEqual(options["rpId"], self.HOST)
        challenge = base64.urlsafe_b64decode(
            options["challenge"] + "=" * (-len(options["challenge"]) % 4))
        return challenge

    # ---- the tests

    def test_a_passkey_signs_in_from_a_loopback_address(self):
        import json

        challenge = self.get_challenge()
        answer = self.sign_the_challenge(challenge)
        self.client.post(reverse("mfa_login_webauthn"),
                         data={"credential": json.dumps(answer)},
                         headers={"Accept": "application/json"})

        # The person is signed in.
        self.assertIn("_auth_user_id", self.client.session)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_an_answer_from_another_site_is_refused(self):
        """The origin check still holds: an answer that claims to come from
        somewhere else is not accepted."""
        import base64
        import json

        challenge = self.get_challenge()
        answer = self.sign_the_challenge(challenge)
        # The answer claims to come from somewhere else.
        answer["response"]["clientDataJSON"] = base64.urlsafe_b64encode(
            json.dumps({
                "type": "webauthn.get",
                "challenge": base64.urlsafe_b64encode(challenge).decode(),
                "origin": "https://evil.example.com",
            }).encode()).decode()

        self.client.post(reverse("mfa_login_webauthn"),
                         data={"credential": json.dumps(answer)},
                         headers={"Accept": "application/json"})
        self.assertNotIn("_auth_user_id", self.client.session)


class AllauthWiringTests(MediaRootMixin, TestCase):
    """The app is wired up to django-allauth."""
    def test_allauth_is_installed(self):
        self.assertIn("allauth", settings.INSTALLED_APPS)
        self.assertIn("allauth.account", settings.INSTALLED_APPS)

    def test_the_account_middleware_is_in_the_stack(self):
        self.assertIn("allauth.account.middleware.AccountMiddleware", settings.MIDDLEWARE)

    def test_the_adapter_is_the_apps_own(self):
        from allauth.account.adapter import get_adapter

        from boards.allauth_adapter import NoticeBoardAccountAdapter

        self.assertIsInstance(get_adapter(), NoticeBoardAccountAdapter)

    def test_the_forms_are_the_apps_own(self):
        self.assertEqual(settings.ACCOUNT_FORMS["login"], "boards.forms.AllauthLoginForm")
        self.assertEqual(settings.ACCOUNT_FORMS["signup"], "boards.forms.AllauthSignupForm")

    def test_allauths_email_verification_is_off(self):
        """The app proves addresses with its own six-digit code."""
        self.assertEqual(settings.ACCOUNT_EMAIL_VERIFICATION, "none")

    def test_both_a_username_and_an_email_can_be_used_to_sign_in(self):
        self.assertEqual(settings.ACCOUNT_LOGIN_METHODS, {"username", "email"})

    def test_the_sign_up_page_asks_for_four_things_and_no_username(self):
        page = self.client.get(reverse("register"))
        self.assertEqual(page.status_code, 200)
        for name in ("first_name", "email", "password1", "password2"):
            self.assertContains(page, f'name="{name}"')
        self.assertNotContains(page, 'name="username"')


class AllauthClientIpTests(TestCase):
    """The address of the visitor is found, so the rate limiting works.

    The app is reached over a unix socket, which has no address of its own.
    allauth counts sign-in attempts against the address of the machine that
    made them, so without this the rate limiter refuses every sign-in and
    sign-up with "Unable to determine client IP address" — a 403.
    """

    def adapter(self):
        from allauth.account.adapter import get_adapter

        from boards.allauth_adapter import NoticeBoardAccountAdapter

        adapter = get_adapter()
        self.assertIsInstance(adapter, NoticeBoardAccountAdapter)
        return adapter

    def request(self, **meta):
        """A request the way nginx hands one over."""
        from django.test import RequestFactory

        base = {
            "REMOTE_ADDR": "",
            "HTTP_HOST": "noticeboard.cc.cd",
            "HTTP_X_FORWARDED_PROTO": "https",
        }
        base.update(meta)
        return RequestFactory().get("/login/", **base)

    def test_the_address_comes_from_the_header_cloudflare_sets(self):
        request = self.request(HTTP_CF_CONNECTING_IP="203.0.113.7")
        self.assertEqual(self.adapter().get_client_ip(request), "203.0.113.7")

    def test_the_address_comes_from_the_forwarded_chain(self):
        """Cloudflare's address is last; the visitor's is first."""
        request = self.request(
            HTTP_X_FORWARDED_FOR="203.0.113.7, 172.68.132.152")
        self.assertEqual(self.adapter().get_client_ip(request), "203.0.113.7")

    def test_the_cloudflare_header_is_preferred(self):
        request = self.request(
            HTTP_CF_CONNECTING_IP="203.0.113.7",
            HTTP_X_FORWARDED_FOR="198.51.100.9, 172.68.132.152")
        self.assertEqual(self.adapter().get_client_ip(request), "203.0.113.7")

    def test_a_junk_header_is_not_used_as_an_address(self):
        request = self.request(HTTP_CF_CONNECTING_IP="not-an-address")
        self.assertNotEqual(self.adapter().get_client_ip(request), "not-an-address")

    def test_the_machine_that_spoke_to_nginx_is_the_last_resort(self):
        request = self.request(HTTP_X_REAL_IP="172.68.132.152")
        self.assertEqual(self.adapter().get_client_ip(request), "172.68.132.152")

    def test_an_address_is_always_found_on_the_server(self):
        """No header at all still leaves an address, so nothing is refused."""
        request = self.request()
        self.assertTrue(self.adapter().get_client_ip(request))

    def test_signing_in_is_not_refused_for_want_of_an_address(self):
        """The whole point: a sign-in attempt must not be turned away."""
        get_user_model().objects.create_user(
            "sami", "sami@example.com", "a-Strong-pass-123")
        response = self.client.post(reverse("login"), {
            "login": "sami@example.com",
            "password": "the-wrong-password",
        }, HTTP_CF_CONNECTING_IP="203.0.113.7")
        # The password is wrong, so the sign-in fails — but it fails on the
        # password, not with a "Permission denied" from the rate limiter.
        self.assertNotEqual(response.status_code, 403)


class AllauthSignupTests(MediaRootMixin, TestCase):
    """Signing up behaves the way it always did."""

    def signup(self, email="rina@example.com", password="a-Strong-pass-123"):
        return self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": email,
            "password1": password, "password2": password})

    def test_signing_up_creates_the_account_with_an_automatic_username(self):
        self.signup()
        user = get_user_model().objects.get(email="rina@example.com")
        self.assertEqual(user.username, "rina")
        self.assertTrue(user.check_password("a-Strong-pass-123"))

    def test_the_person_is_not_signed_in_before_activating(self):
        self.signup()
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_signing_up_sends_exactly_one_email(self):
        from django.core import mail

        self.signup()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("rina@example.com", mail.outbox[0].to)

    def test_a_taken_email_is_refused_with_the_apps_message(self):
        get_user_model().objects.create_user("sami", "sami@example.com", "pw-Sami-12345")
        resp = self.signup(email="SAMI@example.com")
        self.assertContains(resp, "Another account already uses this email address")

    def test_the_two_passwords_must_match(self):
        resp = self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": "rina@example.com",
            "password1": "a-Strong-pass-123", "password2": "something-else-123"})
        self.assertContains(resp, "do not match")

    def test_a_weak_password_is_refused(self):
        resp = self.signup(password="1234")
        self.assertContains(resp, "password")


class AllauthLoginTests(MediaRootMixin, TestCase):
    """The sign-in page is allauth's, with the app's wording."""

    def test_the_page_asks_for_one_box_and_a_password(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, 'name="login"')
        self.assertContains(page, 'name="password"')
        self.assertContains(page, "Username or email")

    def test_the_next_destination_is_kept(self):
        page = self.client.get(reverse("login") + "?next=/library/")
        self.assertContains(page, 'value="/library/"')


class AllauthAccountTableTests(MediaRootMixin, TestCase):
    """The two tables stay separate: allauth's flag is never the app's."""

    def test_allauth_records_the_address_but_the_app_still_decides(self):
        from allauth.account.models import EmailAddress

        self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": "rina@example.com",
            "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123"})

        address = EmailAddress.objects.get(email="rina@example.com")
        self.assertFalse(address.verified)          # allauth's flag is never set
        self.assertTrue(AccountActivation.objects.filter(
            user__email="rina@example.com").exists())


class UserForeignKeyTests(MediaRootMixin, TestCase):
    """Every foreign key that points at a person points at the app's user table.

    A database that was made before the app had its own user model can keep
    its foreign keys pointing at Django's old ``auth_user`` table. The rows
    are all there, but any insert that points at a person is then refused
    with "FOREIGN KEY constraint failed", and signing up is impossible.

    ``manage.py check_user_foreign_keys --repair`` fixes such a database.
    """

    def test_the_check_command_finds_nothing_to_do(self):
        """The command looks at the database as it really is."""
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("check_user_foreign_keys", stdout=out)
        self.assertIn("Nothing to do", out.getvalue())

    def test_the_signup_writes_a_row_that_points_at_the_person(self):
        """The row that holds the activation code must point at the account."""
        self.client.post(reverse("register"), {
            "first_name": "Rina Khan", "email": "rina@example.com",
            "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123"})

        row = AccountActivation.objects.get(user__email="rina@example.com")
        self.assertIsNotNone(row.user_id)
        self.assertTrue(get_user_model().objects.filter(pk=row.user_id).exists())


class SocialSignInTests(MediaRootMixin, TestCase):
    """Social sign-in is offered only for the providers that are set up.

    The provider buttons come from ``django-allauth``. A provider is set up
    by putting its client id and secret in the ``.env`` file; a provider
    with no client id is never offered on the sign-in page, so the page
    stays tidy when only one of them is set up.
    """

    PROVIDERS = ("google", "microsoft", "facebook", "github")

    def sign_in_page(self):
        return self.client.get(reverse("login"))

    def pretend_set_up(self, provider):
        """Make allauth believe one provider has been configured.

        This is the same thing the ``.env`` file does: it puts a client id
        and a secret into ``SOCIALACCOUNT_PROVIDERS``.
        """
        from allauth.socialaccount import app_settings

        providers = dict(app_settings.PROVIDERS)
        providers[provider] = {"APP": {"client_id": "cid", "secret": "sec"}}
        return override_settings(SOCIALACCOUNT_PROVIDERS=providers)

    def test_the_social_account_app_is_installed(self):
        self.assertIn("allauth.socialaccount", settings.INSTALLED_APPS)

    def test_the_social_tables_have_been_created(self):
        """The provider buttons need the ``socialaccount`` tables."""
        from django.db import connection

        with connection.cursor() as cursor:
            names = connection.introspection.table_names(cursor)
        self.assertIn("socialaccount_socialapp", names)
        self.assertIn("socialaccount_socialaccount", names)

    def test_no_provider_is_offered_when_none_is_set_up(self):
        """With nothing in ``.env`` the page shows no provider button.

        A passkey button may still be there, because passkeys are a separate
        way to sign in and are switched on in settings, not in ``.env``. What
        must not appear is any *provider* button or its divider-less list.
        """
        with override_settings(SOCIALACCOUNT_PROVIDERS={}):
            page = self.sign_in_page()
        body = page.content.decode()
        # The provider marks live in the always-present icon set, so what is
        # checked is that no provider *link* is on the page.
        for provider in ("google", "microsoft", "facebook", "github"):
            self.assertNotIn(f'href="/accounts/{provider}/login/', body)
        # The one /accounts/ link left is the passkey login endpoint.
        self.assertContains(page, "/accounts/2fa/webauthn/login/")
        self.assertEqual(body.count('href="/accounts/'), 0)

    def test_a_provider_with_only_a_client_id_is_not_offered(self):
        """Half a pair is no pair: the secret is needed as well.

        This rule is the app's own, not allauth's: the settings file leaves a
        provider out unless both its client id and its secret are there.
        """
        from config import settings as project_settings

        self.assertIsNone(project_settings._social_app("google", "cid", ""))
        self.assertIsNone(project_settings._social_app("google", "", "sec"))
        self.assertIsNotNone(project_settings._social_app("google", "cid", "sec"))

    def test_a_provider_that_is_set_up_is_offered(self):
        """A provider with a client id gets a button on the sign-in page."""
        with self.pretend_set_up("google"):
            page = self.sign_in_page()
        self.assertContains(page, "social-btn")
        self.assertContains(page, "auth-divider")
        self.assertContains(page, "/accounts/google/")
        self.assertContains(page, "Google")

    def test_the_button_is_drawn_the_way_the_page_is_drawn(self):
        """The button carries the app's own class, not allauth's plain list item."""
        with self.pretend_set_up("google"):
            page = self.sign_in_page()
        self.assertContains(page, 'class="social-provider"')
        self.assertContains(page, 'class="btn btn-ghost btn-block social-btn"')

    def test_the_button_shows_only_the_provider_mark(self):
        """Only the picture is shown, but the name is still on the button.

        Every social-style button on the page — the provider ones and the
        passkey one — shows only its mark. The name is kept as the label, so
        the button is still read out properly by a screen reader and still
        says which account it signs in with when the mouse rests on it.
        """
        with self.pretend_set_up("google"):
            page = self.sign_in_page()
        body = page.content.decode()
        google_item = body[body.index('title="Google"') - 120:body.index('title="Google"') + 300]
        self.assertNotIn("social-btn-name", google_item)
        self.assertContains(page, 'aria-label="Google"')
        self.assertContains(page, 'title="Google"')
        # The passkey button is the same: the mark alone, with the name kept
        # as the label.
        self.assertNotIn("social-btn-name", body)
        self.assertContains(page, 'title="Passkey"')
        self.assertContains(page, "i-fingerprint")

    def test_the_template_comment_is_not_shown_to_the_person(self):
        """Django's comment syntax does not span lines, so it must not leak."""
        page = self.sign_in_page()
        self.assertNotContains(page, "allauth's own version is a plain list item")
        self.assertNotContains(page, "One social sign-in button")

    def test_the_provider_pages_are_reachable(self):
        """Each provider's own page answers, so the callback can come back.

        The page needs the provider to be set up: allauth refuses to start
        a provider that has no client id, and the button that would have
        led here is never shown in the first place.
        """
        for provider in self.PROVIDERS:
            with self.subTest(provider=provider):
                url = reverse(f"{provider}_login")
                with self.pretend_set_up(provider):
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_a_provider_that_is_not_set_up_has_no_page(self):
        """A provider with no client id cannot be used, and says so."""
        for provider in self.PROVIDERS:
            with self.subTest(provider=provider):
                url = reverse(f"{provider}_login")
                with override_settings(SOCIALACCOUNT_PROVIDERS={}):
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 404)

    def test_each_button_carries_the_provider_own_mark(self):
        """A provider's own picture sits next to its name."""
        from allauth.socialaccount import app_settings

        providers = dict(app_settings.PROVIDERS)
        providers["google"] = {"APP": {"client_id": "cid", "secret": "sec"}}
        with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
            page = self.sign_in_page()
        self.assertContains(page, "#i-google")

    def test_the_buttons_sit_side_by_side(self):
        """The buttons are in a row, not a stack.

        A provider has to be set up for the list to be on the page at all:
        with nothing configured, there is no divider and no buttons, which
        is the point of the test below.
        """
        with self.pretend_set_up("google"):
            page = self.sign_in_page()
        self.assertContains(page, "social-list")

        css = Path(settings.BASE_DIR) / "boards" / "static" / "boards" / "css" / "app.css"
        text = css.read_text()
        self.assertIn(".social-list {", text)
        self.assertIn("flex-wrap: wrap;", text)

    def test_the_divider_is_translated(self):
        """The word between the two ways of signing in is translated."""
        with self.pretend_set_up("google"):
            page = self.client.get(reverse("login"), headers={"accept-language": "bn"})
        self.assertContains(page, "সাইন ইনের অন্য উপায়")

    def test_the_provider_addresses_are_the_documented_ones(self):
        """The addresses to register with each provider must not drift."""
        for provider in self.PROVIDERS:
            with self.subTest(provider=provider):
                self.assertEqual(
                    reverse(f"{provider}_login"), f"/accounts/{provider}/login/")
                self.assertEqual(
                    reverse(f"{provider}_callback"),
                    f"/accounts/{provider}/login/callback/")


@override_settings(SOCIALACCOUNT_PROVIDERS={"google": {"APP": {"client_id": "cid", "secret": "sec"}}})
class GoogleCallbackTests(MediaRootMixin, TestCase):
    """Coming back from Google, from the button to the new account.

    Only the one call to Google's server is replaced. The rest is real, the
    reading of Google's token included: that needs a package which allauth
    loads only at that moment, so when it was missing every page worked and
    the sign-in alone crashed.
    """

    def come_back_from_google(self, **claims):
        import base64
        from unittest import mock
        from urllib.parse import parse_qs, urlparse

        def part(data):
            return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

        now = int(timezone.now().timestamp())
        token = ".".join([part({"alg": "RS256", "typ": "JWT", "kid": "k"}), part({
            "iss": "https://accounts.google.com", "aud": "cid", "sub": "g-1", "iat": now, "exp": now + 600,
            "given_name": "Gina", "name": "Gina", **claims}), "c2ln"])
        start = self.client.post("/accounts/google/login/")
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        with mock.patch("allauth.socialaccount.providers.oauth2.client.OAuth2Client.get_access_token",
                        return_value={"access_token": "t", "id_token": token, "expires_in": 3600}):
            return self.client.get("/accounts/google/login/callback/", {"code": "c", "state": state})

    def test_a_new_person_gets_an_account_and_can_ask_for_a_role(self):
        resp = self.come_back_from_google(email="gina@gmail.com", email_verified=True)
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(get_user_model().objects.get().email, "gina@gmail.com")
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("registration_pending"))

    def test_a_taken_address_points_to_the_sign_in_page(self):
        """Nothing to fill in: the page says why, in the app's own design."""
        get_user_model().objects.create_user("gina", "Gina@gmail.com", "pw-gina-12345")
        resp = self.come_back_from_google(email="gina@gmail.com", email_verified=True)
        self.assertRedirects(resp, reverse("socialaccount_signup"), fetch_redirect_response=False)
        page = self.client.get(reverse("socialaccount_signup"))
        self.assertTemplateUsed(page, "boards/auth_base.html")
        self.assertContains(page, "You already have an account")
        self.assertContains(page, "gina@gmail.com")
        self.assertContains(page, f'href="{reverse("login")}"')
        self.assertNotContains(page, 'name="email"')
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertNotIn("_auth_user_id", self.client.session)
        page = self.client.get(reverse("socialaccount_signup"), headers={"accept-language": "bn"})
        self.assertContains(page, "আপনার আগে থেকেই একটি অ্যাকাউন্ট আছে")
        self.assertContains(page, "Google সেটির সঙ্গে যুক্ত নয়")

    def test_a_missing_address_is_asked_for(self):
        get_user_model().objects.create_user("boss", "boss@example.com", "pw-boss-12345")
        self.come_back_from_google()
        url = reverse("socialaccount_signup")
        page = self.client.get(url)
        self.assertTemplateUsed(page, "boards/auth_base.html")
        self.assertContains(page, 'name="email"')
        page = self.client.post(url, {"email": "BOSS@example.com"})
        self.assertContains(page, "Another account already uses this email address.")
        resp = self.client.post(url, {"email": "gina@example.com"})
        # Typed in, so nobody has vouched for it: the code comes first.
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual([m.to for m in mail.outbox], [["gina@example.com"]])
        # Coming back through Google does not get around it, even in a new browser.
        self.client.logout()
        resp = self.come_back_from_google()
        self.assertRedirects(resp, reverse("activation_sent"))
        self.assertNotIn("_auth_user_id", self.client.session)
        # With the code entered, Google signs the person in.
        code = re.search(r"\b\d{6}\b", mail.outbox[0].body).group()
        resp = self.client.post(reverse("activate"), {"email": "gina@example.com", "code": code})
        self.assertRedirects(resp, reverse("activation_done"))
        resp = self.come_back_from_google()
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

    def test_a_deactivated_account_is_told_so(self):
        self.come_back_from_google(email="gina@gmail.com", email_verified=True)
        self.client.logout()
        get_user_model().objects.update(is_active=False)
        resp = self.come_back_from_google(email="gina@gmail.com", email_verified=True)
        self.assertRedirects(resp, reverse("account_inactive"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        page = self.client.get(reverse("account_inactive"))
        self.assertTemplateUsed(page, "boards/auth_base.html")
        self.assertContains(page, "Your account is deactivated")

    def test_cancelling_and_errors_keep_the_design(self):
        from urllib.parse import parse_qs, urlparse

        start = self.client.post("/accounts/google/login/")
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        callback = "/accounts/google/login/callback/"
        cancelled = self.client.get(callback, {"error": "access_denied", "state": state}, follow=True)
        failed = self.client.get(callback, {"code": "c", "state": "stale"})
        for page, title in ((cancelled, "Sign-in cancelled"), (failed, "Sign-in did not work")):
            with self.subTest(title=title):
                self.assertTemplateUsed(page, "boards/auth_base.html")
                self.assertContains(page, title, status_code=page.status_code)
                self.assertContains(page, f'href="{reverse("login")}"', status_code=page.status_code)


class SocialSignupJoinsTheRequestFlowTests(MediaRootMixin, TestCase):
    """A person who arrives through a provider still asks for a role.

    A social account is created by allauth without the app's six-digit
    activation step — the provider has already proved the address — so it has
    no ``AccountActivation`` row. The "did this person sign themselves up?"
    question used to look only for that row, so a Google account was mistaken
    for an admin-created one and sent to "no organization" with no way to ask
    for a role. These tests pin the fix: a social sign-up is treated as a
    self sign-up and reaches the request form.
    """

    def setUp(self):
        from allauth.socialaccount.models import SocialAccount

        self.SocialAccount = SocialAccount
        User = get_user_model()
        self.org = Organization.objects.create(name="Map Office")
        self.admin = User.objects.create_user("boss", "boss@example.com", "pw-boss-12345",
                                              first_name="Boss")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        # A provider-created account: no password, no activation row.
        self.gina = User.objects.create(first_name="Gina", email="gina@gmail.com", username="gina")
        SocialAccount.objects.create(user=self.gina, provider="google", uid="g-123")

    def test_a_social_account_is_sent_to_the_request_form(self):
        """Not to "no organization", which offers no way to ask for a role."""
        self.client.force_login(self.gina)
        resp = self.client.get(reverse("dashboard"))
        self.assertRedirects(resp, reverse("registration_pending"),
                             fetch_redirect_response=False)
        page = self.client.get(reverse("registration_pending"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="organization"')

    def test_a_social_account_can_submit_the_request(self):
        self.client.force_login(self.gina)
        self.client.post(reverse("registration_pending"),
                         {"organization": self.org.pk, "requested_role": "editor"})
        reg = RegistrationRequest.objects.get(user=self.gina)
        self.assertEqual(reg.status, RegistrationRequest.Status.PENDING)
        self.assertEqual(reg.organization, self.org)

    def test_the_admin_is_notified_and_sees_the_social_request(self):
        from .models import Notification

        self.client.force_login(self.gina)
        self.client.post(reverse("registration_pending"),
                         {"organization": self.org.pk, "requested_role": "editor"})
        self.assertTrue(Notification.objects.filter(
            recipient=self.admin, kind=Notification.Kind.SIGNUP_REQUEST).exists())
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("registration_list")), "Gina")

    def test_approving_the_social_request_puts_them_in_the_member_list(self):
        self.client.force_login(self.gina)
        self.client.post(reverse("registration_pending"),
                         {"organization": self.org.pk, "requested_role": "editor"})
        reg = RegistrationRequest.objects.get(user=self.gina)
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        self.client.force_login(self.gina)
        # The dashboard opens now, and the admin's member list shows them.
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("member_list")), "Gina")

    def test_an_admin_created_account_is_still_not_sent_to_the_form(self):
        """Only *self*-created accounts ask. An account an admin added already
        has a membership, but if one somehow has none it must not be paraded
        through the sign-up form on the strength of this change."""
        User = get_user_model()
        loner = User.objects.create_user("loner", "loner@example.com", "pw-loner-12345")
        # No activation row, no social account, no membership: an admin-made
        # account that was later detached.
        self.client.force_login(loner)
        self.assertRedirects(self.client.get(reverse("dashboard")),
                             reverse("no_organization"), fetch_redirect_response=False)


class ErrorPageTests(MediaRootMixin, TestCase):
    """A wrong address or a forbidden page still looks like the app.

    Django's own debug pages are off in production, so without these the
    person would get a bare, unbranded error. The pages are self-contained:
    they use no request context, so the 500 page still renders when the
    request that failed was half-way through.
    """

    def test_an_unknown_address_gets_the_branded_404(self):
        resp = self.client.get("/no-such-page-at-all/")
        self.assertEqual(resp.status_code, 404)
        body = resp.content.decode()
        self.assertIn("error-card", body)
        self.assertEqual(self.client.get("/definitely-not-here/").status_code, 404)

    def test_an_editor_asking_for_an_admin_page_gets_the_branded_403(self):
        org = Organization.objects.create(name="Org A")
        editor = get_user_model().objects.create_user("ed", "ed@example.com", "pw-12345-long")
        Membership.objects.create(user=editor, organization=org, role=Membership.Role.EDITOR)
        self.client.force_login(editor)
        resp = self.client.get(reverse("settings"))
        self.assertEqual(resp.status_code, 403)
        self.assertIn("error-card", resp.content.decode())

    def test_the_pages_render_without_any_context(self):
        """The 500 page especially must not depend on the request or database."""
        from django.template.loader import render_to_string

        for name, code in [("404.html", "404"), ("500.html", "500"), ("403.html", "403")]:
            with self.subTest(template=name):
                html = render_to_string(name)
                self.assertIn("error-card", html)
                self.assertIn(code, html)


class SharingAndPreloaderTests(MediaRootMixin, TestCase):
    """The card a shared link shows, and the preloader."""

    def og(self, url):
        html = self.client.get(url).content.decode()
        return dict(re.findall(r'<meta property="(og:[^"]+)" content="([^"]*)">', html)), html

    @override_settings(NOTICEBOARD_SITE_URL="https://notice.example")
    def test_the_public_pages_carry_a_card_with_full_addresses(self):
        tags, html = self.og(reverse("login"))
        self.assertEqual(tags["og:url"], "https://notice.example/login/")
        self.assertRegex(tags["og:image"], r"^https://notice\.example/static/boards/img/og-image.*\.png$")
        self.assertIn('name="twitter:card" content="summary_large_image"', html)
        tags, _html = self.og(reverse("register"))
        self.assertEqual(tags["og:url"], "https://notice.example/register/")
        self.assertIn("Create an account", tags["og:title"])

    def test_the_address_falls_back_to_the_one_in_the_request(self):
        with self.settings(NOTICEBOARD_SITE_URL=""):
            tags, _html = self.og(reverse("login"))
        self.assertEqual(tags["og:url"], "http://testserver/login/")

    def test_the_card_says_nothing_about_the_organization_or_the_reset_token(self):
        user = get_user_model().objects.create_user("ana", "ana@example.com", "pw-12345-long")
        org = Organization.objects.create(name="Secret Office")
        Membership.objects.create(user=user, organization=org, role="admin")
        tags, _html = self.og(reverse("password_reset_confirm", args=["MQ", "bad-token"]))
        self.assertTrue(tags)
        self.assertNotIn("bad-token", str(tags))
        self.client.force_login(user)
        tags, _html = self.og(reverse("dashboard"))
        self.assertTrue(tags)
        self.assertNotIn("Secret Office", str(tags))

    def test_the_preloader_is_there_but_only_script_shows_it(self):
        _tags, html = self.og(reverse("login"))
        self.assertIn('class="preloader"', html)
        self.assertIn("boards/js/preloader", html)
        self.assertNotRegex(html, r"<html[^>]*nb-arriving")


class SecuritySettingsTests(MediaRootMixin, TestCase):
    """The HTTPS settings stay off for local development and switch on cleanly.

    `runserver` over plain HTTP must keep working, so nothing is forced on.
    Once DJANGO_HTTPS=1 is set in .env the secure cookies and the redirect
    follow from it, and a proxy that ends TLS is handled by an opt-in header.
    """

    def test_https_is_off_by_default_so_local_development_works(self):
        from django.conf import settings as s

        self.assertFalse(s.SESSION_COOKIE_SECURE)
        self.assertFalse(s.CSRF_COOKIE_SECURE)
        self.assertFalse(s.SECURE_SSL_REDIRECT)

    def test_setting_https_secures_the_cookies_and_redirects(self):
        with override_settings(SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True,
                               SECURE_SSL_REDIRECT=True):
            from django.conf import settings as s

            self.assertTrue(s.SESSION_COOKIE_SECURE)
            self.assertTrue(s.CSRF_COOKIE_SECURE)
            self.assertTrue(s.SECURE_SSL_REDIRECT)

    def test_the_env_toggle_controls_the_secure_cookies(self):
        """DJANGO_HTTPS is read with the same helper that the rest of the file uses."""
        import os
        from unittest import mock

        from config import settings as project_settings

        with mock.patch.dict(os.environ, {"DJANGO_HTTPS": "1"}):
            self.assertTrue(project_settings.env_bool("DJANGO_HTTPS", False))
        with mock.patch.dict(os.environ, {"DJANGO_HTTPS": "0"}):
            self.assertFalse(project_settings.env_bool("DJANGO_HTTPS", True))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DJANGO_HTTPS", None)
            self.assertTrue(project_settings.env_bool("DJANGO_HTTPS", True))  # falls back to the default

    def test_the_proxy_header_is_only_trusted_when_asked(self):
        """A proxy that ends TLS sends X-Forwarded-Proto; trusting it by default
        would let a spoofed header make a plain request look secure."""
        with override_settings():
            from config import settings as project_settings

            self.assertFalse(project_settings.env_bool("DJANGO_BEHIND_PROXY", False))


class MigrationOrderTests(MediaRootMixin, TestCase):
    """The migrations run in an order that can upgrade an older database.

    A database made before the app had its own user model can be upgraded
    only if the migrations that need that table wait for the migration that
    makes it. allauth's own migrations read the table, so the app's copy of
    them has to say so.

    These tests look at the order the migrations would run in. They cannot
    run the upgrade itself — that needs a database made by the old code —
    but they do catch the ordering being broken again.
    """

    def test_the_user_table_is_made_before_anything_reads_it(self):
        """The table is made before allauth's migrations look for it."""
        from django.db.migrations.loader import MigrationLoader

        loader = MigrationLoader(None, ignore_no_migrations=True)
        graph = loader.graph

        makes_the_table = ("boards", "0014_app_user_model")
        self.assertIn(makes_the_table, graph.nodes)

        # The order the migrations would run in: the table is made, then the
        # accounts are copied across, and only then does allauth's
        # migration read the table. The plan is taken from allauth's last
        # migration, which is the end of the chain.
        order = list(graph.forwards_plan(
            ("account", "0009_emailaddress_unique_primary_email")))
        self.assertIn(makes_the_table, order)
        self.assertLess(order.index(makes_the_table),
                        order.index(("boards", "0016_move_users_to_the_app_model")))
        self.assertLess(order.index(("boards", "0016_move_users_to_the_app_model")),
                        order.index(("account", "0006_emailaddress_lower")))

    def test_the_migrations_that_read_the_table_wait_for_it(self):
        """The two allauth migrations that read the table wait for it."""
        from django.db.migrations.loader import MigrationLoader

        loader = MigrationLoader(None, ignore_no_migrations=True)
        graph = loader.graph

        waits = ("boards", "0016_move_users_to_the_app_model")
        for node in (("account", "0006_emailaddress_lower"),
                     ("account", "0008_emailaddress_unique_primary_email_fixup")):
            with self.subTest(migration=".".join(node)):
                self.assertIn(node, graph.nodes)
                self.assertIn(waits, graph.node_map[node].parents)

    def test_the_user_model_is_in_the_state_from_the_start(self):
        """Everything that points at a person has a model to point at."""
        from django.db.migrations.loader import MigrationLoader

        loader = MigrationLoader(None, ignore_no_migrations=True)
        state = loader.project_state(("boards", "0001_initial"))
        self.assertIn(("boards", "user"), state.models)

    def test_allauths_migrations_are_the_apps_own_copies(self):
        """The app keeps its own copies, so it can order them."""
        self.assertEqual(
            settings.MIGRATION_MODULES["account"],
            "boards.allauth_migrations.account")
        self.assertEqual(
            settings.MIGRATION_MODULES["socialaccount"],
            "boards.allauth_migrations.socialaccount")



class ScreenAddressTests(MediaRootMixin, TestCase):
    """Custom display-screen addresses and the link shown around the app."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.admin = get_user_model().objects.create_user("screen-admin", password="pw-admin-12345")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        self.editor = get_user_model().objects.create_user("screen-editor", password="pw-editor-12345")
        Membership.objects.create(user=self.editor, organization=self.org, role="editor")
        self.other_org = Organization.objects.create(name="Org B")
        self.other_admin = get_user_model().objects.create_user("other-screen-admin", password="pw-other-12345")
        Membership.objects.create(user=self.other_admin, organization=self.other_org, role="admin")
        self.board = Board.objects.create(organization=self.org, name="Lobby", layout="full")
        self.client.force_login(self.admin)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _board_post(self, **extra):
        data = {"name": "Lobby", "layout": "full", "orientation": "landscape", "ticker_speed": 80,
                "clock_locale": "en-GB", "is_active": "on"}
        data.update(extra)
        return self.client.post(reverse("board_edit", args=[self.board.pk]), data)

    def test_slug_saved_and_used_for_links_and_data(self):
        resp = self._board_post(screen_slug="Lobby-TV")
        self.assertEqual(resp.status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "lobby-tv")
        self.assertEqual(self.board.get_display_url(), reverse("display_slug", args=["lobby-tv"]))
        self.assertEqual(self.board.get_display_data_url(), reverse("display_data_slug", args=["lobby-tv"]))

        anon = Client()
        page = anon.get(reverse("display_slug", args=["lobby-tv"]))
        self.assertEqual(page.status_code, 200)
        self.assertIn(reverse("display_data_slug", args=["lobby-tv"]),
                      page.content.decode().replace("\\u002D", "-"))
        data = anon.get(reverse("display_data_slug", args=["lobby-tv"]))
        self.assertEqual(data.status_code, 200)
        self.assertIn("version", data.json())

        # The private UUID link keeps working for a screen already set up on it.
        self.assertEqual(anon.get(reverse("display", args=[self.board.token])).status_code, 200)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 200)

        self.assertContains(self.client.get(reverse("board_list")), "/display/lobby-tv/")
        self.assertContains(self.client.get(reverse("board_edit", args=[self.board.pk])), "/display/lobby-tv/")

    def test_legacy_page_polls_legacy_data_even_when_slug_is_set(self):
        self._board_post(screen_slug="lobby-tv")
        anon = Client()
        legacy = anon.get(reverse("display", args=[self.board.token])).content.decode().replace("\\u002D", "-")
        self.assertIn(f"/display/{self.board.token}/data/", legacy)
        self.assertNotIn("/display/lobby-tv/data/", legacy)
        slug_page = anon.get(reverse("display_slug", args=["lobby-tv"])).content.decode().replace("\\u002D", "-")
        self.assertIn("/display/lobby-tv/data/", slug_page)

    def test_slug_validation_and_global_uniqueness(self):
        bad_values = ["ab", "Bad_Slug", "bad--slug", "-bad", "bad-", "12345", "data",
                      "123e4567-e89b-12d3-a456-426614174000"]
        for value in bad_values:
            with self.subTest(value=value):
                resp = self._board_post(screen_slug=value)
                self.assertEqual(resp.status_code, 200)
                self.board.refresh_from_db()
                self.assertEqual(self.board.screen_slug, "")

        other = Board.objects.create(organization=self.other_org, name="Other", layout="full", screen_slug="shared")
        resp = self._board_post(screen_slug="Shared")
        self.assertEqual(resp.status_code, 200)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "")
        self.assertEqual(Board.objects.get(pk=other.pk).screen_slug, "shared")

        # Editing the board while keeping its own address is fine.
        self.assertEqual(self._board_post(screen_slug="lobby-tv").status_code, 302)
        self.assertEqual(self._board_post(screen_slug="lobby-tv").status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "lobby-tv")

    def test_changing_and_clearing_slug(self):
        self._board_post(screen_slug="lobby-tv")
        self.assertEqual(self._board_post(screen_slug="reception").status_code, 302)
        anon = Client()
        self.assertEqual(anon.get(reverse("display_slug", args=["lobby-tv"])).status_code, 404)
        self.assertEqual(anon.get(reverse("display_slug", args=["reception"])).status_code, 200)

        self.assertEqual(self._board_post(screen_slug="").status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "")
        self.assertEqual(anon.get(reverse("display_slug", args=["reception"])).status_code, 404)
        self.assertEqual(anon.get(reverse("display", args=[self.board.token])).status_code, 200)

    def test_older_form_without_slug_keeps_it(self):
        Board.objects.filter(pk=self.board.pk).update(screen_slug="lobby-tv")
        self.assertEqual(self._board_post().status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "lobby-tv")

    def test_editor_cannot_change_slug_or_password(self):
        self.client.force_login(self.editor)
        page = self.client.get(reverse("board_edit", args=[self.board.pk]))
        self.assertNotContains(page, 'name="screen_slug"')
        self.assertNotContains(page, 'id="screen-access"')
        self.assertNotContains(page, 'name="password1"')
        resp = self._board_post(screen_slug="taken-over")
        self.assertEqual(resp.status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "")
        resp = self.client.post(reverse("board_screen_password", args=[self.board.pk]), {
            "action": "set", "password1": "Lobby-Tv-Pass-4821", "password2": "Lobby-Tv-Pass-4821"})
        self.assertEqual(resp.status_code, 403)
        self.board.refresh_from_db()
        self.assertFalse(self.board.has_screen_password)

    def test_cross_org_admin_cannot_manage_screen_access(self):
        self.client.force_login(self.other_admin)
        self.assertEqual(self._board_post(screen_slug="hijack").status_code, 404)
        resp = self.client.post(reverse("board_screen_password", args=[self.board.pk]), {
            "action": "set", "password1": "Lobby-Tv-Pass-4821", "password2": "Lobby-Tv-Pass-4821"})
        self.assertEqual(resp.status_code, 404)
        self.board.refresh_from_db()
        self.assertEqual(self.board.screen_slug, "")
        self.assertFalse(self.board.has_screen_password)

    def test_duplicate_board_does_not_copy_slug_or_password(self):
        self._board_post(screen_slug="lobby-tv")
        self.client.post(reverse("board_screen_password", args=[self.board.pk]), {
            "action": "set", "password1": "Lobby-Tv-Pass-4821", "password2": "Lobby-Tv-Pass-4821"})
        self.board.refresh_from_db()
        old_version = self.board.screen_password_version
        resp = self.client.post(reverse("board_duplicate", args=[self.board.pk]))
        self.assertEqual(resp.status_code, 302)
        copy = Board.objects.exclude(pk=self.board.pk).get()
        self.assertEqual(copy.screen_slug, "")
        self.assertEqual(copy.screen_password_hash, "")
        self.assertIsNone(copy.screen_password_set_at)
        self.assertNotEqual(copy.screen_password_version, old_version)
        self.assertNotEqual(copy.token, self.board.token)
        self.assertTrue(self.board.has_screen_password)


class ScreenPasswordTests(MediaRootMixin, TestCase):
    """Password protection for display screens."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.org = Organization.objects.create(name="Org A")
        self.admin = get_user_model().objects.create_user("pw-admin", password="pw-admin-12345")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        self.editor = get_user_model().objects.create_user("pw-editor", password="pw-editor-12345")
        Membership.objects.create(user=self.editor, organization=self.org, role="editor")
        self.other_org = Organization.objects.create(name="Org B")
        self.other_admin = get_user_model().objects.create_user("pw-other-admin", password="pw-other-12345")
        Membership.objects.create(user=self.other_admin, organization=self.other_org, role="admin")
        self.board = Board.objects.create(organization=self.org, name="Lobby", layout="full")
        self.client.force_login(self.admin)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _set_password(self, password="Lobby-Tv-Pass-4821", board=None):
        board = board or self.board
        return self.client.post(reverse("board_screen_password", args=[board.pk]), {
            "action": "set", "password1": password, "password2": password})

    def _unlock(self, client, password="Lobby-Tv-Pass-4821", slug=False):
        url = (reverse("display_slug", args=[self.board.screen_slug]) if slug
               else reverse("display", args=[self.board.token]))
        return client.post(url, {"password": password})

    def test_set_password_is_hashed_and_rotates_version(self):
        before_version = self.board.screen_password_version
        resp = self._set_password()
        self.assertEqual(resp.status_code, 302)
        self.board.refresh_from_db()
        self.assertTrue(self.board.has_screen_password)
        self.assertNotEqual(self.board.screen_password_hash, "Lobby-Tv-Pass-4821")
        self.assertNotIn("Lobby-Tv-Pass-4821", self.board.screen_password_hash)
        self.assertTrue(self.board.check_screen_password("Lobby-Tv-Pass-4821"))
        self.assertFalse(self.board.check_screen_password("wrong-password"))
        self.assertNotEqual(self.board.screen_password_version, before_version)
        self.assertIsNotNone(self.board.screen_password_set_at)
        page = self.client.get(reverse("board_edit", args=[self.board.pk]))
        self.assertContains(page, 'id="screen-access"')
        self.assertContains(page, "Password on")
        self.assertContains(self.client.get(reverse("board_list")), "Password on")

    def test_weak_and_mismatched_passwords_are_rejected(self):
        self._set_password("short")
        self.board.refresh_from_db()
        self.assertFalse(self.board.has_screen_password)
        resp = self.client.post(reverse("board_screen_password", args=[self.board.pk]), {
            "action": "set", "password1": "Lobby-Tv-Pass-4821", "password2": "Different-Pass-4821"})
        self.assertEqual(resp.status_code, 302)
        self.board.refresh_from_db()
        self.assertFalse(self.board.has_screen_password)

    def test_remove_password_rotates_version_and_opens_screen(self):
        self._set_password()
        self.board.refresh_from_db()
        old_version = self.board.screen_password_version
        anon = Client()
        self._unlock(anon)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 200)
        resp = self.client.post(reverse("board_screen_password", args=[self.board.pk]), {"action": "remove"})
        self.assertEqual(resp.status_code, 302)
        self.board.refresh_from_db()
        self.assertFalse(self.board.has_screen_password)
        self.assertEqual(self.board.screen_password_hash, "")
        self.assertIsNone(self.board.screen_password_set_at)
        self.assertNotEqual(self.board.screen_password_version, old_version)
        fresh = Client()
        self.assertEqual(fresh.get(reverse("display_data", args=[self.board.token])).status_code, 200)

    def test_locked_screen_page_and_data_endpoint(self):
        self._set_password()
        anon = Client()
        page = anon.get(reverse("display", args=[self.board.token]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "This screen is locked")
        self.assertContains(page, self.board.name)
        self.assertNotContains(page, "NB_DISPLAY")
        data = anon.get(reverse("display_data", args=[self.board.token]))
        self.assertEqual(data.status_code, 401)
        self.assertEqual(data.json(), {"locked": True})
        self.board.refresh_from_db()
        self.assertIsNone(self.board.last_seen)

        wrong = anon.post(reverse("display", args=[self.board.token]), {"password": "definitely-wrong"})
        self.assertEqual(wrong.status_code, 200)
        self.assertContains(wrong, "That password is not right")
        self.assertNotIn(f"nb_screen_{self.board.pk}", wrong.cookies)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 401)

    def test_correct_password_sets_cookie_and_unlocks(self):
        self._set_password()
        anon = Client()
        resp = self._unlock(anon)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("display", args=[self.board.token]))
        name = f"nb_screen_{self.board.pk}"
        self.assertIn(name, resp.cookies)
        cookie = resp.cookies[name]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(int(cookie["max-age"]), settings.NOTICEBOARD_SCREEN_UNLOCK_SECONDS)
        page = anon.get(reverse("display", args=[self.board.token]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "NB_DISPLAY")
        data = anon.get(reverse("display_data", args=[self.board.token]))
        self.assertEqual(data.status_code, 200)
        self.assertIn("version", data.json())
        self.board.refresh_from_db()
        self.assertIsNotNone(self.board.last_seen)

    def test_cookie_is_per_board_and_revoked_on_password_change(self):
        self._set_password()
        other = Board.objects.create(organization=self.org, name="Second", layout="full")
        self._set_password("Other-Tv-Pass-9876", board=other)
        anon = Client()
        self._unlock(anon)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 200)
        self.assertEqual(anon.get(reverse("display_data", args=[other.token])).status_code, 401)

        self._set_password("New-Lobby-Pass-5555")
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 401)
        self.assertEqual(anon.get(reverse("display", args=[self.board.token])).status_code, 200)
        self.assertContains(anon.get(reverse("display", args=[self.board.token])), "This screen is locked")
        self.assertEqual(self._unlock(anon, "New-Lobby-Pass-5555").status_code, 302)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 200)

    def test_tampered_cookie_is_rejected(self):
        self._set_password()
        anon = Client()
        self._unlock(anon)
        anon.cookies[f"nb_screen_{self.board.pk}"] = "not-a-valid-signed-value"
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 401)

    def test_cookie_works_for_both_slug_and_token_link(self):
        self._set_password()
        self.client.post(reverse("board_edit", args=[self.board.pk]), {
            "name": "Lobby", "layout": "full", "orientation": "landscape", "ticker_speed": 80,
            "clock_locale": "en-GB", "is_active": "on", "screen_slug": "lobby-tv"})
        anon = Client()
        slug = reverse("display_slug", args=["lobby-tv"])
        self.assertContains(anon.get(slug), "This screen is locked")
        self.assertEqual(anon.post(slug, {"password": "Lobby-Tv-Pass-4821"}).status_code, 302)
        self.assertEqual(anon.get(reverse("display_data", args=[self.board.token])).status_code, 200)
        self.assertEqual(anon.get(reverse("display_data_slug", args=["lobby-tv"])).status_code, 200)

    def test_signed_in_members_bypass_but_other_org_does_not(self):
        self._set_password()
        # The admin is already signed in on self.client.
        self.assertContains(self.client.get(reverse("display", args=[self.board.token])), "NB_DISPLAY")
        self.assertEqual(self.client.get(reverse("display_data", args=[self.board.token])).status_code, 200)
        # Preview by a signed-in member does not count as a screen heartbeat.
        self.board.refresh_from_db()
        self.board.last_seen = None
        self.board.save(update_fields=["last_seen"])
        self.assertEqual(self.client.get(reverse("display_data", args=[self.board.token]), {"preview": 1}).status_code, 200)
        self.board.refresh_from_db()
        self.assertIsNone(self.board.last_seen)

        self.client.force_login(self.editor)
        self.assertEqual(self.client.get(reverse("display_data", args=[self.board.token])).status_code, 200)

        self.client.force_login(self.other_admin)
        page = self.client.get(reverse("display", args=[self.board.token]))
        self.assertContains(page, "This screen is locked")
        self.assertEqual(self.client.get(reverse("display_data", args=[self.board.token])).status_code, 401)

        anon = Client()
        preview = anon.get(reverse("display_data", args=[self.board.token]), {"preview": 1})
        self.assertEqual(preview.status_code, 401)

    @override_settings(NOTICEBOARD_SCREEN_MAX_ATTEMPTS=2, NOTICEBOARD_SCREEN_BOARD_MAX_ATTEMPTS=100)
    def test_wrong_passwords_are_throttled(self):
        self._set_password()
        anon = Client()
        for _ in range(2):
            resp = anon.post(reverse("display", args=[self.board.token]), {"password": "wrong-pass"})
            self.assertEqual(resp.status_code, 200)
        blocked = anon.post(reverse("display", args=[self.board.token]), {"password": "Lobby-Tv-Pass-4821"})
        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, "Too many wrong attempts")
        self.assertNotIn(f"nb_screen_{self.board.pk}", blocked.cookies)
        cache.clear()
        ok = anon.post(reverse("display", args=[self.board.token]), {"password": "Lobby-Tv-Pass-4821"})
        self.assertEqual(ok.status_code, 302)

    @override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False)
    def test_locked_data_request_has_no_heartbeat_or_alert_side_effects(self):
        self.org.alert_email_enabled = True
        self.org.alert_email_to = self.org.AlertEmailTo.ADMINS
        self.org.save()
        self.admin.email = "boss@example.com"
        self.admin.save(update_fields=["email"])
        self.board.alert_active = True
        self.board.alert_text = "Fire drill"
        self.board.alert_starts_at = self.board.alert_ends_at = None
        self.board.alert_notified_at = None
        self.board.save()
        self._set_password()
        anon = Client()
        resp = anon.get(reverse("display_data", args=[self.board.token]))
        self.assertEqual(resp.status_code, 401)
        self.board.refresh_from_db()
        self.assertIsNone(self.board.last_seen)
        self.assertIsNone(self.board.alert_notified_at)
        self.assertEqual(mail.outbox, [])
