"""Run the exact frozen 44-task OCR benchmark against a local OpenAI-compatible MiniCPM server."""

from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import platform
import re
import statistics
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("baseline", ROOT / "scripts/run_benchmark.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

OCR_RUN = ROOT / "ocr/runs/both-tenders-f16-v1"


def plain(content: str) -> str:
    if "<table" in content.lower() or "<tr" in content.lower():
        soup = BeautifulSoup(content, "html.parser")
        for row in soup.find_all("tr"):
            cells = row.find_all(["td", "th"], recursive=False)
            row.replace_with("\n" + " | ".join(c.get_text(" ", strip=True) for c in cells) + "\n")
        return html.unescape(soup.get_text(" ", strip=True))
    return html.unescape(content)


def ocr_page(sid: str, n: int) -> tuple[str, Path]:
    p = OCR_RUN / "results_json" / f"{sid}_page_{n:03}.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    blocks = data["crop_blocks"]
    text = "\n".join(f'[{b["label"]} #{b["order"]}] ' + plain(b.get("content", "")) for b in blocks)
    return f"【PDF第{n}页；以下内容来自专用OCR，不含原PDF文本层】\n" + text, p


_LEAF = {
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "string": {"type": "string"},
    "verbatim string": {"type": "string"},
    # Allowed enum values are stated only in the question text; the grammar does not hand them to the model.
    "enum": {"type": "string"},
    "array": {"type": "array", "items": {"type": "string"}},
    "array of numbers": {"type": "array", "items": {"type": "number"}},
}


def to_json_schema(shorthand):
    """Translate the benchmark's shorthand result_schema into a JSON Schema for constrained decoding."""
    if isinstance(shorthand, dict):
        return {
            "type": "object",
            "properties": {k: to_json_schema(v) for k, v in shorthand.items()},
            "required": list(shorthand),
            "additionalProperties": False,
        }
    if isinstance(shorthand, list):
        return {"type": "array", "items": to_json_schema(shorthand[0])}
    return dict(_LEAF[shorthand])


def wrapper_schema(case) -> dict:
    """The integration interface: {"result": <case schema>, "source_pages": [int, ...]}.

    source_pages is only typed as a non-empty integer array; the correct page numbers are NOT
    enumerated, so citation correctness is still the model's own answer.
    """
    return {
        "type": "object",
        "properties": {
            "result": to_json_schema(case["result_schema"]),
            "source_pages": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
        },
        "required": ["result", "source_pages"],
        "additionalProperties": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="http://127.0.0.1:18849")
    parser.add_argument("--model", default="MiniCPM5-15B-A2.5B")
    parser.add_argument("--run-name", default="minicpm-ocr-f16-plus-minicpm5-15b-a2.5b-q4")
    parser.add_argument("--qa-max-tokens", type=int, default=384)
    parser.add_argument("--extraction-max-tokens", type=int, default=1800)
    parser.add_argument(
        "--schema-mode",
        choices=["none", "wrapper"],
        default="none",
        help="wrapper: enforce the {result, source_pages} interface with llama.cpp JSON-schema constrained decoding; "
        "the prompt text is unchanged.",
    )
    args = parser.parse_args()

    out = ROOT / "runs" / args.run_name
    out.mkdir(parents=True, exist_ok=True)

    manifest = json.loads((ROOT / "data/frozen_manifest.json").read_text(encoding="utf-8"))
    for name, expected_sha in manifest["files"].items():
        actual_sha = hashlib.sha256((ROOT / "data" / name).read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"Frozen input changed: {name}"

    bench = json.loads((ROOT / "data/benchmark.v0.1.json").read_text(encoding="utf-8"))
    cases = bench["cases"]
    results_path = out / "results.jsonl"
    done = (
        {json.loads(line)["case_id"] for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()}
        if results_path.exists()
        else set()
    )

    health = requests.get(f"{args.endpoint.rstrip('/')}/health", timeout=10)
    health.raise_for_status()
    props = requests.get(f"{args.endpoint.rstrip('/')}/props", timeout=10).json()

    runtime = {
        "backend": "llama.cpp-openai",
        "endpoint": args.endpoint,
        "model": args.model,
        "run_name": args.run_name,
        "platform": platform.platform(),
        "server_props_build": props.get("build_info"),
        "model_path": props.get("model_path"),
        "input_manifest": manifest,
        "ocr_model": "MiniCPM-OCR-1.0 F16",
        "scope": "Fixed 44 tasks; exact same OCR block inputs and scorer as minicpm-ocr-f16-plus-minicpm5-2b.",
        "temperature": 0,
        "enable_thinking": False,
        "max_qa_tokens": args.qa_max_tokens,
        "max_extraction_tokens": args.extraction_max_tokens,
        "native_pdf_text_used": False,
        "schema_mode": args.schema_mode,
    }
    (out / "runtime.json").write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")

    for original in cases:
        if original["id"] in done:
            continue
        c = dict(original)
        parts = []
        inputs = {}
        for n in c["pdf_pages"]:
            t, p = ocr_page(c["source_id"], n)
            parts.append(t)
            inputs[str(p.relative_to(ROOT))] = hashlib.sha256(p.read_bytes()).hexdigest()
        c["context"] = "\n\n".join(parts)
        prompt = base.prompt_for(c)
        (out / f"{c['id']}.prompt.txt").write_text(prompt, encoding="utf-8")

        max_tokens = args.extraction_max_tokens if c["kind"] == "requirement_extraction" else args.qa_max_tokens
        t0 = time.perf_counter()
        output = ""
        error = None
        tokens = 0
        body = {
            "model": args.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "seed": 42,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if args.schema_mode == "wrapper":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "bid_probe_answer", "strict": True, "schema": wrapper_schema(c)},
            }
        try:
            resp = requests.post(f"{args.endpoint.rstrip('/')}/v1/chat/completions", json=body, timeout=180)
            resp.raise_for_status()
            payload = resp.json()
            output = payload["choices"][0]["message"].get("content") or ""
            tokens = int(payload.get("usage", {}).get("completion_tokens") or 0)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"

        scoring = base.score(c, output) if not error else {"json_valid": False, "exact": False, "errors": [error]}
        if c["kind"] == "requirement_extraction" and not error:
            native = "".join(
                json.loads((ROOT / "data" / f"{c['source_id']}.pages.json").read_text(encoding="utf-8"))[n - 1]["raw_text"]
                for n in c["pdf_pages"]
            )
            obj = base.parse_json(output) or {}
            res = obj.get("result", obj)
            items = res.get("items", []) if isinstance(res, dict) else []
            scoring["quotes_exactly_present_in_native_pdf"] = sum(
                bool(q := re.sub(r"\s+", "", str(i.get("quote", "")))) and q in re.sub(r"\s+", "", native)
                for i in items
            )

        row = {
            "case_id": c["id"],
            "kind": c["kind"],
            "source_id": c["source_id"],
            "pdf_pages": c["pdf_pages"],
            "seconds": time.perf_counter() - t0,
            "raw_output": output,
            "output_tokens": tokens,
            "error": error,
            "scoring": scoring,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "ocr_input_files": inputs,
            "schema_mode": args.schema_mode,
        }
        with results_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(
            json.dumps(
                {
                    "case_id": row["case_id"],
                    "kind": row["kind"],
                    "sec": round(row["seconds"], 2),
                    "exact": scoring.get("exact"),
                    "integration_pass": scoring.get("integration_pass"),
                    "err": row["error"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    rows = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_kind = {}
    for kind in sorted({r["kind"] for r in rows}):
        rr = [r for r in rows if r["kind"] == kind]
        secs = [r["seconds"] for r in rr]
        by_kind[kind] = {
            "cases": len(rr),
            "json_valid": sum(bool(r["scoring"].get("json_valid")) for r in rr),
            "exact": sum(r["scoring"].get("exact") is True for r in rr),
            "value_exact": sum(r["scoring"].get("value_exact") is True for r in rr),
            "field_correct": sum(int(r["scoring"].get("field_correct", 0)) for r in rr),
            "field_total": sum(int(r["scoring"].get("field_total", 0)) for r in rr),
            "single_json_object": sum(bool(r["scoring"].get("single_json_object")) for r in rr),
            "identifiable_citations": sum(bool(r["scoring"].get("source_pages_identifiable")) for r in rr),
            "integration_pass": sum(bool(r["scoring"].get("integration_pass")) for r in rr),
            "items": sum(int(r["scoring"].get("items", 0)) for r in rr),
            "valid_quote_count": sum(int(r["scoring"].get("valid_quote_count", 0)) for r in rr),
            "quote_count": sum(int(r["scoring"].get("quote_count", 0)) for r in rr),
            "quotes_in_native_pdf": sum(int(r["scoring"].get("quotes_exactly_present_in_native_pdf", 0)) for r in rr),
            "seconds_total": round(sum(secs), 2),
            "seconds_median": round(statistics.median(secs), 2) if secs else 0.0,
            "errors": sum(bool(r["error"]) for r in rr),
        }
    summary = {
        "run_name": args.run_name,
        "model": args.model,
        "completed": len(rows),
        "schema_mode": args.schema_mode,
        "by_kind": by_kind,
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
