"""Email, text (SMS) and push notifications about scheduled emergency alerts that have started.

Screens and the dashboard already trigger these, so this is a safety net for
when no screen is online. Run it every minute from cron:

    * * * * * cd /path/to/notice-boards && .venv/bin/python manage.py send_alert_emails
"""

from django.conf import settings
from django.core.management.base import BaseCommand
from django.test.utils import override_settings

from boards.notifications import send_due_alerts


class Command(BaseCommand):
    help = "Send 'emergency alert started' emails and texts for alerts that have started and not been announced yet."

    def handle(self, *args, **options):
        if not settings.NOTICEBOARD_SITE_URL:
            self.stderr.write("NOTICEBOARD_SITE_URL is not set, so the emails and texts will have no dashboard link.")
        # Send before exiting: a background thread would die with the process.
        with override_settings(NOTICEBOARD_ALERT_EMAIL_ASYNC=False):
            sent = send_due_alerts()
        if sent:
            self.stdout.write(f"{sent.emails} alert email(s), {sent.texts} text(s) and "
                              f"{sent.pushes} push notification(s) sent.")
        else:
            self.stdout.write("No alerts waiting to be announced.")
