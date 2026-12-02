"""Site managers (Team.managers) see and edit only their site's seats on the Accountability Chart.

The Kentucky plant manager sees the Kentucky subtree and nothing above or beside it: not the leadership seats,
not Le Roy or Mabel. Admins are unchanged, other members still only read.
"""

import json
import re
from io import StringIO

import pytest
from django.core.management import call_command

from api.models import ApiToken, AuditLog
from core.models import Team
from tests.conftest import client_for, make_user
from tests.test_api import bearer, rpc
from tests.test_rollup import all_teams, cur_q  # noqa: F401  (fixtures)
from vision import access
from vision.models import Seat

pytestmark = pytest.mark.django_db


@pytest.fixture
def jacob(all_teams):
    user = make_user("jmiller@steuartnutrition.com", "Jacob Miller", teams=[all_teams["ky"]])
    all_teams["ky"].managers.add(user)
    return user


@pytest.fixture
def chart(all_teams, admin, other, member, jacob):
    t = all_teams
    seats = {}

    def seat(key, title, team, parent=None, person=None, status=Seat.FILLED, name=""):
        seats[key] = Seat.objects.create(title=title, team=t[team], parent=seats.get(parent), person=person, person_name=name,
                                         status=status, sort=len(seats))

    seat("ceo", "Visionary", "company", None, admin)
    seat("ops", "Operations Director", "company", "ceo", other)
    seat("ky_pm", "Kentucky Plant Manager", "ky", "ops", jacob)
    seat("ky_sup", "Kentucky Shift Supervisor", "ky", "ky_pm", member)
    seat("ky_op", "Kentucky Operator", "ky", "ky_sup", None, Seat.OPEN)
    seat("ky_qa", "Kentucky Quality", "ky", "ky_pm", None, Seat.FILLED, name="Departed Dan")
    seat("lr_pm", "Le Roy Plant Manager", "lr", "ops", other)
    seat("mb_pm", "Mabel Plant Manager", "mabel", "ceo", admin)
    return seats


def names(body):
    return set(re.findall(r'aria-label="([^"]+?)(?:,[^"]*)?"', body))


def post(c, url, data=None):
    return c.post(url, data or {})


KY = {"Kentucky Plant Manager", "Kentucky Shift Supervisor", "Kentucky Operator", "Kentucky Quality"}
OUTSIDE = ["Visionary", "Operations Director", "Le Roy Plant Manager", "Mabel Plant Manager"]


# ---- what the chart shows ------------------------------------------------------------------------------

def test_a_site_manager_sees_only_the_site_subtree(jacob, chart):
    body = client_for(jacob).get("/chart/").content.decode()
    assert KY <= {t for t in KY if t in body}
    for title in OUTSIDE:
        assert title not in body, title
    assert "Whole company" not in body
    assert re.search(r"Kentucky</div>\s*<h1", body)


@pytest.mark.parametrize("query", ["?all=1", "?all=0", "?team=company", "?team=lr&all=1", "?view=list&all=1", "?view=list&status=open"])
def test_the_request_cannot_widen_a_site_managers_chart(jacob, chart, all_teams, query):
    c = client_for(jacob, all_teams["company"])
    body = c.get("/chart/" + query).content.decode()
    for title in OUTSIDE:
        assert title not in body, (query, title)
    assert "Kentucky Plant Manager" in body or "status=open" in query


def test_the_top_of_the_site_does_not_reveal_who_it_reports_to(jacob, chart):
    c = client_for(jacob)
    listing = c.get("/chart/?view=list").content.decode()
    assert "Operations Director" not in listing and "Visionary" not in listing
    panel = c.get(f"/chart/seats/{chart['ky_pm'].pk}/panel/").content.decode()
    assert "Reports to" not in panel and "Operations Director" not in panel
    inner = c.get(f"/chart/seats/{chart['ky_sup'].pk}/panel/").content.decode()
    assert "Reports to Kentucky Plant Manager" in inner


