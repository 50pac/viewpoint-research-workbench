"""PDF page-highlight evidence viewer for clickable ``evidence://`` anchors.

Renders the exact physical PDF page via ``pypdfium2`` + ``Pillow`` (no Poppler
required), overlays a translucent highlight box at the anchor's exact ``bbox``,
and returns a cropped or full-page PNG preview with strict file-handle cleanup.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from .clickable_evidence import BBox, parse_click_target


def render_evidence_page_highlight(
    pdf_path: Path,
    physical_page: int,
    *,
    bbox: BBox | None = None,
    dpi: int = 150,
    crop_around_bbox: bool = True,
    crop_margin_pt: float = 72.0,
) -> tuple[bytes, dict[str, Any]]:
    """Render a 1-based physical PDF page to PNG bytes with optional ``bbox`` highlight.

    ``bbox`` follows pdfplumber's top-left coordinate system ``(x0, top, x1, bottom)``
    in PDF points (72 pt = 1 inch).
    """
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF 原件不存在：{path}")

    scale = max(72, int(dpi)) / 72.0
    pdf = pdfium.PdfDocument(str(path))
    try:
        total_pages = len(pdf)
        if physical_page < 1 or physical_page > total_pages:
            raise ValueError(f"物理页码 {physical_page} 超出原件页数范围（1..{total_pages}）")
        page = pdf[physical_page - 1]
        try:
            page_w_pt, page_h_pt = page.get_size()
            bitmap = page.render(scale=scale)
            try:
                base_img = bitmap.to_pil().convert("RGBA")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf.close()

    img_w, img_h = base_img.size
    sx = img_w / float(page_w_pt or 1.0)
    sy = img_h / float(page_h_pt or 1.0)
    highlight_px: tuple[int, int, int, int] | None = None

    if bbox is not None and len(bbox) == 4 and bbox != (0.0, 0.0, 1.0, 1.0):
        x0 = max(0, min(img_w - 1, int(round(bbox[0] * sx))))
        y0 = max(0, min(img_h - 1, int(round(bbox[1] * sy))))
        x1 = max(x0 + 2, min(img_w, int(round(bbox[2] * sx))))
        y1 = max(y0 + 2, min(img_h, int(round(bbox[3] * sy))))
        highlight_px = (x0, y0, x1, y1)

        overlay = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        # Translucent amber-cyan highlight + crisp red-orange border for high contrast on white paper
        pad = 3
        box = (max(0, x0 - pad), max(0, y0 - pad), min(img_w - 1, x1 + pad), min(img_h - 1, y1 + pad))
        draw.rectangle(box, fill=(255, 196, 0, 68), outline=(220, 38, 38, 235), width=3)
        base_img = Image.alpha_composite(base_img, overlay)

        if crop_around_bbox:
            margin_px = int(round(crop_margin_pt * sy))
            crop_top = max(0, y0 - margin_px)
            crop_bottom = min(img_h, y1 + margin_px)
            # Keep a readable minimum strip height so surrounding table headers remain visible
            min_h = min(img_h, int(round(220 * sy)))
            if crop_bottom - crop_top < min_h:
                extra = (min_h - (crop_bottom - crop_top)) // 2
                crop_top = max(0, crop_top - extra)
                crop_bottom = min(img_h, crop_top + min_h)
            base_img = base_img.crop((0, crop_top, img_w, crop_bottom))

    buf = io.BytesIO()
    base_img.convert("RGB").save(buf, format="PNG", optimize=True)
    meta = {
        "physical_page": physical_page,
        "total_pages": total_pages,
        "page_size_pt": (round(float(page_w_pt), 1), round(float(page_h_pt), 1)),
        "image_size_px": base_img.size,
        "highlight_px": highlight_px,
        "cropped": bool(crop_around_bbox and highlight_px is not None),
    }
    return buf.getvalue(), meta


def _locate_pdf_path(
    document_id: str,
    *,
    source_sha256: str = "",
    documents: dict[str, Any] | None = None,
    archive: Any = None,
    source_paths: dict[str, Path] | None = None,
) -> Path | None:
    if source_paths and document_id in source_paths:
        cand = Path(source_paths[document_id])
        if cand.is_file():
            return cand
    doc = (documents or {}).get(document_id)
    if archive is not None:
        if doc is not None and hasattr(archive, "source_path"):
            try:
                cand = Path(archive.source_path(doc))
                if cand.is_file():
                    return cand
            except Exception:
                pass
        sha = source_sha256 or (getattr(doc, "sha256", "") if doc is not None else "")
        if sha and hasattr(archive, "root"):
            root = Path(archive.root)
            for folder in ("sources", "online-sources"):
                for name in (f"{sha}.pdf", sha):
                    cand = root / folder / name
                    if cand.is_file():
                        return cand
            # Fallback for online-sources sidecar files: source-<hash>.json + source-<hash>.pdf
            online_dir = root / "online-sources"
            if online_dir.is_dir():
                for sidecar in online_dir.glob("source-*.json"):
                    try:
                        if sidecar.stat().st_size > 8 * 1024 * 1024:
                            continue
                        record = json.loads(sidecar.read_text(encoding="utf-8"))
                        if isinstance(record, dict) and str(record.get("sha256") or "") == sha:
                            pdf_cand = sidecar.with_suffix(".pdf")
                            if pdf_cand.is_file():
                                return pdf_cand
                    except Exception:
                        continue
    return None


def resolve_evidence_preview(
    click_target: str,
    *,
    snapshot: dict[str, Any] | None = None,
    documents: dict[str, Any] | None = None,
    archive: Any = None,
    source_paths: dict[str, Path] | None = None,
    crop_around_bbox: bool = True,
    dpi: int = 150,
) -> dict[str, Any]:
    """Resolve an ``evidence://`` link into verbatim text, metadata, and optional highlighted PNG preview."""
    parsed = parse_click_target(click_target)
    doc_id = parsed["document_id"]
    page_no = parsed["physical_page"]
    bbox: BBox | None = parsed.get("bbox")

    index_entry = ((snapshot or {}).get("evidence_anchors_index") or {}).get(click_target) or {}
    if bbox is None and isinstance(index_entry.get("bbox"), (list, tuple)) and len(index_entry["bbox"]) == 4:
        bbox = tuple(float(v) for v in index_entry["bbox"])  # type: ignore[assignment]

    sources_meta = ((snapshot or {}).get("sources") or {}).get(doc_id) or {}
    sha = str(index_entry.get("source_sha256") or sources_meta.get("sha256") or "")
    title = str(index_entry.get("title") or sources_meta.get("title") or doc_id)
    exact_text = str(index_entry.get("exact_text") or "")

    doc = (documents or {}).get(doc_id)
    if not exact_text and doc is not None and "start" in parsed and "end" in parsed:
        page_obj = next((p for p in getattr(doc, "pages", ()) if p.number == page_no), None)
        if page_obj is not None:
            exact_text = page_obj.text[parsed["start"] : parsed["end"]]
    if not sha and doc is not None:
        sha = str(getattr(doc, "sha256", "") or "")
    if title == doc_id and doc is not None:
        title = str(getattr(getattr(doc, "meta", None), "title", "") or doc_id)

    pdf_path = _locate_pdf_path(
        doc_id,
        source_sha256=sha,
        documents=documents,
        archive=archive,
        source_paths=source_paths,
    )
    image_bytes: bytes | None = None
    render_meta: dict[str, Any] = {}
    render_error = ""
    if pdf_path is not None:
        try:
            image_bytes, render_meta = render_evidence_page_highlight(
                pdf_path,
                page_no,
                bbox=bbox,
                dpi=dpi,
                crop_around_bbox=crop_around_bbox,
            )
        except Exception as exc:
            render_error = str(exc)

    return {
        "click_target": click_target,
        "document_id": doc_id,
        "source_sha256": sha,
        "title": title,
        "physical_page": page_no,
        "label": str(index_entry.get("label") or ""),
        "exact_text": exact_text,
        "bbox": bbox,
        "table": parsed.get("table"),
        "row": parsed.get("row"),
        "col": parsed.get("col"),
        "pdf_available": image_bytes is not None,
        "pdf_path": str(pdf_path) if pdf_path is not None else "",
        "image_bytes": image_bytes,
        "render_meta": render_meta,
        "render_error": render_error,
    }
