"""The in-app notification centre behind the dashboard bell.

Covers the two-way flow the bell exists for: an admin is told about a sign-up
request, the person is told when it is approved or rejected, both read them
through the bell's JSON feed, and neither can see or change the other's.
"""

import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import inbox
from .models import Membership, Notification, Organization, RegistrationRequest
from .tests import MediaRootMixin


class NotificationFlowTests(MediaRootMixin, TestCase):
    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Map Office")
        self.other_org = Organization.objects.create(name="Other Office")

        self.admin = User.objects.create_user("boss", "boss@example.com", "pw-boss-12345", first_name="Boss")
        Membership.objects.create(user=self.admin, organization=self.org, role="admin")
        # A second admin, so we can prove both are told.
        self.admin2 = User.objects.create_user("deputy", "deputy@example.com", "pw-dep-12345", first_name="Dep")
        Membership.objects.create(user=self.admin2, organization=self.org, role="admin")
        # An editor in the same org must never be told about sign-ups.
        self.editor = User.objects.create_user("eddie", "eddie@example.com", "pw-eddie-12345")
        Membership.objects.create(user=self.editor, organization=self.org, role="editor")

        # The applicant, approved-account but no membership: waiting for review.
        self.applicant = User.objects.create_user("rina", "rina@example.com", "pw-rina-12345",
                                                  first_name="Rina")

    def make_request(self, role="editor", user=None):
        return RegistrationRequest.objects.create(
            user=user or self.applicant, organization=self.org, requested_role=role)

    def another_applicant(self, username="sam"):
        User = get_user_model()
        return User.objects.create_user(username, f"{username}@example.com", "pw-sam-12345",
                                        first_name=username.title())

    # ---- creation -----------------------------------------------------
    def test_a_new_request_notifies_every_admin_but_not_editors(self):
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        admin_ids = set(Notification.objects.values_list("recipient_id", flat=True))
        self.assertIn(self.admin.pk, admin_ids)
        self.assertIn(self.admin2.pk, admin_ids)
        self.assertNotIn(self.editor.pk, admin_ids)

    def test_the_same_request_does_not_notify_twice(self):
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        inbox.notify_signup_request(reg)   # e.g. the person resubmitted
        self.assertEqual(Notification.objects.filter(recipient=self.admin).count(), 1)

    def test_a_superuser_in_another_office_is_notified(self):
        """A superuser can act as admin in every organization.

        Their own membership may be in one office (or none), but a request in a
        different office must still ring their bell — otherwise they sit in that
        office's dashboard with "Nobody is waiting" and no notification.
        """
        User = get_user_model()
        boss = User.objects.create_superuser("platform", "platform@example.com", "pw-platform-12345")
        # Their only membership is in a *different* office.
        Membership.objects.create(user=boss, organization=self.other_org, role="admin")

        reg = self.make_request()          # in self.org, not other_org
        inbox.notify_signup_request(reg)

        note = Notification.objects.filter(recipient=boss, registration=reg).first()
        self.assertIsNotNone(note)
        self.assertEqual(note.organization, self.org)
        # The link opens the requesting organization, not the superuser's own.
        self.assertIn(f"?org={self.org.pk}", note.target_url())

    def test_the_superuser_is_notified_only_once_even_if_also_a_member_admin(self):
        User = get_user_model()
        boss = User.objects.create_superuser("boss2", "boss2@example.com", "pw-boss2-12345")
        Membership.objects.create(user=boss, organization=self.org, role="admin")  # also a member-admin
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        self.assertEqual(Notification.objects.filter(recipient=boss, registration=reg).count(), 1)

    def test_approval_notifies_the_applicant_not_the_admin(self):
        reg = self.make_request()
        reg.approve(self.admin, "editor")
        inbox.notify_request_reviewed(reg)
        note = Notification.objects.get(recipient=self.applicant)
        self.assertEqual(note.kind, Notification.Kind.REQUEST_APPROVED)
        self.assertIn("Map Office", note.body_for())
        self.assertFalse(Notification.objects.filter(recipient=self.admin,
                                                     kind=Notification.Kind.REQUEST_APPROVED).exists())

    def test_rejection_carries_the_reason(self):
        reg = self.make_request()
        reg.status = RegistrationRequest.Status.REJECTED
        reg.note = "That is the wrong office."
        reg.save()
        inbox.notify_request_reviewed(reg)
        note = Notification.objects.get(recipient=self.applicant)
        self.assertEqual(note.kind, Notification.Kind.REQUEST_REJECTED)
        self.assertIn("That is the wrong office.", note.body_for())

    def test_reviewing_twice_does_not_notify_twice(self):
        reg = self.make_request()
        reg.approve(self.admin, "editor")
        inbox.notify_request_reviewed(reg)
        inbox.notify_request_reviewed(reg)
        self.assertEqual(Notification.objects.filter(recipient=self.applicant).count(), 1)

    # ---- the JSON feed -------------------------------------------------
    def test_the_feed_is_scoped_to_the_signed_in_person(self):
        reg = self.make_request()
        inbox.notify_signup_request(reg)      # to admins
        self.client.force_login(self.editor)  # editor got nothing
        data = self.client.get(reverse("notifications_feed")).json()
        self.assertEqual(data["unread"], 0)
        self.assertEqual(data["items"], [])

        self.client.force_login(self.admin)
        data = self.client.get(reverse("notifications_feed")).json()
        self.assertEqual(data["unread"], 1)
        self.assertEqual(data["items"][0]["kind"], "signup_request")
        self.assertIn("Rina", data["items"][0]["body"])

    def test_the_bell_badge_counts_unread(self):
        inbox.notify_signup_request(self.make_request())
        inbox.notify_signup_request(self.make_request(user=self.another_applicant()))
        self.client.force_login(self.admin)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("data-notif", html)
        self.assertIn(">2<", html)  # badge text

    def test_the_feed_returns_304_when_nothing_changed(self):
        self.client.force_login(self.admin)
        first = self.client.get(reverse("notifications_feed"))
        etag = first["ETag"]
        self.assertTrue(etag)
        again = self.client.get(reverse("notifications_feed"), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(again.status_code, 304)

    def test_the_etag_changes_when_a_new_notification_arrives(self):
        self.client.force_login(self.admin)
        first = self.client.get(reverse("notifications_feed"))
        etag = first["ETag"]
        inbox.notify_signup_request(self.make_request())
        again = self.client.get(reverse("notifications_feed"), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(again.status_code, 200)
        self.assertNotEqual(again["ETag"], etag)

    # ---- marking read --------------------------------------------------
    def mark_read(self, body):
        return self.client.post(reverse("notifications_read"),
                                data=json.dumps(body), content_type="application/json")

    def test_mark_one_read_leaves_the_others(self):
        a = self.make_request()
        b = self.make_request(user=self.another_applicant())
        inbox.notify_signup_request(a)
        inbox.notify_signup_request(b)
        self.client.force_login(self.admin)
        note = Notification.objects.filter(recipient=self.admin).first()
        resp = self.mark_read({"ids": [note.pk]})
        self.assertEqual(resp.json()["unread"], 1)
        note.refresh_from_db()
        self.assertTrue(note.is_read)

    def test_mark_all_read(self):
        inbox.notify_signup_request(self.make_request())
        inbox.notify_signup_request(self.make_request(user=self.another_applicant()))
        self.client.force_login(self.admin)
        resp = self.mark_read({"all": True})
        self.assertEqual(resp.json()["unread"], 0)
        self.assertFalse(Notification.objects.filter(recipient=self.admin, read_at__isnull=True).exists())

    def test_a_person_cannot_mark_someone_elses_notification_read(self):
        inbox.notify_signup_request(self.make_request())
        note = Notification.objects.filter(recipient=self.admin).first()
        self.client.force_login(self.editor)
        self.mark_read({"ids": [note.pk]})
        note.refresh_from_db()
        self.assertFalse(note.is_read)  # untouched: it is not their row

    # ---- the click target ----------------------------------------------
    def test_the_signup_notification_opens_the_requesting_organization(self):
        """The request list shows one organization at a time. A person who
        belongs to more than one (a superuser always can) would otherwise be
        taken to whichever organization the session last used, and could see
        "Nobody is waiting" while the request sat in the other one."""
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        note = Notification.objects.get(recipient=self.admin, registration=reg)
        self.assertEqual(note.target_url(),
                         reverse("registration_list") + f"?org={self.org.pk}")

    def test_clicking_the_notification_switches_to_the_right_organization(self):
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        note = Notification.objects.get(recipient=self.admin, registration=reg)
        # Put the session on the *other* organization first.
        self.client.force_login(self.admin)
        Membership.objects.create(user=self.admin, organization=self.other_org, role="admin")
        self.client.get(reverse("registration_list") + f"?org={self.other_org.pk}")
        page = self.client.get(note.target_url())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Rina")              # the request in this org
        self.assertNotContains(page, "Nobody is waiting")

    def test_an_older_bare_url_still_lands_on_the_right_organization(self):
        """Rows created before the organization was pinned must still work: the
        target is derived from the notification's own organization."""
        reg = self.make_request()
        stale = Notification.objects.create(
            recipient=self.admin, organization=self.org, kind=Notification.Kind.SIGNUP_REQUEST,
            payload={"person": "Rina", "org": self.org.name},
            url=reverse("registration_list"), registration=reg)  # bare url, as before
        self.assertEqual(stale.target_url(),
                         reverse("registration_list") + f"?org={self.org.pk}")

    # ---- end to end through the real views ----------------------------
    def test_submitting_a_request_through_the_view_notifies_admins(self):
        self.client.force_login(self.applicant)
        self.client.post(reverse("registration_pending"), {
            "organization": self.org.pk, "requested_role": "editor"})
        self.assertTrue(Notification.objects.filter(recipient=self.admin,
                                                    kind=Notification.Kind.SIGNUP_REQUEST).exists())

    def test_approving_through_the_view_notifies_the_applicant(self):
        reg = self.make_request()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_approve", args=[reg.pk]), {"role": "editor"})
        note = Notification.objects.get(recipient=self.applicant)
        self.assertEqual(note.kind, Notification.Kind.REQUEST_APPROVED)
        # Clicking it lands them on the dashboard, which they can now use.
        self.assertEqual(note.url, reverse("dashboard"))

    def test_rejecting_through_the_view_notifies_the_applicant_with_the_note(self):
        reg = self.make_request()
        self.client.force_login(self.admin)
        self.client.post(reverse("registration_reject", args=[reg.pk]), {"note": "Wrong office"})
        note = Notification.objects.get(recipient=self.applicant)
        self.assertEqual(note.kind, Notification.Kind.REQUEST_REJECTED)
        self.assertIn("Wrong office", note.body_for())

    # ---- auth ----------------------------------------------------------
    def test_the_feed_needs_a_signed_in_person(self):
        self.assertEqual(self.client.get(reverse("notifications_feed")).status_code, 302)

    def test_marking_read_needs_a_post(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("notifications_read")).status_code, 405)

    # ---- text ----------------------------------------------------------
    def test_notification_text_is_composed_now_not_frozen(self):
        """The message is built from payload at read time, so it follows the
        reader's language rather than whoever caused the event."""
        reg = self.make_request()
        inbox.notify_signup_request(reg)
        note = Notification.objects.filter(recipient=self.admin).first()
        self.assertEqual(note.payload["person"], "Rina")
        # title/body are methods, not stored text
        self.assertTrue(callable(note.title_for))
        self.assertIn("Rina", note.body_for())

    def test_every_notification_reads_in_bengali(self):
        """Nothing the bell shows may fall back to English."""
        from django.utils import translation

        reg = self.make_request()
        kinds = Notification.Kind
        cases = [(kinds.SIGNUP_REQUEST, {}), (kinds.REQUEST_APPROVED, {}), (kinds.REQUEST_REJECTED, {}),
                 (kinds.REQUEST_REJECTED, {"note": "১২৩"})]
        with translation.override("bn"):
            for kind, extra in cases:
                for role in ("admin", "editor", ""):
                    note = Notification(recipient=self.admin, kind=kind, registration=reg,
                                        payload={"person": "রিনা", "org": "মানচিত্র অফিস", "role": role, **extra})
                    with self.subTest(kind=kind, role=role, extra=extra):
                        self.assertNotRegex(note.title_for() + note.body_for(), r"[A-Za-z%]")
                note.payload = {}
                self.assertNotRegex(note.body_for(), r"[A-Za-z%]")

    def test_the_bell_itself_is_in_bengali(self):
        self.client.force_login(self.admin)
        with self.settings(LANGUAGE_CODE="bn"):
            page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "নোটিফিকেশন")
        for text in ("Mark all as read", "Mark as read", "all caught up", "View sign-up requests",
                     "Could not load notifications"):
            self.assertNotContains(page, text)
