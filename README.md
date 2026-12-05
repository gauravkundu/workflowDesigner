# qac-nl-tester

Offline natural-language GUI test automation for Perforce QAC (`qagui` 2026.4).
Write test steps in plain English; a **local** LLM (Ollama) compiles them into a
plan of known, verified GUI skills; pywinauto executes the plan against the real
GUI through Windows UI Automation and writes a JUnit report. No network access
at runtime: the only HTTP call is to Ollama on `127.0.0.1`.

```
nl_tests/*.md --(local LLM, once)--> plans/*.plan.json --(pywinauto/UIA)--> qagui
  plain-English steps   planner + validator    cached, reviewable   runner -> artifacts/<run>/junit.xml
```

## Why it's built this way

- **Closed skill set.** The model can only choose from `skills.py`'s registry
  (enforced by a JSON-schema-constrained response and a validator). An 8B
  local model maps sentences to named skills reliably; it does not improvise clicks.
- **Plans are compiled once and cached.** A plan is reused until the test text,
  model or skill catalog changes, so reruns are deterministic and need no
  LLM, which matters for a test suite. Commit `plans/` and review plan diffs like code.
- **Repair loop.** An invalid plan is sent back to the model with the exact
  validation errors (up to `max_repairs` times).
- **Name-based, not pixel-based.** The driver finds controls by UIA name and
  automation id. The Qt quirks it works around come from `qac-gui-tutor` and are
  documented in `src/qac_nl/driver.py`. Keep them.

## Setup (once, while online)

```powershell
cd C:\Users\gkundu\qac-nl-tester
uv sync
ollama pull qwen3:8b          # default model in config.toml; fits the 6 GB RTX A1000
```

Endpoint policy on this machine blocks the generated `.venv\Scripts\*.exe`
launchers, so call Python directly: `.venv\Scripts\python.exe -m qac_nl.cli ...`

## Use

```powershell
$q = ".venv\Scripts\python.exe -m qac_nl.cli"
iex "$q skills"                                   # what the planner can do
iex "$q plan nl_tests\add_dataflow.md"            # compile + show the plan (cached in plans/)
iex "$q run  nl_tests\add_dataflow.md"            # plan (if needed) + execute + report
iex "$q run  nl_tests\*.md --var project=C:\temp\other"
iex "$q inspect --depth 8"                        # dump qagui's UIA tree (qagui must be running)
iex "$q inspect --props"                          # dump the open Project Properties dialog
```

`run` drives the real mouse and keyboard, so leave the machine alone while it
runs. It uses an already-running qagui or launches one. Always point tests at a
**copy** of a sample project, because tests change project configuration:

```powershell
New-Item -ItemType Directory -Force C:\temp\qac-nl | Out-Null
Copy-Item -Recurse C:\Perforce\QAC-2026.4\samples\sample_mixsource C:\temp\qac-nl\
```

Results: `artifacts/<timestamp>/junit.xml`, `results.json`, and a screenshot for
each failing or erroring step.

## Object Spy and Object Map (Squish-style)

```powershell
iex "$q spy"                         # Object Spy window
iex "$q spy --cursor --delay 3"      # identify the control under the mouse, print JSON
iex "$q spy --at 822 1170 --add"     # identify the control at a screen point and save it
iex "$q objects list"                # Object Map entries
iex "$q objects verify"              # which entries are found on screen right now
```

In the Spy window, click **Pick**, hover over any control in any application
(a red outline follows the cursor), and press **Ctrl** to capture it (**Esc**
cancels). Popup menus and drop-down lists close on any key press, so for those use
**Pick in 3s**: open the menu, hover over the item and wait. It is captured with no key press. You get its properties and supported patterns, its window's
hierarchy (expand nodes; select one to inspect it), and a generated **real
name**: the most stable set of properties that matches exactly one visible
control (automation id, then label, then position as a last resort). **Verify**
resolves the real name live. **Add to Object Map** stores it in `objects.json`
under a symbolic name such as `MainWindow.Open_Project_Button`.

Once `objects.json` has entries, the planner gets `click_object`,
`check_object_exists` and `check_object_enabled`, with the symbolic names as the
allowed values. A control captured with the Spy can be used in English tests
straight away, with no new code. Set `QAC_NL_OBJECT_MAP` to use a different map file.

## Workflow Designer (no code)

```powershell
iex "$q designer"                              # empty workflow
iex "$q designer workflows\demo_app.wf.json"   # open one
```

A test is a table of steps. Each step has three fields:

