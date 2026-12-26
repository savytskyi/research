from scripts.maintenance import dependency_licenses as licenses


def test_locked_dependencies_have_reviewed_licenses_and_a_current_inventory(capsys):
    assert licenses.main(["--check"]) == 0, capsys.readouterr().err


def test_license_expressions_need_every_required_term():
    allowed = {"MIT", "Apache-2.0"}
    assert licenses.permitted("MIT", allowed)
    assert licenses.permitted("(GPL-2.0-only OR MIT) AND Apache-2.0", allowed)
    assert not licenses.permitted("MIT AND SSPL-1.0", allowed)
    assert not licenses.permitted(None, allowed)


def test_unreviewed_and_development_only_licenses_are_reported():
    rows = [
        ("runtime", "1", "CC-BY-4.0", "transitive"),
        ("tool", "1", "CC-BY-4.0", "development"),
        ("unknown", "1", None, "direct"),
    ]
    assert [row.split()[0] for row in licenses.problems(rows)] == ["runtime", "unknown"]
