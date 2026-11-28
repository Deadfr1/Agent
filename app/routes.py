import secrets
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import is_manager_authenticated, require_manager
from app.agent.orchestrator import (
    _is_explicit_human_request,
    run_turn,
)
from app.config import get_settings
from app.db import get_db
from app.llm import OpenRouterClient
from app.models import Conversation, Message, QuoteDraft
from app.pii import mask_pii
from app.quotes import format_amount, quote_preview_text
from app.schemas import ChatRequest

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


def _quote_details(quote: QuoteDraft, status: str) -> dict:
    return {
        "id": quote.id,
        "conversation_id": quote.conversation_id,
        "status": status,
        "items": [
            {
                "sku": item.sku,
                "title": item.title,
                "quantity": item.quantity,
                "unit_price": (
                    format_amount(item.unit_price)
                    if item.unit_price is not None
                    else None
                ),
                "line_total": (
                    format_amount(item.line_total)
                    if item.line_total is not None
                    else None
                ),
                "currency": item.product.currency,
                "source_url": item.product.source_url,
            }
            for item in quote.items
        ],
        "buyer_fields": (
            quote.buyer_fields if isinstance(quote.buyer_fields, dict) else {}
        ),
        "subtotal": format_amount(quote.subtotal) if quote.subtotal is not None else None,
        "vat": format_amount(quote.vat) if quote.vat is not None else None,
        "grand_total": (
            format_amount(quote.grand_total)
            if quote.grand_total is not None
            else None
        ),
    }


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request):
    return templates.TemplateResponse(request, "chat.html")


@router.post("/chat/new")
async def new_chat():
    response = RedirectResponse("/chat", status_code=303)
    response.set_cookie(
        "session_token",
        secrets.token_urlsafe(32),
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/manager", response_class=HTMLResponse)
async def manager_page(request: Request):
    if not is_manager_authenticated(request):
        return RedirectResponse("/auth/login", status_code=303)
    return templates.TemplateResponse(request, "manager.html")


@router.get("/workspace", response_class=HTMLResponse)
async def workspace_page(request: Request):
    return templates.TemplateResponse(request, "workspace.html")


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

    if conversation.status != "open":
        if _is_explicit_human_request(payload.text):
            db.add(
                Message(
                    conversation_id=conversation.id,
                    role="customer",
                    text=payload.text,
                    masked_text=mask_pii(payload.text),
                )
            )
            handoff_text = "Передаю диалог менеджеру."
            db.add(
                Message(
                    conversation_id=conversation.id,
                    role="agent",
                    text=handoff_text,
                    masked_text=handoff_text,
                    citations=[],
                )
            )
            db.commit()
            return {
                "conversation_id": conversation.id,
                "text": handoff_text,
                "status": conversation.status,
                "citations": [],
                "product_cards": [],
                "quote_draft_id": None,
                "quote_preview": None,
            }
        conversation.status = "open"
        db.commit()

    settings = get_settings()
    if settings.openrouter_api_key and settings.openrouter_model:
        client = OpenRouterClient(
            settings.openrouter_api_key,
            settings.openrouter_model,
            settings.openrouter_timeout,
            max_output_tokens=settings.openrouter_max_output_tokens,
            proxy=settings.openrouter_proxy or None,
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
            "product_cards": [],
            "quote_draft_id": None,
            "quote_preview": None,
        }

    result = await run_turn(db, conversation.id, payload.text, client)
    quote = (
        db.get(QuoteDraft, result.quote_draft_id)
        if result.quote_draft_id and result.status == "open"
        else None
    )
    return {
        "conversation_id": conversation.id,
        "text": result.text,
        "status": result.status,
        "citations": result.citations,
        "show_citations": bool(result.citations),
        "product_cards": [
            card.model_dump(mode="json") for card in result.product_cards
        ],
        "quote_draft_id": result.quote_draft_id if result.status == "open" else None,
        "quote_preview": result.quote_preview,
        "quote_details": _quote_details(quote, "pending") if quote else None,
    }


@router.get("/api/chat/history")
async def chat_history(
    db: Annotated[Session, Depends(get_db)],
    session_token: Annotated[str | None, Cookie()] = None,
):
    if not session_token:
        return []
    conversation = db.query(Conversation).filter_by(
        session_token=session_token
    ).one_or_none()
    if conversation is None:
        return []
    messages = (
        db.query(Message)
        .filter_by(conversation_id=conversation.id)
        .order_by(Message.created_at, Message.id)
        .all()
    )
    state = conversation.state if isinstance(conversation.state, dict) else {}
    pending_quote_id = state.get("pending_quote_id")
    confirmed_quote_id = state.get("confirmed_quote_id")
    quote_id = pending_quote_id or confirmed_quote_id
    quote = (
        db.query(QuoteDraft)
        .filter_by(id=quote_id, conversation_id=conversation.id)
        .one_or_none()
        if isinstance(quote_id, int)
        else None
    )
    quote_status = (
        "reviewed" if quote and quote.status == "reviewed"
        else "pending" if pending_quote_id == quote_id
        else "customer_confirmed"
    )
    preview_message_id = state.get("quote_preview_message_id")
    quote_response_id = next(
        (
            message.id
            for message in messages
            if (
                quote
                and isinstance(preview_message_id, int)
                and message.id > preview_message_id
                and message.role == "agent"
            )
        ),
        None,
    )
    history = []
    for message in messages:
        if quote and message.id == preview_message_id:
            continue
        item = {
            "id": message.id,
            "role": message.role,
            "text": message.text,
            "citations": message.citations,
            "show_citations": message.role == "agent" and bool(message.citations),
            "created_at": message.created_at.isoformat(),
            "product_cards": [
                card.snapshot for card in message.product_cards
            ],
        }
        if quote and message.id == quote_response_id:
            item["quote_details"] = _quote_details(quote, quote_status)
        history.append(item)
    return history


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
    history = []
    for message in messages:
        history.append({
            "id": message.id,
            "role": message.role,
            "text": message.text,
            "citations": message.citations,
            "show_citations": message.role == "agent" and bool(message.citations),
            "created_at": message.created_at.isoformat(),
            "product_cards": [
                card.snapshot for card in message.product_cards
            ],
        })
    return history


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
        "quote_preview_message_id": preview.id,
        "confirmed_quote_id": quote.id,
    }
    db.commit()
    return {"status": conversation.status, "quote_draft_id": quote.id}