def test_the_tree_partial_is_scoped_too(jacob, chart):
    r = client_for(jacob).get("/chart/?part=tree&all=1", HTTP_HX_REQUEST="true").content.decode()
    assert "Kentucky Operator" in r and "Visionary" not in r and "Le Roy" not in r


def test_counts_cover_only_the_site(jacob, chart):
    body = client_for(jacob).get("/chart/").content.decode()
    assert re.search(r"<b class=\"tabular-nums\">4</b> seats", body)


def test_admin_still_sees_everything_and_other_members_still_only_read(admin, member, chart, all_teams):
    body = client_for(admin, all_teams["company"]).get("/chart/?all=1").content.decode()
    for title in OUTSIDE + sorted(KY):
        assert title in body
    assert "Drop here to make it a top-level seat" in body
    kim = client_for(member, all_teams["company"]).get("/chart/?all=1").content.decode()
    assert "Visionary" in kim and "Drop here" not in kim and 'draggable="true"' not in kim
    assert post(client_for(member), f"/chart/seats/{chart['ky_sup'].pk}/panel/", {"title": "x"}).status_code == 403


def test_a_manager_of_a_site_does_not_become_a_manager_of_another(jacob, chart, all_teams):
    all_teams["lr"].managers.add(make_user("lee2@steuartnutrition.com", "Lee Two", teams=[all_teams["lr"]]))
    assert access.managed_team_ids(jacob) == {all_teams["ky"].pk}


# ---- reading and editing seats outside the site -------------------------------------------------------

@pytest.mark.parametrize("key", ["ceo", "ops", "lr_pm", "mb_pm"])
def test_seats_outside_the_site_do_not_exist_for_a_site_manager(jacob, chart, key):
    c = client_for(jacob)
    seat = chart[key]
    assert c.get(f"/chart/seats/{seat.pk}/panel/").status_code == 404
    assert c.get(f"/chart/seats/{seat.pk}/").status_code == 404
    assert post(c, f"/chart/seats/{seat.pk}/panel/", {"title": "Hacked", "status": "open"}).status_code == 404
    assert post(c, f"/chart/seats/{seat.pk}/", {"title": "Hacked"}).status_code == 404
    assert post(c, f"/chart/seats/{seat.pk}/panel/", {"delete": "1"}).status_code == 404
    assert post(c, f"/chart/seats/{seat.pk}/move/", {"parent": chart["ky_pm"].pk}).status_code == 404
    seat.refresh_from_db()
    assert seat.title != "Hacked" and Seat.objects.filter(pk=seat.pk).exists()


def test_a_site_manager_can_mark_a_seat_filled_and_edit_it(jacob, chart):
    c = client_for(jacob)
    seat = chart["ky_op"]
    r = post(c, f"/chart/seats/{seat.pk}/panel/", {"title": "Operator", "status": "filled", "person_name": "New Hire", "parent": chart["ky_sup"].pk,
                                                 "roles": "Run the line\nClean up", "agency": "on"})
    assert r.status_code == 204
    seat.refresh_from_db()
    assert (seat.status, seat.person_name, seat.title, seat.agency) == ("filled", "New Hire", "Operator", True)
    assert seat.team.slug == "kentucky" and seat.parent_id == chart["ky_sup"].pk


def test_a_site_manager_can_take_people_off_a_seat_without_deleting_them(jacob, member, chart):
    c = client_for(jacob)
    seat = chart["ky_sup"]
    r = post(c, f"/chart/seats/{seat.pk}/panel/", {"title": seat.title, "person": "", "person_name": "", "status": "open", "parent": chart["ky_pm"].pk})
    assert r.status_code == 204
    seat.refresh_from_db()
    member.refresh_from_db()
    assert seat.person_id is None and seat.display_status == "open"
    assert member.is_active and type(member).objects.filter(pk=member.pk).exists()
    gone = chart["ky_qa"]
    post(c, f"/chart/seats/{gone.pk}/panel/", {"title": gone.title, "person": "", "person_name": "", "status": "open", "parent": chart["ky_pm"].pk})
    gone.refresh_from_db()
    assert gone.holder == ""


