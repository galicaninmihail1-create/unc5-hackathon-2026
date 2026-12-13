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
        assert (
            command(owner, exports, "not-consent", format="json", explicit_consent=1).status_code
            == 422
        )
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
        for i, bad in enumerate((1, "true", None, False)):
            assert (
                command(
                    owner, endpoint, f"deny-{i}", **(args | {"explicit_consent": bad})
                ).status_code
                == 422
            )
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


def preferences(client, path, key="prefs", format_="json"):
    receipt = require(
        command(
            client,
            path + "/data/exports",
            key,
            format=format_,
            explicit_consent=True,
            sections=["direction_preferences"],
        ),
        201,
    )
    return path + "/data/exports/" + receipt["export_id"] + "/download"


def test_selective_direction_transfer_copies_only_chosen_declarations(settings):
    from test_execution import materialize

    app = create_app(settings)
    with browser(app) as lead, browser(app) as peer, browser(app) as mentor:
        for i, client in enumerate((lead, peer, mentor)):
            register(client, f"participant{i}")
        source, _, (task, _) = materialize(lead, member=peer, mentor=mentor)
        target = create(lead, "Target")
        joined(lead, peer, target)
        endpoint = source + "/skills/me/competence"
        declaration = dict(
            task_id=task["id"],
            expected_version=0,
            familiarity="some",
            depth="hint",
            explicit_consent=True,
        )
        changed = require(lead.put(endpoint, json=declaration), 200)
        direction = changed["direction"].casefold()
        download = preferences(lead, source)
        first = require(lead.get(download), 200)
        assert set(first) == {"scope", "direction_preferences"}
        (record,) = first["direction_preferences"]
        assert (record["basis"], record["version"], record["direction"]) == (
            "declared",
            1,
            direction,
        )
        assert task["id"] not in str(first) and "PRIVATE" not in str(first)
        for reader in (peer, mentor):
            assert reader.get(download).status_code == 404
        assert require(peer.get(preferences(peer, source)), 200)["direction_preferences"] == []
        url = target + "/data/transfers"
        option = dict(
            direction=direction.upper(), source_version=1, expected_version=0, fields=["depth"]
        )
        request = dict(
            source_project_id=source.rsplit("/", 1)[1],
            source_version=1,
            expected_version=0,
            explicit_consent=True,
            directions=[option],
        )
        for i, fields in enumerate((["history"], ["personal_memory"], ["confirmed_work"], [])):
            invalid = request | {"directions": [option | {"fields": fields}]}
            assert command(lead, url, f"invalid-{i}", **invalid).status_code == 422
        duplicate = request | {"directions": [option, option | {"direction": direction}]}
        assert command(lead, url, "duplicate", **duplicate).status_code == 422
        assert command(peer, url, "other", **request).status_code == 409
        assert (
            command(lead, url, "no", **(request | {"explicit_consent": False})).status_code == 422
        )
        refused = request | {"source_tools": {"cursor": 1}, "target_tools": {"cursor": 0}}
        assert command(lead, url, "missing-tool", **refused).status_code == 409
        assert require(lead.get(preferences(lead, target)), 200)["direction_preferences"] == []
        first_move = require(command(lead, url, "depth", **request), 200)
        assert first_move == {"directions": {direction: 1}, "fields": [], "tools": [], "version": 0}
        assert require(command(lead, url, "depth", **request), 200) == first_move
        assert command(lead, url, "stale-target", **request).status_code == 409
        after = preferences(lead, target, "depth-only")
        (moved,) = require(lead.get(after), 200)["direction_preferences"]
        assert (moved["familiarity"], moved["depth"]) == ("unknown", "hint")
        require(
            lead.put(
                endpoint,
                json=declaration
                | {"expected_version": 1, "familiarity": "familiar", "depth": "practice"},
            ),
            200,
        )
        assert lead.get(download).status_code == 409
        assert lead.get(after).status_code == 200
        update = option | {"expected_version": 1, "fields": ["familiarity"]}
        assert (
            command(lead, url, "stale-source", **(request | {"directions": [update]})).status_code
            == 409
        )
        request["directions"] = [update | {"source_version": 2}]
        assert command(lead, url, "depth", **request).status_code == 409
        assert require(command(lead, url, "self-assessment", **request), 200)["directions"] == {
            direction: 2
        }
        assert lead.get(after).status_code == 409
        current = require(lead.get(preferences(lead, target, "latest")), 200)[
            "direction_preferences"
        ]
        assert len(current) == 1 and current[0]["depth"] == "hint"
        assert current[0]["familiarity"] == "familiar" and current[0]["basis"] == "declared"
        assert require(peer.get(preferences(peer, target)), 200)["direction_preferences"] == []
        assert peer.post(source + "/leave").status_code == 204
        assert command(peer, url, "lost-access", **request).status_code == 404


def test_archived_project_keeps_scoped_exports_without_writable_access(settings):
    from test_execution import materialize
    from test_governance import offer
    from test_shared_feedback import final

    app = create_app(settings)
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        register(peer, "peer")
        path, plan, _ = materialize(lead, member=peer)
        assert final(lead, path)["status"] == "accepted"
        archive = offer(
            lead,
            path + "/governance",
            "archive",
            "archive_project",
            {"expected_archive_version": 0},
        )
        assert archive["status"] == "accepted"
        receipt = require(
            command(
                peer,
                path + "/data/exports",
                "read",
                format="markdown",
                explicit_consent=True,
                sections=["work_context"],
            ),
            201,
        )
        route = path + "/data/exports/" + receipt["export_id"]
        response = peer.get(route + "/download")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert plan["id"] in response.text and "PRIVATE" not in response.text
        assert lead.get(route + "/download").status_code == 404
        assert save_skills(peer, path, 1, private_constraints="changed").status_code == 409
        assert peer.delete(route).status_code == 204
        assert peer.get(route + "/download").status_code == 404
