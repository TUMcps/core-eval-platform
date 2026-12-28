"""Invalidate every password and end every session, and make one-time links to come back.

Run it on a new server before it goes online, after the old passwords may have leaked:
no old password works afterwards, the session table is empty, and each user gets a link
to choose a new password. Without ``--yes`` nothing is changed.

Make the links after the final ``SECRET_KEY`` is set: a key change invalidates them.
"""
import csv
import os

from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from comp_eval_platform.core.models import User
from comp_eval_platform.core.password_links import make_link


class Command(BaseCommand):
    help = "Make all passwords unusable, delete all sessions, and write one-time password links."

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true",
                            help="Do it. Without this the command only reports what it would do.")
        parser.add_argument("--base-url", help="Public site URL for the links, e.g. https://arch.example.org")
        parser.add_argument("--links-file", help="New CSV file (mode 600) for email,enabled,link rows.")

    def handle(self, *args, yes, base_url, links_file, **options):
        if bool(base_url) != bool(links_file):
            raise CommandError("--base-url and --links-file go together.")
        if links_file and os.path.exists(links_file):
            raise CommandError(f"{links_file} already exists; it will not be overwritten.")

        users = list(User.objects.order_by("email"))
        sessions = Session.objects.count()
        if not yes:
            self.stdout.write(
                f"Would make the passwords of {len(users)} users unusable and delete {sessions} "
                f"sessions. Nothing changed. Run again with --yes to do it."
            )
            return

        out = None
        if links_file:
            # Created first (and never overwritten), so a bad path fails before anything changes.
            out = os.fdopen(os.open(links_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", newline="")
        try:
            with transaction.atomic():
                for user in users:
                    user.set_unusable_password()
                    user.save(update_fields=["password"])
                Session.objects.all().delete()
            if out:
                # After the change: a token belongs to the password hash it was made for.
                writer = csv.writer(out)
                writer.writerow(["email", "enabled", "link"])
                for user in users:
                    writer.writerow([user.email, user.enabled, make_link(user, base_url)])
        except BaseException:
            if out:
                out.close()
                os.unlink(links_file)
            raise
        if out:
            out.close()

        self.stdout.write(self.style.SUCCESS(
            f"Made the passwords of {len(users)} users unusable and deleted {sessions} sessions."
        ))
        if links_file:
            self.stdout.write(
                f"Links written to {links_file}. Each link lets its owner set a password, so send "
                f"every one only to its own address and delete the file afterwards."
            )
