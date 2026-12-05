# workflowDesigner
A codeless workflow designer to automate windows based applications

Required (designer, Spy, workflows)

┌───────────────┬─────────────────────────────────────────────────────────────────────────────────────────────────┐
│     What      │                                             Details                                             │
├───────────────┼─────────────────────────────────────────────────────────────────────────────────────────────────┤
│ Windows 10 or │ The tool drives real windows through Windows UI Automation, so a Linux or headless server won't │
│  11 desktop   │  work. Runs need an unlocked, signed-in desktop session (not a minimised remote desktop         │
│               │ window), and you shouldn't use the mouse or keyboard while a test runs.                         │
├───────────────┼─────────────────────────────────────────────────────────────────────────────────────────────────┤
│ Python 3.11   │ The project was built and tested with 3.11.0.                                                   │
│ or newer      │                                                                                                 │
├───────────────┼─────────────────────────────────────────────────────────────────────────────────────────────────┤
│ Python        │ pywinauto and pillow, from pyproject.toml. uv sync installs them; pytest is only needed to run  │
│ packages      │ the tests.                                                                                      │
├───────────────┼─────────────────────────────────────────────────────────────────────────────────────────────────┤
│ The project   │ Copy qac-nl-tester\ but leave out .venv\ and artifacts\. Keep workflows\, functions\,           │
│ folder        │ objects.json and config.toml. It isn't its own git repository yet; it sits inside your          │
│               │ home-folder repo, so copying it is the way to move it.                                          │
├───────────────┼─────────────────────────────────────────────────────────────────────────────────────────────────┤
│ The app under │ Installed, plus a licence. Update aut = in config.toml.                             │
└───────────────┴─────────────────────────────────────────────────────────────────────────────────────────────────┘

Setup on the new machine:
cd C:\path\to\qac-nl-tester
uv sync                      # or: python -m venv .venv; .venv\Scripts\pip install pywinauto pillow pytest
.venv\Scripts\python.exe -m pytest -q          # should report all tests passing
.venv\Scripts\python.exe -m qac_nl.cli designer

To use the tool yourself (no Claude needed)
cd C:\Users\gkundu\qac-nl-tester
.venv\Scripts\python.exe -m qac_nl.cli designer workflows\new_workflow.wf.json

Things to watch for

- Blocked launchers: if endpoint security blocks the .venv\Scripts\*.exe launchers, as it does on this machine, always run .venv\Scripts\python.exe -m qac_nl.cli ….
- Screen scaling and resolution: objects are found by name, not by screen position, so different scaling or resolution is fine. The exception is objects saved with a position number (found_index; the designer shows "position-based: less stable"), which may need spying again.
- Language and version: objects found by visible text, like "File" or "Open Settings", only match the same UI language. A different QAC version can rename controls; ✓ Check objects in the designer shows which saved objects are found on screen.
- Admin rights: not needed, unless the app under test runs as administrator. Windows then blocks automation from a normal process, so the designer must also run as administrator.
- Sharing tests: workflow files carry their own object names, so they work without objects.json. Any functions they call must come along in functions\.

To check a new machine quickly, run the demo workflow. All 17 steps should pass:
.venv\Scripts\python.exe -m qac_nl.cli workflow run workflows\demo_app.wf.json
