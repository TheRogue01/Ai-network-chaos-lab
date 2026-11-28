# Final checklist

## 1. Code freeze (two days before)

- [ ] No more feature changes. Only fixes for real problems.
- [ ] `python selfcheck.py` passes
- [ ] `pytest -m "not slow" -q` passes
- [ ] `pytest -m slow -v` passes
- [ ] `pip freeze > requirements-lock.txt` saved (records the versions you tested with)

## 2. Evidence and documents

- [ ] Screenshots 1 to 16 are in `screenshots/` (see `docs/SCREENSHOTS.md`)
- [ ] `docs/TEST_PLAN.md` manual checklist filled in and signed
- [ ] README reads correctly (open it in VS Code: Ctrl+Shift+V previews it)
- [ ] Results tables in the report and slides are filled from your own runs
- [ ] Report written from `docs/REPORT_TEMPLATE.md`
- [ ] Slides built from `docs/PRESENTATION_OUTLINE.md`
- [ ] Demo rehearsed twice with a timer (`docs/DEMO_SCRIPT.md`)

## 3. Packaging

- [ ] `python make_submission.py` creates `submission\chaos_lab_<date>.zip` (it refuses if it finds an API key)
- [ ] **Fresh-install test:** unzip into a NEW folder, then:
  ```powershell
  cd path\to\new\chaos_lab
  python -m venv .venv
  .venv\Scripts\Activate.ps1
  pip install -r requirements.txt
  python selfcheck.py
  streamlit run app.py
  ```
  Everything must work without the `.env` file (the AI part will say "No API key found", which is correct).
- [ ] Keep a second copy of the zip on a USB drive or cloud storage

## 4. Key hygiene

- [ ] `.env` is not in the zip (the packager excludes it)
- [ ] You never pasted your key into chat, screenshots, slides, or the report
- [ ] After the demo, consider deleting the API key in the Claude Console if you no longer need it

## 5. Demo day

- [ ] Follow section A of `docs/DEMO_SCRIPT.md` 30 minutes before
- [ ] Charger plugged in, notifications off, other programs closed
- [ ] Backups ready: screenshots, the `pytest` and `selfcheck` screenshots, the zip
- [ ] Know the five likely failures and their fixes (section C of the demo script)

## 6. After the submission

- [ ] Keep the project folder and the database; do not delete anything until you receive your grade
