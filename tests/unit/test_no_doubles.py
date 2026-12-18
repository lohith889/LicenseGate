from pathlib import Path

from scripts.check_no_doubles import violations


def test_flags_doubles_in_deploy_config(tmp_path: Path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "compose.yml").write_text("services:\n  v:\n    image: x\n    command: "
                                                     "python -m tests.doubles.vendor\n")
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "env.yml").write_text("VENDOR: EchoVendor\n")
    (tmp_path / "Dockerfile").write_text("FROM python\nCOPY mock_vendor /x\n")
    found = violations(tmp_path)
    assert len(found) == 3
    assert any(f.startswith("deploy") and ":4:" in f for f in found)


def test_clean_config_and_tests_dir_pass(tmp_path: Path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "compose.yml").write_text("services:\n  gate:\n    image: lg\n")
    (tmp_path / "tests" / "doubles").mkdir(parents=True)
    (tmp_path / "tests" / "doubles" / "vendor.py").write_text("class EchoVendor: ...\n")
    assert violations(tmp_path) == []


def test_repository_itself_is_clean() -> None:
    assert violations(Path(__file__).resolve().parents[2]) == []