def test_a_site_manager_cannot_set_the_team_of_a_seat(jacob, chart, all_teams):
    seat = chart["ky_op"]
    post(client_for(jacob), f"/chart/seats/{seat.pk}/panel/", {"title": "Op", "status": "open", "parent": chart["ky_sup"].pk, "team": all_teams["company"].pk})
    seat.refresh_from_db()
    assert seat.team_id == all_teams["ky"].pk


# ---- reparenting is held inside the site ----------------------------------------------------------------

def test_a_seat_can_move_within_the_site(jacob, chart):
    r = post(client_for(jacob), f"/chart/seats/{chart['ky_op'].pk}/move/", {"parent": chart["ky_qa"].pk})
    assert r.status_code == 200
    chart["ky_op"].refresh_from_db()
    assert chart["ky_op"].parent_id == chart["ky_qa"].pk


@pytest.mark.parametrize("target", ["ceo", "ops", "lr_pm", "mb_pm"])
def test_a_seat_cannot_be_moved_onto_a_seat_outside_the_site(jacob, chart, target):
    r = post(client_for(jacob), f"/chart/seats/{chart['ky_sup'].pk}/move/", {"parent": chart[target].pk})
    assert r.status_code in (403, 404)
    chart["ky_sup"].refresh_from_db()
    assert chart["ky_sup"].parent_id == chart["ky_pm"].pk


def test_a_seat_cannot_be_made_top_level_and_the_site_root_cannot_move(jacob, chart):
    c = client_for(jacob)
    assert post(c, f"/chart/seats/{chart['ky_sup'].pk}/move/", {"parent": ""}).status_code == 403
    assert post(c, f"/chart/seats/{chart['ky_pm'].pk}/move/", {"parent": chart["ky_sup"].pk}).status_code == 403
    assert post(c, f"/chart/seats/{chart['ky_pm'].pk}/move/", {"parent": ""}).status_code == 403
    chart["ky_pm"].refresh_from_db()
    assert chart["ky_pm"].parent_id == chart["ops"].pk


def test_moves_that_make_a_cycle_are_refused(jacob, chart):
    r = post(client_for(jacob), f"/chart/seats/{chart['ky_sup'].pk}/move/", {"parent": chart["ky_op"].pk})
    assert r.status_code == 400


def test_the_seat_form_cannot_reparent_out_of_the_site_either(jacob, chart):
    c = client_for(jacob)
    seat = chart["ky_sup"]
    r = post(c, f"/chart/seats/{seat.pk}/panel/", {"title": seat.title, "status": "filled", "parent": chart["ops"].pk})
    assert r.status_code == 422
    r = post(c, f"/chart/seats/{seat.pk}/panel/", {"title": seat.title, "status": "filled", "parent": ""})
    assert r.status_code == 422
    seat.refresh_from_db()
    assert seat.parent_id == chart["ky_pm"].pk
    root = chart["ky_pm"]
    post(c, f"/chart/seats/{root.pk}/panel/", {"title": "Plant Manager", "status": "filled", "parent": chart["ky_sup"].pk})
    root.refresh_from_db()
    assert root.title == "Plant Manager" and root.parent_id == chart["ops"].pk  # edited, but still under Operations


def test_the_no_js_seat_page_follows_the_same_rules(jacob, chart):
    c = client_for(jacob)
    seat = chart["ky_sup"]
    r = post(c, f"/chart/seats/{seat.pk}/", {"title": seat.title, "status": "filled", "parent": chart["ceo"].pk})
    assert r.status_code == 200  # form re-shown with an error
    seat.refresh_from_db()
    assert seat.parent_id == chart["ky_pm"].pk
    r = post(c, f"/chart/seats/{seat.pk}/", {"title": "Lead", "status": "filled", "parent": chart["ky_pm"].pk})
    assert r.status_code == 302
    seat.refresh_from_db()
    assert seat.title == "Lead"


# ---- adding and removing seats --------------------------------------------------------------------------