@router.get("/api/manager/conversations")
async def manager_conversations(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
):
    latest_message_id = (
        select(func.max(Message.id))
        .where(Message.conversation_id == Conversation.id)
        .correlate(Conversation)
        .scalar_subquery()
    )
    conversations = (
        db.query(Conversation, Message)
        .outerjoin(Message, Message.id == latest_message_id)
        .order_by(
            func.coalesce(Message.created_at, Conversation.updated_at).desc(),
            Conversation.id.desc(),
        )
        .all()
    )
    return [
        {
            "id": conversation.id,
            "status": conversation.status,
            "stage": conversation.stage,
            "updated_at": conversation.updated_at.isoformat(),
            "latest_message_preview": (
                _summary_excerpt(latest_message.text, limit=140)
                if latest_message
                else ""
            ),
            "latest_message_role": latest_message.role if latest_message else None,
            "latest_message_at": (
                latest_message.created_at.isoformat()
                if latest_message
                else None
            ),
        }
        for conversation, latest_message in conversations
    ]


def _summary_excerpt(text: str, limit: int = 240) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    excerpt = normalized[: limit - 1].rsplit(" ", 1)[0]
    return f"{excerpt}…"


@router.get("/api/manager/conversations/{conversation_id}")
async def manager_conversation(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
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
    state = conversation.state if isinstance(conversation.state, dict) else {}
    confirmed_quote_id = state.get("confirmed_quote_id")
    quote = (
        db.query(QuoteDraft)
        .filter_by(id=confirmed_quote_id, conversation_id=conversation.id)
        .one_or_none()
        if isinstance(confirmed_quote_id, int)
        else None
    )
    customer_message = next(
        (message for message in messages if message.role == "customer"),
        None,
    )
    latest_agent_message = next(
        (message for message in reversed(messages) if message.role == "agent"),
        None,
    )
    summary = {
        "request": (
            _summary_excerpt(customer_message.text)
            if customer_message
            else "Запрос клиента пока не зафиксирован."
        ),
        "outcome": (
            "Черновик КП подготовлен: "
            + ", ".join(item.title for item in quote.items)
            if quote
            else (
                _summary_excerpt(latest_agent_message.text)
                if latest_agent_message
                else "Решение пока не зафиксировано."
            )
        ),
        "next_action": "Уточнить запрос клиента и определить следующий шаг.",
    }
    if quote:
        price_differences = [
            (
                item,
                item.product.price,
            )
            for item in quote.items
            if item.unit_price is not None
            and item.product.price is not None
            and item.unit_price != item.product.price
        ]
        if price_differences:
            item, current_price = price_differences[0]
            currency = item.product.currency or ""
            summary["next_action"] = (
                f"Цена {item.title} требует сверки: в черновике "
                f"{item.unit_price} {currency}, в каталоге сейчас "
                f"{current_price} {currency}; подтвердить условия КП."
            )
        else:
            summary["next_action"] = (
                "Проверить актуальность цены и наличия, а также подтвердить "
                "НДС, оплату, поставку и срок действия КП."
            )
    elif conversation.status == "manager_review":
        summary["next_action"] = "Проверить обращение и связаться с клиентом."
    return {
        "id": conversation.id,
        "status": conversation.status,
        "summary": summary,
        "quote": (
            {
                **_quote_details(
                    quote,
                    "reviewed" if quote.status == "reviewed" else "customer_confirmed",
                ),
                "print_url": (
                    f"/api/manager/conversations/{conversation.id}"
                    f"/quotes/{quote.id}/print"
                ),
                "preview_message_id": state.get("quote_preview_message_id"),
                "buyer_fields": (
                    quote.buyer_fields
                    if isinstance(quote.buyer_fields, dict)
                    else {}
                ),
            }
            if quote
            else None
        ),
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "text": message.text,
                "citations": message.citations,
                "show_citations": message.role == "agent" and bool(message.citations),
                "created_at": message.created_at.isoformat(),
                "product_cards": [
                    card.snapshot for card in message.product_cards
                ],
            }
            for message in messages
        ],
    }


