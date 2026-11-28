import zipfile

from make_submission import build_zip, find_secrets, iter_files, main

FAKE_REAL_LOOKING_KEY = "sk-ant-api03-" + "A" * 60


def make_tree(base):
    project = base / "proj"
    for relative, content in {
        "app.py": "print('hello')",
        "ui/page.py": "x = 1",
        ".env": f"ANTHROPIC_API_KEY={FAKE_REAL_LOOKING_KEY}",
        ".env.example": "ANTHROPIC_API_KEY=your-key-here",
        ".venv/lib/module.py": "y = 2",
        "__pycache__/app.cpython-312.pyc": "binary",
        "data/chaos_lab.db": "sqlite",
        "docs/README.md": "docs",
        "screenshots/01.png": "png",
    }.items():
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return project


def names(project):
    return {p.relative_to(project).as_posix() for p in iter_files(project)}


def test_private_and_generated_files_are_excluded(tmp_path):
    project = make_tree(tmp_path)
    assert names(project) == {"app.py", "ui/page.py", ".env.example", "docs/README.md", "screenshots/01.png"}


def test_secret_scan_flags_long_key_like_strings_only(tmp_path):
    project = make_tree(tmp_path)
    leaky = project / "notes.txt"
    leaky.write_text("fine\nmy key: " + FAKE_REAL_LOOKING_KEY + "\n", encoding="utf-8")
    harmless = project / "test_data.py"
    harmless.write_text('KEY = "sk-ant-api03-ABCDEFGH1234"', encoding="utf-8")     # short, obviously fake
    hits = find_secrets([leaky, harmless, project / "app.py"])
    assert [(p.name, n) for p, n in hits] == [("notes.txt", 2)]


def test_zip_contains_the_project_but_not_the_key(tmp_path):
    project = make_tree(tmp_path)
    out = tmp_path / "out" / "result.zip"
    assert build_zip(project, out) == 5
    with zipfile.ZipFile(out) as archive:
        listed = set(archive.namelist())
    assert "proj/app.py" in listed and "proj/ui/page.py" in listed and "proj/.env.example" in listed
    assert not any(name.endswith(".env") for name in listed)
    assert not any(".venv" in name or name.endswith(".db") for name in listed)


def test_main_refuses_when_a_key_is_in_a_file_and_succeeds_otherwise(tmp_path):
    project = make_tree(tmp_path)
    (project / "notes.txt").write_text(FAKE_REAL_LOOKING_KEY, encoding="utf-8")
    assert main(root=project) == 1
    assert not (project / "submission").exists()

    (project / "notes.txt").unlink()
    assert main(root=project) == 0
    assert len(list((project / "submission").glob("chaos_lab_*.zip"))) == 1
