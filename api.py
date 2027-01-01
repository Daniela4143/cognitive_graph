import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, field_validator  # 自動檢驗型別
from extract import (
    ExtractionValidationError,
    GeminiExtractionTimeoutError,
    extract_cognitive_graph,
)
from services import process_extraction
from services import ExtractionProcessingError, TransactionStatusUnknownError
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger(__name__)

"""
RUN CMD: uvicorn api:app --reload
指令中的 api (檔案名稱): api.py 是 FastAPI 的 server 端程式，提供 API 給前端或其他服務使用
指令中的 app (FastAPI 的實例名稱): 對應到程式中的 app = FastAPI()
"""

class ExtractRequest(BaseModel):
    text: str   
    reaction_type: str | None = None
    reaction_note: str | None = None

    @field_validator("text")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be empty or whitespace")
        return value

app = FastAPI() 

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],    # 允許所有來源的請求
    allow_methods=["*"],      # 允許所有 HTTP 方法
    allow_headers=["*"]     # 允許所有標頭
)

@app.get("/")   # get: client 端獲取 server 端的資料
async def root():
    return {"message": "Hello from cognitive graph API"}

@app.post("/extract")   # post: client 端向 server 端發送資料
def extract(request: ExtractRequest): # 使用自定義class, 檢驗傳入的資料型別
    try:
        result = extract_cognitive_graph(request.text)
    except GeminiExtractionTimeoutError as e:
        logger.exception("Gemini extraction timed out.")
        raise HTTPException(
            status_code=504,
            detail="Gemini extraction timed out. Please try again.",
        ) from e
    except ExtractionValidationError as e:
        logger.exception("Gemini returned an invalid extraction result.")
        raise HTTPException(
            status_code=422,
            detail="Gemini returned an invalid extraction result.",
        ) from e
    except Exception as e:
        logger.exception("Gemini extraction failed.")
        raise HTTPException(
            status_code=502,
            detail="Gemini extraction failed. Please try again.",
        ) from e

    try:
        processing_result = process_extraction(
            request.text,
            result,
            reaction_type=request.reaction_type,
            reaction_note=request.reaction_note
        )
    except ExtractionProcessingError as e:
        logger.exception("Extraction processing failed before the database transaction.")
        raise HTTPException(
            status_code=503,
            detail="Extraction processing failed. Please try again.",
        ) from e
    except TransactionStatusUnknownError as e:
        logger.exception("Database transaction status could not be confirmed.")
        raise HTTPException(
            status_code=503,
            detail="Data status could not be confirmed. Check whether it was saved before retrying.",
        ) from e
    except Exception as e:
        logger.exception("Unexpected extraction processing failure.")
        raise HTTPException(
            status_code=503,
            detail="Extraction processing failed. Please try again.",
        ) from e

    matching_status = (
        processing_result.get("matching_status")
        if isinstance(processing_result, dict)
        else None
    )

    return {
        "status": (
            "saved_matching_incomplete"
            if matching_status != "complete"
            else "success"
        ),
        "node_count": len(result.get("nodes", [])),
        "forward_question": result.get("forward_question")
    }
