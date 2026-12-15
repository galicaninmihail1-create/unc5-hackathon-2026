import hashlib
import io
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from test_auth import ROOT, browser, register
from test_lobby import confirm, snapshot
from test_memberships import accept, approve, create, invite

from backend.api.auth import COOKIE
from backend.database import store
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.lobby import LOBBY_SCHEMA
from backend.database.membership import MEMBERSHIP_SCHEMA
from backend.database.store import SCHEMA, Database
from backend.main import create_app
from backend.services import case_documents


def pdf(text=None, trailing_blank=False):
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    if text is not None:
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 14 Tf 50 350 Td ({text}) Tj ET".encode())
        page.replace_contents(content)
    if trailing_blank:
        writer.add_blank_page(width=400, height=400)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def docx(main=None, extra=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/word/document.xml" ContentType="'
            + case_documents.WORD_MIME
            + '"/></Types>',
        )
        z.writestr(
            "word/document.xml",
            main
            or (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>First</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Second</w:t></w:r></w:p></w:body></w:document>"
            ),
        )
        for name, value in (extra or {}).items():
            z.writestr(name, value)
    return out.getvalue()


def upload(client, path, name, data, version=0):
    return client.post(
        path + "/case/upload",
        data={"expected_version": str(version)},
        files={"file": (name, data, "application/octet-stream")},
    )


def manual(client, path, text="Deliver a README. Usability: 20% and 5 points.", version=0):
    response = client.post(path + "/case/manual", json={"expected_version": version, "text": text})
    assert response.status_code == 201, response.text
    return response.json()


def source(case, quote="Deliver a README.", **changes):
    first = case["text"].index(quote)
    return {
        "case_version_id": case["id"],
        "quote": quote,
        "start": first,
        "end": first + len(quote),
    } | changes


def item(case, **changes):
    return {
        "description": "Deliver a README",
        "category": "deliverable",
        "origin": "organizer",
        "mandatory": True,
        "source": source(case),
        "review_status": "confirmed",
    } | changes


def draft(client, path, case, items, version=0, reason=""):
    return client.put(
        path + "/requirements/draft",
        json={
            "case_version_id": case["id"],
            "expected_version": version,
            "items": items,
            "reason": reason,
        },
    )


def publish(client, path, case, version=1, key="approve-1", reason=""):
    return client.post(
        path + "/requirements/approve",
        headers={"Idempotency-Key": key},
        json={
            "case_version_id": case["id"],
            "expected_version": version,
            "reason": reason,
        },
    )


@pytest.mark.parametrize(
    ("name", "raw", "text", "kind"),
    [
        ("case.pdf", pdf("Source PDF"), "Source PDF", "page"),
        ("case.docx", docx(), "First\n\nSecond", "paragraph"),
        ("case.txt", "Текст\r\nкейса".encode("utf-16"), "Текст\nкейса", "text"),
    ],
)
def test_upload_content_and_boundaries(client, project, name, raw, text, kind):
    path = ROOT + "/projects/" + project["id"]
    response = upload(client, path, name, raw)
    assert response.status_code == 201, response.text
    value = response.json()
    assert value["text"] == text
    assert value["sha256"] == hashlib.sha256(raw).hexdigest()
    assert value["extraction_status"] == "ready"
    assert value["segments"][0]["kind"] == kind
    assert value["segments"][-1]["end"] == len(text)
    assert "original" not in value
    db = client.app.state.cases.database
    with db.transaction() as repo:
        assert repo.connection.execute("SELECT original FROM case_versions").fetchone() == (raw,)


@pytest.mark.parametrize(
    ("name", "raw", "error"),
    [
        ("bad.pdf", b"%PDF-1.6\ninvalid", "invalid_document"),
        ("image.pdf", pdf(), "no_text_layer"),
        ("empty.txt", b" \n", "empty_document"),
        ("unknown.txt", b"\x80\x81", "unsupported_encoding"),
        ("long.txt", b"a" * (case_documents.MAX_TEXT + 1), "text_too_large"),
        ("unsafe.docx", docx(extra={"../outside": b"data"}), "invalid_archive"),
        (
            "oversize.docx",
            docx(extra={"large.xml": b"a" * (case_documents.MAX_DOCX_EXPANDED + 1)}),
            "archive_limit",
        ),
        (
            "entity.docx",
            docx(main="<!DOCTYPE x [<!ENTITY a 'test'>]><x>&a;</x>"),
            "invalid_document",
        ),
    ],
    ids=lambda val: f"bytes_{len(val)}" if isinstance(val, bytes) else str(val),
)
def test_extraction_failure_explicit_and_manual_retry(client, project, name, raw, error):
    path = ROOT + "/projects/" + project["id"]
    failure = upload(client, path, name, raw)
    assert failure.status_code == 201
    assert failure.json()["extraction_status"] == "failed"
    assert failure.json()["extraction_error"] == error
    assert failure.json()["text"] == ""
    if error == "no_text_layer":
        assert failure.json()["unreadable_pages"] == [1]
    assert snapshot(client, path)["case_status"] == "failed"
    corrected = manual(client, path, version=1)
    assert corrected["version"] == 2 and corrected["extraction_status"] == "ready"
    older = client.get(path + "/case/versions/" + failure.json()["id"]).json()
    assert older == failure.json()


def test_upload_rejects_mismatched_paths_and_size_without_versions(client, project):
    path = ROOT + "/projects/" + project["id"]
    assert upload(client, path, "bare.pdf", b"plain text").status_code == 415
    assert upload(client, path, "pdf.txt", pdf()).status_code == 415
    assert upload(client, path, "../file.txt", b"text").status_code == 422
    assert upload(client, path, "huge.txt", b"X" * (case_documents.MAX_FILE + 1)).status_code == 413
    assert client.get(path + "/case/versions").json() == []


def test_manual_versions_approval_and_revision_diff(client, project):
    path = ROOT + "/projects/" + project["id"]
    first = manual(client, path)
    assert client.get(path + "/case").json() == first
    assert (
        client.post(
            path + "/case/manual",
            json={
                "text": "Stale edit",
                "expected_version": 0,
            },
        ).status_code
        == 409
    )
    current = draft(client, path, first, [item(first)])
    assert current.status_code == 200
    accepted = publish(client, path, first)
    assert accepted.status_code == 200
    assert publish(client, path, first).json() == accepted.json()
    assert publish(client, path, first, reason="different").json()["error"]["code"] == (
        "idempotency_conflict"
    )
    assert publish(client, path, first, key="other").status_code == 409
    second = manual(client, path, "Deliver a README. Deliver a demo.", 1)
    state = client.get(path + "/requirements").json()
    assert state["needs_review"] and state["approved"] == accepted.json()
    assert snapshot(client, path)["effective_case_version_id"] == first["id"]
    assert publish(client, path, first, key="new-key").status_code == 409
    id_ = current.json()["items"][0]["id"]
    rebase = draft(
        client,
        path,
        second,
        [item(second, id=id_), item(second, source=source(second, "Deliver a demo."))],
        version=1,
        reason="New source",
    )
    assert rebase.status_code == 200
    changes = client.get(path + "/requirements").json()["diff"]
    assert changes == {"changed": [id_], "added": [rebase.json()["items"][1]["id"]], "removed": []}
    latest = publish(client, path, second, version=2, key="approve-2")
    assert latest.status_code == 200
    assert (
        client.get(path + "/requirements/versions/" + accepted.json()["id"]).json()
        == accepted.json()
    )
    assert [v["version"] for v in client.get(path + "/case/versions").json()] == [2, 1]


