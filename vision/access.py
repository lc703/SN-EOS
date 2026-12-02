"""Who sees and edits which seats on the Accountability Chart.

Three kinds of person:

* **Admins** see and edit every seat.
* **Site managers** (`Team.managers`, for example the Kentucky plant manager) see and edit only the seats of the
  teams they manage. They never see the rest of the company: not the leadership seats, not other sites, and not
  who a seat at the top of their site reports to.
* **Everyone else** sees the chart as before and edits nothing.

A seat belongs to a site when its `team` is that site (the Battle Planner's "facility", carried over by the
importer). A site's *roots* are its seats whose boss is not in the site; a manager may not move a root, because
that would take the site out from under whoever it reports to. Every chart write goes through the helpers here,
so the view, the API and the MCP server cannot drift apart.
"""

from core.permissions import is_admin

from .models import Seat


def managed_team_ids(user):
    """Ids of the teams `user` manages (empty for admins, who are never limited, and for anonymous users)."""
    if not (user and getattr(user, "is_authenticated", False)) or is_admin(user):
        return frozenset()
    cached = getattr(user, "_managed_team_ids", None)
    if cached is None:
        cached = frozenset(user.managed_teams.values_list("pk", flat=True))
        user._managed_team_ids = cached
    return cached


def is_site_scoped(user):
    return bool(managed_team_ids(user))


def scoped_seats(user, qs=None):
    """`qs` (default: every seat) limited to what `user` may see. Unchanged for admins and everyone else."""
    qs = Seat.objects.all() if qs is None else qs
    ids = managed_team_ids(user)
    return qs.filter(team_id__in=ids) if ids else qs


def in_scope(user, seat):
    """Is this seat inside the user's site? Always true for anyone who is not site-scoped."""
    ids = managed_team_ids(user)
    return not ids or (seat is not None and seat.team_id in ids)


def can_view_seat(user, seat):
    return in_scope(user, seat)


def can_edit_seat(user, seat):
    if is_admin(user):
        return True
    return is_site_scoped(user) and seat is not None and seat.team_id in managed_team_ids(user)


def is_site_root(user, seat):
    """A seat whose boss is outside the user's site (or who has no boss)."""
    return seat.parent_id is None or not in_scope(user, seat.parent)


def can_move_seat(user, seat, new_parent):
    """Reparenting. Admins: anything. A site manager: an in-site, non-root seat under another in-site seat."""
    if is_admin(user):
        return True
    if not can_edit_seat(user, seat) or new_parent is None:
        return False
    return new_parent.team_id in managed_team_ids(user) and not is_site_root(user, seat)


def can_add_seat_under(user, parent):
    if is_admin(user):
        return True
    return parent is not None and can_edit_seat(user, parent)


def can_remove_seat(user, seat):
    """Admins: any seat. A site manager: an in-site seat that is not a root (its reports stay in the site)."""
    if is_admin(user):
        return True
    return can_edit_seat(user, seat) and not is_site_root(user, seat)


def can_assign_holder(user, seat):
    return can_edit_seat(user, seat)


def visible_parent(user, seat):
    """The seat's boss, or None when the user may not see it (a site's root reports to someone outside it)."""
    parent = seat.parent
    return parent if parent is not None and can_view_seat(user, parent) else None


def mask_parents(user, seats):
    """Set `parent_shown` on each seat for templates, so a site manager is never shown a boss outside the site."""
    seats = list(seats)
    for s in seats:
        s.parent_shown = visible_parent(user, s)
    return seats