def test_a_new_seat_goes_under_a_site_seat_and_takes_its_team(jacob, chart):
    c = client_for(jacob)
    r = post(c, "/chart/seats/panel/", {"title": "Maintenance", "status": "future", "parent": chart["ky_pm"].pk})
    assert r.status_code == 200
    new = Seat.objects.get(title="Maintenance")
    assert new.team.slug == "kentucky" and new.parent_id == chart["ky_pm"].pk


@pytest.mark.parametrize("parent", ["ceo", "lr_pm", None])
def test_a_new_seat_cannot_go_outside_the_site(jacob, chart, parent):
    data = {"title": "Sneaky", "status": "open"}
    if parent:
        data["parent"] = chart[parent].pk
    r = post(client_for(jacob), "/chart/seats/panel/", data)
    assert r.status_code == 200 and not Seat.objects.filter(title="Sneaky").exists()


def test_a_site_manager_can_remove_inner_seats_but_not_the_site_root(jacob, chart):
    c = client_for(jacob)
    assert post(c, f"/chart/seats/{chart['ky_pm'].pk}/panel/", {"delete": "1"}).status_code == 403
    assert post(c, f"/chart/seats/{chart['ky_sup'].pk}/panel/", {"delete": "1"}).status_code == 200
    assert not Seat.objects.filter(pk=chart["ky_sup"].pk).exists()
    chart["ky_op"].refresh_from_db()
    assert chart["ky_op"].parent_id == chart["ky_pm"].pk  # its reports move up inside the site


# ---- admins are unchanged ------------------------------------------------------------------------------

def test_admin_can_still_do_everything(admin, chart, all_teams):
    c = client_for(admin, all_teams["company"])
    assert post(c, f"/chart/seats/{chart['ky_sup'].pk}/move/", {"parent": chart['lr_pm'].pk}).status_code == 200
    assert post(c, f"/chart/seats/{chart['ky_sup'].pk}/move/", {"parent": ""}).status_code == 200
    assert post(c, f"/chart/seats/{chart['ceo'].pk}/panel/", {"title": "CEO", "status": "filled", "team": all_teams["company"].pk}).status_code == 204
    assert post(c, f"/chart/seats/{chart['ky_pm'].pk}/panel/", {"delete": "1"}).status_code == 200


def test_a_manager_who_is_also_an_admin_is_not_limited(admin, chart, all_teams):
    all_teams["ky"].managers.add(admin)
    assert not access.is_site_scoped(admin)
    assert "Visionary" in client_for(admin, all_teams["company"]).get("/chart/?all=1").content.decode()


# ---- the same people shown elsewhere do not leak the company chart -----------------------------------

def test_person_and_dashboard_pages_hide_seats_outside_the_site(jacob, admin, other, chart, cur_q):
    c = client_for(jacob)
    page = c.get(f"/people/{admin.pk}/").content.decode()
    assert "Visionary" not in page and "Mabel Plant Manager" not in page
    page = c.get(f"/people/{other.pk}/dashboard/").content.decode()
    assert "Operations Director" not in page and "Le Roy Plant Manager" not in page
    page = c.get(f"/people/{jacob.pk}/").content.decode()
    assert "Kentucky Plant Manager" in page and "Operations Director" not in page and "reports to" not in page
    home = c.get("/").content.decode()
    assert "Kentucky Plant Manager" in home and "reports to Operations" not in home


def test_people_list_and_picker_hide_outside_seat_titles(jacob, admin, other, chart, cur_q, all_teams):
    c = client_for(jacob, all_teams["company"])
    for path in ("/people/?all=1", "/"):
        body = c.get(path).content.decode()
        assert "Visionary" not in body and "Operations Director" not in body and "Le Roy Plant Manager" not in body, path
    assert "Visionary" in client_for(admin, all_teams["company"]).get("/people/?all=1").content.decode()


# ---- API and MCP ---------------------------------------------------------------------------------------

def api(raw, method, path, body=None):
    from django.test import Client

    kwargs = {"content_type": "application/json", **bearer(raw)}
    c = Client()
    fn = getattr(c, method.lower())
    return fn(f"/api/v1/{path}", json.dumps(body), **kwargs) if body is not None else fn(f"/api/v1/{path}", **bearer(raw))


