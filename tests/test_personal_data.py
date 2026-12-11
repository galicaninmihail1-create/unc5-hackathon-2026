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
