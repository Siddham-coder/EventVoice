"""News generation studio, editorial workspace, and TXT/PDF export routes."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app.database import db_session, row_to_dict
from app.models import ArticleActionRequest, ArticleUpdateRequest, NewsGenerateRequest
from app.services.export_service import export_article_pdf, export_article_txt
from app.services.news_generator import (
    NewsGenerationError,
    apply_editorial_action,
    generate_news_article,
    get_article,
    list_articles,
    update_article,
)

router = APIRouter(prefix="/api/news", tags=["news"])


@router.post("/generate", status_code=201)
async def generate_news(payload: NewsGenerateRequest) -> dict:
    """Generate a structured news article, 60-word brief, bulletin, chronological report, or social post."""
    try:
        return await generate_news_article(
            event_id=payload.event_id,
            fmt=payload.format,
            language=payload.language,
        )
    except NewsGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/articles")
def get_articles(event_id: int | None = Query(default=None)) -> list[dict]:
    """List saved articles, optionally filtered by event_id."""
    return list_articles(event_id=event_id)


@router.get("/articles/{article_id}")
def get_single_article(article_id: int) -> dict:
    """Retrieve a single saved article with its evidence map."""
    article = get_article(article_id)
    if not article:
        raise HTTPException(status_code=404, detail=f"Article {article_id} not found.")
    return article


@router.patch("/articles/{article_id}")
def edit_article(article_id: int, payload: ArticleUpdateRequest) -> dict:
    """Edit headline, subheadline, content, or editorial approval status."""
    try:
        return update_article(
            article_id,
            headline=payload.headline,
            subheadline=payload.subheadline,
            dateline=payload.dateline,
            content=payload.content,
            language=payload.language,
            editorial_status=payload.editorial_status,
        )
    except NewsGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/articles/{article_id}/action")
async def editorial_action(article_id: int, payload: ArticleActionRequest) -> dict:
    """Run an editorial action: regenerate_headline, regenerate_article, shorten, expand, or translate."""
    try:
        return await apply_editorial_action(
            article_id,
            action=payload.action,
            target_language=payload.target_language,
        )
    except NewsGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _safe_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_")[:60] or "eventvoice_report"
    return f"{slug}.{ext}"


@router.get("/articles/{article_id}/export/txt")
def export_txt(article_id: int) -> Response:
    """Download the article as a TXT file."""
    article = get_article(article_id)
    if not article:
        raise HTTPException(status_code=404, detail=f"Article {article_id} not found.")
    with db_session() as conn:
        event = row_to_dict(conn.execute("SELECT * FROM events WHERE id = ?", (article["event_id"],)).fetchone())
    data = export_article_txt(article, event)
    filename = _safe_filename(article["headline"], "txt")
    return Response(
        content=data,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/articles/{article_id}/export/pdf")
def export_pdf(article_id: int) -> Response:
    """Download the article as a formatted PDF file."""
    article = get_article(article_id)
    if not article:
        raise HTTPException(status_code=404, detail=f"Article {article_id} not found.")
    with db_session() as conn:
        event = row_to_dict(conn.execute("SELECT * FROM events WHERE id = ?", (article["event_id"],)).fetchone())
    data = export_article_pdf(article, event)
    filename = _safe_filename(article["headline"], "pdf")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