def test_rest_chart_lists_only_the_site(jacob, chart):
    _, raw = ApiToken.issue(jacob, "rw")
    data = api(raw, "GET", "chart").json()["data"]
    assert data["scoped"] is True and data["count"] == 4
    assert {s["title"] for s in data["seats"]} == KY
    text = json.dumps(data)
    for title in OUTSIDE:
        assert title not in text
    root = next(s for s in data["seats"] if s["title"] == "Kentucky Plant Manager")
    assert root["reports_to"] is None and root["can_edit"] is True
    assert api(raw, "GET", "chart?team=company").json()["data"]["count"] == 0
    assert api(raw, "GET", "chart?status=open").json()["data"]["count"] == 1


def test_rest_site_manager_can_update_assign_and_unassign(jacob, member, chart):
    token, raw = ApiToken.issue(jacob, "rw")
    op = chart["ky_op"].pk
    r = api(raw, "PATCH", f"chart/seats/{op}", {"status": "future"})
    assert r.status_code == 200 and r.json()["data"]["status"] == "future"
    r = api(raw, "PUT", f"chart/seats/{op}/holder", {"person": member.email})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["holder"]["email"] == member.email and data["status"] == "filled"
    r = api(raw, "DELETE", f"chart/seats/{op}/holder")
    assert r.status_code == 200 and r.json()["data"]["holder"] is None and r.json()["data"]["display_status"] == "open"
    member.refresh_from_db()
    assert member.is_active
    named = api(raw, "PUT", f"chart/seats/{op}/holder", {"person_name": "Walk-in Wes"}).json()["data"]
    assert named["holder_name"] == "Walk-in Wes"
    actions = list(AuditLog.objects.filter(user=jacob).order_by("id").values_list("action", flat=True))
    assert actions == ["seat.update", "seat.assign", "seat.unassign", "seat.assign"]
    entry = AuditLog.objects.filter(action="seat.unassign").get()
    assert entry.token == token and entry.object_id == str(op)


@pytest.mark.parametrize("key", ["ceo", "ops", "lr_pm", "mb_pm"])
def test_rest_cannot_touch_seats_outside_the_site(jacob, chart, key):
    _, raw = ApiToken.issue(jacob, "rw")
    seat = chart[key]
    for method, path, body in (
        ("PATCH", f"chart/seats/{seat.pk}", {"status": "open"}),
        ("PUT", f"chart/seats/{seat.pk}/holder", {"person_name": "Mallory"}),
        ("DELETE", f"chart/seats/{seat.pk}/holder", None),
    ):
        r = api(raw, method, path, body)
        assert r.status_code == 400 and "No seat" in r.json()["error"], (method, path)
    seat.refresh_from_db()
    assert seat.person_name == "" and seat.status == Seat.FILLED
    assert not AuditLog.objects.filter(user=jacob).exists()


def test_read_only_token_reads_the_site_but_cannot_write(jacob, chart):
    _, raw = ApiToken.issue(jacob, "ro", can_write=False)
    assert api(raw, "GET", "chart").json()["data"]["count"] == 4
    op = chart["ky_op"].pk
    for method, path, body in (("PATCH", f"chart/seats/{op}", {"status": "filled"}), ("PUT", f"chart/seats/{op}/holder", {"person_name": "x"}),
                               ("DELETE", f"chart/seats/{op}/holder", None)):
        assert api(raw, method, path, body).status_code == 403
    assert not AuditLog.objects.exists()
    chart["ky_op"].refresh_from_db()
    assert chart["ky_op"].status == Seat.OPEN


def test_other_members_tokens_cannot_edit_seats_and_admin_tokens_can(member, admin, chart):
    _, kim = ApiToken.issue(member, "rw")
    assert api(kim, "PATCH", f"chart/seats/{chart['ky_op'].pk}", {"status": "filled"}).status_code == 403
    assert api(kim, "GET", "chart").json()["data"]["count"] == 8  # members still read the whole chart, as on the web
    _, ada = ApiToken.issue(admin, "rw")
    assert api(ada, "GET", "chart").json()["data"]["count"] == 8
    assert api(ada, "PATCH", f"chart/seats/{chart['ceo'].pk}", {"status": "future"}).status_code == 200


