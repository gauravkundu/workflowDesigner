import pytest

from qac_nl import skills
from qac_nl.workflow.engine import parse_skill_args
from qac_nl.workflow.export import _val, to_python
from qac_nl.workflow.model import (APP, OBJECT_ACTIONS, Step, Workflow, actions_for, compare, escape_text,
                                   get_action, keys_to_pywinauto)

MAIN = {"class_name": "PRQA::UI::GUI::Workplace::MainWindow", "control_type": "Window"}
SAVE = {"window": MAIN, "title": "Save", "control_type": "Button"}


@pytest.mark.parametrize("op, actual, expected, ic, ok", [
    ("equals", "Save", "Save", False, True),
    ("equals", "Save", "save", False, False),
    ("equals", "Save", "save", True, True),
    ("not_equals", "Save", "Close", False, True),
    ("contains", "Perforce QAC - sample", "QAC", False, True),
    ("not_contains", "abc", "x", False, True),
    ("starts_with", "dataflow 2.7.0", "dataflow", False, True),
    ("ends_with", "a.txt", ".TXT", True, True),
    ("regex", "dataflow 2.7.0", r"\d+\.\d+\.\d+", False, True),
    ("empty", "  ", "", False, True),
    ("not_empty", "x", "", False, True),
    ("true", True, "", False, True),
    ("false", True, "", False, False),
    ("gt", 3, "2", False, True),
    ("le", "2", "2", False, True),
    ("eq", 2, "2.0", False, True),
    ("contains", ["qac 3.1", "dataflow 2.7.0"], "dataflow", False, True),
    ("not_contains", ["qac 3.1"], "dataflow", False, True),
    ("equals", ["a", "b"], "a, b", False, True),
    ("empty", [], "", False, True),
    ("", "anything", "", False, True),
])
def test_compare(op, actual, expected, ic, ok):
    assert compare(op, actual, expected, ic) is ok


def test_compare_bad_number():
    with pytest.raises(ValueError):
        compare("gt", "abc", "1")


def test_keys():
    assert keys_to_pywinauto("Ctrl+S") == "^s"
    assert keys_to_pywinauto("Alt+F4") == "%{F4}"
    assert keys_to_pywinauto("Ctrl+Shift+N Enter") == "^+n{ENTER}"
    assert keys_to_pywinauto("Esc") == "{ESC}"
    assert keys_to_pywinauto("^s") == "^s"  # raw pywinauto passes through
    assert escape_text("a+b (x){ENTER}") == "a{+}b {(}x{)}{ENTER}"
    assert escape_text("100%") == "100{%}"


def test_actions_and_step_validation():
    assert get_action("Click") in OBJECT_ACTIONS
    assert all(a.kind == "app" for a in actions_for(APP))
    assert any(a.name == "QAC: open_project" for a in actions_for(APP))
    good = Step("MainWindow.Save_Button", "Is enabled", "true")
    assert good.problems({"MainWindow.Save_Button"}) == []
    assert "Check is enabled of MainWindow.Save_Button is True" == good.sentence()
    assert Step("X", "Is enabled", "equals").problems({"X"})  # wrong comparison for a bool
    assert Step("X", "Get item count", "gt", "lots").problems({"X"})  # not a number
    assert Step(APP, "Click").problems()  # object action on the application
    assert Step("X", "Press keys").problems({"X"})  # application action on an object
    assert Step("Missing", "Click").problems({"X"})  # unknown object
    assert Step("${bad name}", "Set value", value="1").problems()  # invalid variable name
    assert Step("O", "Click", store_as="x").problems(), "a click has no result to save"
    assert Step("X", "Get text / value", "regex", "(").problems({"X"})  # bad pattern


def test_sentences():
    assert Step("O", "Type text", value="hello").sentence() == "Type text O: hello"
    assert Step("O", "Get text / value", "contains", "QAC", store_as="t").sentence() == \
        'Check get text / value of O contains "QAC"  → save as ${t}'
    assert Step(APP, "Press keys", value="Ctrl+S").sentence() == "Press keys: Ctrl+S"


def test_workflow_roundtrip(tmp_path):
    wf = Workflow("Save is enabled", {"project": r"C:\temp\p"}, {"MainWindow.Save_Button": SAVE, "Unused": SAVE},
                  [Step("MainWindow.Save_Button", "Is enabled", "true"),
                   Step(APP, "QAC: open_project", value="${project}", on_fail="continue", enabled=False)])
    p = wf.save(tmp_path / "x.wf.json")
    wf2 = Workflow.load(p)
    assert wf2.name == wf.name and wf2.variables == wf.variables
    assert list(wf2.objects) == ["MainWindow.Save_Button"]  # unused objects are dropped
    assert wf2.steps == wf.steps
    assert wf2.problems() == []


