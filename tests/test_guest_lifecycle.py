"""One invitation identity survives recovery and explicit creation of a new account."""

from concurrent.futures import ThreadPoolExecutor

from test_auth import ROOT, browser, credentials, register
from test_conversations import messages, require, send, spaces
from test_governance import action, offer, votes
from test_hako_dialogue import setup_dialogue
from test_memberships import accept, approve, create, invite

from backend.account_lifecycle import export_registry

GUEST = ROOT + "/auth/guest"


def entry(client, token):
    return client.post(GUEST, json={"invitation_token": token, "display_name": "Guest contributor"})


def test_guest_recovery_binding_acl_and_history(settings):
    app, jobs, _, _ = setup_dialogue(settings)
    with (
        browser(app) as lead,
        browser(app) as guest,
        browser(app) as stranger,
        browser(app) as recovered,
        browser(app) as fresh,
    ):
        register(lead, "lead")
        path = create(lead)
        lead_team = messages(path, spaces(lead, path)["team"])
        require(send(lead, lead_team, "before", "Not for a later admission"), 201)
        mentoring = invite(lead, path, "mentor")["token"]
        assert entry(stranger, mentoring).status_code == 404
        token = invite(lead, path, "member")["token"]
        response = entry(guest, token)
        joined = require(response, 201)
        identity, membership = joined["id"], joined["membership_id"]
        recovery = joined["recovery_secret"]
        assert joined["state"] == "pending" and response.headers["cache-control"] == "no-store"
        assert guest.get(path).status_code == 404
        assert entry(guest, token).status_code == 409
        assert stranger.post(GUEST + "/recover", json={"recovery_secret": token}).status_code == 404
        require(approve(lead, path, {"id": membership}))
        assert accept(guest, {"token": mentoring}).status_code == 404
        assert (
            guest.post(ROOT + "/personal-projects", json={"name": "Own project"}).status_code == 403
        )
        assert guest.post(ROOT + "/projects", json={"name": "Team project"}).status_code == 403
        governance = path + "/governance"
        candidate = offer(
            lead,
            governance,
            "guest-owner",
            "ownership",
            {"recipient_id": membership, "reason": "Request ownership"},
        )
        candidate = votes([lead, guest], governance, candidate, ["yes", "yes"], "guest")
        assert action(guest, governance, candidate, "responsibility", "ownership")[
            "error_code"
        ] == ("registered_account_required")

        scopes = spaces(guest, path)
        private = messages(path, scopes["private"])
        team = messages(path, scopes["team"])
        assert require(guest.get(team))["messages"] == []
        own_message = require(send(guest, private, "mine", "My personal guest history"), 201)
        proof = require(recovered.post(GUEST + "/recover", json={"recovery_secret": recovery}))
        assert proof["id"] == identity and proof["recovery_secret"] != recovery
        assert guest.get(ROOT + "/auth/me").status_code == 401
        assert (
            stranger.post(GUEST + "/recover", json={"recovery_secret": recovery}).status_code == 404
        )
        current = {"recovery_secret": proof["recovery_secret"]}
        assert require(recovered.get(private))["messages"] == [own_message]

        with jobs.database.transaction() as repo:
            saved = repo.connection.execute(
                "SELECT recovery_hash FROM guest_identities WHERE user_id=?", (identity,)
            ).fetchone()[0]
            assert len(saved) == 64 and saved != proof["recovery_secret"]

        request = credentials("lead") | current | {"explicit_consent": True}
        assert recovered.post(GUEST + "/register", json=request).status_code == 409
        assert require(recovered.get(GUEST)) == {"guest": True}
        assert (
            recovered.post(
                ROOT + "/auth/register", json=credentials("unlinked") | {"display_name": "Unlinked"}
            ).status_code
            == 409
        )
        request["username"] = "bound"
        assert require(recovered.post(GUEST + "/register", json=request)) == {"guest": False}
        assert require(recovered.get(ROOT + "/auth/me"))["id"] == identity
        assert require(recovered.get(private))["messages"] == [own_message]
        matches = [
            row for row in require(lead.get(path + "/members")) if row["user_id"] == identity
        ]
        assert [(row["id"], row["state"], row["role"]) for row in matches] == [
            (membership, "active", "member")
        ]
        assert stranger.post(GUEST + "/recover", json=current).status_code == 404
        assert (
            require(fresh.post(ROOT + "/auth/login", json=credentials("bound")))["id"] == identity
        )
        own = require(fresh.post(ROOT + "/personal-projects", json={"name": "Bound project"}), 201)
        assert own["id"] != joined["project_id"]
        with jobs.database.transaction() as repo:
            assert repo.connection.execute(
                "SELECT count(*) FROM project_memberships WHERE project_id=? AND user_id=?",
                (joined["project_id"], identity),
            ).fetchone() == (1,)


def test_one_use_guest_redemption_revoke_and_delete(settings):
    app, jobs, _, _ = setup_dialogue(settings)
    with (
        browser(app) as lead,
        browser(app) as first,
        browser(app) as second,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        register(lead, "lead")
        path = create(lead)
        token = require(
            lead.post(path + "/invitations", json={"role": "member", "max_uses": 1}), 201
        )["token"]
        clients = first, second
        pending = [pool.submit(entry, client, token) for client in clients]
        responses = [future.result(timeout=10) for future in pending]
        assert sorted(response.status_code for response in responses) == [201, 404]
        index = [response.status_code for response in responses].index(201)
        winner, old = clients[index], clients[1 - index]
        accepted = responses[index].json()
        require(approve(lead, path, {"id": accepted["membership_id"]}))
        secret = {"recovery_secret": accepted["recovery_secret"]}
        assert winner.post(GUEST + "/revoke-sessions", json=secret).status_code == 204
        assert winner.get(path).status_code == 401
        recovered = require(old.post(GUEST + "/recover", json=secret))
        assert old.get(path).status_code == 200
        assert lead.delete(f"{path}/members/{accepted['membership_id']}").status_code == 204
        assert old.get(path).status_code == 404
        assert (
            old.request(
                "DELETE",
                GUEST,
                json={"recovery_secret": recovered["recovery_secret"], "confirm_deletion": True},
            ).status_code
            == 204
        )
        assert (
            winner.post(
                GUEST + "/recover", json={"recovery_secret": recovered["recovery_secret"]}
            ).status_code
            == 404
        )
        assert export_registry(jobs.database)["accounts"][0]["user_id"] == accepted["id"]
