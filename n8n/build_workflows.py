#!/usr/bin/env python3
"""Generate the importable n8n workflow JSON from the JavaScript in n8n/code/.

The JS files are the source of truth (reviewable, diffable). `//@include file.js` inlines a
shared snippet, because n8n Code nodes cannot import local modules.

    python3 n8n/build_workflows.py      # writes n8n/workflows/*.json

The generated workflows contain no secrets: keys and URLs are read from n8n's environment
($env) at run time.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CODE = ROOT / "code"
OUT = ROOT / "workflows"

MAIN_ID = "compAnalysisWf01"
ERROR_ID = "compAnalysisErr1"
WEBHOOK_ID = "5f1d6c1e-8f3a-4c2b-9a51-2f6a1d0c7b11"


def js(name: str) -> str:
    src = (CODE / name).read_text()
    return re.sub(r"^//@include (\S+)\s*$", lambda m: (CODE / m.group(1)).read_text(), src, flags=re.M)


def code_node(node_id, name, file, pos, each_item=False, notes=None):
    params = {"jsCode": js(file)}
    if each_item:
        params = {"mode": "runOnceForEachItem", **params}
    node = {"id": node_id, "name": name, "type": "n8n-nodes-base.code", "typeVersion": 2, "position": pos, "parameters": params}
    if notes:
        node |= {"notes": notes, "notesInFlow": True}
    return node


def signed_post_node(node_id, name, pos):
    """POST the pre-serialised, pre-signed body to the backend callback URL."""
    return {
        "id": node_id,
        "name": name,
        "type": "n8n-nodes-base.httpRequest",
        "typeVersion": 4.5,
        "position": pos,
        "retryOnFail": True,
        "maxTries": 3,
        "waitBetweenTries": 3000,
        "parameters": {
            "method": "POST",
            "url": "={{ $env.BACKEND_CALLBACK_URL }}",
            "sendHeaders": True,
            "specifyHeaders": "keypair",
            "headerParameters": {
                "parameters": [
                    {"name": "X-Callback-Timestamp", "value": "={{ $json.timestamp }}"},
                    {"name": "X-Callback-Signature", "value": "={{ $json.signature }}"},
                ]
            },
            "sendBody": True,
            "contentType": "raw",
            "rawContentType": "application/json",
            "body": "={{ $json.body }}",
            "options": {"timeout": 30000},
        },
    }


def chain(*names):
    return {a: {"main": [[{"node": b, "type": "main", "index": 0}]]} for a, b in zip(names, names[1:])}


def main_workflow():
    nodes = [
        {
            "id": "n01",
            "name": "Analysis request (webhook)",
            "type": "n8n-nodes-base.webhook",
            "typeVersion": 2.3,
            "position": [0, 300],
            "webhookId": WEBHOOK_ID,
            "parameters": {"httpMethod": "POST", "path": "competitive-analysis", "responseMode": "responseNode", "options": {}},
        },
        code_node("n02", "Verify signature & validate", "01_verify_request.js", [220, 300],
                  notes="HMAC check (no secret in payload)"),
        {
            "id": "n03",
            "name": "Respond 202 / 4xx",
            "type": "n8n-nodes-base.respondToWebhook",
            "typeVersion": 1.5,
            "position": [440, 300],
            "parameters": {
                "respondWith": "json",
                "responseBody": "={{ JSON.stringify($json.response) }}",
                "options": {"responseCode": "={{ $json.http_status }}"},
            },
        },
        code_node("n04", "Plan research (1 item per company)", "02_plan_targets.js", [660, 300]),
        code_node("n05", "Research official website", "03_crawl_official_site.js", [880, 300], each_item=True,
                  notes="robots.txt-aware, same-site only"),
        code_node("n06", "Claude: extract cited facts", "04_claude_extract_facts.js", [1100, 300], each_item=True,
                  notes="LLM pass 1, one call per company"),
        code_node("n07", "Validate citations & build table", "05_validate_citations.js", [1320, 300],
                  notes="Drops claims citing unknown evidence"),
        code_node("n08", "Claude: strategic synthesis", "06_claude_synthesize.js", [1540, 300],
                  notes="LLM pass 2, interpretation"),
        code_node("n09", "Assemble report & sign", "07_assemble_and_sign.js", [1760, 300]),
        signed_post_node("n10", "Send result to backend", [1980, 300]),
    ]
    return {
        "id": MAIN_ID,
        "name": "Competitive Analysis (reusable)",
        "active": False,
        "nodes": nodes,
        "connections": chain(*(n["name"] for n in nodes)),
        "settings": {
            "executionOrder": "v1",
            "errorWorkflow": ERROR_ID,
            "saveDataErrorExecution": "all",
            "saveDataSuccessExecution": "all",
            "saveExecutionProgress": True,
            "executionTimeout": 1800,
        },
        "pinData": {},
        "tags": [],
    }


def error_workflow():
    nodes = [
        {"id": "e01", "name": "On workflow error", "type": "n8n-nodes-base.errorTrigger", "typeVersion": 1, "position": [0, 300], "parameters": {}},
        code_node("e02", "Build & sign failure callback", "err_01_sign_failure.js", [220, 300]),
        signed_post_node("e03", "Report failure to backend", [440, 300]),
    ]
    return {
        "id": ERROR_ID,
        "name": "Competitive Analysis - error handler",
        "active": False,
        "nodes": nodes,
        "connections": chain(*(n["name"] for n in nodes)),
        "settings": {"executionOrder": "v1"},
        "pinData": {},
        "tags": [],
    }


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for filename, wf in (("competitive_analysis.json", main_workflow()), ("error_handler.json", error_workflow())):
        (OUT / filename).write_text(json.dumps(wf, indent=2) + "\n")
        print(f"wrote {OUT / filename}")