| ① Object | ② Action | ③ Comparison / Value |
|---|---|---|
| `DemoForm.Save_Button` | Is enabled | is False |
| `DemoForm.Project_name_Edit` | Type text | `${project}` |
| `DemoForm.Toolchain_ComboBox` | Select | Whole Project Components |
| `DemoForm.Active_Components_List` | Get items | contains "dataflow" |
| `DemoForm.Status_Text` | Get text / value | equals "Saved ${project} with 2 components" |

- **① Object:** click **🎯 Spy (Ctrl)** (or F8), hover over the control in any
  application, and press **Ctrl**. For a menu item or drop-down entry use **⏱ Spy in 3s**
  (Shift+F8): open the menu, hover over the item and wait, because a key press would close the menu.
  The control is saved to the Object Map, and
  a likely action is chosen for it. **＋ Spy new step** adds a step and starts
  spying in one click. Choose **⚙ Application** for steps that target no
  control.
- **② Action:**
  - *Do:* Click, Double-click, Right-click, Hover, Type text, Set text, Select, Check, Uncheck, Wait for.
  - *Read:* Get text / value, Get items, Get item count, Is enabled, Is visible, Exists, Is checked, Is selected.
  - *Application:* Launch application, Press keys (e.g. `Ctrl+S`), Wait (seconds), Set variable, Take screenshot,
    **Run command** (cmd.exe), **Run PowerShell**, **Get exit code of command**,
    and every verified QAC skill (`QAC: open_project`, `QAC: switch_properties_tab`, …).
- **③ Comparison:** depends on the action. Text can be compared with equals, contains,
  starts with, ends with, matches pattern or is empty, with an option to ignore case.
  Numbers use = ≠ > ≥ < ≤, and true/false results use is True or is False. Actions
  that use a value (Type text, Select, …) show a plain value box. `${name}`
  inserts a variable.

Checks wait for the expected result, like Squish's `waitFor`. A check re-reads
the control until the comparison holds or **Wait up to (s)** runs out, so you
rarely need fixed waits.

Extras:
- **Windows commands:** card ③ shows the command and, below it, an optional check of its output (or exit code),
  for example `dir /b C:\temp\out` → output contains `report.html`. *Run command* and *Run PowerShell* fail when the exit
  code is not 0. A command that is still running after **Wait up to (s)** is stopped (with its child processes), and so is
  one running when you press **■ Stop**. **Save result as variable** keeps the output for later steps.
- **Variables** (`${name}`) can be used in any value:
  - *Starting values:* **⚙ Variables**. Override them headless with `--var name=value`.
  - *Keep a step's result:* **Save result as variable**. It is only offered for actions that produce a result:
    reads, commands and QAC skills.
  - *Set, check or log a variable:* choose it in ① (or **＋ New variable…**), then ② **Set value**, **Check value**,
    **Check number** or **Log value**. For example: `① ${exitcode}  ② Check number  ③ = 0`.
  - *Variables tab:* every variable's current value and the step that set it, updated live. **Run step** and
    **Run from step** continue with these values; **Run all** starts from the starting values.
  - Older workflows' "Set variable" steps are converted automatically.
- **Functions** (reusable sequences of steps, kept in `functions/*.fn.json`):
  - *Save:* select steps (Shift/Ctrl+click), then **ƒ Save as function…** (button, right-click or the Functions menu).
    Parameters are found automatically: they are the variables the steps use without setting them. You can give them
    default values, and the selected steps can be replaced by a call.
  - *Use:* `① ƒ (Function)  ② Call: Open project  ③ project=${project}; user=admin` (missing parameters use their defaults).
    Calls stay linked, so a change to the function applies to every workflow that calls it. Parameters are local to the
    call; variables the function saves stay set afterwards, which is how it returns values. Functions can call other
    functions (up to 10 levels).
  - *Import:* **ƒ Functions** (library) lets you **Insert call**, **Insert a copy of its steps** (unlinked),
    **Open for editing** (in the designer; ⚙ Variables are then its parameters; **◀ Back** returns to the workflow)
    or **Delete**. Right-click a call to open it or replace it with a copy of its steps.
  - *Running:* the log shows each inner step as `ƒ Open project 2. ✔ …`. A failure names the function and the step,
    for example "in function 'Open project', step 2 (…): …". **Export as Python** writes the steps of each call inline.
  - To use a different folder for the library, set `QAC_NL_FUNCTIONS`.
