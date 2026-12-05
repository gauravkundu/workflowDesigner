from qac_nl.spy.core import pywinauto_code
from qac_nl.spy.objectmap import ObjectMap, suggest_name

MAIN = {"class_name": "PRQA::UI::GUI::Workplace::MainWindow", "control_type": "Window"}


def test_suggest_name_squish_style():
    rn = {"window": MAIN, "title": "Open Project...", "control_type": "Button"}
    assert suggest_name(rn) == "MainWindow.Open_Project_Button"
    rn2 = {"window": MAIN, "auto_id": "A.B.addComponentToToolchainButton", "control_type": "Button"}
    assert suggest_name(rn2) == "MainWindow.addComponentToToolchainButton_Button"
    assert suggest_name(rn2, {"name": ">"}) == "MainWindow.addComponentToToolchainButton_Button"
    assert suggest_name({"window": MAIN}) == "MainWindow"
    assert suggest_name({"window": MAIN, "title": "OK", "control_type": "Button", "found_index": 2}).endswith("_2")


def test_object_map_add_dedupe_save_reload(tmp_path):
    p = tmp_path / "objects.json"
    om = ObjectMap(p)
    a = {"window": MAIN, "title": "Save", "control_type": "Button"}
    b = {"window": MAIN, "title": "Save", "control_type": "Button", "found_index": 1}
    assert om.add("Save", a) == "Save"
    assert om.add("Other", a) == "Save"          # same real name -> existing entry
    assert om.add("Save", b) == "Save_2"         # name clash -> suffixed
    om.save()
    om2 = ObjectMap(p)
    assert om2.names() == ["Save", "Save_2"] and om2.get("Save_2") == b
    om2.rename("Save_2", "SaveSecond")
    om2.remove("Save")
    assert om2.names() == ["SaveSecond"]


def test_pywinauto_code():
    rn = {"window": MAIN, "title": "Save", "control_type": "Button"}
    assert pywinauto_code(rn) == ('Desktop(backend="uia").window(class_name="PRQA::UI::GUI::Workplace::MainWindow", '
                                  'control_type="Window").child_window(title="Save", control_type="Button")')


def test_volatile_window_classes_and_names():
    from qac_nl.spy.core import VOLATILE_CLASS
    assert VOLATILE_CLASS.search("WindowsForms10.Window.8.app.0.1ae23bb_r8_ad1")
    assert VOLATILE_CLASS.search("HwndWrapper[App.exe;;3f2a]")
    assert not VOLATILE_CLASS.search("PRQA::UI::GUI::Workplace::MainWindow")
    assert not VOLATILE_CLASS.search("Notepad")
    rn = {"window": {"control_type": "Window", "auto_id": "DemoForm"}, "auto_id": "saveButton", "control_type": "Button"}
    assert suggest_name(rn, {"name": "Save"}) == "DemoForm.Save_Button"
    assert suggest_name(rn) == "DemoForm.saveButton_Button"
    assert suggest_name({**rn, "title": "Save"}) == "DemoForm.Save_Button"


class _Win:
    def __init__(self, cls, title, ct="Window"):
        self.class_name, self.name, self.control_type = cls, title, ct


def test_find_window_title_is_only_a_preference(monkeypatch):
    import pytest
    from qac_nl.spy import core
    wins = [_Win(MAIN["class_name"], "sample_mixsource - Perforce QAC 2026.4"), _Win("Other", "x")]

    def fake_find(top_level_only=True, **crit):
        keys = {"class_name": "class_name", "title": "name", "control_type": "control_type"}
        return [w for w in wins if all(getattr(w, keys[k]) == v for k, v in crit.items())]
    monkeypatch.setattr(core, "_find", fake_find)
    # captured while the title was different: still found through the stable class name
    assert core.find_window({**MAIN, "title": "Perforce QAC Source Code Analysis 2026.4"}) is wins[0]
    # two instances open: a clear error instead of driving a random one
    wins.append(_Win(MAIN["class_name"], "Perforce QAC Source Code Analysis 2026.4"))
    assert core.find_window({**MAIN, "title": "Perforce QAC Source Code Analysis 2026.4"}) is wins[2]
    with pytest.raises(core.ResolveError, match="more than once"):
        core.find_window(dict(MAIN))
    # a title-only window that is gone is still "not found"
    with pytest.raises(core.ResolveError, match="window not found"):
        core.find_window({"control_type": "Window", "title": "Gone"})
