"""Container smoke test; no model/API calls or saved test conversations."""
from pathlib import Path
from unittest.mock import patch
import sqlite3
from copy import deepcopy

from ktem.main import App
from ktem.pages.chat.common import STATE

app = App()
app.make()
chat = app.chat_page
assert chat._indices_input[0].value == "all"
assert app.index_manager.indices[0].default_selector[0] == "all"
for component in (chat.reasoning_type, chat.model_type, chat.language,
                  chat.citation, chat.use_mindmap):
    assert component.value is None, "Hidden controls must defer to Settings"
settings = app.default_settings.flatten()
assert "reasoning.options.simple.highlight_citation" in settings
assert "reasoning.options.simple.create_mindmap" in settings

vehicle = {"Description": "Toyota RAV4 2012",
           "CarMake": {"CurrentTextValue": "Toyota"},
           "CarModel": {"CurrentTextValue": "RAV4"},
           "RegistrationYear": "2012"}
with patch("ktem.pages.chat.lookup_australia", return_value=vehicle):
    with sqlite3.connect("file:/app/ktem_app_data/user_data/sql.db?mode=ro", uri=True) as db:
        choices = db.execute("SELECT name,id FROM index__1__source").fetchall()
    result = chat.lookup_vehicle("ZDX925", "VIC", choices, STATE)
assert result[4] == "select"
assert len(result[5]["value"]) == 517
assert all("CBR" not in name for name, sid in choices if sid in result[5]["value"])
assert result[6]["app"]["selected_vehicle_context"]
assert "selected_vehicle_context" not in STATE.get("app", {})

# Exercise the actual pipeline-construction seam without calling an LLM. A stale
# selection containing Honda must be corrected even when reopening an old chat.
class StopBeforeRetrieval(Exception):
    pass

index = app.index_manager.indices[0]
with sqlite3.connect("file:/app/ktem_app_data/user_data/sql.db?mode=ro", uri=True) as db:
    uid = db.execute("SELECT id FROM user WHERE username='admin'").fetchone()[0]
legacy = deepcopy(STATE)
legacy.setdefault("app", {})["selected_vehicle_context"] = "make: Toyota; model: RAV4; year: 2012"
for mode in ("all", "select"):
    with patch.object(index, "get_retriever_pipelines", side_effect=StopBeforeRetrieval) as build:
        try:
            chat.create_pipeline(settings, None, None, None, None, None,
                                 legacy, None, uid, mode, [sid for _, sid in choices], uid)
        except StopBeforeRetrieval:
            pass
        scoped = build.call_args.args[2]
        assert scoped[0] == "select" and len(scoped[1]) == 517
        assert all("CBR" not in name for name, sid in choices if sid in scoped[1])
print("PASS: old chat scopes and Search All revalidated server-side")

assets = Path("/app/libs/ktem/ktem/assets")
js = (assets / "js/main.js").read_text()
assert 'conv_column.style.display = "none";' in js
assert 'conv_column.style.display === "none" ? "flex" : "none"' in js
assert "chat_setting_panel.insertBefore" not in js
assert "#chat-settings-expand { display: none !important; }" in (assets / "css/main.css").read_text()
print("PASS: Search All defaults, Settings delegation, vehicle scope, sidebar and controls")
