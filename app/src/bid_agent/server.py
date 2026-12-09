"""FastAPI backend server for MiniCPM Bid Response Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .agent import BidAgentOrchestrator
from .company_docs import render_company_page_png
from .exporters import DEFAULT_EXPORT_ROOT, compute_export_preflight, export_project_bundle
from .ingestion import DEFAULT_UPLOAD_ROOT
from .model_gateway import LocalMiniCPMGateway
from .ocr_index import render_fragment_crop_png
from .seed_data import BUILTIN_SUPPLEMENTS, TEMPLATE_SPECS
from .storage import ProjectStore

WEB_DIR = Path(__file__).resolve().parent / "web"


class CreateProjectRequest(BaseModel):
    name: str = ""
    scope_mode: str = "hn_core_demo"  # hn_core_demo | hn_full_85 | sx_regression
    project_code: str = "豫财招标采购-2025-示例"
    use_llm: bool = False


class ProductModelRequest(BaseModel):
    product_model: str


class UpdateRowRequest(BaseModel):
    user_response: Optional[str] = None
    deviation: Optional[str] = None
    deviation_note: Optional[str] = None
    product_model: Optional[str] = None


class ConfirmRowRequest(BaseModel):
    actor: str = "售前复核员"
    allow_negative_deviation: bool = False
    review_note: str = ""


class BuiltinSupplementRequest(BaseModel):
    supplement_id: str
    use_llm: bool = False


class ExportRequest(BaseModel):
    mode: str = "draft"


class ModelConfigRequest(BaseModel):
    llm_base_url: Optional[str] = None
    llm_model_name: Optional[str] = None
    ocr_base_url: Optional[str] = None


def create_app(
    store: Optional[ProjectStore] = None,
    export_root: Optional[Path] = None,
    upload_root: Optional[Path] = None,
) -> FastAPI:
    app = FastAPI(title="MiniCPM 投标响应表 Agent", version="0.2.0")
    proj_store = store or ProjectStore()
    gateway = LocalMiniCPMGateway()
    up_root = upload_root or DEFAULT_UPLOAD_ROOT
    orchestrator = BidAgentOrchestrator(store=proj_store, gateway=gateway, upload_root=up_root)
    exp_root = export_root or DEFAULT_EXPORT_ROOT

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (WEB_DIR / "index.html").read_text(encoding="utf-8")

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "models": gateway.health_status(),
            "templates": {k: v.model_dump() for k, v in TEMPLATE_SPECS.items()},
            "builtin_supplements": [
                {
                    "supplement_id": v["supplement_id"],
                    "title": v["title"],
                    "description": v["description"],
                }
                for v in BUILTIN_SUPPLEMENTS.values()
            ],
        }

    @app.post("/api/models/config")
    def update_model_config(body: ModelConfigRequest):
        if body.llm_base_url:
            gateway.config.llm_base_url = body.llm_base_url.strip()
        if body.llm_model_name:
            gateway.config.llm_model_name = body.llm_model_name.strip()
        if body.ocr_base_url:
            gateway.config.ocr_base_url = body.ocr_base_url.strip()
        return gateway.health_status()

    @app.get("/api/projects")
    def list_projects():
        return {"projects": proj_store.list_projects()}

    @app.post("/api/projects")
    def create_project(body: CreateProjectRequest):
        state = orchestrator.create_project(
            name=body.name,
            scope_mode=body.scope_mode,
            project_code=body.project_code,
            use_llm=body.use_llm,
        )
        return _project_response(state, orchestrator)

    @app.post("/api/projects/upload")
    async def upload_project(
        tender_file: UploadFile = File(...),
        company_files: list[UploadFile] = File(default=[]),
        name: str = Form(""),
        project_code: str = Form(""),
        bidder_name: str = Form("本企业（待填写）"),
        product_model: str = Form(""),
        template_id: str = Form("HN-F02"),
        page_range: str = Form(""),
        use_llm: bool = Form(False),
        use_ocr: bool = Form(True),
    ):
        tender_bytes = await tender_file.read()
        comp_payload: list[tuple[str, bytes]] = []
        for cf in company_files:
            if cf and cf.filename:
                comp_payload.append((cf.filename, await cf.read()))
        try:
            # Live OCR of scanned pages can take minutes; keep it off the event loop.
            state = await run_in_threadpool(
                orchestrator.create_project_from_upload,
                tender_filename=tender_file.filename or "tender.pdf",
                tender_bytes=tender_bytes,
                company_files=comp_payload,
                name=name,
                project_code=project_code,
                bidder_name=bidder_name,
                product_model=product_model,
                template_id=template_id,
                page_range=page_range,
                use_llm=use_llm,
                use_ocr=use_ocr,
            )
            return _project_response(state, orchestrator)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str):
        state = proj_store.load(project_id)
        if not state:
            raise HTTPException(status_code=404, detail="项目不存在")
        return _project_response(state, orchestrator)

    @app.get("/api/projects/{project_id}/fragments/{fragment_id}/crop.png")
    def get_fragment_crop(project_id: str, fragment_id: str, req_id: Optional[str] = None):
        state = proj_store.load(project_id)
        if not state:
            raise HTTPException(status_code=404, detail="项目不存在")
        frag = state.fragments.get(fragment_id)
        if not frag:
            raise HTTPException(status_code=404, detail=f"未找到OCR区域：{fragment_id}")
        pdf_override = None
        if state.uploaded_tender_filename:
            candidate = up_root / state.project_id / state.uploaded_tender_filename
            if candidate.is_file():
                pdf_override = candidate
        try:
            req = state.requirements.get(req_id) if req_id else None
            highlight = req.ocr_highlight_bbox if req and fragment_id in req.fragment_ids else None
            png = render_fragment_crop_png(frag, pdf_path_override=pdf_override, highlight_bbox=highlight)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return Response(content=png, media_type="image/png")

    @app.get("/api/projects/{project_id}/facts/{fact_id}/page.png")
    def get_fact_page(project_id: str, fact_id: str):
        state = proj_store.load(project_id)
        if not state:
            raise HTTPException(status_code=404, detail="项目不存在")
        fact = state.facts.get(fact_id)
        if not fact:
            raise HTTPException(status_code=404, detail=f"未找到企业事实：{fact_id}")
        doc = next((d for d in state.docs if d.doc_id == fact.doc_id), None)
        if not doc or not doc.stored_name or fact.source_page is None:
            raise HTTPException(status_code=404, detail="该证据没有可打开的原件页")
        path = up_root / state.project_id / doc.stored_name
        if not path.is_file():
            raise HTTPException(status_code=404, detail="原件文件已不在上传目录中")
        try:
            png = render_company_page_png(doc.stored_name, path.read_bytes(), fact.source_page, fact.source_bbox)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(content=png, media_type="image/png")

    @app.post("/api/projects/{project_id}/product_model")
    def set_product_model(project_id: str, body: ProductModelRequest):
        try:
            state = orchestrator.set_product_model(project_id, body.product_model)
            return _project_response(state, orchestrator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/projects/{project_id}/rows/{row_id}")
    def patch_row(project_id: str, row_id: str, body: UpdateRowRequest):
        try:
            state = orchestrator.update_row(
                project_id,
                row_id,
                user_response=body.user_response,
                deviation=body.deviation,
                deviation_note=body.deviation_note,
                product_model=body.product_model,
            )
            return _project_response(state, orchestrator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/rows/{row_id}/confirm")
    def confirm_row(project_id: str, row_id: str, body: ConfirmRowRequest):
        try:
            state = orchestrator.confirm_row(
                project_id,
                row_id,
                actor=body.actor,
                allow_negative_deviation=body.allow_negative_deviation,
                review_note=body.review_note,
            )
            return _project_response(state, orchestrator)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/rows/{row_id}/redraft")
    def redraft_row(project_id: str, row_id: str):
        try:
            res = orchestrator.redraft_row_with_minicpm(project_id, row_id)
            out = _project_response(res["state"], orchestrator)
            out["model_used"] = res["model_used"]
            return out
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/supplements/builtin")
    def apply_builtin_supplement(project_id: str, body: BuiltinSupplementRequest):
        try:
            res = orchestrator.apply_supplement(
                project_id,
                builtin_supplement_id=body.supplement_id,
                use_llm=body.use_llm,
            )
            out = _project_response(res["state"], orchestrator)
            out["changes"] = res["changes"]
            out["preserved_untouched_rows"] = res["preserved_untouched_rows"]
            return out
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/supplements/upload")
    async def upload_supplement(
        project_id: str,
        file: UploadFile = File(...),
        use_llm: bool = Form(False),
        use_ocr: bool = Form(True),
    ):
        raw_bytes = await file.read()
        try:
            res = orchestrator.apply_supplement(
                project_id,
                filename=file.filename or "upload.txt",
                file_bytes=raw_bytes,
                use_llm=use_llm,
                use_ocr=use_ocr,
            )
            out = _project_response(res["state"], orchestrator)
            out["changes"] = res["changes"]
            out["preserved_untouched_rows"] = res["preserved_untouched_rows"]
            return out
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/export")
    def export_project(project_id: str, body: ExportRequest):
        state = proj_store.load(project_id)
        if not state:
            raise HTTPException(status_code=404, detail="项目不存在")
        try:
            record, _ = export_project_bundle(state, mode=body.mode, export_root=exp_root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        state.exports.append(record)
        proj_store.save(state)
        out = _project_response(state, orchestrator)
        out["latest_export"] = record.model_dump()
        return out

    @app.get("/api/projects/{project_id}/exports/{export_id}/{filename}")
    def download_export_file(project_id: str, export_id: str, filename: str):
        safe_name = Path(filename).name
        file_path = exp_root / project_id / export_id / safe_name
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="导出文件不存在")
        return FileResponse(path=file_path, filename=safe_name)

    return app


def _project_response(state, orchestrator: BidAgentOrchestrator) -> dict:
    return {
        "project": state.model_dump(),
        "counts": orchestrator.compute_summary_counts(state),
        "triage": orchestrator.compute_gap_triage(state),
        "preflight": compute_export_preflight(state),
        "template": TEMPLATE_SPECS[state.template_id].model_dump(),
    }


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run("bid_agent.server:app", host="127.0.0.1", port=8790, reload=False)


if __name__ == "__main__":
    main()