def test_bad_input_is_a_clear_error(jacob, chart):
    _, raw = ApiToken.issue(jacob, "rw")
    op = chart["ky_op"].pk
    assert api(raw, "PATCH", f"chart/seats/{op}", {"status": "bogus"}).status_code == 400
    assert api(raw, "PATCH", f"chart/seats/{op}", {}).status_code == 400
    assert api(raw, "PUT", f"chart/seats/{op}/holder", {}).status_code == 400
    assert api(raw, "PUT", f"chart/seats/{op}/holder", {"person": "nobody@steuartnutrition.com"}).status_code == 400
    assert api(raw, "PATCH", "chart/seats/999999", {"status": "open"}).status_code == 400


def test_mcp_exposes_the_chart_tools_and_hides_writes_from_read_only_tokens(jacob, chart):
    _, rw = ApiToken.issue(jacob, "rw")
    _, ro = ApiToken.issue(jacob, "ro", can_write=False)
    rw_tools = {t["name"] for t in rpc(rw, "tools/list").json()["result"]["tools"]}
    ro_tools = {t["name"] for t in rpc(ro, "tools/list").json()["result"]["tools"]}
    chart_tools = {"get_chart", "update_seat", "assign_seat_holder", "unassign_seat_holder"}
    assert chart_tools <= rw_tools and ro_tools & chart_tools == {"get_chart"}
    got = rpc(rw, "tools/call", {"name": "get_chart", "arguments": {}}).json()["result"]
    seats = json.loads(got["content"][0]["text"])["seats"]
    assert {s["title"] for s in seats} == KY
    ok = rpc(rw, "tools/call", {"name": "update_seat", "arguments": {"seat_id": chart["ky_op"].pk, "status": "filled"}}).json()["result"]
    assert not ok.get("isError")
    bad = rpc(rw, "tools/call", {"name": "update_seat", "arguments": {"seat_id": chart["ceo"].pk, "status": "open"}}).json()["result"]
    assert bad["isError"] is True
    denied = rpc(ro, "tools/call", {"name": "update_seat", "arguments": {"seat_id": chart["ky_op"].pk, "status": "open"}}).json()["result"]
    assert denied["isError"] is True


def test_my_90_does_not_list_seats_outside_the_site(jacob, admin, chart):
    _, raw = ApiToken.issue(jacob, "rw")
    r = rpc(raw, "tools/call", {"name": "my_90", "arguments": {"person": admin.email}}).json()["result"]
    assert json.loads(r["content"][0]["text"])["seats"] == []
    mine = json.loads(rpc(raw, "tools/call", {"name": "my_90", "arguments": {}}).json()["result"]["content"][0]["text"])
    assert [s["title"] for s in mine["seats"]] == ["Kentucky Plant Manager"]


# ---- granting it ---------------------------------------------------------------------------------------

def test_grant_command_is_idempotent_and_reports_the_scope(all_teams, chart, member):
    out = StringIO()
    call_command("grant_site_manager", member.email, "kentucky", stdout=out)
    call_command("grant_site_manager", member.email, "kentucky", stdout=out)
    assert all_teams["ky"].managers.filter(pk=member.pk).count() == 1
    text = out.getvalue()
    assert "4 seat(s) in scope" in text and "top of the site: Kentucky Plant Manager" in text
    assert access.is_site_scoped(type(member).objects.get(pk=member.pk))
    call_command("grant_site_manager", member.email, "kentucky", "--revoke", stdout=out)
    assert not all_teams["ky"].managers.filter(pk=member.pk).exists()


def test_grant_command_warns_about_seats_that_hang_under_the_site_but_are_not_in_it(all_teams, chart, member):
    stray = Seat.objects.create(title="Floating Contractor", parent=chart["ky_pm"], team=None)
    out = StringIO()
    call_command("grant_site_manager", member.email, "kentucky", stdout=out)
    assert "Floating Contractor" in out.getvalue() and "not in scope" in out.getvalue()
    assert stray.team_id is None
