from __future__ import annotations

import io
import time
import zipfile
import re
from xml.etree import ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
import pypdfium2 as pdfium

from .config import get_settings
from .db import wizard_referenced_paths


@dataclass
class DocumentContent:
    source_type: str
    text: str
    images: list[bytes]
    pages: int
    warnings: list[str]


def _image_to_jpeg_bytes(im: Image.Image) -> bytes:
    settings = get_settings()
    if im.width * im.height > settings.max_image_pixels:
        ratio = (settings.max_image_pixels / float(im.width * im.height)) ** 0.5
        im = im.resize((max(1, int(im.width * ratio)), max(1, int(im.height * ratio))))
    im = im.convert("RGB")
    im.thumbnail((settings.image_max_dim, settings.image_max_dim))
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=90, optimize=True)
    return out.getvalue()


def _image_variants(im: Image.Image) -> list[bytes]:
    """Full image plus high-resolution tiles for tiny print/handwriting.

    The full frame gives layout context; tiles give the VLM enough pixels for
    small text. We intentionally avoid classical OCR here because handwritten
    notes and irregular family screenshots are better handled by the VLM.
    """
    settings = get_settings()
    rgb = im.convert("RGB")
    variants: list[bytes] = [_image_to_jpeg_bytes(rgb)]
    if settings.vision_max_images <= 1:
        return variants

    w, h = rgb.size
    # Do not create tiles for already-small images.
    if max(w, h) < 1100:
        return variants

    # 2x2 overlapping-ish quadrants. Full image remains item 0.
    boxes = [
        (0, 0, int(w * 0.55), int(h * 0.55)),
        (int(w * 0.45), 0, w, int(h * 0.55)),
        (0, int(h * 0.45), int(w * 0.55), h),
        (int(w * 0.45), int(h * 0.45), w, h),
    ]
    for box in boxes:
        if len(variants) >= settings.vision_max_images:
            break
        variants.append(_image_to_jpeg_bytes(rgb.crop(box)))
    return variants


def prepare_image_for_ai(path: Path) -> bytes:
    return prepare_image_variants_for_ai(path)[0]


def prepare_image_variants_for_ai(path: Path) -> list[bytes]:
    settings = get_settings()
    Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
    try:
        with Image.open(path) as im:
            # Phone photos often rely on EXIF orientation rather than rotated pixels.
            im = ImageOps.exif_transpose(im)
            return _image_variants(im)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Файл не является корректным изображением") from exc


def _render_pdf_pages(path: Path, page_count: int, render_limit: int) -> list[bytes]:
    settings = get_settings()
    images: list[bytes] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        base_scale = settings.pdf_render_dpi / 72.0
        visible_pages = min(len(doc), page_count, render_limit)
        for idx in range(visible_pages):
            if len(images) >= settings.vision_max_images:
                break
            page = doc[idx]
            try:
                width_pt, height_pt = page.get_size()
                # Allow a larger render before the JPEG helper downsizes/tile-crops it.
                safe_scale = min(base_scale, (settings.image_max_dim * 1.5) / max(width_pt, height_pt))
                bitmap = page.render(scale=max(0.75, safe_scale))
                try:
                    pil = bitmap.to_pil()
                    if visible_pages == 1:
                        images.extend(_image_variants(pil)[: settings.vision_max_images])
                    else:
                        images.append(_image_to_jpeg_bytes(pil))
                finally:
                    try:
                        bitmap.close()
                    except Exception:
                        pass
            finally:
                page.close()
    finally:
        doc.close()
    return images[: settings.vision_max_images]


def extract_pdf(path: Path) -> DocumentContent:
    settings = get_settings()
    warnings: list[str] = []
    try:
        reader = PdfReader(str(path))
        total_pages = len(reader.pages)
    except Exception as exc:
        raise ValueError("Не удалось открыть PDF") from exc

    if total_pages > settings.pdf_max_pages:
        warnings.append(f"PDF содержит {total_pages} стр.; анализирую первые {settings.pdf_max_pages}.")
    page_count = min(total_pages, settings.pdf_max_pages)

    text_parts: list[str] = []
    for page in reader.pages[:page_count]:
        try:
            text_parts.append(page.extract_text() or "")
        except Exception:
            text_parts.append("")
    text = "\n\n".join(x.strip() for x in text_parts if x and x.strip()).strip()

    # Text-layer PDF first. Do NOT render pages yet: the caller first attempts a
    # deterministic parser. Rendering is deferred and used only if that parser
    # cannot confidently interpret the document.
    if len(text) >= 120:
        return DocumentContent("pdf_text", text[:60000], [], page_count, warnings)

    # Scanned / image-heavy PDF.
    render_pages = min(page_count, settings.pdf_vlm_max_pages)
    try:
        images = _render_pdf_pages(path, page_count, render_pages)
    except Exception as exc:
        if text:
            warnings.append("Не удалось отрисовать страницы; использую доступный текстовый слой.")
            return DocumentContent("pdf_text", text[:60000], [], page_count, warnings)
        raise ValueError("PDF похож на скан, но страницы не удалось отрисовать") from exc

    if page_count > render_pages:
        warnings.append(f"Сканированный PDF: визуально анализирую первые {render_pages} стр.")
    return DocumentContent("pdf_scan", text[:12000], images, page_count, warnings)