def test_parse_skill_args():
    sk = skills.REGISTRY["open_project"]
    assert parse_skill_args(sk, r"C:\temp\p") == {"path": r"C:\temp\p"}
    assert parse_skill_args(sk, r"path=C:\temp\p") == {"path": r"C:\temp\p"}
    sk2 = skills.REGISTRY["check_control_exists"]
    assert parse_skill_args(sk2, "name=Save; control_type=Button") == {"name": "Save", "control_type": "Button"}
    assert parse_skill_args(skills.REGISTRY["launch_qagui"], "") == {}
    with pytest.raises(ValueError):
        parse_skill_args(sk2, "Save")


def test_export_python_compiles():
    wf = Workflow("Demo", {"name": "x"}, {"MainWindow.Save_Button": SAVE}, [
        Step(APP, "Launch application", value="notepad.exe"),
        Step("MainWindow.Save_Button", "Click"),
        Step("MainWindow.Save_Button", "Type text", value="hi ${name}{ENTER}"),
        Step("MainWindow.Save_Button", "Get text / value", "contains", "${name}", ignore_case=True, store_as="t"),
        Step("MainWindow.Save_Button", "Get items", "contains", "data"),
        Step("MainWindow.Save_Button", "Get item count", "ge", "2"),
        Step("MainWindow.Save_Button", "Is enabled", "true"),
        Step("MainWindow.Save_Button", "Check"),
        Step(APP, "Press keys", value="Ctrl+S"),
        Step(APP, "QAC: launch_qagui"),
    ])
    code = to_python(wf, "demo.py")
    compile(code, "demo.py", "exec")
    assert 'MainWindow_Save_Button = Desktop(backend="uia")' in code
    assert 'keyboard.send_keys("^s"' in code
    assert _val("C:\\p\\${name}\\src") == '"C:\\\\p\\\\" + V["name"] + "\\\\src"'


# ---- Windows command steps --------------------------------------------------------------

def _cmd(action, value, op="", expected="", **kw):
    return Step(object=APP, action=action, value=value, op=op, expected=expected, **kw)


def test_run_command_helper():
    import threading
    from qac_nl.workflow.engine import run_command
    assert run_command("echo hello & echo world") == (0, "hello \r\nworld")
    assert run_command("exit /b 3")[0] == 3
    assert run_command("Write-Output (2+3)", "powershell", timeout=60) == (0, "5")
    with pytest.raises(TimeoutError, match="still running"):
        run_command("ping -n 30 127.0.0.1 > nul", timeout=1)
    stop = threading.Event()
    stop.set()
    with pytest.raises(TimeoutError, match="stopped by user"):
        run_command("ping -n 30 127.0.0.1 > nul", stop=stop)


def test_command_steps_validation_and_sentences():
    assert _cmd("Run command", "").problems() == ["no command to run"]
    assert _cmd("Get exit code of command", "x", "eq", "zero").problems() == ["expected value 'zero' is not a number"]
    assert _cmd("Run command", "ver", "contains", "Windows").problems() == []
    assert _cmd("Run command", "ver", "contains", "Windows").sentence() == 'Run command: ver  → output contains "Windows"'
    assert _cmd("Get exit code of command", "x", "eq", "0").sentence() == "Get exit code of command: x  → exit code = 0"
    assert _cmd("Run PowerShell", "Get-Date").sentence() == "Run PowerShell: Get-Date"


def test_command_steps_run(tmp_path):
    import threading
    from qac_nl.workflow.engine import Engine
    wf = Workflow("cmds", variables={"dir": str(tmp_path)}, steps=[
        _cmd("Run command", 'echo qac> "${dir}\\out.txt"'),
        _cmd("Run command", 'type "${dir}\\out.txt"', "equals", "qac", store_as="content"),
        _cmd("Run PowerShell", "'${content}'.ToUpper()", "equals", "QAC"),
        _cmd("Get exit code of command", "exit /b 2", "eq", "2"),
        _cmd("Run command", "exit /b 1", on_fail="continue"),                # non-zero exit = failure
        _cmd("Run command", "echo abc", "contains", "xyz", on_fail="continue"),
    ])
    res = Engine(wf, tmp_path / "art", {}, lambda *a: None, threading.Event()).run()
    assert [r.status for r in res.results] == ["passed"] * 4 + ["failed"] * 2
    assert res.results[1].actual == "qac" and res.variables["content"] == "qac"
    assert "exit code 1" in res.results[4].message
    assert "output of the command was 'abc', expected: contains 'xyz'" in res.results[5].message


