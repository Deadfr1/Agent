import secrets
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.orm import Session

from app.agent.orchestrator import run_turn
from app.config import get_settings
from app.db import get_db
from app.llm import OpenRouterClient
from app.models import Conversation, Message, QuoteDraft
from app.quotes import quote_preview_text
from app.schemas import ChatRequest

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")
security = HTTPBasic()


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request):
    return templates.TemplateResponse(request, "chat.html")


@router.get("/manager", response_class=HTMLResponse)
async def manager_page(request: Request):
    return templates.TemplateResponse(request, "manager.html")


@router.post("/api/chat")
async def chat(
    payload: ChatRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    session_token: Annotated[str | None, Cookie()] = None,
):
    conversation = None
    if session_token:
        conversation = db.query(Conversation).filter_by(session_token=session_token).one_or_none()
    if conversation is None:
        session_token = secrets.token_urlsafe(32)
        conversation = Conversation(session_token=session_token, status="open")
        db.add(conversation)
        db.commit()
        db.refresh(conversation)
        response.set_cookie(
            "session_token",
            session_token,
            httponly=True,
            samesite="lax",
        )

    settings = get_settings()
    if settings.openrouter_api_key and settings.openrouter_model:
        client = OpenRouterClient(
            settings.openrouter_api_key,
            settings.openrouter_model,
            settings.openrouter_timeout,
        )
    else:
        client = None

    if client is None:
        text = "Модель не настроена. Передаю вопрос в очередь менеджера."
        conversation.status = "manager_review"
        db.add(
            Message(
                conversation_id=conversation.id,
                role="customer",
                text=payload.text,
                masked_text=payload.text,
            )
        )
        db.add(
            Message(
                conversation_id=conversation.id,
                role="agent",
                text=text,
                masked_text=text,
            )
        )
        db.commit()
        return {
            "conversation_id": conversation.id,
            "text": text,
            "status": conversation.status,
            "citations": [],
            "quote_draft_id": None,
            "quote_preview": None,
        }

    result = await run_turn(db, conversation.id, payload.text, client)
    return {
        "conversation_id": conversation.id,
        "text": result.text,
        "status": result.status,
        "citations": result.citations,
        "quote_draft_id": result.quote_draft_id if result.status == "open" else None,
        "quote_preview": result.quote_preview,
    }


@router.get("/api/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    session_token: Annotated[str | None, Cookie()] = None,
):
    conversation = db.query(Conversation).filter_by(
        id=conversation_id,
        session_token=session_token,
    ).one_or_none()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    messages = (
        db.query(Message)
        .filter_by(conversation_id=conversation.id)
        .order_by(Message.created_at)
        .all()
    )
    return [
        {
            "id": message.id,
            "role": message.role,
            "text": message.text,
            "citations": message.citations,
            "created_at": message.created_at.isoformat(),
        }
        for message in messages
    ]


@router.post("/api/conversations/{conversation_id}/quotes/{quote_id}/confirm")
async def confirm_quote(
    conversation_id: int,
    quote_id: int,
    db: Annotated[Session, Depends(get_db)],
    session_token: Annotated[str | None, Cookie()] = None,
):
    conversation = db.query(Conversation).filter_by(
        id=conversation_id,
        session_token=session_token,
    ).one_or_none()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conversation.status != "open":
        raise HTTPException(status_code=409, detail="Conversation is not open")

    state = conversation.state if isinstance(conversation.state, dict) else {}
    if state.get("pending_quote_id") != quote_id:
        raise HTTPException(status_code=409, detail="Quote is not awaiting confirmation")
    quote = db.query(QuoteDraft).filter_by(
        id=quote_id,
        conversation_id=conversation.id,
        status="draft",
        reviewed_at=None,
    ).one_or_none()
    preview_id = state.get("quote_preview_message_id")
    preview = db.query(Message).filter_by(
        id=preview_id,
        conversation_id=conversation.id,
        role="agent",
    ).one_or_none() if isinstance(preview_id, int) else None
    if quote is None or preview is None or preview.text != quote_preview_text(quote):
        raise HTTPException(status_code=409, detail="Quote preview must be presented first")

    confirmation = "Подтверждаю подготовку черновика коммерческого предложения."
    db.add(
        Message(
            conversation_id=conversation.id,
            role="customer",
            text=confirmation,
            masked_text=confirmation,
        )
    )
    db.add(
        Message(
            conversation_id=conversation.id,
            role="agent",
            text="Черновик передан менеджеру на проверку.",
            masked_text="Черновик передан менеджеру на проверку.",
        )
    )
    conversation.status = "manager_review"
    conversation.state = {
        **state,
        "pending_quote_id": None,
        "quote_preview_message_id": None,
        "confirmed_quote_id": quote.id,
    }
    db.commit()
    return {"status": conversation.status, "quote_draft_id": quote.id}


def require_manager(
    credentials: Annotated[HTTPBasicCredentials, Depends(security)],
):
    if not secrets.compare_digest(
        credentials.password,
        get_settings().manager_password,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid manager password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


@router.get("/api/manager/conversations")
async def manager_conversations(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[str, Depends(require_manager)],
):
    conversations = (
        db.query(Conversation)
        .order_by(Conversation.updated_at.desc())
        .all()
    )
    return [
        {
            "id": conversation.id,
            "status": conversation.status,
            "stage": conversation.stage,
            "updated_at": conversation.updated_at.isoformat(),
        }
        for conversation in conversations
    ]


@router.get("/api/manager/conversations/{conversation_id}")
async def manager_conversation(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[str, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    messages = (
        db.query(Message)
        .filter_by(conversation_id=conversation.id)
        .order_by(Message.created_at)
        .all()
    )
    return {
        "id": conversation.id,
        "status": conversation.status,
        "messages": [
            {
                "role": message.role,
                "text": message.text,
                "citations": message.citations,
                "created_at": message.created_at.isoformat(),
            }
            for message in messages
        ],
    }


@router.post("/api/manager/conversations/{conversation_id}/takeover")
async def manager_takeover(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[str, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation.status = "manager_assigned"
    db.commit()
    return {"status": conversation.status}


@router.post("/api/manager/conversations/{conversation_id}/messages")
async def manager_reply(
    conversation_id: int,
    payload: ChatRequest,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[str, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    db.add(
        Message(
            conversation_id=conversation.id,
            role="manager",
            text=payload.text,
            masked_text=payload.text,
        )
    )
    db.commit()
    return {"status": "ok"}


@router.post("/api/manager/conversations/{conversation_id}/close")
async def manager_close(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[str, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation.status = "closed"
    db.commit()
    return {"status": conversation.status}