def render_pdf_visual_fallback(path: Path, page_count: int) -> list[bytes]:
    settings = get_settings()
    render_pages = min(page_count, settings.pdf_vlm_max_pages)
    return _render_pdf_pages(path, page_count, render_pages)


def extract_plain_text(path: Path) -> DocumentContent:
    """Read limited UTF-8 text; no external command or filesystem traversal."""
    settings = get_settings()
    if path.stat().st_size > settings.max_upload_bytes:
        raise ValueError('Текстовый файл превышает лимит размера')
    raw = path.read_bytes()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = raw.decode('utf-16')
    else:
        if b'\x00' in raw[:4096]:
            raise ValueError('Двоичный файл нельзя импортировать как текст')
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp1251')
    if len(text) > 60000:
        raise ValueError('Текст длиннее 60000 символов; разделите документ. Ничего не обрезано')
    return DocumentContent('text', text, [], 1, [])


def extract_docx_text(path: Path) -> DocumentContent:
    """Read only document.xml with bounded XML size (no macros/external links)."""
    settings = get_settings()
    if path.stat().st_size > settings.max_upload_bytes:
        raise ValueError('DOCX превышает лимит размера')
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo('word/document.xml')
            if info.file_size > 1_000_000:
                raise ValueError('DOCX содержит слишком большой текстовый XML')
            with archive.open(info) as source:
                xml = source.read(1_000_001)
        if len(xml) > 1_000_000 or b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
            raise ValueError('DOCX содержит неподдерживаемый XML')
        root = ET.fromstring(xml)
        ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        def cell_text(element):
            return ' '.join(''.join(t.text or '' for t in para.iter(ns + 't')).strip()
                            for para in element.iter(ns + 'p')).strip()
        paragraphs = []
        body = root.find(ns + 'body')
        if body is None:
            raise ValueError('DOCX не содержит раздел body')
        for child in body:
            if child.tag == ns + 'p':
                line = cell_text(child)
                if line:
                    paragraphs.append(line)
            elif child.tag == ns + 'tbl':
                for row in child.findall(ns + 'tr'):
                    # Keep empty cells and table position. Descendant table rows
                    # must not be visited twice; nested content remains in its cell.
                    cells = [cell_text(c) for c in row.findall(ns + 'tc')]
                    if any(cells):
                        if len(cells) > 1 and re.match(r'^(?:пн|вт|ср|чт|пт|сб|вс|понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)\b(?=\s|:|$)',cells[0],re.I):
                            paragraphs.append(cells[0].rstrip(':') + ': ' + ' | '.join(cells[1:]))
                        else:
                            paragraphs.append(' | '.join(cells))
        text = '\n'.join(paragraphs)
        if len(text) > 60000:
            raise ValueError('DOCX длиннее 60000 символов; разделите документ')
        return DocumentContent('text', text, [], 1, [])
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError('Не удалось прочитать DOCX') from exc


def load_document(path: Path) -> DocumentContent:
    suffix = path.suffix.casefold()
    if suffix == ".pdf":
        return extract_pdf(path)
    if suffix == ".txt":
        return extract_plain_text(path)
    if suffix == ".docx":
        return extract_docx_text(path)
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        return DocumentContent("image_document", "", prepare_image_variants_for_ai(path), 1, [])
    raise ValueError("Поддерживаются TXT, DOCX, PDF и изображения PNG/JPG/JPEG/WEBP/BMP")


async def cleanup_old_attachments() -> int:
    settings = get_settings()
    root = Path(settings.attachments_dir)
    if not root.exists():
        return 0
    protected = {str(Path(x).resolve()) for x in await wizard_referenced_paths()}
    cutoff = time.time() - settings.attachment_retention_days * 86400
    removed = 0
    for path in root.iterdir():
        try:
            if str(path.resolve()) in protected:
                continue
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed
