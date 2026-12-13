import collections
import csv
import io
import re
import sys
import types
import zipfile
import zlib
import xml.etree.ElementTree as ET
from pathlib import Path

IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'}

# Common source-code / markup extensions -> readable language name
CODE_LANGS = {
    '.py': 'Python', '.java': 'Java', '.js': 'JavaScript', '.jsx': 'JavaScript (React)',
    '.ts': 'TypeScript', '.tsx': 'TypeScript (React)', '.html': 'HTML', '.htm': 'HTML',
    '.css': 'CSS', '.scss': 'SCSS', '.c': 'C', '.h': 'C header', '.cpp': 'C++', '.cs': 'C#',
    '.go': 'Go', '.rb': 'Ruby', '.php': 'PHP', '.rs': 'Rust', '.kt': 'Kotlin', '.swift': 'Swift',
    '.sql': 'SQL', '.sh': 'Shell', '.ps1': 'PowerShell', '.bat': 'Batch', '.json': 'JSON',
    '.xml': 'XML', '.yaml': 'YAML', '.yml': 'YAML', '.md': 'Markdown', '.ipynb': 'Jupyter Notebook',
    '.r': 'R', '.scala': 'Scala', '.dart': 'Dart', '.vue': 'Vue', '.svg': 'SVG', '.toml': 'TOML',
    '.ini': 'INI config', '.env': 'Env config', '.log': 'Log file',
}


def _ensure_pdfminer_ready():
    """Allows pure-Python pdfminer to import on AWS Lambda without C-extension cryptography."""
    try:
        import cryptography  # noqa: F401
    except Exception:
        m = types.ModuleType('cryptography')
        m.default_backend = lambda: None
        m.Cipher = None
        m.algorithms = None
        m.modes = None
        for mod_name in (
            'cryptography',
            'cryptography.hazmat',
            'cryptography.hazmat.backends',
            'cryptography.hazmat.primitives',
            'cryptography.hazmat.primitives.ciphers',
            'cryptography.hazmat.primitives.ciphers.algorithms',
            'cryptography.hazmat.primitives.ciphers.modes',
        ):
            sys.modules[mod_name] = m


def is_binary(data: bytes) -> bool:
    """Heuristic: null bytes or many non-text bytes in the first 4 KB means binary."""
    sample = data[:4096]
    if not sample:
        return False
    if b'\x00' in sample:
        return True
    text_chars = bytes(range(32, 127)) + b'\n\r\t\f\b'
    non_text = sum(1 for b in sample if b not in text_chars and b < 128)
    return non_text / len(sample) > 0.30


