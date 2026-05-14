from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter, HTTPException, UploadFile, File

from models.schemas import ChatRequest, ChatResponse, HealthResponse, DocumentUploadResponse
from services.investigation import run_investigation, continue_investigation

logger = structlog.get_logger()

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health():
    return HealthResponse()


@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    session_id = request.session_id or str(uuid.uuid4())

    logger.info(
        "chat_request",
        session_id=session_id,
        is_continuation=bool(request.session_id),
        user_id=request.user_id,
        message_preview=request.message,
    )

    try:
        if request.session_id:
            result = await continue_investigation(
                session_id=session_id,
                user_response=request.message,
            )
        else:
            result = await run_investigation(
                raw_query=request.message,
                session_id=session_id,
                user_id=request.user_id,
                airweave_collection=request.airweave_collection,
            )

        if result.get("clarification_needed"):
            logger.info("chat_clarification", session_id=session_id)

            return ChatResponse(
                session_id=session_id,
                type="clarification",
                message=result.get(
                    "clarification_question",
                    "Could you provide more details about the issue?",
                ),
            )

        report = result.get("final_report", {})

        logger.info(
            "chat_response",
            session_id=session_id,
            confidence=report.get("confidence"),
            affected_services=report.get("affected_services"),
        )

        return ChatResponse(
            session_id=session_id,
            type="response",
            message=report.get("summary", "Investigation complete."),
            report=report,
            confidence=report.get("confidence"),
        )

    except Exception as e:
        logger.error("chat_error", session_id=session_id, error=str(e))
        raise HTTPException(
            status_code=500,
            detail=f"Investigation failed: {str(e)}",
        )


@router.post("/documents/upload", response_model=DocumentUploadResponse)
async def upload_document(file: UploadFile = File(...)):
    if not file.filename or not file.filename.endswith(".md"):
        raise HTTPException(
            status_code=400,
            detail="Only .md (markdown) files are accepted.",
        )

    try:
        content_bytes = await file.read()
        content = content_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="File must be valid UTF-8 text.")

    if not content.strip():
        raise HTTPException(status_code=400, detail="File is empty.")

    logger.info("document_upload", filename=file.filename, size=len(content))

    try:
        from services.document_processor import process_document

        result = await process_document(
            title=file.filename.removesuffix(".md"),
            content=content,
        )

        return DocumentUploadResponse(
            filename=file.filename,
            status=result["status"],
            entities_count=result.get("entities_count", 0),
            relationships_count=result.get("relationships_count", 0),
            message=(
                f"Document processed: {result.get('entities_count', 0)} entities, "
                f"{result.get('relationships_count', 0)} relationships extracted."
                if result["status"] == "ok"
                else f"Document skipped: {result.get('reason', 'unknown')}"
            ),
        )

    except Exception as e:
        logger.error("document_upload_error", error=str(e))
        raise HTTPException(
            status_code=500,
            detail=f"Document processing failed: {str(e)}",
        )