def test_command_steps_export_runs(tmp_path):
    import subprocess
    import sys
    wf = Workflow("cmds", steps=[_cmd("Run command", "echo hi", "equals", "hi", store_as="x"),
                                 _cmd("Get exit code of command", "exit /b 4", "eq", "4"),
                                 _cmd("Run PowerShell", "'${x}' * 2", "equals", "hihi")])
    script = tmp_path / "wf.py"
    script.write_text(to_python(wf, "wf.py"), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "PASSED" in out.stdout


# ---- variables and logging ----------------------------------------------------------------

def test_variable_steps(tmp_path):
    import threading
    from qac_nl.workflow.engine import Engine, write_reports
    events = []
    wf = Workflow("vars", variables={"project": "demo"}, steps=[
        Step("${copy}", "Set value", value="${project}_copy"),
        Step("${copy}", "Check value", "equals", "demo_copy"),
        Step("${copy}", "Check value", "starts_with", "DEMO", ignore_case=True),
        Step(APP, "Run command", value="echo 7", store_as="n"),
        Step("${n}", "Check number", "gt", "5"),
        Step("${n}", "Log value"),
        Step(APP, "Log message", value="project=${project} n=${n}"),
        Step("${copy}", "Check value", "equals", "other", on_fail="continue"),
        Step("${missing}", "Check value", "equals", "x", on_fail="continue"),
        Step(APP, "Log message", value="${nope}", on_fail="continue"),
    ])
    assert [s.sentence() for s in wf.steps[:3]] == [
        'Set ${copy} to "${project}_copy"', 'Check ${copy} equals "demo_copy"',
        'Check ${copy} starts with "DEMO" (ignore case)']
    assert wf.variable_names() == ["project", "copy", "n", "missing"]
    res = Engine(wf, tmp_path, {}, lambda *e: events.append(e), threading.Event(), debug=True).run()
    assert [r.status for r in res.results] == ["passed"] * 7 + ["failed", "error", "error"]
    assert res.variables == {"project": "demo", "copy": "demo_copy", "n": "7"}
    assert "${n} = '7'" in res.results[5].log
    assert "project=demo n=7" in res.results[6].log
    assert any("'project=${project} n=${n}' → 'project=demo n=7'" in m for m in res.results[6].log)  # detailed log
    assert res.results[7].message == "${copy} is 'demo_copy', expected: equals 'other'"
    assert res.results[8].message.startswith("variable ${missing} has no value yet")
    assert res.results[9].message.startswith("variable ${nope} has no value yet")
    assert ("var", 0, ("copy", "demo_copy")) in events                        # live variables view
    write_reports([res], tmp_path / "rep")
    log = (tmp_path / "rep" / "run.log").read_text(encoding="utf-8")
    assert "| project=demo n=7" in log and "${copy} = 'demo_copy'" in log


def test_old_set_variable_steps_are_migrated(tmp_path):
    import json
    p = tmp_path / "old.wf.json"
    p.write_text(json.dumps({"steps": [{"object": APP, "action": "Set variable", "value": "1", "store_as": "op"}]}))
    s = Workflow.load(p).steps[0]
    assert (s.object, s.action, s.value, s.store_as) == ("${op}", "Set value", "1", "")


def test_variable_steps_export_runs(tmp_path):
    import subprocess
    import sys
    wf = Workflow("v", variables={"a": "x"}, steps=[
        Step("${b}", "Set value", value="${a}y"), Step("${b}", "Check value", "equals", "xy"),
        Step("${b}", "Log value"), Step(APP, "Log message", value="b is ${b}"),
        Step(APP, "Run command", value="echo 3", store_as="n"), Step("${n}", "Check number", "le", "3")])
    script = tmp_path / "v.py"
    script.write_text(to_python(wf, "v.py"), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "b is xy" in out.stdout and "PASSED" in out.stdout


# ---- functions -------------------------------------------------------------------------------

def _fn_lib(tmp_path, monkeypatch):
    from qac_nl.workflow import functions
    monkeypatch.setenv("QAC_NL_FUNCTIONS", str(tmp_path / "functions"))
    return functions


def test_function_save_detect_params_and_call(tmp_path, monkeypatch):
    import threading
    from qac_nl.workflow.engine import Engine
    from qac_nl.workflow.model import FUNC
    functions = _fn_lib(tmp_path, monkeypatch)
    body = [Step("${greeting}", "Set value", value="Hello ${who}"),
            Step(APP, "Run command", value="echo ${greeting}!", store_as="said"),
            Step("${said}", "Check value", "contains", "${who}"),
            Step(APP, "Log message", value="said ${said}")]
    assert functions.needed_variables(body) == ["who"]          # greeting and said are set inside
    fn = functions.make_function("Greet", body, {}, {"who": "world"}, "Say hello")
    path = functions.save(fn)
    assert path.name == "greet.fn.json" and '"format": "qac-nl-function/1"' in path.read_text(encoding="utf-8")
    assert "Call: Greet" in [a.name for a in actions_for(FUNC)]

    wf = Workflow("uses greet", variables={"who": "caller"}, steps=[
        Step(FUNC, "Call: Greet", value="who=QAC"),
        Step("${said}", "Check value", "equals", "Hello QAC!"),   # functions return values via variables
        Step("${who}", "Check value", "equals", "caller"),        # parameters are restored after the call
        Step(FUNC, "Call: Greet"),                                # default parameter value
        Step("${said}", "Check value", "equals", "Hello world!"),
        Step(FUNC, "Call: Greet", value="nobody=1", on_fail="continue"),
        Step(FUNC, "Call: Missing", on_fail="continue"),
    ])
    assert wf.steps[0].sentence() == "Call Greet (who=QAC)"
    assert "has no parameter 'nobody'" in wf.steps[5].problems()[0]
    assert "not found" in wf.steps[6].problems()[0]
    res = Engine(wf, tmp_path / "art", {}, lambda *e: None, threading.Event()).run()
    assert [r.status for r in res.results] == ["passed"] * 5 + ["error", "error"]
    log = res.results[0].log
    assert log[0] == "ƒ Greet: start (who=QAC)" and "ƒ Greet 2. ✔ Run command: echo ${greeting}!  → save as ${said}  => Hello QAC!" in log
    assert "said Hello QAC!" in log and log[-1] == "ƒ Greet: done"


def test_function_failure_message_and_nesting(tmp_path, monkeypatch):
    import threading
    from qac_nl.workflow.engine import Engine
    from qac_nl.workflow.model import FUNC
    functions = _fn_lib(tmp_path, monkeypatch)
    functions.save(functions.make_function("Inner", [Step("${x}", "Check value", "equals", "1")], {}, {"x": "1"}))
    functions.save(functions.make_function("Outer", [Step(FUNC, "Call: Inner", value="x=${y}")], {}, {"y": "1"}))
    wf = Workflow("w", steps=[Step(FUNC, "Call: Outer"), Step(FUNC, "Call: Outer", value="y=2")])
    res = Engine(wf, tmp_path / "art", {}, lambda *e: None, threading.Event()).run()
    assert res.results[0].status == "passed"
    assert res.results[1].status == "failed"
    assert res.results[1].message == ("in function 'Outer', step 1 (Call Inner (x=${y})): in function 'Inner', "
                                      "step 1 (Check ${x} equals \"1\"): ${x} is '2', expected: equals '1'")
    # recursion is stopped with a clear error
    functions.save(functions.make_function("Loop", [Step(FUNC, "Call: Loop")], {}, {}))
    res = Engine(Workflow("w", steps=[Step(FUNC, "Call: Loop")]), tmp_path / "a", {}, None, threading.Event()).run()
    assert res.results[0].status == "error" and "10 levels deep" in res.results[0].message


def test_function_inline_and_export(tmp_path, monkeypatch):
    import subprocess
    import sys
    from qac_nl.workflow.model import FUNC
    functions = _fn_lib(tmp_path, monkeypatch)
    functions.save(functions.make_function("Twice", [Step("${out}", "Set value", value="${v}${v}")], {}, {"v": "a"}))
    steps, _ = functions.inline([Step(FUNC, "Call: Twice", value="v=b")])
    assert [(s.object, s.action, s.value) for s in steps] == [("${v}", "Set value", "b"), ("${out}", "Set value", "${v}${v}")]
    wf = Workflow("e", steps=[Step(FUNC, "Call: Twice", value="v=xy"), Step("${out}", "Check value", "equals", "xyxy")])
    script = tmp_path / "e.py"
    script.write_text(to_python(wf, "e.py"), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