- **Log / debugging:**
  - **Log message** (⚙ Application) prints any text, including variables, while the workflow runs.
  - **Detailed log** adds the value after `${…}` substitution, the object found and where it was, and each step's
    time (`--debug` when running headless).
  - The Log tab can be copied, saved or cleared. Every run writes `run.log` (steps, log lines and the final
    variables) next to `junit.xml`.
- **Running:** **▶ Run all** (F5), **Run step** (F6, or double-click a row) and **Run from step** (F7).
  Rows turn green or red and show the value that was actually read. **■ Stop** aborts.
- **If it fails:** set to *Stop the run* or *Continue with next step*. **Step enabled** skips a step without deleting it.
- **Failures:** a screenshot is taken, and a JUnit and JSON report goes in `artifacts/<timestamp>/`.
- **⏺ Record clicks** (F9): your clicks on another application become Click,
  Double-click and Right-click steps; press Esc to stop. Then add Type text steps and checks.
- **✓ Check objects:** checks which of the workflow's objects are on screen now.
  Highlight, Rename and Details work on a single object.
- **File ▸ Export as Python:** writes a stand-alone pywinauto script that does the same thing.
- **Missing fields:** incomplete steps are shown in red with the reason.

Workflows are JSON files in `workflows/`. They include the real names of their
objects, so a workflow file works on another machine without `objects.json`.
To run them headless (for CI):

```powershell
iex "$q workflow run workflows\demo_app.wf.json --var project=other"   # JUnit in artifacts/
iex "$q workflow check workflows\*.wf.json"                           # validate without running
iex "$q workflow export workflows\demo_app.wf.json --python demo.py"
```

**Try it without QAC or VPN:** `workflows\demo_app.wf.json` drives
`examples\demo_app.ps1`, a small Windows Forms app that imitates the Analysis
tab. It launches the app itself. All 17 steps pass in about 7 seconds, and so does
its exported Python script. `workflows\qac_add_dataflow.wf.json` is the same
scenario on real qagui, using QAC skills and Analysis-tab objects. It has
**not yet been run live** (that needs VPN).

## Writing tests

```markdown
# Title of the test

- project: C:\temp\qac-nl\sample_mixsource      <- variables, used as ${project}

## Steps
1. Launch QAC and open the project at ${project}
2. Open the project properties and go to the Analysis tab
3. Verify dataflow is in the active toolchain
```

Phrase checks with verify/check/confirm/should so they map to `check_*` skills.

## Adding a skill

1. Run `inspect` on the screen you need to automate and note control names/ids.
2. Add a primitive in `driver.py` (prefer `wait_until` over `sleep`).
3. Register it in `skills.py` with `@skill(...)`. The description is all the
   planner sees, so make it precise. Use `verified=False` until you've run it
   against 2026.4.
4. Existing plans are re-planned automatically, because the skill catalog is
   part of the cache fingerprint.

## Status

- Unit tests (`python -m pytest`) cover parsing, validation, repair, caching. No GUI or LLM needed.
- `nl_tests/add_dataflow.md` **passes live against qagui 2026.4** (10/10 calls, ~33 s run,
  ~40 s one-time planning with `qwen3:8b`); the change is confirmed in the project's `default.acf`.
- 2026.4 differences from 2025.3, already handled: the open dialog needs `prqaproject.xml`
  (not the directory); "Common C and C++ Components" is now "Whole Project Components";
  Project Properties has Close instead of Cancel.
- Still unverified on 2026.4: `remove_component`, `cancel_properties`, `click_button`.
- Workflow Designer: tested end to end against `examples\demo_app.ps1`:
  - Spy capture with Ctrl, editing the three fields, and Run all (17/17 pass).
  - Failure screenshots and continue-on-fail.
  - Recording single, double and right clicks.
  - Running the exported Python script.
  
  `workflows\qac_add_dataflow.wf.json` has not yet been run against qagui.
- Real names avoid generated window classes (WindowsForms10.*, HwndWrapper[…], Afx:…), which change on
  every launch. They use the window's automation id or title instead. A window title is only a
  preference when a stable class name or automation id is present, so objects still resolve after the
  title changes (for example, when a project is opened).
- **Launch application** with an .exe path reuses an instance that is already open (a second qagui
  needs a second license and creates two identical main windows). Otherwise it waits for the app's window.

## Roadmap

- More skills: run analysis, results/message browser filters, suppressions, baselines, reports.
- Local RAG over the QAC manuals, so the planner can resolve vocabulary ("MISRA config", "CMA").
- Fallback exploratory mode (UIA-tree observe/act loop) to draft new skills for uncovered steps.
- Optional Squish driver behind the same skill interface.
