"""Optional real ComfyUI CPU execution. Pass the ComfyUI root as argument."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
sys.argv = ["smoke", "--cpu", "--disable-metadata"]
import execution
import folder_paths
import nodes

sys.path.insert(0, str(root))
from examples.workflows import graph

folder_paths.set_output_directory(str(root / ".smoke"))
(root / ".smoke").mkdir(exist_ok=True)
assert asyncio.run(nodes.load_custom_node(str(root)))
assert len([n for n in nodes.NODE_CLASS_MAPPINGS if n.startswith("DevTools")]) >= 30
server = SimpleNamespace(client_id=None, send_sync=lambda *args: None, last_node_id=None)
executor = execution.PromptExecutor(server, cache_args={"ram": 0, "ram_inactive": 0, "lru": 0})
# Validate the live preset without making external requests or spending API credits.
live_api, _ = graph("github_openai")
valid = asyncio.run(execution.validate_prompt("github_openai", live_api, None))
assert valid[0] and not valid[3], valid

comparison_api, _ = graph("model_comparison")
valid = asyncio.run(execution.validate_prompt("model_comparison", comparison_api, None))
assert valid[0] and not valid[3], valid
for node in comparison_api.values():
    if node["class_type"] == "DevToolsGit":
        node["inputs"].update(provider="fixture", repository="broken")
    elif node["class_type"] == "DevToolsLLM":
        node["inputs"].update(provider="fixture", model="demo")
    elif node["class_type"] == "DevToolsComparison":
        node["inputs"]["monitor_gpu"] = False
executor.execute(comparison_api, "comparison", execute_outputs=valid[2])
assert executor.success, executor.status_messages
rows = json.loads(next(iter(executor.history_result["outputs"].values()))["comparison"][0])["rows"]
assert len(rows) == 3 and all(r["status"] == "success" for r in rows)
print("model_comparison: 3 fixture runs")
for kind in ("minimal", "offline", "full", "fixed", "lazy"):
    api, _ = graph("full" if kind == "fixed" else kind)
    if kind == "fixed":
        api["1"]["inputs"]["repository"] = "fixed"
    if kind == "lazy":
        api["90"] = {
            "class_type": "DevToolsGit",
            "inputs": dict(api["1"]["inputs"], provider="local", local_path="DO_NOT_EVALUATE"),
        }
        api["91"] = {
            "class_type": "DevToolsChangeset",
            "inputs": dict(api["2"]["inputs"], git=["90", 0]),
        }
        api["92"] = {
            "class_type": "DevToolsSwitchChangeset",
            "inputs": {"condition": True, "true_branch": ["2", 0], "false_branch": ["91", 0]},
        }
        api["3"]["inputs"]["cs"] = ["92", 0]
    if kind == "offline":
        api["93"] = {"class_type": "DevToolsInspector", "inputs": {"value": ["3", 0]}}
        api["94"] = {"class_type": "DevToolsModels", "inputs": {"llm": ["5", 0]}}
        api["95"] = {"class_type": "DevToolsInspector", "inputs": {"value": ["94", 0]}}
    valid = asyncio.run(execution.validate_prompt(kind, api, None))
    assert valid[0] and not valid[3], valid
    executor.execute(api, kind, execute_outputs=valid[2])
    assert executor.success, executor.status_messages
    outputs = executor.history_result["outputs"]
    report = json.loads(next(v for v in outputs.values() if "report" in v)["report"][0])
    if kind == "offline":
        assert outputs["95"]["text"] == ["demo"] and outputs["93"]["bytes"][0] > 0
    print(kind, report["gate"], report["counts"])
    assert report["gate"]["status"] == ("PASSED" if kind == "fixed" else "NEEDS_HUMAN_REVIEW"), (
        report["results"]
    )
if root.parent.name == "dm-custom-nodes":
    assert asyncio.run(nodes.load_custom_node(str(root.parent)))
    assert "DMLlmModel" in nodes.NODE_CLASS_MAPPINGS
