"""Exports use live scope and transfer requires the same user's explicit field choice."""

from test_auth import browser, register
from test_governance import command
from test_lobby import joined, save_skills
from test_memberships import create
from test_planning import create_app
from test_verification import require


def test_private_profile_export_checks_version_recipient_and_revocation(settings):
    app = create_app(settings)
    with browser(app) as owner, browser(app) as member:
        register(owner, "owner")
        register(member, "member")
        path = create(owner)
        joined(owner, member, path)
        require(save_skills(owner, path, private_constraints="Own private note"), 200)
        exports = path + "/data/exports"
        body = {"format": "json", "explicit_consent": True}
        receipt = require(command(owner, exports, "request", **body), 201)
        assert require(command(owner, exports, "request", **body), 201) == receipt
        address = exports + "/" + receipt["export_id"]
        downloaded = owner.get(address + "/download")
        assert require(downloaded, 200)["profile"]["private_constraints"] == "Own private note"
        assert downloaded.headers["cache-control"] == "no-store"
        assert member.get(address + "/download").status_code == 404
        require(save_skills(owner, path, 1, private_constraints="Changed private note"), 200)
        assert owner.get(address + "/download").status_code == 409
        fresh = require(
            command(owner, exports, "markdown", format="markdown", explicit_consent=True), 201
        )
        markdown = exports + "/" + fresh["export_id"]
        assert owner.get(markdown + "/download").headers["content-disposition"].endswith('.md"')
        assert owner.delete(markdown).status_code == 204
        assert owner.get(markdown + "/download").status_code == 404


def test_selective_profile_transfer_keeps_destination_private_inputs(settings):
    app = create_app(settings)
    with browser(app) as owner:
        register(owner, "owner")
        src, dst = create(owner, "Source"), create(owner, "Destination")
        profile = require(
            save_skills(
                owner,
                src,
                preferred_directions=["DevOps"],
                private_constraints="Source private field",
            ),
            200,
        )
        require(save_skills(owner, dst, private_constraints="Destination private field"), 200)
        args = {
            "source_project_id": src.rsplit("/", 1)[-1],
            "source_version": profile["version"],
            "expected_version": 1,
            "fields": ["preferred_directions"],
            "explicit_consent": True,
        }
        endpoint = dst + "/data/transfers"
        result = require(command(owner, endpoint, "transfer", **args), 200)
        assert result["fields"] == ["preferred_directions"]
        assert require(command(owner, endpoint, "transfer", **args), 200) == result
        data = require(owner.get(dst + "/skills/me"), 200)["data"]
        assert data["preferred_directions"] == ["DevOps"]
        assert data["private_constraints"] == "Destination private field"


def test_private_export_is_bound_to_current_history_and_consent(settings):
    from test_conversations import messages, send, spaces
    from test_hako_dialogue import setup_dialogue
    from test_hako_memory_runtime import decide, propose

    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        lead_private = messages(path, spaces(lead, path)["private"])
        owner_private = messages(path, spaces(member, path)["private"])
        require(send(lead, lead_private, "secret", "Unshared other participant text"), 201)
        item, _ = propose(member, path, owner_private, fake, worker)
        consent = require(decide(member, path, item, "accept", "consent"), 200)
        exports = path + "/data/exports"
        request = {
            "format": "json",
            "explicit_consent": True,
            "sections": ["personal_history", "personal_memory"],
        }
        exported = require(command(member, exports, "open", **request), 201)
        download = f"{exports}/{exported['export_id']}/download"
        body = require(member.get(download), 200)
        assert [row["id"] for row in body["personal_memory"]] == [item["id"]]
        assert "profile" not in body and "Unshared other participant" not in str(body)
        assert lead.get(download).status_code == 404
        assert (
            command(member, exports, "open", **(request | {"sections": ["profile"]})).status_code
            == 409
        )
        require(decide(member, path, consent, "revoke", "revoke"), 200)
        assert member.get(download).status_code == 409
        replacement = require(command(member, exports, "next", **request), 201)
        renewed = require(member.get(f"{exports}/{replacement['export_id']}/download"), 200)
        assert renewed["personal_memory"] == []
        assert "Unshared other participant" not in str(renewed)


def test_selective_tool_transfer_requires_both_versions_and_a_local_declaration(settings):
    app = create_app(settings)
    with browser(app) as user:
        register(user, "user")
        source, target = create(user, "Source"), create(user, "Target")
        require(
            user.put(
                source + "/skills/me/tools/cursor",
                json={"expected_version": 0, "availability": "available", "access": "paid"},
            ),
            200,
        )
        request = {
            "source_project_id": source.rsplit("/", 1)[-1],
            "source_version": 0,
            "expected_version": 0,
            "source_tools": {"cursor": 1},
            "target_tools": {"cursor": 0},
            "explicit_consent": True,
        }
        address = target + "/data/transfers"
        assert (
            command(
                user, address, "stale", **(request | {"source_tools": {"cursor": 9}})
            ).status_code
            == 409
        )
        moved = require(command(user, address, "selected", **request), 200)
        assert moved == {"version": 0, "fields": [], "tools": ["cursor"]}
        assert require(command(user, address, "selected", **request), 200) == moved
        item = next(
            row
            for row in require(user.get(target + "/skills/me/tools"), 200)
            if row["id"] == "cursor"
        )
        assert (item["availability"], item["access"], item["version"]) == ("unknown", "unknown", 1)


def test_work_export_rechecks_authorization_and_excludes_all_chat(settings):
    from test_conversations import messages, send, spaces
    from test_execution import decision, materialize, route

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        for i, client in enumerate((lead, member, mentor)):
            register(client, f"persona{i}")
        path, approved, (root, child) = materialize(lead, member=member, mentor=mentor)
        private = messages(path, spaces(lead, path)["private"])
        team = messages(path, spaces(lead, path)["team"])
        for url in (private, team):
            require(send(lead, url, "transcript", "CHAT_IS_OUTSIDE_WORK_EXPORT"), 201)
        address = path + "/data/exports"
        request = {"format": "json", "explicit_consent": True, "sections": ["work_context"]}
        assert command(mentor, address, "scoped-mentor", **request).status_code == 404

        ready = require(command(member, address, "work", **request), 201)
        url = f"{address}/{ready['export_id']}/download"
        body = require(member.get(url), 200)
        assert set(body) == {"scope", "work_context"}
        snapshot = body["work_context"]
        assert snapshot["plan_id"] == approved["id"]
        assert {task["id"] for task in snapshot["tasks"]} == {root["id"], child["id"]}
        assert snapshot["requirements"] and snapshot["schedule"]["submission_deadline"]
        assert "CHAT_IS_OUTSIDE_WORK_EXPORT" not in str(body)
        assert lead.get(url).status_code == 404

        require(decision(lead, route(path, root), "defer", 1), 200)
        assert member.get(url).status_code == 409
        fresh = require(command(member, address, "work-fresh", **request), 201)
        assert require(member.get(f"{address}/{fresh['export_id']}/download"), 200)
        assert member.post(path + "/leave").status_code == 204
        assert member.get(f"{address}/{fresh['export_id']}/download").status_code == 404