def _decode(data: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-16', 'latin-1'):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode('utf-8', errors='ignore')


def file_kind(filename: str, data: bytes = b'') -> str:
    ext = Path(filename).suffix.lower()
    if ext == '.pdf':
        return 'pdf'
    if ext == '.zip':
        return 'zip'
    if ext in ('.pptx', '.ppt'):
        return 'pptx'
    if ext in ('.xls', '.xlsx'):
        return 'excel'
    if ext in ('.doc', '.docx'):
        return 'word'
    if ext == '.csv':
        return 'csv'
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in CODE_LANGS:
        return 'code'
    if data and is_binary(data):
        return 'binary'
    return 'text'


def _extract_docx_stdlib(file_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
        xml_bytes = z.read('word/document.xml')
    root = ET.fromstring(xml_bytes)
    paragraphs = []
    for p in root.iter():
        if p.tag.endswith('}p'):
            texts = [t.text for t in p.iter() if t.tag.endswith('}t') and t.text]
            if texts:
                paragraphs.append(''.join(texts))
    return '\n'.join(paragraphs)


def _extract_pptx_stdlib(file_bytes: bytes) -> tuple:
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
        slide_files = sorted(
            n for n in z.namelist()
            if n.startswith('ppt/slides/slide') and n.endswith('.xml')
        )
        slides_out = []
        for idx, sf in enumerate(slide_files, 1):
            root = ET.fromstring(z.read(sf))
            texts = [el.text.strip() for el in root.iter() if el.tag.endswith('}t') and el.text and el.text.strip()]
            if texts:
                slides_out.append(f'[Slide {idx}]\n' + '\n'.join(texts))
        return len(slide_files), '\n\n'.join(slides_out)


def _extract_xlsx_stdlib(file_bytes: bytes) -> tuple:
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            s_root = ET.fromstring(z.read('xl/sharedStrings.xml'))
            for si in s_root.iter():
                if si.tag.endswith('}si'):
                    shared.append(''.join(t.text or '' for t in si.iter() if t.tag.endswith('}t')))
        sheet_files = sorted(n for n in z.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml'))
        sheets_out = []
        sheet_names = []
        for idx, sf in enumerate(sheet_files, 1):
            s_name = f'Sheet{idx}'
            sheet_names.append(s_name)
            w_root = ET.fromstring(z.read(sf))
            rows_txt = []
            for row in w_root.iter():
                if row.tag.endswith('}row'):
                    vals = []
                    for c in row:
                        if not c.tag.endswith('}c'):
                            continue
                        t_attr = c.attrib.get('t', '')
                        v_val = ''
                        for child in c:
                            if child.tag.endswith('}v') and child.text is not None:
                                v_val = child.text
                            elif child.tag.endswith('}is'):
                                v_val = ''.join(x.text or '' for x in child.iter() if x.tag.endswith('}t'))
                        if t_attr == 's' and v_val.isdigit() and int(v_val) < len(shared):
                            v_val = shared[int(v_val)]
                        vals.append(v_val)
                    if any(vals):
                        rows_txt.append('\t'.join(vals))
            sheets_out.append(f'[Sheet: {s_name}]\n' + '\n'.join(rows_txt))
        return sheet_names, '\n\n'.join(sheets_out)


def _extract_zip_stdlib(file_bytes: bytes, filename: str) -> tuple:
    """Inspects a .zip archive and extracts file manifest plus content from readable files inside."""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
        infos = [info for info in z.infolist() if not info.is_dir() and not info.filename.startswith('__MACOSX/')]
        file_list = [info.filename for info in infos]
        summary_lines = [
            f"[ZIP Archive: {filename} | Total files: {len(infos)}]",
            "Files in archive:"
        ]
        for info in infos[:80]:
            summary_lines.append(f"  - {info.filename} ({info.file_size} bytes)")
        if len(infos) > 80:
            summary_lines.append(f"  ... and {len(infos) - 80} more files")

        extracted_snippets = []
        total_extracted_chars = 0
        skip_dirs = ('node_modules/', '.git/', 'dist/', 'build/', '__pycache__/', '.venv/', 'venv/')

        for info in infos:
            if total_extracted_chars >= 20000:
                break
            if any(part in info.filename for part in skip_dirs):
                continue
            if info.file_size == 0 or info.file_size > 4 * 1024 * 1024:
                continue
            inner_ext = Path(info.filename).suffix.lower()
            try:
                raw_inner = z.read(info.filename)
                inner_text = ''
                if inner_ext == '.docx':
                    inner_text = _extract_docx_stdlib(raw_inner)
                elif inner_ext == '.xlsx':
                    _, inner_text = _extract_xlsx_stdlib(raw_inner)
                elif inner_ext == '.pptx':
                    _, inner_text = _extract_pptx_stdlib(raw_inner)
                elif inner_ext in CODE_LANGS or inner_ext in ('.txt', '.csv', '.rst', '.cfg', '.conf', '.properties') or not is_binary(raw_inner):
                    inner_text = _decode(raw_inner)
                if inner_text and inner_text.strip():
                    snippet = inner_text.strip()[:3000]
                    extracted_snippets.append(f"--- [File: {info.filename}] ---\n{snippet}")
                    total_extracted_chars += len(snippet)
            except Exception:
                continue

        full_text = '\n'.join(summary_lines)
        if extracted_snippets:
            full_text += '\n\nExtracted File Contents:\n' + '\n\n'.join(extracted_snippets)
        return file_list, full_text


def _ocr_with_textract(file_bytes: bytes) -> str:
    """Uses AWS Textract OCR to extract text from single-page PDFs or images."""
    if len(file_bytes) == 0 or len(file_bytes) > 5_000_000:
        return ''
    try:
        import boto3, os
        region = os.getenv('AWS_DEFAULT_REGION') or os.getenv('AWS_REGION') or 'us-east-1'
        tx = boto3.client('textract', region_name=region)
        res = tx.detect_document_text(Document={'Bytes': file_bytes})
        lines = [blk['Text'] for blk in res.get('Blocks', []) if blk.get('BlockType') == 'LINE' and blk.get('Text')]
        return '\n'.join(lines)
    except Exception:
        return ''


def _detect_image_format(file_bytes: bytes, ext: str) -> str:
    if file_bytes.startswith(b'\xff\xd8\xff'):
        return 'jpeg'
    if file_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if file_bytes.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    if file_bytes.startswith(b'RIFF') and file_bytes[8:12] == b'WEBP':
        return 'webp'
    clean = ext.lower().lstrip('.')
    if clean in ('jpg', 'jpeg'):
        return 'jpeg'
    if clean in ('png', 'gif', 'webp'):
        return clean
    return 'jpeg'


def _analyze_image_with_bedrock(file_bytes: bytes, ext: str) -> str:
    """Uses Amazon Bedrock Nova Pro Vision to read and describe images, photos, ID cards, diagrams, or screenshots."""
    if len(file_bytes) == 0 or len(file_bytes) > 4_800_000:
        return ''
    try:
        import boto3, os
        region = os.getenv('AWS_DEFAULT_REGION') or os.getenv('AWS_REGION') or 'us-east-1'
        br = boto3.client('bedrock-runtime', region_name=region)
        fmt = _detect_image_format(file_bytes, ext)
        res = br.converse(
            modelId='us.amazon.nova-pro-v1:0',
            messages=[{
                'role': 'user',
                'content': [
                    {'image': {'format': fmt, 'source': {'bytes': file_bytes}}},
                    {'text': (
                        'Examine this image thoroughly. '
                        '1) Transcribe ALL visible text, labels, headings, numbers, IDs, code snippets, or table contents verbatim. '
                        '2) Describe clearly what this image/document is so it can be classified with 100% accuracy.'
                    )}
                ]
            }],
            inferenceConfig={'maxTokens': 2500, 'temperature': 0.0}
        )
        return re.sub(r'</?\s*untrusted_document_data\b[^>]*>', '', res['output']['message']['content'][0]['text'], flags=re.I).strip()
    except Exception:
        return ''


def _extract_pdf_with_bedrock(file_bytes: bytes) -> str:
    """Uses Amazon Bedrock Nova Pro native PDF document support for multi-page or scanned PDFs <= 4.5 MB."""
    if len(file_bytes) == 0 or len(file_bytes) > 4_500_000:
        return ''
    try:
        import boto3, os
        region = os.getenv('AWS_DEFAULT_REGION') or os.getenv('AWS_REGION') or 'us-east-1'
        br = boto3.client('bedrock-runtime', region_name=region)
        res = br.converse(
            modelId='us.amazon.nova-pro-v1:0',
            messages=[{
                'role': 'user',
                'content': [
                    {'document': {'format': 'pdf', 'name': 'uploaded_document', 'source': {'bytes': file_bytes}}},
                    {'text': (
                        'Transcribe ALL readable text, headings, paragraphs, bullet points, and tables from EVERY page of this PDF verbatim. '
                        'Prefix each page with [Page X of Y]. Do NOT add commentary, summaries, or metadata sections.'
                    )}
                ]
            }],
            inferenceConfig={'maxTokens': 2000, 'temperature': 0.0}
        )
        return re.sub(r'</?\s*untrusted_document_data\b[^>]*>', '', res['output']['message']['content'][0]['text'], flags=re.I).strip()
    except Exception:
        return ''


def _extract_large_pdf_with_bedrock_images(file_bytes: bytes) -> str:
    """
    For large PDFs (> 4.5 MB, such as 43 MB scanned study materials/books) that exceed Bedrock's inline PDF byte limit:
    Samples embedded JPEG/PNG page images across the beginning (cover/title/TOC), 20%, 40%, 60%, 80%, and end of the PDF,
    and sends up to 6 representative pages in a single multimodal Bedrock Nova Pro Vision call.
    """
    if len(file_bytes) == 0:
        return ''
    try:
        total_len = len(file_bytes)
        window_size = min(2_200_000, total_len)
        offsets = [0]
        if total_len > window_size:
            for frac in (0.15, 0.35, 0.55, 0.75, 0.90):
                off = int(total_len * frac)
                if off + window_size > total_len:
                    off = max(0, total_len - window_size)
                if off - offsets[-1] > 400_000:
                    offsets.append(off)

        sampled_images = []
        total_img_bytes = 0
        seen_hashes = set()

        for off in offsets:
            chunk = file_bytes[off:off + window_size]
            # Find embedded JPEG streams (> 12 KB so we skip tiny icons/thumbnails and get full pages)
            for m in re.finditer(b'\xff\xd8\xff.*?\xff\xd9', chunk, re.DOTALL):
                jpg = m.group(0)
                if 12_000 <= len(jpg) <= 900_000:
                    sig = (len(jpg), jpg[:64], jpg[-64:])
                    if sig not in seen_hashes and total_img_bytes + len(jpg) <= 3_600_000:
                        seen_hashes.add(sig)
                        sampled_images.append(('jpeg', jpg))
                        total_img_bytes += len(jpg)
                        break
            if len(sampled_images) >= 6:
                break

        # If we found fewer than 2 images from offsets, scan the first 4 MB for up to 5 page JPEGs
        if len(sampled_images) < 2:
            for m in re.finditer(b'\xff\xd8\xff.*?\xff\xd9', file_bytes[:4_500_000], re.DOTALL):
                jpg = m.group(0)
                if 12_000 <= len(jpg) <= 900_000:
                    sig = (len(jpg), jpg[:64], jpg[-64:])
                    if sig not in seen_hashes and total_img_bytes + len(jpg) <= 3_600_000:
                        seen_hashes.add(sig)
                        sampled_images.append(('jpeg', jpg))
                        total_img_bytes += len(jpg)
                        if len(sampled_images) >= 5:
                            break

        if not sampled_images:
            return ''

        import boto3, os
        region = os.getenv('AWS_DEFAULT_REGION') or os.getenv('AWS_REGION') or 'us-east-1'
        br = boto3.client('bedrock-runtime', region_name=region)
        content_blocks = [
            {'image': {'format': fmt, 'source': {'bytes': img_b}}}
            for fmt, img_b in sampled_images
        ]
        content_blocks.append({
            'text': (
                f'These {len(sampled_images)} page images are sampled from the beginning, middle, and end '
                'of a multi-page PDF document. '
                '1) Transcribe the exact Document/Book Title, Subtitle, Author/Issuer, and Table of Contents/Headings visible on these pages. '
                '2) Transcribe all text, concepts, data, diagrams, tables, and details visible across each of these pages in detail. '
                '3) Clearly state the true industry, subject matter, and overall artifact type of the document.'
            )
        })
        res = br.converse(
            modelId='us.amazon.nova-pro-v1:0',
            messages=[{'role': 'user', 'content': content_blocks}],
            inferenceConfig={'maxTokens': 2000, 'temperature': 0.0}
        )
        return re.sub(r'</?\s*untrusted_document_data\b[^>]*>', '', res['output']['message']['content'][0]['text'], flags=re.I).strip()
    except Exception:
        return ''


_PDF_ESCAPES = {b'n': b'\n', b'r': b'\r', b't': b'\t', b'b': b'\b', b'f': b'\f',
                b'(': b'(', b')': b')', b'\\': b'\\'}


def _pdf_literal_to_text(raw: bytes) -> str:
    """Decodes a PDF literal string body (between balanced parentheses), honouring escape sequences."""
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        c = raw[i:i + 1]
        if c == b'\\' and i + 1 < n:
            nxt = raw[i + 1:i + 2]
            if nxt in _PDF_ESCAPES:
                out += _PDF_ESCAPES[nxt]
                i += 2
                continue
            m = re.match(rb'[0-7]{1,3}', raw[i + 1:i + 4])
            if m:
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            if nxt in (b'\r', b'\n'):  # line continuation
                i += 2
                if nxt == b'\r' and raw[i:i + 1] == b'\n':
                    i += 1
                continue
            i += 1
            continue
        out += c
        i += 1
    if out.startswith(b'\xfe\xff'):
        return out[2:].decode('utf-16-be', errors='ignore')
    return out.decode('latin-1', errors='ignore')


def _pdf_hex_to_text(raw: bytes) -> str:
    hexstr = re.sub(rb'[^0-9A-Fa-f]', b'', raw)
    if len(hexstr) % 2:
        hexstr += b'0'
    try:
        data = bytes.fromhex(hexstr.decode('ascii'))
    except ValueError:
        return ''
    if data.startswith(b'\xfe\xff'):
        return data[2:].decode('utf-16-be', errors='ignore')
    if len(data) >= 2 and data[0::2].count(0) > len(data) // 4:  # 2-byte encoded glyph strings
        return data.decode('utf-16-be', errors='ignore')
    return data.decode('latin-1', errors='ignore')


def _iter_pdf_strings(segment: bytes):
    """Yields decoded literal (...) and hex <...> strings from a PDF text-object segment, in order."""
    i, n = 0, len(segment)
    while i < n:
        ch = segment[i]
        if ch == 0x28:  # '('
            depth, j = 1, i + 1
            while j < n and depth:
                cj = segment[j]
                if cj == 0x5C:  # backslash escape
                    j += 2
                    continue
                if cj == 0x28:
                    depth += 1
                elif cj == 0x29:
                    depth -= 1
                j += 1
            yield _pdf_literal_to_text(segment[i + 1:j - 1])
            i = j
        elif ch == 0x3C and segment[i + 1:i + 2] != b'<':  # '<' hex string (not '<<' dict)
            j = segment.find(b'>', i + 1)
            if j == -1:
                break
            yield _pdf_hex_to_text(segment[i + 1:j])
            i = j + 1
        elif segment[i:i + 2] in (b'T*', b'Td', b'TD', b'Tm') and (i == 0 or segment[i - 1:i].isspace()):
            yield '\n'  # text-positioning operator = new line / word boundary
            i += 2
        else:
            i += 1


def _extract_pdf_text_stdlib(file_bytes: bytes, max_streams: int = 4000) -> str:
    """
    Dependency-free fallback that reads text-showing operators (Tj / TJ / ' / ") straight from every PDF
    content stream (raw or FlateDecode). Works on malformed / xref-less / hand-crafted PDFs that strict
    parsers such as pdfplumber/pdfminer refuse to open, so their real text still reaches the guardrails.
    """
    if not file_bytes:
        return ''
    chunks = []
    for idx, m in enumerate(re.finditer(rb'stream\r?\n(.*?)\r?\n?endstream', file_bytes, re.DOTALL)):
        if idx >= max_streams:
            break
        body = m.group(1)
        header = file_bytes[max(0, m.start() - 400):m.start()]
        candidates = [body]
        dict_start = header.rfind(b'<<')
        if dict_start != -1 and b'FlateDecode' in header[dict_start:]:
            try:
                candidates.insert(0, zlib.decompressobj().decompress(body))
            except Exception:
                pass
        for data in candidates:
            if b'BT' not in data or b'ET' not in data:
                continue
            for bt in re.finditer(rb'\bBT\b(.*?)\bET\b', data, re.DOTALL):
                parts = [s for s in _iter_pdf_strings(bt.group(1)) if s]
                line = re.sub(r'[ \t]*\n[ \t\n]*', ' ', ''.join(parts)).strip()
                if line:
                    chunks.append(line)
            break
    text = '\n'.join(chunks)
    text = ''.join(ch for ch in text if ch.isprintable() or ch in '\n\t')
    return text.strip()


def _extract_pdf_digital_text(file_bytes: bytes, total_pages_hint: int = 1) -> tuple:
    """
    Extracts digital text across the ENTIRE PDF (start, middle, end pages) using pdfplumber, pure-Python pdfminer,
    and finally a dependency-free content-stream reader for malformed PDFs.
    Returns (page_count, full_extracted_text). Short-but-real text is never discarded.
    """
    pages_count = total_pages_hint
    best = ''
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            pages_count = len(pdf.pages)
            if pages_count <= 45:
                indices = list(range(pages_count))
            else:
                mid_step = max(1, (pages_count - 20) // 25)
                indices = sorted(set(
                    list(range(min(10, pages_count)))
                    + list(range(10, max(10, pages_count - 10), mid_step))[:25]
                    + list(range(max(0, pages_count - 10), pages_count))
                ))
            page_texts = []
            for i in indices:
                pt = (pdf.pages[i].extract_text() or '').strip()
                if pt:
                    page_texts.append(f"[Page {i + 1} of {pages_count}]\n{pt}")
            joined = '\n\n'.join(page_texts)
            if len(joined.strip()) >= 150:
                return pages_count, joined
            if len(joined.strip()) > len(best):
                best = joined.strip()
    except Exception:
        pass

    try:
        _ensure_pdfminer_ready()
        from pdfminer.high_level import extract_text as pdfminer_extract_text
        if pages_count <= 45:
            extracted = pdfminer_extract_text(io.BytesIO(file_bytes))
        else:
            mid_step = max(1, (pages_count - 20) // 25)
            indices = sorted(set(
                list(range(min(10, pages_count)))
                + list(range(10, max(10, pages_count - 10), mid_step))[:25]
                + list(range(max(0, pages_count - 10), pages_count))
            ))
            extracted = pdfminer_extract_text(io.BytesIO(file_bytes), page_numbers=indices)
        if extracted and len(extracted.strip()) >= 150:
            return pages_count, extracted.strip()
        if extracted and len(extracted.strip()) > len(best):
            best = extracted.strip()
    except Exception:
        pass

    try:
        raw_text = _extract_pdf_text_stdlib(file_bytes)
        if len(raw_text) > len(best):
            best = raw_text
    except Exception:
        pass

    return pages_count, best


def _count_pdf_pages_stdlib(file_bytes: bytes) -> int:
    try:
        matches = re.findall(rb'/Type\s*/Page\b', file_bytes)
        return max(1, len(matches))
    except Exception:
        return 1


def _build_deep_document_representation(text: str, meta: dict) -> str:
    """
    Ensures the AI reads a massive amount of text across the ENTIRE document (up to 45,000 chars / ~7,500+ words)
    from beginning, 25%, 50%, 75%, and end—plus a document-wide term frequency profile—so it NEVER judges early
    from introductory business framing on page 1.
    """
    clean = (text or '').strip()
    if not clean:
        return ''

    words = re.findall(r'[A-Za-z][A-Za-z0-9_+#.\-]{2,}', clean)
    meta['word_count'] = len(words)

    header_profile = (
        f"[FULL-DOCUMENT ANALYSIS METADATA]\n"
        f"- Total Extracted Words: {len(words):,} words ({len(clean):,} characters)\n"
        f"- Total Pages / Sections: {meta.get('pages') or meta.get('slides') or meta.get('sheets') or 1}\n"
        f"- Instruction: Read all sections below from beginning to end before classifying. Do NOT judge early from page 1 alone.\n"
        f"====================================================================\n"
    )

    max_chars = 44000
    if len(clean) <= max_chars:
        return header_profile + clean

    # Stratified multi-section sampling across 0%, 25%, 50%, 75%, and 100% of the entire document
    sec_len = max_chars // 5
    n = len(clean)
    s1 = clean[0:sec_len]
    s2 = clean[int(n * 0.22):int(n * 0.22) + sec_len]
    s3 = clean[int(n * 0.45):int(n * 0.45) + sec_len]
    s4 = clean[int(n * 0.68):int(n * 0.68) + sec_len]
    s5 = clean[max(0, n - sec_len):n]

    return (
        header_profile
        + f"\n[SECTION 1: DOCUMENT BEGINNING / TITLE / TOC (0% - 20%)]\n{s1}\n"
        + f"\n[SECTION 2: EARLY CHAPTERS / BODY (20% - 40%)]\n{s2}\n"
        + f"\n[SECTION 3: MIDDLE CORE CHAPTERS (40% - 65%)]\n{s3}\n"
        + f"\n[SECTION 4: ADVANCED / LATER CHAPTERS (65% - 85%)]\n{s4}\n"
        + f"\n[SECTION 5: FINAL CHAPTERS & CONCLUSION (85% - 100%)]\n{s5}\n"
    )


def _color_to_hex(col) -> str | None:
    """Converts pdfplumber RGB/Gray/CMYK tuple or int to #rrggbb hex."""
    if col is None:
        return None
    if isinstance(col, (int, float)):
        v = max(0, min(255, int(round(col * 255 if col <= 1.0 else col))))
        return f"#{v:02x}{v:02x}{v:02x}"
    if isinstance(col, (list, tuple)):
        if len(col) == 1:
            return _color_to_hex(col[0])
        if len(col) == 3:
            r, g, b = [max(0, min(255, int(round(c * 255 if c <= 1.0 else c)))) for c in col]
            return f"#{r:02x}{g:02x}{b:02x}"
        if len(col) == 4:
            c, m, y, k = [max(0.0, min(1.0, float(x))) for x in col]
            r = int(round(255 * (1 - c) * (1 - k)))
            g = int(round(255 * (1 - m) * (1 - k)))
            b = int(round(255 * (1 - y) * (1 - k)))
            return f"#{r:02x}{g:02x}{b:02x}"
    return None


def _is_neutral_dark(hx: str) -> bool:
    if not hx or len(hx) != 7:
        return True
    r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
    return max(r, g, b) < 55 and (max(r, g, b) - min(r, g, b)) < 20


def _is_near_white(hx: str) -> bool:
    if not hx or len(hx) != 7:
        return True
    r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
    return min(r, g, b) > 242


def _classify_font(font_name: str) -> tuple[str, str, str]:
    fn = (font_name or '').strip()
    low = fn.lower()
    if any(k in low for k in ('times', 'georgia', 'garamond', 'cambria', 'palatino', 'serif', 'baskerville')):
        clean = fn.split('+')[-1].split(',')[0].strip() or 'Times New Roman'
        return 'serif', clean, f"'{clean}', Georgia, 'Times New Roman', serif"
    if any(k in low for k in ('courier', 'consolas', 'mono', 'menlo', 'monaco')):
        clean = fn.split('+')[-1].split(',')[0].strip() or 'Courier New'
        return 'mono', clean, f"'{clean}', 'Courier New', monospace"
    clean = fn.split('+')[-1].split('-')[0].split(',')[0].strip() or 'Helvetica'
    return 'sans', clean, f"'{clean}', 'Segoe UI', Arial, Helvetica, sans-serif"


def _extract_pdf_design_stdlib(file_bytes: bytes, profile: dict) -> None:
    """Pure-stdlib PDF stream parser (handles FlateDecode & ASCII85Decode) for AWS Lambda without pdfplumber."""
    import base64
    mb = re.search(rb'/MediaBox\s*\[\s*([\d.-]+)\s+([\d.-]+)\s+([\d.-]+)\s+([\d.-]+)\s*\]', file_bytes)
    if mb:
        try:
            profile['page_width'] = abs(float(mb.group(3)) - float(mb.group(1)))
            profile['page_height'] = abs(float(mb.group(4)) - float(mb.group(2)))
        except Exception:
            pass

    fonts = collections.Counter()
    for fn in re.findall(rb'/BaseFont\s*/([^\s/<>\[\]()]+)', file_bytes):
        f_str = fn.decode('latin-1', errors='ignore')
        if 'ZapfDingbats' not in f_str and 'Symbol' not in f_str:
            fonts[f_str] += 1
    if fonts:
        ff, fn, cssf = _classify_font(fonts.most_common(1)[0][0])
        profile['font_family'] = ff
        profile['font_name'] = fn
        profile['css_font'] = cssf

    rg_colors = collections.Counter()
    RG_colors = collections.Counter()
    sizes = collections.Counter()
    for s in re.findall(rb'stream[\r\n]+(.*?)endstream', file_bytes, re.S):
        raw = s.strip()
        txt = None
        for decoder in (
            lambda b: zlib.decompress(b),
            lambda b: zlib.decompress(base64.a85decode(b, adobe=b'~>' in b)),
            lambda b: base64.a85decode(b, adobe=b'~>' in b),
        ):
            try:
                txt = decoder(raw).decode('latin-1', errors='ignore')
                break
            except Exception:
                pass
        if txt is None:
            txt = raw.decode('latin-1', errors='ignore')
        for r, g, b in re.findall(r'([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg\b', txt):
            hx = '#%02x%02x%02x' % (
                max(0, min(255, int(round(float(r) * 255)))),
                max(0, min(255, int(round(float(g) * 255)))),
                max(0, min(255, int(round(float(b) * 255)))),
            )
            rg_colors[hx] += 1
        for r, g, b in re.findall(r'([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+RG\b', txt):
            hx = '#%02x%02x%02x' % (
                max(0, min(255, int(round(float(r) * 255)))),
                max(0, min(255, int(round(float(g) * 255)))),
                max(0, min(255, int(round(float(b) * 255)))),
            )
            RG_colors[hx] += 1
        for sz in re.findall(r'/\S+\s+([\d.]+)\s+Tf\b', txt):
            val = float(sz)
            if 6.0 <= val <= 48.0:
                sizes[round(val, 1)] += 1

    if sizes:
        body_sz = sizes.most_common(1)[0][0]
        profile['body_size'] = max(8.5, min(13.0, float(body_sz)))
        profile['heading_size'] = round(max(profile['body_size'] + 2.0, min(16.0, profile['body_size'] * 1.35)), 1)
        profile['title_size'] = round(max(profile['heading_size'] + 3.0, min(26.0, max(sizes.keys()))), 1)

    # Pick primary accent color (non-neutral, non-near-white)
    for hx, _ in rg_colors.most_common(15):
        if not _is_neutral_dark(hx) and not _is_near_white(hx):
            r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
            if min(r, g, b) < 190:  # vivid brand/heading color, not a pale box tint
                profile['primary_color'] = hx
                profile['table_header_fg'] = hx
                break
    # Pick body color (darkest/most frequent neutral dark)
    for hx, _ in rg_colors.most_common(10):
        if _is_neutral_dark(hx) and not _is_near_white(hx):
            profile['body_color'] = hx
            break
    # Pick light tint for accent_bg / table_header_bg
    for hx, _ in rg_colors.most_common(15):
        if not _is_near_white(hx):
            r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
            if min(r, g, b) >= 210:
                profile['accent_bg'] = hx
                profile['table_header_bg'] = hx
                break
    if RG_colors:
        for hx, _ in RG_colors.most_common(6):
            if not _is_near_white(hx):
                profile['table_border_color'] = hx
                break


def extract_design_profile(file_bytes: bytes, filename: str) -> dict:
    """Extracts original typography, colors, page dimensions, and table styling from PDF, DOCX, or HTML."""
    profile = {
        'font_family': 'sans',
        'font_name': 'Helvetica',
        'css_font': "'Segoe UI', Arial, Helvetica, sans-serif",
        'primary_color': '#163a5f',
        'accent_bg': '#e8f1f8',
        'body_color': '#1e293b',
        'table_header_bg': '#f1f5f9',
        'table_header_fg': '#163a5f',
        'table_border_color': '#cbd5e1',
        'title_size': 20.0,
        'heading_size': 12.5,
        'body_size': 10.0,
        'page_width': 612.0,
        'page_height': 792.0,
    }
    ext = Path(filename).suffix.lower()
    try:
        if ext == '.pdf':
            _extract_pdf_design_stdlib(file_bytes, profile)
            try:
                _ensure_pdfminer_ready()
                import pdfplumber
                with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                    if pdf.pages:
                        p0 = pdf.pages[0]
                        profile['page_width'] = float(p0.width or 612.0)
                        profile['page_height'] = float(p0.height or 792.0)

                    font_counts = collections.Counter()
                    size_counts = collections.Counter()
                    text_color_counts = collections.Counter()
                    accent_text_colors = collections.Counter()
                    rect_fills = collections.Counter()
                    rect_strokes = collections.Counter()
                    max_size = 0.0

                    for pg in pdf.pages[:3]:
                        for ch in (pg.chars or [])[:1500]:
                            fn = ch.get('fontname') or ''
                            if fn:
                                font_counts[fn] += 1
                            sz = float(ch.get('size') or 0)
                            if 6.0 <= sz <= 48.0:
                                size_counts[round(sz, 1)] += 1
                                if sz > max_size:
                                    max_size = sz
                            hx = _color_to_hex(ch.get('non_stroking_color'))
                            if hx and not _is_near_white(hx):
                                text_color_counts[hx] += 1
                                if not _is_neutral_dark(hx):
                                    accent_text_colors[hx] += 1
                        for rc in (pg.rects or [])[:200]:
                            fhx = _color_to_hex(rc.get('non_stroking_color'))
                            shx = _color_to_hex(rc.get('stroking_color'))
                            if fhx and not _is_near_white(fhx):
                                rect_fills[fhx] += 1
                            if shx and not _is_near_white(shx):
                                rect_strokes[shx] += 1

                    if font_counts:
                        top_font = font_counts.most_common(1)[0][0]
                        ff, fn, cssf = _classify_font(top_font)
                        profile['font_family'] = ff
                        profile['font_name'] = fn
                        profile['css_font'] = cssf
                    if size_counts:
                        body_sz = size_counts.most_common(1)[0][0]
                        profile['body_size'] = max(8.5, min(13.0, float(body_sz)))
                        profile['heading_size'] = round(max(profile['body_size'] + 2.0, min(16.0, profile['body_size'] * 1.25)), 1)
                        profile['title_size'] = round(max(profile['heading_size'] + 3.0, min(26.0, max_size or profile['body_size'] * 1.9)), 1)
                    if accent_text_colors:
                        profile['primary_color'] = accent_text_colors.most_common(1)[0][0]
                        profile['table_header_fg'] = profile['primary_color']
                    elif rect_fills:
                        for fhx, _ in rect_fills.most_common(5):
                            if not _is_neutral_dark(fhx):
                                profile['primary_color'] = fhx
                                break
                    if text_color_counts:
                        for thx, _ in text_color_counts.most_common(5):
                            if _is_neutral_dark(thx) or thx != profile['primary_color']:
                                profile['body_color'] = thx
                                break
                    if rect_fills:
                        for fhx, _ in rect_fills.most_common(5):
                            r, g, b = int(fhx[1:3], 16), int(fhx[3:5], 16), int(fhx[5:7], 16)
                            if min(r, g, b) > 195:
                                profile['accent_bg'] = fhx
                                profile['table_header_bg'] = fhx
                                break
                            else:
                                profile['table_header_bg'] = fhx
                                profile['table_header_fg'] = '#ffffff'
                                break
                    if rect_strokes:
                        profile['table_border_color'] = rect_strokes.most_common(1)[0][0]
            except Exception:
                pass
        elif ext == '.docx':
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
                xml_data = z.read('word/document.xml')
                root = ET.fromstring(xml_data)
                font_counts = collections.Counter()
                color_counts = collections.Counter()
                accent_colors = collections.Counter()
                sz_counts = collections.Counter()
                tbl_fills = collections.Counter()
                tbl_borders = collections.Counter()
                for el in root.iter():
                    tag = el.tag.split('}')[-1]
                    if tag == 'rFonts':
                        f = el.attrib.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ascii') or el.attrib.get('ascii')
                        if f:
                            font_counts[f] += 1
                    elif tag == 'color':
                        v = el.attrib.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val') or el.attrib.get('val')
                        if v and v.lower() != 'auto' and len(v) == 6:
                            hx = f"#{v.lower()}"
                            color_counts[hx] += 1
                            if not _is_neutral_dark(hx) and not _is_near_white(hx):
                                accent_colors[hx] += 1
                    elif tag == 'sz':
                        v = el.attrib.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val') or el.attrib.get('val')
                        if v and v.isdigit():
                            sz_counts[int(v) / 2.0] += 1
                    elif tag == 'shd':
                        v = el.attrib.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}fill') or el.attrib.get('fill')
                        if v and v.lower() != 'auto' and len(v) == 6:
                            hx = f"#{v.lower()}"
                            if not _is_near_white(hx):
                                tbl_fills[hx] += 1
                    elif tag in ('top', 'bottom', 'left', 'right', 'insideH', 'insideV'):
                        v = el.attrib.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}color') or el.attrib.get('color')
                        if v and v.lower() != 'auto' and len(v) == 6:
                            tbl_borders[f"#{v.lower()}"] += 1

                if font_counts:
                    ff, fn, cssf = _classify_font(font_counts.most_common(1)[0][0])
                    profile['font_family'] = ff
                    profile['font_name'] = fn
                    profile['css_font'] = cssf
                if accent_colors:
                    profile['primary_color'] = accent_colors.most_common(1)[0][0]
                    profile['table_header_fg'] = profile['primary_color']
                if color_counts:
                    for chx, _ in color_counts.most_common(5):
                        if _is_neutral_dark(chx):
                            profile['body_color'] = chx
                            break
                if sz_counts:
                    profile['body_size'] = max(8.5, min(13.0, float(sz_counts.most_common(1)[0][0])))
                    profile['title_size'] = round(max(sz_counts.keys()), 1) if sz_counts else 20.0
                    profile['heading_size'] = round(max(profile['body_size'] + 2.0, min(16.0, profile['body_size'] * 1.25)), 1)
                if tbl_fills:
                    fhx = tbl_fills.most_common(1)[0][0]
                    r, g, b = int(fhx[1:3], 16), int(fhx[3:5], 16), int(fhx[5:7], 16)
                    profile['table_header_bg'] = fhx
                    profile['accent_bg'] = fhx if min(r, g, b) > 190 else profile['accent_bg']
                    if max(r, g, b) < 130:
                        profile['table_header_fg'] = '#ffffff'
                if tbl_borders:
                    profile['table_border_color'] = tbl_borders.most_common(1)[0][0]
        elif ext in ('.html', '.htm'):
            txt = _decode(file_bytes)[:20000]
            fm = re.search(r'font-family\s*:\s*([^;}"\n]+)', txt, re.IGNORECASE)
            if fm:
                ff, fn, cssf = _classify_font(fm.group(1))
                profile['font_family'] = ff
                profile['font_name'] = fn
                profile['css_font'] = fm.group(1).strip()
            cols = re.findall(r'(?:^|[;\s{])color\s*:\s*(#[0-9a-fA-F]{6})', txt, re.IGNORECASE)
            for c in cols:
                if not _is_neutral_dark(c.lower()) and not _is_near_white(c.lower()):
                    profile['primary_color'] = c.lower()
                    profile['table_header_fg'] = c.lower()
                    break
    except Exception:
        pass
    return profile


def extract_text(file_bytes: bytes, filename: str, total_size_override: int | None = None) -> dict:
    """Extracts deep text across the entire document. Never raises: unreadable files get a note instead."""
    ext = Path(filename).suffix.lower()
    kind = file_kind(filename, file_bytes)
    actual_size = total_size_override if total_size_override is not None else len(file_bytes)
    meta = {'filename': filename, 'type': ext or 'unknown', 'kind': kind, 'size_bytes': actual_size}
    if kind == 'code':
        meta['language'] = CODE_LANGS[ext]

    text = ''
    note = ''
    try:
        if kind == 'pdf':
            est_pages = _count_pdf_pages_stdlib(file_bytes)
            pages_count, digital_text = _extract_pdf_digital_text(file_bytes, est_pages)
            meta['pages'] = pages_count
            text = digital_text

            if len(text.strip()) < 150 and len(file_bytes) > 0:
                if len(file_bytes) <= 4_500_000 and actual_size <= 4_500_000:
                    br_text = _extract_pdf_with_bedrock(file_bytes)
                    if br_text.strip():
                        text = br_text
                if len(text.strip()) < 150:
                    # Large or scanned PDF: extract multiple page images across start, middle, and end via Bedrock Vision
                    large_vision_text = _extract_large_pdf_with_bedrock_images(file_bytes)
                    if large_vision_text.strip():
                        text = large_vision_text
                if len(text.strip()) < 100 and len(file_bytes) <= 5_000_000:
                    tx_text = _ocr_with_textract(file_bytes)
                    if tx_text.strip():
                        text = tx_text
                # Never let an AI/OCR paraphrase replace the verbatim text layer: keep the exact embedded
                # text first so security guardrails always inspect what the file really contains.
                verbatim = digital_text.strip()
                if verbatim and verbatim not in text:
                    text = f"{verbatim}\n\n{text.strip()}".strip()
        elif kind == 'zip':
            file_list, text = _extract_zip_stdlib(file_bytes, filename)
            meta['files_count'] = len(file_list)
            meta['files'] = file_list[:60]
        elif kind == 'pptx':
            slides_count, text = _extract_pptx_stdlib(file_bytes)
            meta['slides'] = slides_count
        elif kind == 'word':
            try:
                from docx import Document
                doc = Document(io.BytesIO(file_bytes))
                parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
                for tbl in doc.tables:
                    for row in tbl.rows:
                        cells = [c.text.strip().replace('\n', ' ') for c in row.cells]
                        if any(cells):
                            parts.append(' | '.join(cells))
                text = '\n'.join(parts)
            except Exception:
                text = _extract_docx_stdlib(file_bytes)
        elif kind == 'excel':
            try:
                import pandas as pd
                sheets = pd.read_excel(io.BytesIO(file_bytes), sheet_name=None)
                meta['sheets'] = list(sheets.keys())
                text = '\n\n'.join(f'[Sheet: {n}]\n{df.to_string()}' for n, df in sheets.items())
            except Exception:
                s_names, text = _extract_xlsx_stdlib(file_bytes)
                meta['sheets'] = s_names
        elif kind == 'csv':
            try:
                import pandas as pd
                text = pd.read_csv(io.BytesIO(file_bytes)).to_string()
            except Exception:
                decoded = _decode(file_bytes)
                reader = csv.reader(io.StringIO(decoded))
                text = '\n'.join('\t'.join(r) for r in reader)
        elif kind == 'image':
            if len(file_bytes) > 0:
                ocr_text = _ocr_with_textract(file_bytes)
                vision_text = _analyze_image_with_bedrock(file_bytes, ext)
                if ocr_text.strip() and len(ocr_text.strip()) >= 40 and vision_text.strip():
                    text = f"[Image Visual Analysis]\n{vision_text}\n\n[Extracted OCR Text]\n{ocr_text}"
                elif vision_text.strip():
                    text = f"[Image Visual Analysis]\n{vision_text}"
                elif ocr_text.strip():
                    text = ocr_text
            if not text.strip():
                note = f'This is an image file ({ext or "image"}).'
        elif kind == 'binary':
            note = f'This is a binary file ({ext or "no extension"}); no text could be extracted.'
        else:  # code / text / unknown text-like
            text = _decode(file_bytes)
            meta['lines'] = text.count('\n') + 1
    except Exception as e:
        if not is_binary(file_bytes):
            text = _decode(file_bytes)
        else:
            note = f'Could not read this {ext or "unknown"} file ({e}).'

    meta['char_count'] = len(text)
    meta['is_empty'] = (actual_size == 0 or (kind in ('text', 'code') and len(text.strip()) == 0))
    meta['preview'] = text[:6000] if text else (note or '[Empty file - 0 bytes]')
    if not meta['is_empty']:
        meta['design_profile'] = extract_design_profile(file_bytes, filename)

    if meta['is_empty']:
        ai_text = '[FILE CONTENT IS EMPTY (0 BYTES)]'
    else:
        if text:
            ai_text = _build_deep_document_representation(text, meta)
        else:
            ai_text = f'[{note} Classify using the file name and type only.]'
        if kind == 'code':
            ai_text = f'[Source code file, language: {meta["language"]}]\n{ai_text}'

    return {'text': ai_text, 'metadata': meta}