def test_exact_quote_ranges_classification_and_rubric(client, project):
    path = ROOT + "/projects/" + project["id"]
    case = manual(client, path)
    for forged in (
        source(case) | {"quote": "Invented document"},
        source(case) | {"end": 99_999},
        source(case) | {"start": 2},
        source(case) | {"segment_kind": "page", "segment_index": 1},
    ):
        response = draft(client, path, case, [item(case, source=forged)])
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_source"
    assert draft(client, path, case, [item(case, source=None)]).status_code == 422
    assert draft(client, path, case, [item(case, origin="assumption")]).status_code == 422
    criterion = item(
        case,
        category="judging_criterion",
        source=source(case, "Usability: 20% and 5 points."),
        weight=20,
        points=5,
    )
    assert draft(client, path, case, [criterion | {"weight": 25}]).status_code == 422
    difference = item(
        case, origin="assumption", mandatory=False, review_status="pending", source=None
    )
    clarification = item(
        case,
        source={
            "case_version_id": case["id"],
            "kind": "organizer_clarification",
            "start": 0,
            "end": 12,
            "quote": "Demo offline",
            "clarification_text": "Demo offline",
            "clarification_label": "Organizer Q&A",
        },
    )
    response = draft(client, path, case, [criterion, difference, clarification])
    assert response.status_code == 200
    assert response.json()["items"][0]["source"]["segment_kind"] == "text"
    assert response.json()["items"][1]["review_status"] == "pending"


def test_reject_stale_source_foreign_case_and_pending_mandatory(client, project):
    path = ROOT + "/projects/" + project["id"]
    other = manual(client, create(client, "Other"))
    previous = manual(client, path)
    case = manual(client, path, version=1)
    assert draft(client, path, case, [item(other)]).status_code == 422
    assert draft(client, path, case, [item(previous)]).status_code == 422
    pending = item(case, review_status="pending", source=None)
    assert draft(client, path, case, [pending]).status_code == 200
    response = publish(client, path, case)
    assert (
        response.status_code == 422 and response.json()["error"]["code"] == "mandatory_unreviewed"
    )


def test_concurrent_drafts_and_idempotent_approval(client, project):
    path = ROOT + "/projects/" + project["id"]
    case = manual(client, path)
    barrier = Barrier(2)

    def write(label):
        barrier.wait(timeout=5)
        return draft(client, path, case, [item(case, description=label)])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ("first", "second")))
    assert sorted(result.status_code for result in results) == [200, 409]
    with ThreadPoolExecutor(max_workers=2) as pool:
        approvals = list(pool.map(lambda _: publish(client, path, case), range(2)))
    assert approvals[0].status_code == approvals[1].status_code == 200
    assert approvals[0].json() == approvals[1].json()
    versions = client.get(path + "/requirements/versions").json()
    assert sorted(v["kind"] for v in versions) == ["approved", "draft"]


