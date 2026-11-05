from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print(json.dumps({"ok": False, "error": "usage"}, ensure_ascii=False))
        return 2
    path = Path(sys.argv[1]).resolve()
    max_chars = int(os.environ.get("DOCLING_MAX_CHARS", "60000"))
    langs = [x.strip() for x in os.environ.get("DOCLING_OCR_LANGS", "ru,en").split(",") if x.strip()]
    try:
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TableStructureOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        if path.suffix.casefold() == ".pdf":
            opts = PdfPipelineOptions()
            opts.do_ocr = True
            opts.do_table_structure = True
            try:
                opts.table_structure_options = TableStructureOptions(do_cell_matching=True)
            except Exception:
                pass
            try:
                opts.ocr_options.lang = langs
            except Exception:
                pass
            # Keep Docling on CPU. Ollama owns the GPU and this prevents VRAM thrashing.
            try:
                opts.accelerator_options = AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=4)
            except Exception:
                pass
            converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
        else:
            converter = DocumentConverter()

        result = converter.convert(path)
        text = result.document.export_to_markdown()
        warnings = []
        if len(text) > max_chars:
            text = text[:max_chars]
            warnings.append(f"Docling output truncated to {max_chars} chars")
        print(json.dumps({"ok": True, "text": text, "warnings": warnings}, ensure_ascii=False))
        return 0
    except Exception as exc:
        # Do not print exception values: they can contain paths or document text.
        print(json.dumps({"ok": False, "error": type(exc).__name__}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
