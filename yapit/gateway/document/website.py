"""Website content: the markdown a page's extraction gave, made fit to read."""

from fastapi import HTTPException, status

from yapit.gateway.document.http import resolve_relative_urls


def readable_markdown(markdown: str, url: str | None) -> str:
    """Markdown with its relative URLs resolved against url. Raises HTTPException if it holds no content."""
    if not markdown.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Could not extract readable content from this page",
        )
    return resolve_relative_urls(markdown, url) if url else markdown
