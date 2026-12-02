"""Make someone a site manager: on the Accountability Chart they see and edit only that site's seats.

    python manage.py grant_site_manager jmiller@steuartnutrition.com kentucky
    python manage.py grant_site_manager jmiller@steuartnutrition.com kentucky --revoke

The same thing can be done in the Django admin (Teams > the site > Managers). Either way the change is
idempotent, and the command prints the seats the person will get so a wrong site or an unexpected seat
layout shows up before they sign in. Nothing else about their access changes.
"""

from django.core.management.base import BaseCommand, CommandError

from core.models import Team, User
from vision.models import Seat


class Command(BaseCommand):
    help = "Grant (or --revoke) site-manager access to the Accountability Chart for one site."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("team", help="Team slug or name, for example kentucky.")
        parser.add_argument("--revoke", action="store_true", help="Remove the grant instead of adding it.")

    def handle(self, *args, email, team, revoke=False, **opts):
        user = User.objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"No user with email {email}. They need to have signed in (or been imported) first.")
        site = Team.objects.filter(slug__iexact=team).first() or Team.objects.filter(name__iexact=team).first()
        if site is None:
            raise CommandError(f"No team '{team}'. Teams: {', '.join(Team.objects.values_list('slug', flat=True))}.")
        if user.is_admin:
            self.stdout.write(self.style.WARNING(f"{user.display_name} is an admin and already sees and edits everything; the grant has no effect."))
        if revoke:
            site.managers.remove(user)
            self.stdout.write(f"{user.display_name} is no longer a manager of {site.name}.")
            return
        if site.is_leadership:
            self.stdout.write(self.style.WARNING(
                f"{site.name} is the leadership team. A manager of it would see only the seats on that team, not the whole company."))
        site.managers.add(user)
        seats = list(Seat.objects.filter(team=site).select_related("person", "parent"))
        site_ids = {s.pk for s in seats}
        roots = [s for s in seats if s.parent_id not in site_ids]
        self.stdout.write(f"{user.display_name} now manages {site.name}: {len(seats)} seat(s) in scope.")
        for s in roots:
            self.stdout.write(f"  top of the site: {s.title} ({s.holder or 'open'})")
        stray = Seat.objects.filter(parent_id__in=site_ids).exclude(team=site).select_related("team")
        for s in stray:
            self.stdout.write(self.style.WARNING(
                f"  not in scope: '{s.title}' reports to a {site.name} seat but belongs to {s.team.name if s.team_id else 'no team'}. "
                f"Set its team to {site.name} in the admin if it should be part of the site."))
        if not seats:
            self.stdout.write(self.style.WARNING(f"  No seat has {site.name} as its team yet, so the chart will be empty for them."))