def test_permissions_lobby_readiness_and_restart(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        case = manual(lead, path)
        assert draft(lead, path, case, [item(case)]).status_code == 200
        pending = accept(member, invite(lead, path)).json()
        assert member.get(path + "/case").status_code == 404
        assert approve(lead, path, pending).status_code == 200
        invited = accept(mentor, invite(lead, path, "mentor")).json()
        assert approve(lead, path, invited).status_code == 200
        from test_shared_feedback import grant_team

        assert mentor.get(path + "/case").status_code == 404
        assert mentor.get(path + "/requirements").status_code == 404
        grant_team(lead, mentor, path)
        assert mentor.get(path + "/case").json() == case
        assert mentor.get(path + "/requirements").json()["draft"] is None
        assert member.get(path + "/requirements").json()["draft"]
        assert publish(member, path, case).status_code == 403
        assert publish(mentor, path, case).status_code == 403
        assert snapshot(lead, path)["requirements_status"] == "draft"
        assert publish(lead, path, case).status_code == 200
        lobby = snapshot(lead, path)
        assert not lobby["ready_for_roles"] and lobby["case_analysis_status"] == "unavailable"
        assert (
            confirm(lead, path, lobby["lobby_version"], "Proceed with current team").status_code
            == 200
        )
        lobby = snapshot(lead, path)
        assert lobby["ready_for_roles"] and not lobby["ready_for_planning"]
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as restarted:
        assert restarted.get(path + "/case").json() == case
        assert snapshot(restarted, path)["ready_for_roles"]


@pytest.mark.parametrize("race", ["revoke", "new_version", "logout"])
def test_upload_rechecks_project_at_commit(settings, monkeypatch, race):
    app = create_app(settings)
    started, release = Event(), Event()

    def hold(kind, raw):
        started.set()
        assert release.wait(5)
        return case_documents.extract_bytes(kind, raw)

    monkeypatch.setattr(case_documents, "extract", hold)
    with browser(app) as lead, browser(app) as partner:
        owner = register(lead, "lead").json()
        register(partner, "partner")
        path = create(lead)
        member = accept(partner, invite(lead, path)).json()
        assert approve(lead, path, member).status_code == 200
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(upload, lead, path, "file.txt", b"Delayed result")
            try:
                assert started.wait(5)
                if race == "revoke":
                    assert (
                        lead.post(
                            path + "/transfer-ownership",
                            json={
                                "member_id": member["id"],
                            },
                        ).status_code
                        == 200
                    )
                    original = next(
                        row
                        for row in partner.get(path + "/members").json()
                        if row["user_id"] == owner["id"]
                    )
                    assert partner.delete(path + "/members/" + original["id"]).status_code == 204
                elif race == "logout":
                    assert lead.post(ROOT + "/auth/logout").status_code == 204
                else:
                    manual(lead, path, "Earlier committed result")
            finally:
                release.set()
            assert (
                future.result().status_code
                == {"revoke": 404, "new_version": 409, "logout": 401}[race]
            )
        history = partner.get(path + "/case/versions").json()
        assert len(history) == int(race == "new_version")


def test_v6_migration_preserves_v5_and_rolls_back(settings, monkeypatch):
    db = Database(settings.database_path)
    with closing(db.connect()) as conn, conn:
        for statement in (*SCHEMA, *IDENTITY_SCHEMA, *MEMBERSHIP_SCHEMA, *LOBBY_SCHEMA):
            conn.execute(statement)
        conn.execute("INSERT INTO projects VALUES ('p', ?)", ('{"name":"old"}',))
        conn.execute("PRAGMA user_version=5")
    with monkeypatch.context() as patch:
        patch.setattr(store, "CASE_SCHEMA", (*store.CASE_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (5,)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='case_versions'").fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (45,)
        assert conn.execute("SELECT data FROM projects").fetchone() == ('{"name":"old"}',)
        assert conn.execute("SELECT count(*) FROM case_versions").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_partial_pdf_requires_review_note_before_approval(client, project):
    path = ROOT + "/projects/" + project["id"]
    response = upload(client, path, "partial.pdf", pdf("Deliver a README.", trailing_blank=True))
    assert response.status_code == 201
    case = response.json()
    assert case["extraction_status"] == "ready" and case["unreadable_pages"] == [2]
    assert draft(client, path, case, [item(case)]).status_code == 200
    blocked = publish(client, path, case)
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "unreadable_pages_reason_required"
    assert (
        publish(client, path, case, reason="Organizer confirmed page 2 is blank.").status_code
        == 200
    )


def test_same_case_mandatory_requirement_needs_explicit_rejection(client, project):
    path = ROOT + "/projects/" + project["id"]
    case = manual(client, path)
    required = item(case)
    extra = item(case, mandatory=False, description="Second requirement")
    first = draft(client, path, case, [required, extra]).json()
    assert publish(client, path, case).status_code == 200
    ids = [row["id"] for row in first["items"]]
    other = extra | {"id": ids[1]}
    assert draft(client, path, case, [other], 1, "Edit list").status_code == 200
    blocked = publish(client, path, case, 2, key="approve-2")
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "mandatory_requirement_removed"
    rejected = required | {
        "id": ids[0],
        "review_status": "rejected",
        "review_note": "Incorrect interpretation",
    }
    assert draft(client, path, case, [rejected, other], 2, "Correct analysis").status_code == 200
    assert publish(client, path, case, 3, key="approve-3").status_code == 200
    changes = client.get(path + "/requirements").json()["diff"]
    assert changes == {"added": [], "changed": [ids[0]], "removed": []}


def test_json_and_multipart_body_limits(client, project):
    path = ROOT + "/projects/" + project["id"]
    large_json = b'{"expected_version":0,"text":"' + b"x" * (6 * 1024**2) + b'"}'
    r = client.post(
        path + "/case/manual",
        content=large_json,
        headers={
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 413
    r = client.post(
        path + "/case/upload",
        content=b"--cut\r\n",
        headers={
            "Content-Type": "multipart/form-data; boundary=cut",
        },
    )
    assert r.status_code == 400
    assert client.get(path + "/case/versions").json() == []