@router.get(
    "/api/manager/conversations/{conversation_id}/quotes/{quote_id}/print",
    response_class=HTMLResponse,
)
async def manager_quote_print(
    request: Request,
    conversation_id: int,
    quote_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
):
    quote = db.query(QuoteDraft).filter_by(
        id=quote_id,
        conversation_id=conversation_id,
    ).one_or_none()
    if quote is None:
        raise HTTPException(status_code=404, detail="Quote not found")
    return templates.TemplateResponse(
        request,
        "quote_print.html",
        {
            "quote": quote,
            "today": date.today().strftime("%d.%m.%Y"),
            "format_amount": format_amount,
        },
    )


@router.post("/api/manager/conversations/{conversation_id}/takeover")
async def manager_takeover(
    conversation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation.status = "manager_assigned"
    db.commit()
    return {"status": conversation.status}


@router.post(
    "/api/manager/conversations/{conversation_id}/quotes/{quote_id}/approve"
)
async def manager_approve_quote(
    conversation_id: int,
    quote_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    state = conversation.state if isinstance(conversation.state, dict) else {}
    if state.get("confirmed_quote_id") != quote_id:
        raise HTTPException(status_code=409, detail="Quote is not awaiting review")
    quote = db.query(QuoteDraft).filter_by(
        id=quote_id,
        conversation_id=conversation.id,
    ).one_or_none()
    if quote is None:
        raise HTTPException(status_code=404, detail="Quote not found")
    if quote.status == "reviewed":
        return {
            "status": conversation.status,
            "quote_status": quote.status,
            "quote_draft_id": quote.id,
        }
    if conversation.status != "manager_review":
        raise HTTPException(status_code=409, detail="Conversation is not awaiting review")

    quote.status = "reviewed"
    quote.reviewed_at = datetime.utcnow()
    conversation.status = "manager_assigned"
    db.add(
        Message(
            conversation_id=conversation.id,
            role="manager",
            text=(
                "Черновик КП проверен менеджером и передан в работу. "
                "Это не является оформлением заказа."
            ),
            masked_text=(
                "Черновик КП проверен менеджером и передан в работу. "
                "Это не является оформлением заказа."
            ),
        )
    )
    db.commit()
    return {
        "status": conversation.status,
        "quote_status": quote.status,
        "quote_draft_id": quote.id,
    }


@router.post("/api/manager/conversations/{conversation_id}/messages")
async def manager_reply(
    conversation_id: int,
    payload: ChatRequest,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[None, Depends(require_manager)],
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
    _: Annotated[None, Depends(require_manager)],
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation.status = "closed"
    db.commit()
    return {"status": conversation.status}
