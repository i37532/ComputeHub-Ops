"""Self-contained dashboard. Only synthetic observation data is included."""
import json
from .runtime import TITLES, ADVICE, BASE

def render(results,path):
    data=dict(results, titles=TITLES, advice=ADVICE)
    template=(BASE/"ops"/"report.html").read_text(encoding="utf8")
    payload=json.dumps(data,ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c")
    path.write_text(template.replace("/*DATA*/null",payload),encoding="utf8")
