"""Create demo organizations, users, contents, notice sets and boards.

    python manage.py seed_demo

Accounts created (passwords as shown):
    admin  / admin12345   platform admin (superuser), can enter every organization
    editor / editor12345  editor in "কৃষি সম্প্রসারণ অধিদপ্তর"
    rajshahi / rajshahi12345  admin of the second organization only
"""

import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.utils import timezone
from PIL import Image, ImageDraw

from boards.models import Asset, Board, Membership, Organization, Playlist, PlaylistItem


def make_image(title, subtitle, colors, size=(1600, 900)):
    img = Image.new("RGB", size, colors[0])
    draw = ImageDraw.Draw(img)
    w, h = size
    for y in range(h):  # vertical gradient
        t = y / h
        c = tuple(int(colors[0][k] * (1 - t) + colors[1][k] * t) for k in range(3))
        draw.line([(0, y), (w, y)], fill=c)
    draw.rounded_rectangle([80, 80, w - 80, h - 80], radius=40, outline=(255, 255, 255), width=6)
    try:
        from PIL import ImageFont
        big = ImageFont.load_default(size=110)
        small = ImageFont.load_default(size=48)
    except (TypeError, OSError):
        big = small = None
    draw.text((w / 2, h / 2 - 40), title, fill="white", font=big, anchor="mm")
    draw.text((w / 2, h / 2 + 80), subtitle, fill=(230, 240, 255), font=small, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return ContentFile(buf.getvalue())


class Command(BaseCommand):
    help = "Create demo data and an admin user so you can try the app."

    def user(self, username, password, **extra):
        user, created = get_user_model().objects.get_or_create(username=username, defaults=extra)
        if created:
            user.set_password(password)
            user.save()
            self.stdout.write(f"Created user {username} / {password}")
        return user

    def handle(self, *args, **opts):
        user = self.user("admin", "admin12345", is_staff=True, is_superuser=True, first_name="Admin")
        editor = self.user("editor", "editor12345", first_name="Nusrat Jahan")
        other_admin = self.user("rajshahi", "rajshahi12345", first_name="Rajshahi Admin")

        org = Organization.objects.order_by("pk").first() or Organization.objects.create()
        org.name = "কৃষি সম্প্রসারণ অধিদপ্তর"
        org.alt_name = "Department of Agricultural Extension"
        org.save()
        Membership.objects.get_or_create(user=user, organization=org, defaults={"role": "admin"})
        Membership.objects.get_or_create(user=editor, organization=org, defaults={"role": "editor"})

        other, _ = Organization.objects.get_or_create(
            name="Rajshahi Regional Office", defaults={"alt_name": "রাজশাহী আঞ্চলিক কার্যালয়",
                                                       "header_bg": "#1e3a8a", "headline_bg": "#1d4ed8"})
        Membership.objects.get_or_create(user=other_admin, organization=other, defaults={"role": "admin"})
        if not other.boards.exists():
            notice = Asset.objects.create(organization=other, name="Welcome", kind=Asset.Kind.TEXT,
                                          text="Rajshahi Regional Office\nWelcome", text_size=140)
            pl = Playlist.objects.create(organization=other, name="Reception")
            PlaylistItem.objects.create(playlist=pl, asset=notice)
            board = Board.objects.create(organization=other, name="Reception screen")
            zone = board.ensure_zones()[0]
            zone.playlist = pl
            zone.save()

        if org.assets.exists():
            self.stdout.write("Demo contents already exist; skipping.")
            return

        images = []
        for title, sub, colors in [
            ("Daily Report", "Field activity summary", ((15, 118, 110), (8, 47, 73))),
            ("Training Schedule", "Sunday to Thursday, 10:00 AM", ((30, 64, 175), (15, 23, 42))),
            ("Seed Distribution", "Collect from the Upazila office", ((161, 98, 7), (69, 26, 3))),
        ]:
            a = Asset(organization=org, name=title, kind=Asset.Kind.IMAGE, created_by=user, tags="demo")
            a.file.save(f"{title.lower().replace(' ', '-')}.png", make_image(title, sub, colors), save=False)
            a.save()
            images.append(a)

        welcome = Asset.objects.create(
            organization=org, name="স্বাগতম", kind=Asset.Kind.TEXT, created_by=user, text_size=130,
            text="সরেজমিন উইং\nমাঠ পর্যায়ে বার্ষিক কৃষি সম্প্রসারণ কর্মপরিকল্পনা প্রণয়ন, বাস্তবায়ন, মনিটরিং ও মূল্যায়ন।")
        meeting = Asset.objects.create(
            organization=org, name="Monthly meeting", kind=Asset.Kind.TEXT, created_by=user,
            text="Monthly coordination meeting\nThursday, 3:00 PM\nConference Room 2")

        main = Playlist.objects.create(organization=org, name="Main notices", description="Rotates on the big zone")
        for i, a in enumerate(images):
            PlaylistItem.objects.create(playlist=main, asset=a, order=i, caption=a.name)
        side = Playlist.objects.create(organization=org, name="Announcements", transition=Playlist.Transition.SLIDE, default_duration=8)
        PlaylistItem.objects.create(playlist=side, asset=welcome, order=0)
        PlaylistItem.objects.create(playlist=side, asset=meeting, order=1,
                                    ends_at=timezone.now() + timedelta(days=2))

        lobby = Board.objects.create(
            organization=org, name="Lobby screen", location="Ground floor", layout="main_side",
            show_headline=True, headline="সরেজমিন উইং · Field Services Wing",
            show_ticker=True, ticker_text="Office hours: 9:00 AM – 5:00 PM\nজরুরি প্রয়োজনে হেল্পলাইন ১৬১২৩")
        zones = lobby.ensure_zones()
        zones[0].playlist = main
        zones[0].save()
        zones[1].playlist = side
        zones[1].save()

        hall = Board.objects.create(organization=org, name="Conference hall", location="2nd floor", layout="full", clock_locale="bn-BD")
        z = hall.ensure_zones()[0]
        z.playlist = main
        z.save()
        self.stdout.write(self.style.SUCCESS("Demo data created."))
