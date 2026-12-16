from __future__ import annotations

import zlib

from fastapi import HTTPException, Request, status

_SUPPORTED_ENCODINGS = frozenset({"", "identity", "gzip", "deflate"})


def _parse_content_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None or not raw.strip():
        return None
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Content-Length header",
        ) from exc
    if val < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Content-Length header",
        )
    return val


async def read_body_limited(
    request: Request,
    max_bytes: int,
    *,
    allow_compression: bool = True,
) -> bytes:
    """Read and optionally decompress an HTTP request body with strict streaming byte limits.

    Protects against:
    - Oversized Content-Length (fast-rejected before reading chunks)
    - Spoofed small Content-Length headers (actual streamed bytes are always counted)
    - Chunked Transfer-Encoding floods (aborts as soon as received bytes exceed max_bytes)
    - gzip/deflate decompression bombs (incremental chunked decompression bounded by max_bytes)
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    encoding = (request.headers.get("content-encoding") or "").strip().lower()
    if "," in encoding:
        # Reject stacked/chained encodings (e.g. "gzip, gzip") to prevent multi-layer bombs
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported stacked Content-Encoding: {encoding}",
        )
    if encoding not in _SUPPORTED_ENCODINGS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported Content-Encoding: {encoding}",
        )
    if encoding in ("gzip", "deflate") and not allow_compression:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Content-Encoding '{encoding}' is not supported on this endpoint",
        )

    declared_len = _parse_content_length(request)
    if declared_len is not None and declared_len > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Payload exceeds limit of {max_bytes} bytes",
        )

    if encoding in ("", "identity"):
        raw_buf = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            if len(raw_buf) + len(chunk) > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Payload exceeds limit of {max_bytes} bytes",
                )
            raw_buf.extend(chunk)
        return bytes(raw_buf)

    # Incremental bounded decompression for gzip / deflate
    wbits = (16 + zlib.MAX_WBITS) if encoding == "gzip" else zlib.MAX_WBITS
    decomp = zlib.decompressobj(wbits)
    raw_received = 0
    out_buf = bytearray()

    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            raw_received += len(chunk)
            if raw_received > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Payload exceeds limit of {max_bytes} bytes",
                )

            data_slice = chunk
            while data_slice:
                remaining = max_bytes - len(out_buf)
                # Ask for at most remaining + 1 bytes so we detect overflow immediately
                piece = decomp.decompress(data_slice, remaining + 1)
                if len(out_buf) + len(piece) > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
                    )
                out_buf.extend(piece)
                data_slice = decomp.unconsumed_tail
                if data_slice and len(out_buf) >= max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
                    )

        # Flush any buffered trailing bytes with bounded size check
        while True:
            remaining = max_bytes - len(out_buf)
            tail = decomp.flush(remaining + 1)
            if not tail:
                break
            if len(out_buf) + len(tail) > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
                )
            out_buf.extend(tail)
            # flush() with length drains once; if it returned > remaining we already raised
            break

        if not decomp.eof:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Truncated or invalid compressed payload",
            )
    except HTTPException:
        raise
    except zlib.error as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid compressed payload",
        ) from exc

    return bytes(out_buf)
