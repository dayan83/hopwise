"""Replay the authored walkthrough offline; not a Jupyter-kernel/rendering test.

Keeps the committed notebook output-free. The executed copy, Vega-Lite chart
specifications and execution evidence are written only under ignored local_data.
"""
import ast
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import socket
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def execute():
    source = ROOT / "notebooks/01_silver_data_walkthrough.ipynb"
    original = source.read_bytes()
    notebook = json.loads(original)
    out = ROOT / "data_collection/local_data/silver/notebook_runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True)
    outputs = []; charts = []
    def display(value):
        if type(value).__module__.startswith("altair"):
            spec = value.to_dict()  # Includes Altair schema validation; no network rendering.
            path = out / (f"chart_{len(charts)+1}.vl.json")
            path.write_text(json.dumps(spec, default=str, indent=2), encoding="utf-8")
            charts.append(path.name)
            outputs.append({"output_type":"display_data", "metadata":{},
                "data":{"application/vnd.vegalite.v6+json":spec,"text/plain":"Validated offline Altair chart; VS Code visual rendering requires manual inspection."}})
        else:
            text = repr(value)
            data = {"text/plain":text}
            if hasattr(value,"to_html"): data["text/html"] = value.to_html()
            outputs.append({"output_type":"display_data","metadata":{},"data":data})
    def blocked(*args, **kwargs): raise RuntimeError("Walkthrough replay is offline; network access is forbidden")
    namespace = {"display":display,"__name__":"__main__"}
    started = time.monotonic(); cells = 0
    connect = socket.create_connection
    try:
        socket.create_connection = blocked
        for cell in notebook["cells"]:
            if cell["cell_type"] != "code": continue
            code = "".join(cell["source"]); tree = ast.parse(code)
            outputs = []; stdout = io.StringIO()
            with redirect_stdout(stdout):
                exec(compile(tree,str(source),"exec"),namespace)
            if stdout.getvalue(): outputs.append({"output_type":"stream","name":"stdout","text":stdout.getvalue()})
            cells += 1
            cell["execution_count"] = cells; cell["outputs"] = outputs
    finally:
        socket.create_connection = connect
    notebook["metadata"]["hopwise_execution_method"] = "Sequential offline Python replay; NOT a Jupyter kernel or VS Code rendering test"
    executed = out / "executed_walkthrough.ipynb"
    executed.write_text(json.dumps(notebook,indent=1,default=str)+"\n",encoding="utf-8")
    result = {"completed_utc":datetime.now(timezone.utc).isoformat(),"code_cells_passed":cells,
        "elapsed_seconds":round(time.monotonic()-started,3),"python":sys.version.split()[0],"platform":sys.platform,
        "execution_method":notebook["metadata"]["hopwise_execution_method"],"actual_jupyter_kernel":False,
        "notebook_source_sha256":sha256(original).hexdigest(),"executed_notebook_sha256":sha256(executed.read_bytes()).hexdigest(),
        "charts":charts,"output_directory":str(out),"source_notebook_unchanged":source.read_bytes()==original}
    (out/"execution.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2))
    return result


if __name__ == "__main__":
    execute()
