"""ISBN lookup and exact duplicate detection for the book intake flow."""

import re
from typing import Annotated, Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from homebox_companion import HomeboxGateway

from ..dependencies import get_gateway

router = APIRouter()

_COVER_HOSTS = {"books.google.com", "books.googleusercontent.com", "covers.openlibrary.org"}
_MAX_COVER_BYTES = 5 * 1024 * 1024


def normalize_isbn(value: str) -> str:
    return re.sub(r"[-\s]", "", str(value or "")).upper()


def valid_isbn(value: str) -> bool:
    isbn = normalize_isbn(value)
    if len(isbn) == 13 and isbn.startswith(("978", "979")) and isbn.isdigit():
        return sum(int(digit) * (1 if index % 2 == 0 else 3) for index, digit in enumerate(isbn)) % 10 == 0
    if len(isbn) == 10 and re.fullmatch(r"\d{9}[\dX]", isbn):
        return sum((10 - index) * (10 if digit == "X" else int(digit)) for index, digit in enumerate(isbn)) % 11 == 0
    return False


async def _provider_lookup(isbn: str) -> dict[str, Any] | None:
    timeout = httpx.Timeout(8.0, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        try:
            response = await client.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": f"isbn:{isbn}", "maxResults": 5},
            )
            response.raise_for_status()
            payload = response.json()
            for volume in payload.get("items", []):
                info = volume.get("volumeInfo", {})
                identifiers = {
                    normalize_isbn(x.get("identifier", "")) for x in info.get("industryIdentifiers", [])
                }
                if isbn not in identifiers:
                    continue
                return {
                    "title": info.get("title", ""),
                    "authors": info.get("authors", []),
                    "publisher": info.get("publisher", ""),
                    "published_date": info.get("publishedDate", ""),
                    "description": info.get("description", ""),
                    "language": info.get("language", ""),
                    "categories": info.get("categories", []),
                    "cover_url": info.get("imageLinks", {}).get("thumbnail", ""),
                    "average_rating": info.get("averageRating"),
                    "ratings_count": info.get("ratingsCount", 0),
                    "source": "Google Books",
                    "source_url": info.get("infoLink", ""),
                }
        except (httpx.HTTPError, ValueError):
            pass
        response = await client.get(
            "https://openlibrary.org/api/books",
            params={"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"},
        )
        response.raise_for_status()
        edition = response.json().get(f"ISBN:{isbn}")
        if edition:
            cover = edition.get("cover", {})
            authors = [author.get("name", "") for author in edition.get("authors", []) if author.get("name")]
            return {
                "title": edition.get("title", ""),
                "authors": authors,
                "publisher": ", ".join(p.get("name", "") for p in edition.get("publishers", [])),
                "published_date": edition.get("publish_date", ""),
                "description": "",
                "language": "",
                "categories": [subject.get("name", "") for subject in edition.get("subjects", [])],
                "cover_url": cover.get("medium") or cover.get("large") or cover.get("small") or "",
                "average_rating": None,
                "ratings_count": 0,
                "source": "Open Library",
                "source_url": (
                    edition.get("url", "https://openlibrary.org")
                    if edition.get("url", "").startswith("https://")
                    else f"https://openlibrary.org{edition.get('url', '')}"
                ),
            }
    return None


@router.get("/books/lookup")
async def lookup_book(
    isbn: Annotated[str, Query(min_length=10, max_length=20)],
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
) -> dict[str, Any]:
    """Resolve exact ISBN metadata and search Homebox for possible duplicates."""
    normalized = normalize_isbn(isbn)
    if not valid_isbn(normalized):
        raise HTTPException(status_code=422, detail="Invalid ISBN-10 or ISBN-13 checksum")

    matches = await gateway.search_items(query=normalized, limit=50)
    duplicates = []
    for item in matches:
        item_id = item.get("id")
        if not item_id:
            continue
        # If Homebox cannot verify a search result, fail the lookup. Treating
        # an authorization or API error as "no duplicate" could create copies.
        full = await gateway.get_item(item_id)
        searchable = [full.get("name", ""), full.get("description", "")]
        for field in full.get("fields", []) or []:
            searchable.extend(str(value) for value in field.values() if isinstance(value, str))
        if any(normalized in normalize_isbn(text) for text in searchable):
            duplicates.append({"id": item_id, "name": full.get("name", "Untitled")})

    try:
        book = await _provider_lookup(normalized)
    except (httpx.HTTPError, ValueError):
        book = None
    return {"isbn": normalized, "book": book, "duplicates": duplicates}


@router.post("/books/{item_id}/cover")
async def attach_book_cover(
    item_id: str,
    isbn: Annotated[str, Query(min_length=10, max_length=20)],
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
) -> dict[str, Any]:
    """Fetch the reviewed book's provider cover and attach it to the saved item."""
    normalized = normalize_isbn(isbn)
    if not valid_isbn(normalized):
        raise HTTPException(status_code=422, detail="Invalid ISBN-10 or ISBN-13 checksum")

    item = await gateway.get_item(item_id)
    item_isbns = {
        normalize_isbn(str(value))
        for field in item.get("fields", []) or []
        if "isbn" in str(field.get("name", "")).lower()
        for value in field.values()
        if isinstance(value, str)
    }
    if normalized not in item_isbns:
        raise HTTPException(status_code=409, detail="The saved item does not match this ISBN")

    book = await _provider_lookup(normalized)
    cover_url = book.get("cover_url", "") if book else ""
    parsed = urlparse(cover_url)
    if parsed.scheme != "https" or parsed.hostname not in _COVER_HOSTS:
        raise HTTPException(status_code=404, detail="No supported cover image is available for this ISBN")

    timeout = httpx.Timeout(10.0, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        async with client.stream("GET", cover_url, headers={"Accept": "image/jpeg,image/png,image/webp"}) as response:
            response.raise_for_status()
            mime_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
            if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
                raise HTTPException(status_code=415, detail="The metadata provider returned an unsupported image")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > _MAX_COVER_BYTES:
                    raise HTTPException(status_code=413, detail="The book cover exceeds the 5 MB limit")
                chunks.append(chunk)

    image = b"".join(chunks)
    signatures = {
        "image/jpeg": image.startswith(b"\xff\xd8\xff"),
        "image/png": image.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/webp": image.startswith(b"RIFF") and image[8:12] == b"WEBP",
    }
    if not signatures.get(mime_type, False):
        raise HTTPException(status_code=415, detail="The cover image content did not match its media type")

    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime_type]
    result = await gateway.upload_attachment(
        item_id=item_id,
        file_bytes=image,
        filename=f"book-cover-{normalized}.{extension}",
        mime_type=mime_type,
        attachment_type="photo",
    )
    return {"attached": True, "attachment": result}
