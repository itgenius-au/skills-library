"""Project custom field writes; no real Asana calls."""
import pytest

import _asana
import update_project as up

PROJECT = "1200000000000001"
DATE_F = "1200000000000011"
ENUM_F = "1200000000000012"
TEXT_F = "1200000000000013"
NUM_F = "1200000000000014"
ACTIVE = "1200000000000021"
ON_HOLD = "1200000000000022"


def field(gid, kind, **value):
    row = {"gid": gid, "name": {DATE_F: "Kick-Off Date", ENUM_F: "Project Status",
                                TEXT_F: "Sales REP", NUM_F: "Project Points"}[gid],
           "resource_subtype": kind, "enum_value": None, "date_value": None,
           "text_value": None, "number_value": None, "display_value": None}
    if kind == "enum":
        row["enum_options"] = [{"gid": ACTIVE, "name": "Active"}, {"gid": ON_HOLD, "name": "On Hold"}]
    row.update(value)
    return row


class FakeAsana:
    def __init__(self, fields=None, readback=None, read_fails_after_write=False, write_fails=False):
        self.fields = fields if fields is not None else [
            field(DATE_F, "date"), field(ENUM_F, "enum"), field(TEXT_F, "text"), field(NUM_F, "number")]
        self.readback = readback          # fields list the read-back shows (default: the write applied)
        self.read_fails_after_write = read_fails_after_write
        self.write_fails = write_fails
        self.calls = []
        self.written = None

    def _apply(self, payload):
        out = []
        for f in self.fields:
            f = dict(f)
            if f["gid"] in payload:
                v = payload[f["gid"]]
                if v is None or (f["resource_subtype"] == "people" and v == []):
                    f.update(enum_value=None, date_value=None, text_value=None, number_value=None,
                             display_value=None, people_value=[])
                elif f["resource_subtype"] == "people":
                    f["people_value"] = [{"gid": g} for g in v]
                    f["display_value"] = ", ".join(v)
                elif f["resource_subtype"] == "date":
                    f["date_value"] = v
                    f["display_value"] = v["date"] + "T00:00:00.000Z"
                elif f["resource_subtype"] == "enum":
                    f["enum_value"] = {"gid": v}
                    f["display_value"] = {ACTIVE: "Active", ON_HOLD: "On Hold"}[v]
                elif f["resource_subtype"] == "number":
                    f["number_value"] = v
                    f["display_value"] = str(v)
                else:
                    f["text_value"] = v
                    f["display_value"] = v
            out.append(f)
        return out

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if method == "GET" and path == f"/projects/{PROJECT}":
            if self.written is not None:
                if self.read_fails_after_write:
                    raise RuntimeError("boom")
                fields = self.readback if self.readback is not None else self._apply(self.written)
            else:
                fields = self.fields
            return {"data": {"gid": PROJECT, "name": "GWM - example.com", "custom_fields": fields}}
        if method == "PUT" and path == f"/projects/{PROJECT}":
            self.written = data["data"]["custom_fields"]
            if self.write_fails:
                raise RuntimeError("write boom")
            return {"data": {"gid": PROJECT}}
        raise AssertionError(f"unexpected request: {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] == "PUT"]


@pytest.fixture
def setup(monkeypatch):
    def install(fake):
        monkeypatch.setattr(_asana, "fetch_token", lambda **kw: "fake-token")
        monkeypatch.setattr(_asana, "request", fake)
    return install


def run(*pairs, extra=()):
    argv = [PROJECT]
    for p in pairs:
        argv += ["--custom-field", p]
    return up.main([*argv, *extra])


def test_date_field_is_wrapped_and_read_back(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert run(f"{DATE_F}=2026-11-24") == 0
    assert fake.writes() == [("PUT", f"/projects/{PROJECT}",
                              {"data": {"custom_fields": {DATE_F: {"date": "2026-11-24"}}}}, None)]
    out = capsys.readouterr().out
    assert out.startswith("UPDATED GWM - example.com") and "Kick-Off Date = 2026-11-24" in out


def test_enum_text_and_number_in_one_call(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert run(f"{ENUM_F}={ACTIVE}", f"{TEXT_F}=Alfie", f"{NUM_F}=21") == 0
    sent = fake.writes()[0][2]["data"]["custom_fields"]
    assert sent == {ENUM_F: ACTIVE, TEXT_F: "Alfie", NUM_F: 21}
    out = capsys.readouterr().out
    assert "Project Status = Active" in out and "Project Points = 21" in out


def test_values_already_set_write_nothing(setup, capsys):
    fake = FakeAsana(fields=[field(DATE_F, "date", date_value={"date": "2026-11-24"},
                                   display_value="2026-11-24T00:00:00.000Z"),
                             field(ENUM_F, "enum", enum_value={"gid": ACTIVE}, display_value="Active")])
    setup(fake)
    assert run(f"{DATE_F}=2026-11-24", f"{ENUM_F}={ACTIVE}") == 0
    assert capsys.readouterr().out.strip() == "ALREADY Kick-Off Date, Project Status"
    assert fake.writes() == []


def test_field_not_on_the_project_is_refused_before_any_write(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run("1299999999999999=x")
    assert exc.value.code == 2 and "not a custom field on project" in capsys.readouterr().err
    assert fake.writes() == []


def test_enum_option_of_another_field_is_refused(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{ENUM_F}=1299999999999998")
    assert exc.value.code == 2 and "not an option of" in capsys.readouterr().err
    assert fake.writes() == []


def test_bad_date_and_bad_number_are_refused(setup, capsys):
    setup(FakeAsana())
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=24/11/2026")
    assert exc.value.code == 2 and "YYYY-MM-DD" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        run(f"{NUM_F}=lots")
    assert exc.value.code == 2 and "number" in capsys.readouterr().err


def test_repeated_field_and_bad_pair_are_refused(setup):
    setup(FakeAsana())
    with pytest.raises(SystemExit):
        run(f"{DATE_F}=2026-11-24", f"{DATE_F}=2026-11-25")
    with pytest.raises(SystemExit):
        run("no-equals-sign")


def test_readback_mismatch_fails(setup, capsys):
    fake = FakeAsana(readback=[field(DATE_F, "date")])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=2026-11-24")
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("FAILED") and "Kick-Off Date" in out and "UPDATED" not in out


def test_readback_that_cannot_run_is_uncertain(setup, capsys):
    fake = FakeAsana(read_fails_after_write=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=2026-11-24")
    assert exc.value.code == 4
    assert capsys.readouterr().out.startswith("UNCERTAIN")


def test_failed_write_is_reported_as_failed(setup, capsys):
    fake = FakeAsana(write_fails=True, readback=[field(DATE_F, "date")])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=2026-11-24")
    assert exc.value.code == 1 and "write failed" in capsys.readouterr().out


def test_dry_run_reads_and_writes_nothing(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert run(f"{DATE_F}=2026-11-24", extra=["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"DRY_RUN PUT /projects/{PROJECT}" in out and "Kick-Off Date: (empty) -> 2026-11-24" in out
    assert fake.writes() == []


def test_project_url_is_accepted(setup):
    fake = FakeAsana()
    setup(fake)
    assert up.main([f"https://app.asana.com/0/{PROJECT}/list", "--custom-field", f"{DATE_F}=2026-11-24"]) == 0


def test_draft_first_config_blocks_a_live_write_without_approved(setup, monkeypatch):
    import _defaults
    d, problem = _defaults.parse({"post_mode": "draft-first"})
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=2026-11-24")
    assert "draft-first" in str(exc.value)
    assert fake.writes() == []
    run(f"{DATE_F}=2026-11-24", extra=["--approved"])
    assert len(fake.writes()) == 1


def test_project_links_are_read_and_bad_links_refused(setup, capsys):
    setup(FakeAsana())
    assert up.project_gid(f"https://app.asana.com/1/1200000000000000/project/{PROJECT}/list") == PROJECT
    assert up.project_gid(f"https://app.asana.com/0/{PROJECT}/list") == PROJECT
    for bad in ("https://app.asana.com/0/0/3333333333333/f",
                "https://app.asana.com/1/1111111111111/portfolio/2222222222222/list", "not a link"):
        with pytest.raises(SystemExit) as exc:
            up.project_gid(bad)
        assert exc.value.code == 2


def test_unsupported_type_empty_text_impossible_date_and_nan_are_refused(setup, capsys):
    people = dict(field(TEXT_F, "text"), resource_subtype="people")
    setup(FakeAsana(fields=[people, field(DATE_F, "date"), field(NUM_F, "number")]))
    for pair in (f"{TEXT_F}=x", f"{DATE_F}=2026-13-45", f"{NUM_F}=nan", f"{NUM_F}=inf"):
        with pytest.raises(SystemExit) as exc:
            run(pair)
        assert exc.value.code == 2
    setup(FakeAsana())
    with pytest.raises(SystemExit) as exc:
        run(f"{TEXT_F}=")
    assert exc.value.code == 2 and "clear" in capsys.readouterr().err


def test_text_and_number_already_set_write_nothing(setup, capsys):
    fake = FakeAsana(fields=[field(TEXT_F, "text", text_value="Alfie"), field(NUM_F, "number", number_value=21.0)])
    setup(fake)
    assert run(f"{TEXT_F}=Alfie", f"{NUM_F}=21") == 0
    assert capsys.readouterr().out.startswith("ALREADY")
    assert fake.writes() == []


def test_task_links_in_a_project_are_refused():
    for bad in (f"https://app.asana.com/0/{PROJECT}/3333333333333/f",
                f"https://app.asana.com/0/{PROJECT}/3333333333333",
                f"https://app.asana.com/1/1111111111111/project/{PROJECT}/task/3333333333333"):
        with pytest.raises(SystemExit) as exc:
            up.project_gid(bad)
        assert exc.value.code == 2
    assert up.project_gid(f"https://app.asana.com/0/{PROJECT}/board") == PROJECT
    assert up.project_gid(f"https://app.asana.com/0/{PROJECT}") == PROJECT


def test_number_with_more_decimals_than_the_field_keeps_is_refused(setup, capsys):
    fake = FakeAsana(fields=[field(NUM_F, "number", precision=2)])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{NUM_F}=1.2345")
    assert exc.value.code == 2 and "decimal places" in capsys.readouterr().err
    assert fake.writes() == []
    assert run(f"{NUM_F}=1.23") == 0


PEOPLE_F = "1200000000000015"


def people_field(*gids):
    return {"gid": PEOPLE_F, "name": "Sales REP", "resource_subtype": "people",
            "people_value": [{"gid": g} for g in gids], "display_value": None}


def test_people_field_is_sent_as_a_list_and_read_back(setup, capsys):
    fake = FakeAsana(fields=[people_field()])
    setup(fake)
    assert run(f"{PEOPLE_F}=222, 111") == 0
    assert fake.writes()[0][2]["data"]["custom_fields"] == {PEOPLE_F: ["111", "222"]}
    assert "Sales REP = people 111, 222" in capsys.readouterr().out


def test_people_already_held_in_any_order_writes_nothing(setup, capsys):
    fake = FakeAsana(fields=[people_field("222", "111")])
    setup(fake)
    assert run(f"{PEOPLE_F}=111,222") == 0
    assert capsys.readouterr().out.startswith("ALREADY") and fake.writes() == []


def test_people_value_that_is_not_gids_is_refused(setup, capsys):
    fake = FakeAsana(fields=[people_field()])
    setup(fake)
    for bad in ("alfie@example.com", ",", "111,abc"):
        with pytest.raises(SystemExit) as exc:
            run(f"{PEOPLE_F}={bad}")
        assert exc.value.code == 2
    assert fake.writes() == []


def test_people_readback_mismatch_fails(setup, capsys):
    fake = FakeAsana(fields=[people_field()], readback=[people_field("111")])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        run(f"{PEOPLE_F}=111,222")
    assert exc.value.code == 1 and capsys.readouterr().out.startswith("FAILED")


def clear(*gids, extra=()):
    argv = [PROJECT]
    for g in gids:
        argv += ["--clear-field", g]
    return up.main([*argv, *extra])


def test_clear_field_sends_null_and_reads_back(setup, capsys):
    fake = FakeAsana(fields=[field(ENUM_F, "enum", enum_value={"gid": ACTIVE}, display_value="Active"),
                             field(DATE_F, "date", date_value={"date": "2026-11-24"}), people_field("111")])
    setup(fake)
    assert clear(ENUM_F, DATE_F, PEOPLE_F) == 0
    assert fake.writes()[0][2]["data"]["custom_fields"] == {ENUM_F: None, DATE_F: None, PEOPLE_F: []}
    assert "Project Status = (empty)" in capsys.readouterr().out


def test_clear_combines_with_a_set(setup, capsys):
    fake = FakeAsana(fields=[field(ENUM_F, "enum", enum_value={"gid": ACTIVE}), field(NUM_F, "number")])
    setup(fake)
    assert up.main([PROJECT, "--clear-field", ENUM_F, "--custom-field", f"{NUM_F}=12.3"]) == 0
    assert fake.writes()[0][2]["data"]["custom_fields"] == {ENUM_F: None, NUM_F: 12.3}


def test_clear_of_an_empty_field_is_already(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert clear(TEXT_F) == 0
    assert capsys.readouterr().out.strip() == "ALREADY Sales REP" and fake.writes() == []


def test_clear_that_does_not_land_fails(setup, capsys):
    held = field(ENUM_F, "enum", enum_value={"gid": ACTIVE}, display_value="Active")
    fake = FakeAsana(fields=[held], readback=[held])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        clear(ENUM_F)
    assert exc.value.code == 1 and "expected (empty)" in capsys.readouterr().out


def test_clear_dry_run_writes_nothing(setup, capsys):
    fake = FakeAsana(fields=[field(ENUM_F, "enum", enum_value={"gid": ACTIVE})])
    setup(fake)
    assert clear(ENUM_F, extra=["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Project Status: Active -> (empty)" in out and '"1200000000000012": null' in out
    assert fake.writes() == []


def test_clear_of_unknown_field_or_bad_gid_is_refused(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    for bad in ("1299999999999999", "abc"):
        with pytest.raises(SystemExit) as exc:
            clear(bad)
        assert exc.value.code == 2
    assert fake.writes() == []


def test_same_field_set_and_cleared_is_refused(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--clear-field", NUM_F, "--custom-field", f"{NUM_F}=1"])
    assert exc.value.code == 2 and fake.writes() == []


def test_neither_set_nor_clear_is_an_error(setup):
    setup(FakeAsana())
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT])
    assert exc.value.code == 2


def test_dry_run_that_cannot_read_the_project_exits_non_zero(setup, monkeypatch, capsys):
    def no_read(*a, **k):
        raise RuntimeError("HTTP 403")
    setup(FakeAsana())
    monkeypatch.setattr(_asana, "request", no_read)
    with pytest.raises(SystemExit) as exc:
        run(f"{DATE_F}=2026-11-24", extra=["--dry-run"])
    assert exc.value.code == 1 and "could not read project" in capsys.readouterr().err


def test_people_clear_is_sent_as_an_empty_list(setup, capsys):
    fake = FakeAsana(fields=[people_field("111")])
    setup(fake)
    assert clear(PEOPLE_F) == 0
    assert fake.writes()[0][2]["data"]["custom_fields"] == {PEOPLE_F: []}


@pytest.mark.parametrize("write_fails", [False, True])
def test_clear_with_the_field_missing_from_the_read_back_fails(setup, capsys, write_fails):
    held = field(ENUM_F, "enum", enum_value={"gid": ACTIVE}, display_value="Active")
    fake = FakeAsana(fields=[held], readback=[], write_fails=write_fails)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        clear(ENUM_F)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("FAILED") and "missing from the read-back" in out


# --archive / --unarchive

class FakeArchive:
    def __init__(self, archived=False, readback=None, read_fails_after_write=False, write_fails=False,
                 no_flag=False, lands=True, bad_shape_after_write=False):
        self.archived = archived
        self.readback = readback
        self.read_fails_after_write = read_fails_after_write
        self.write_fails = write_fails
        self.no_flag = no_flag
        self.lands = lands
        self.bad_shape_after_write = bad_shape_after_write
        self.calls = []
        self.written = None

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if method == "GET" and path == f"/projects/{PROJECT}":
            if self.written is not None and self.read_fails_after_write:
                raise RuntimeError("boom")
            if self.written is not None and self.bad_shape_after_write:
                return {"data": [{"archived": True}]}
            row = {"gid": PROJECT, "name": "Old board"}
            if not self.no_flag:
                row["archived"] = (self.readback if self.readback is not None and self.written is not None
                                   else self.archived)
            return {"data": row}
        if method == "PUT" and path == f"/projects/{PROJECT}":
            self.written = data
            if self.lands:
                self.archived = data["data"]["archived"]   # the write lands even when the response errors
            if self.write_fails:
                raise RuntimeError("write boom")
            return {"data": {"gid": PROJECT}}
        raise AssertionError(f"unexpected request: {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] == "PUT"]


def test_archive_writes_flag_and_reads_back(setup, capsys):
    fake = FakeArchive(archived=False)
    setup(fake)
    assert up.main([PROJECT, "--archive"]) == 0
    assert fake.writes() == [("PUT", f"/projects/{PROJECT}", {"data": {"archived": True}}, None)]
    assert capsys.readouterr().out.strip() == "ARCHIVED Old board"


def test_unarchive_is_the_undo(setup, capsys):
    fake = FakeArchive(archived=True)
    setup(fake)
    assert up.main([PROJECT, "--unarchive"]) == 0
    assert fake.writes()[0][2] == {"data": {"archived": False}}
    assert capsys.readouterr().out.strip() == "UNARCHIVED Old board"


def test_archive_already_archived_writes_nothing(setup, capsys):
    fake = FakeArchive(archived=True)
    setup(fake)
    assert up.main([PROJECT, "--archive"]) == 0
    assert fake.writes() == []
    assert capsys.readouterr().out.strip() == "ALREADY archived Old board"


def test_archive_dry_run_writes_nothing(setup, capsys):
    fake = FakeArchive(archived=False)
    setup(fake)
    assert up.main([PROJECT, "--archive", "--dry-run"]) == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert "DRY_RUN PUT" in out and "archived: False -> True" in out


def test_archive_wrong_readback_fails(setup, capsys):
    fake = FakeArchive(archived=False, readback=False)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive"])
    assert exc.value.code == 1
    assert "FAILED" in capsys.readouterr().out


def test_archive_write_error_but_landed_is_ok(setup, capsys):
    fake = FakeArchive(archived=False, write_fails=True)
    setup(fake)
    assert up.main([PROJECT, "--archive"]) == 0
    assert "ARCHIVED" in capsys.readouterr().out


def test_archive_readback_fails_is_uncertain(setup, capsys):
    fake = FakeArchive(archived=False, read_fails_after_write=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive"])
    assert exc.value.code == 4
    assert capsys.readouterr().out.startswith("UNCERTAIN")


def test_archive_missing_flag_writes_nothing(setup, capsys):
    fake = FakeArchive(no_flag=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive"])
    assert exc.value.code == 1
    assert fake.writes() == []


def test_archive_with_field_change_is_refused(setup):
    fake = FakeArchive()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive", "--custom-field", f"{TEXT_F}=x"])
    assert exc.value.code == 2
    assert fake.calls == []


def test_archive_and_unarchive_together_is_refused(setup):
    fake = FakeArchive()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive", "--unarchive"])
    assert exc.value.code == 2
    assert fake.calls == []


def test_archive_write_error_not_landed_fails(setup, capsys):
    fake = FakeArchive(archived=False, write_fails=True, lands=False)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive"])
    assert exc.value.code == 1
    assert "FAILED: write failed" in capsys.readouterr().out


def test_archive_malformed_readback_is_uncertain(setup, capsys):
    fake = FakeArchive(archived=False, bad_shape_after_write=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        up.main([PROJECT, "--archive"])
    assert exc.value.code == 4
    assert capsys.readouterr().out.startswith("UNCERTAIN")


def test_unarchive_already_writes_nothing(setup, capsys):
    fake = FakeArchive(archived=False)
    setup(fake)
    assert up.main([PROJECT, "--unarchive"]) == 0
    assert fake.writes() == []
    assert capsys.readouterr().out.strip() == "ALREADY unarchived Old board"


def test_archive_runs_the_write_gate_before_the_put(setup, monkeypatch):
    fake = FakeArchive(archived=False)
    setup(fake)

    def stop(args):
        raise SystemExit("gate: nothing written")
    monkeypatch.setattr(_asana, "write_gate", stop)
    with pytest.raises(SystemExit):
        up.main([PROJECT, "--archive"])
    assert fake.writes() == []


def test_archive_dry_run_skips_the_write_gate(setup, monkeypatch):
    fake = FakeArchive(archived=False)
    setup(fake)

    def stop(args):
        raise AssertionError("the gate must not run on a dry run")
    monkeypatch.setattr(_asana, "write_gate", stop)
    assert up.main([PROJECT, "--archive", "--dry-run"]) == 0
