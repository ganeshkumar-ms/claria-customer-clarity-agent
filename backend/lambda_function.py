import base64
import difflib
import json
import os
import re
import tempfile
import uuid
from email.parser import BytesParser
from email.policy import default as default_email_policy
from pathlib import Path
from urllib.parse import quote, unquote

import boto3
from botocore.config import Config
from services import (
    claria_service,
    document_service,
    file_validation,
    viewer_service,
    document_intelligence_service,
    redesign_engine_service,
    document_export_service,
    governance_store_service,
)
from services.enterprise_security import classify_user_intent

REFINEMENT_INTENT_RE = (
    r'\b(?:empath\w*|harsh\w*|soft\w*|warm\w*|gentl\w*|kind\w*|compassion\w*|reassur\w*|'
    r'supportive|polite\w*|respectful|friendly|friendlier|conversational|simpl\w*|plain\s+english|'
    r'easy|easier|clearer|concise|short\w*|brief|formal|corporate|professional|tone|tune|rewrite|'
    r'redesign|rephrase|reword|make\s+it|want\s+it|change\s+the|less\s+harsh|not\s+harsh|too\s+harsh|'
    r'very\s+harsh|intimidating|threatening|strict|cold|senior\w*|audience|refine)\b'
)

FUZZY_INTENT_WORDS = (
    'empathy', 'empathetic', 'harsh', 'softer', 'gentle', 'warm', 'reassuring',
    'supportive', 'polite', 'friendly', 'conversational', 'simple', 'simplify',
    'concise', 'formal', 'professional', 'tone', 'rewrite', 'redesign',
    'rephrase', 'reword', 'refine', 'clearer', 'welcoming', 'approachable',
)


def _has_refinement_intent(text: str, has_active_doc: bool = False) -> bool:
    if not text or not text.strip():
        return False
    low = text.strip().lower()
    if re.search(REFINEMENT_INTENT_RE, low, re.IGNORECASE):
        return True
    tokens = re.findall(r'[a-z]+', low)
    for tok in tokens:
        if len(tok) >= 4:
            for kw in FUZZY_INTENT_WORDS:
                if difflib.SequenceMatcher(None, tok, kw).ratio() >= 0.72:
                    return True
    if has_active_doc and len(tokens) <= 25:
        pure_greetings = {'hi', 'hello', 'hey', 'ok', 'okay', 'thanks', 'thank', 'bye'}
        if tokens and not all(t in pure_greetings for t in tokens):
            if not re.match(r'^(?:what|when|where|who|how|why|is|are|can|do)\b.*\?$', low):
                return True
    return False

TMP_UPLOADS = Path(tempfile.gettempdir()) / 'uploads'
TMP_UPLOADS.mkdir(parents=True, exist_ok=True)
S3_BUCKET = os.environ.get('CLARIA_S3_BUCKET', 'claria-ui-984625844016')
REGION = os.environ.get('AWS_REGION', 'us-east-1')

s3_client = boto3.client(
    's3',
    region_name=REGION,
    endpoint_url=f'https://s3.{REGION}.amazonaws.com',
    config=Config(signature_version='s3v4', s3={'addressing_style': 'virtual'})
)

CORS_HEADERS = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
    'Access-Control-Allow-Headers': '*',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
}


import uuid as _uuid

_CURRENT_TRACE_ID = ''


def _init_request_trace(event: dict, context) -> str:
    global _CURRENT_TRACE_ID
    from datetime import datetime, timezone
    hdrs = {str(k).lower(): str(v) for k, v in ((event or {}).get('headers') or {}).items()}
    incoming = (hdrs.get('x-trace-id') or '').strip()
    aws_id = str(getattr(context, 'aws_request_id', '') or '').strip().replace('-', '')
    suffix = (aws_id[:6] if aws_id else _uuid.uuid4().hex[:6]).upper()
    _CURRENT_TRACE_ID = incoming or f"CLA-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{suffix}"
    return _CURRENT_TRACE_ID


def _json_response(status_code: int, payload: dict) -> dict:
    body_obj = dict(payload) if isinstance(payload, dict) else payload
    trace_id = (body_obj.get('trace_id') if isinstance(body_obj, dict) else None) or _CURRENT_TRACE_ID or _uuid.uuid4().hex[:12].upper()
    if isinstance(body_obj, dict) and not body_obj.get('trace_id'):
        body_obj['trace_id'] = trace_id
    print(f"[TRACE] trace_id={trace_id} status={status_code}")
    return {
        'statusCode': status_code,
        'headers': {
            **CORS_HEADERS,
            'Access-Control-Expose-Headers': 'X-Trace-Id',
            'X-Trace-Id': str(trace_id),
            'Content-Type': 'application/json',
        },
        'body': json.dumps(body_obj),
    }


def _parse_multipart(body_bytes: bytes, content_type: str) -> dict:
    raw_msg = b'Content-Type: ' + content_type.encode('utf-8') + b'\r\nMIME-Version: 1.0\r\n\r\n' + body_bytes
    msg = BytesParser(policy=default_email_policy).parsebytes(raw_msg)
    fields = {}
    file_info = None
    if msg.is_multipart():
        for part in msg.iter_parts():
            cd = part.get('Content-Disposition', '')
            if not cd:
                continue
            name = part.get_param('name', header='content-disposition')
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b''
            if filename:
                file_info = {'filename': filename, 'bytes': payload}
            elif name:
                fields[name] = payload.decode('utf-8', errors='replace')
    return {'fields': fields, 'file': file_info}


def _display_name(stored: str) -> str:
    return stored.split('_', 1)[1] if (len(stored) > 33 and stored[32] == '_') or (len(stored) > 9 and stored[8] == '_') else stored


def _sanitize_filename(filename: str) -> str:
    name = Path(filename or 'document').name
    return re.sub(r'[^\w.\- ()+\[\]]', '_', name) or 'document'


def _get_s3_size(s3_key: str) -> int:
    try:
        head = s3_client.head_object(Bucket=S3_BUCKET, Key=s3_key)
        return int(head.get('ContentLength', 0))
    except Exception:
        return -1


def _resolve_upload(filename: str) -> Path:
    safe = Path(unquote(filename)).name
    local_path = TMP_UPLOADS / safe
    if not local_path.exists():
        try:
            obj = s3_client.get_object(Bucket=S3_BUCKET, Key=f'uploads/{safe}')
            local_path.write_bytes(obj['Body'].read())
        except Exception:
            return None
    return local_path


def _apply_fix_all_corrections(raw_text: str, risk_flags: list | None = None) -> tuple[str, list[str]]:
    """Deterministically fixes flagged dates, balance mismatches, duplicate transactions, and missing disclosures."""
    text = str(raw_text or '')
    fixes: list[str] = []
    flag_codes = {str(f.get('flag_code') or '') for f in (risk_flags or []) if isinstance(f, dict)}

    def _is_leap(yr: int) -> bool:
        return yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)

    # 1. Fix invalid calendar dates (e.g. February 30/31, 31-day months with 30 days, non-leap Feb 29)
    def _fix_named_date(m: re.Match) -> str:
        day = int(m.group(1))
        mon = m.group(2)
        yr_str = m.group(3)
        yr = int(yr_str) if yr_str else 2026
        mon_low = mon.lower()[:3]
        new_day = day
        if mon_low == 'feb':
            max_d = 29 if _is_leap(yr) else 28
            if day > max_d:
                new_day = max_d
        elif mon_low in ('apr', 'jun', 'sep', 'nov') and day > 30:
            new_day = 30
        if new_day != day:
            fixes.append(f"Fixed invalid date '{m.group(0)}' -> '{new_day} {mon}" + (f" {yr_str}'" if yr_str else "'"))
            return f"{new_day} {mon}" + (f" {yr_str}" if yr_str else "")
        return m.group(0)

    text = re.sub(
        r'\b(29|30|31)\s+(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b(?:\s+(\d{4}))?',
        _fix_named_date,
        text,
        flags=re.I,
    )

    def _fix_iso_feb(m: re.Match) -> str:
        yr = int(m.group(1))
        sep = m.group(2)
        day = int(m.group(3))
        max_d = 29 if _is_leap(yr) else 28
        if day > max_d:
            fixes.append(f"Fixed invalid date '{m.group(0)}' -> '{yr}{sep}02{sep}{max_d}'")
            return f"{yr}{sep}02{sep}{max_d}"
        return m.group(0)

    text = re.sub(r'\b(\d{4})([/-])0?2\2(29|30|31)\b', _fix_iso_feb, text)

    def _fix_dmy_feb(m: re.Match) -> str:
        day = int(m.group(1))
        sep = m.group(2)
        mon = m.group(3)
        yr = int(m.group(4))
        max_d = 29 if _is_leap(yr) else 28
        if day > max_d:
            fixes.append(f"Fixed invalid date '{m.group(0)}' -> '{max_d}{sep}{mon}{sep}{yr}'")
            return f"{max_d}{sep}{mon}{sep}{yr}"
        return m.group(0)

    text = re.sub(r'\b(29|30|31)([/-])(0?2)\2(\d{4})\b', _fix_dmy_feb, text)

    # 2. Fix Opening + Credits - Debits = Closing Balance mismatch
    def _extract_amt(pattern: str) -> float | None:
        m = re.search(pattern, text, re.I)
        if not m:
            return None
        try:
            return float(m.group(1).replace(',', ''))
        except Exception:
            return None

    cur_prefix = r'(?:Rs\.?|INR|USD|EUR|GBP|[$€£₹])?\s*'
    opening = _extract_amt(rf'\bOpening\s+Balance\s*[:\-]?\s*{cur_prefix}([\d,]+(?:\.\d+)?)')
    credits = _extract_amt(rf'\b(?:Total\s+)?Credits?\s*[:\-]?\s*{cur_prefix}([\d,]+(?:\.\d+)?)')
    debits = _extract_amt(rf'\b(?:Total\s+)?Debits?\s*[:\-]?\s*{cur_prefix}([\d,]+(?:\.\d+)?)')
    closing_m = re.search(rf'(\bClosing\s+Balance\s*[:\-]?\s*{cur_prefix})([\d,]+(?:\.\d+)?)', text, re.I)
    if opening is not None and credits is not None and debits is not None and closing_m:
        stated_closing = float(closing_m.group(2).replace(',', ''))
        expected_closing = round(opening + credits - debits, 2)
        if abs(expected_closing - stated_closing) > 0.009:
            new_closing_str = f"{expected_closing:,.2f}"
            text = text[:closing_m.start(2)] + new_closing_str + text[closing_m.end(2):]
            fixes.append(f"Reconciled Closing Balance {closing_m.group(2)} -> {new_closing_str}")

    # 3. Standardize mixed currencies to the dominant currency if flagged
    if 'CURRENCY_INCONSISTENCY' in flag_codes:
        currency_counts: dict[str, int] = {}
        for tok in re.findall(r'(?:Rs\.?|INR|USD|EUR|GBP|AUD|CAD|SGD|[$€£₹])', text):
            norm = 'Rs.' if tok.upper() in ('RS', 'RS.', 'INR', '₹') else tok.upper() if tok.isalpha() else tok
            currency_counts[norm] = currency_counts.get(norm, 0) + 1
        if len(currency_counts) > 1:
            primary_cur = max(currency_counts.items(), key=lambda kv: kv[1])[0]
            text = re.sub(r'(?:Rs\.?|INR|USD|EUR|GBP|AUD|CAD|SGD|[$€£₹])(?=\s*[\d,])', primary_cur + ' ', text)
            text = re.sub(r'[ \t]{2,}', ' ', text)
            fixes.append(f"Standardized mixed currencies to '{primary_cur}'")

    # 4. Remove duplicate transaction lines if flagged
    if 'DUPLICATE_TRANSACTION' in flag_codes or 'DUPLICATE_TRANSACTION_FLAG' in flag_codes:
        seen_tx = set()
        deduped_lines = []
        for ln in text.splitlines():
            stripped = ln.strip()
            has_amt = bool(re.search(r'(?:Rs\.?|INR|USD|[$€£₹]|\d+\.\d{2})', stripped, re.I))
            if stripped and has_amt and stripped in seen_tx:
                fixes.append(f"Removed duplicate line: {stripped[:50]}")
                continue
            if stripped and has_amt:
                seen_tx.add(stripped)
            deduped_lines.append(ln)
        text = '\n'.join(deduped_lines)

    # 4. Add missing mandatory customer support / regulatory disclosure
    low = text.lower()
    has_disclosure = any(k in low for k in ('ombudsman', 'grievance', 'customer support', 'helpline', 'customer care', 'regulatory', 'dispute'))
    if 'MISSING_MANDATORY_DISCLOSURE' in flag_codes or not has_disclosure:
        text = (
            text.rstrip()
            + "\n\nCustomer Support & Regulatory Disclosure:\n"
            + "For questions, billing disputes, or unauthorized transaction reporting, please contact our 24/7 Customer Support Helpline or write to Grievance Redressal / Customer Care. "
            + "This communication is issued in accordance with applicable banking and regulatory guidelines; customers have the right to escalate unresolved concerns to the Banking Ombudsman."
        )
        fixes.append("Added mandatory Customer Support & Regulatory Disclosure")

    return text, fixes


def _run_enterprise_pipeline(
    raw_text: str,
    filename: str,
    instruction: str,
    doc_meta: dict | None,
    doc_id: str | None = None,
    prior_redesigned: dict | None = None,
    version_reason: str = 'Initial redesign',
    creator: str = 'Document Creator',
    design_profile: dict | None = None,
) -> dict:
    """Runs full-document intelligence, redesign, fact verification, comparison, export & S3 sync on Lambda."""
    structured = document_intelligence_service.parse_structured_document(raw_text, filename, doc_id=doc_id or '')
    used_doc_id = structured['document_id']
    eff_design = design_profile or (doc_meta or {}).get('design_profile')
    redesigned = redesign_engine_service.generate_redesigned_document(
        structured,
        instruction=instruction,
        prior_redesigned=prior_redesigned,
        design_profile=eff_design,
    )
    fact_ver = document_intelligence_service.verify_output_facts(
        structured.get('source_facts') or [],
        redesigned.get('plain_text') or '',
    )
    comparison = redesign_engine_service.compare_original_vs_redesigned(structured, redesigned, fact_ver)
    detected_issues = redesign_engine_service.detect_communication_issues(structured, redesigned, fact_ver, comparison)

    ver_hint = 1
    existing_rec = governance_store_service.get_document_record(used_doc_id)
    if existing_rec:
        ver_hint = len(existing_rec.get('versions') or []) + 1

    prefix = f"{used_doc_id}_v{ver_hint}_{uuid.uuid4().hex[:5]}"
    exports = document_export_service.generate_all_outputs(
        out_dir=TMP_UPLOADS,
        file_prefix=prefix,
        redesigned=redesigned,
        fact_verification=fact_ver,
        comparison=comparison,
        version_label=f"Version {ver_hint} — {version_reason}",
        source_filename=filename,
    )

    # Persist generated PDF/DOCX exports to S3 so /api/document/{filename} works across any Lambda instance
    for dl_info in (exports.get('downloads') or {}).values():
        stored_dl = dl_info.get('stored_name')
        if stored_dl:
            local_dl = TMP_UPLOADS / stored_dl
            if local_dl.exists():
                try:
                    s3_client.put_object(
                        Bucket=S3_BUCKET,
                        Key=f'uploads/{stored_dl}',
                        Body=local_dl.read_bytes(),
                    )
                except Exception:
                    pass

    gov = governance_store_service.create_or_add_version(
        doc_id=used_doc_id,
        original_meta=doc_meta or {'filename': filename},
        structured_doc=structured,
        redesigned=redesigned,
        fact_verification=fact_ver,
        comparison=comparison,
        downloads=exports['downloads'],
        quality_validation=exports['quality_validation'],
        instruction=instruction,
        version_reason=version_reason,
        creator=creator,
    )

    return {
        'document_id': used_doc_id,
        'version_number': gov['version_number'],
        'version_label': gov['version_label'],
        'intelligence': {
            'document_title': structured['document_title'],
            'document_type': structured['document_type'],
            'total_pages': structured['total_pages'],
            'word_count': structured['word_count'],
            'customer_elements_count': len(structured['customer_elements']),
            'internal_elements_count': len(structured['internal_elements']),
            'internal_sections': [
                {'section': el.get('section'), 'text': el.get('text')}
                for el in structured['internal_elements'][:10]
            ],
            'headings': structured['headings'][:20],
            'audience_clarification_needed': structured['audience_clarification_needed'],
            'communication_intelligence': structured.get('communication_intelligence') or {},
        },
        'redesigned_document': redesigned,
        'fact_verification': fact_ver,
        'comparison': comparison,
        'issues': detected_issues,
        'downloads': exports['downloads'],
        'quality_validation': exports['quality_validation'],
        'governance': gov,
    }


try:
    from services.enterprise_security import enforce_payload_and_ip_guard, install_bedrock_guardrail_hook
    install_bedrock_guardrail_hook()
except Exception:
    enforce_payload_and_ip_guard = None


def lambda_handler(event, context):
    _init_request_trace(event, context)
    method = (
        event.get('requestContext', {}).get('http', {}).get('method')
        or event.get('httpMethod')
        or 'GET'
    ).upper()

    raw_path = (
        event.get('requestContext', {}).get('http', {}).get('path')
        or event.get('rawPath')
        or event.get('path')
        or '/'
    )

    if method == 'OPTIONS':
        return {'statusCode': 204, 'headers': CORS_HEADERS, 'body': ''}

    if method == 'POST' and enforce_payload_and_ip_guard is not None:
        _src_ip = (event.get('requestContext') or {}).get('http', {}).get('sourceIp') or 'unknown'
        _raw_len = len(event.get('body') or '')
        _hdrs = {str(k).lower(): str(v).lower() for k, v in (event.get('headers') or {}).items()}
        _raw_body = event.get('body') or ''
        _is_file_req = (
            'multipart/form-data' in _hdrs.get('content-type', '')
            or bool(event.get('isBase64Encoded'))
            or any(k in _raw_body for k in ('"file_content_base64"', '"file_content_b64"', '"image_b64"', '"file_b64"', '"files"', '"documents"', '"content_base64"', '"extracted_text"', '"s3_key"', '"data:image/', '"content_b64"', '"file_name"', '"file"'))
        )
        _max_chars = 25_000_000 if _is_file_req else 60_000
        _ip_guard_rej = enforce_payload_and_ip_guard(_src_ip, _raw_len, max_chars=_max_chars)
        if _ip_guard_rej:
            return _json_response(_ip_guard_rej.get('status_code', 429), {
                'type': 'chat',
                'rejected': True,
                'message': _ip_guard_rej['message'],
                'guardrails': {'status': 'BLOCKED', 'triggered_rule': _ip_guard_rej['reason']},
            })

    if raw_path in ('/api/health', '/health'):
        return _json_response(200, {
            'status': 'ok',
            'agent': 'CLARIA',
            'eyebrow': 'CUSTOMER COMMUNICATIONS REDESIGN',
            'aws_account': '984625844016',
        })

    if raw_path.startswith('/api/document/') and method == 'GET':
        tail = raw_path[len('/api/document/'):]
        is_view = tail.endswith('/view')
        fname = tail[:-len('/view')] if is_view else tail
        safe_stored = Path(unquote(fname)).name
        disp = _display_name(safe_stored)
        s3_size = _get_s3_size(f'uploads/{safe_stored}')

        if s3_size > 4_000_000 and (not is_view or safe_stored.lower().endswith('.pdf')):
            params = {
                'Bucket': S3_BUCKET,
                'Key': f'uploads/{safe_stored}',
                'ResponseContentDisposition': f'{"inline" if is_view else "attachment"}; filename="{disp}"',
            }
            if is_view and safe_stored.lower().endswith('.pdf'):
                params['ResponseContentType'] = 'application/pdf'
            presigned = s3_client.generate_presigned_url(
                ClientMethod='get_object',
                Params=params,
                ExpiresIn=300,
            )
            return {'statusCode': 302, 'headers': {**CORS_HEADERS, 'Location': presigned}, 'body': ''}

        file_path = _resolve_upload(fname)
        if not file_path or not file_path.exists():
            return _json_response(404, {'detail': 'File not found. Please upload it again.'})

        if is_view:
            if file_path.suffix.lower() == '.pdf':
                return {
                    'statusCode': 200,
                    'headers': {
                        **CORS_HEADERS,
                        'Content-Type': 'application/pdf',
                        'Content-Disposition': f'inline; filename="{disp}"',
                    },
                    'isBase64Encoded': True,
                    'body': base64.b64encode(file_path.read_bytes()).decode('ascii'),
                }
            if file_path.name.startswith('highlighted_') and file_path.suffix.lower() in ('.html', '.htm'):
                return {
                    'statusCode': 200,
                    'headers': {**CORS_HEADERS, 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': 'sandbox'},
                    'body': file_path.read_text(encoding='utf-8', errors='ignore'),
                }
            html_out = viewer_service.render_html(file_path, disp)
            return {
                'statusCode': 200,
                'headers': {**CORS_HEADERS, 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': 'sandbox'},
                'body': html_out,
            }
        else:
            return {
                'statusCode': 200,
                'headers': {
                    **CORS_HEADERS,
                    'Content-Type': 'application/octet-stream',
                    'Content-Disposition': f'attachment; filename="{disp}"',
                },
                'isBase64Encoded': True,
                'body': base64.b64encode(file_path.read_bytes()).decode('ascii'),
            }

    if raw_path in ('/api/simplify', '/api/redesign', '/api/claria/redesign') and method == 'POST':
        headers = {k.lower(): v for k, v in (event.get('headers') or {}).items()}
        ct = headers.get('content-type', '')
        body_raw = event.get('body') or ''
        body_bytes = base64.b64decode(body_raw) if event.get('isBase64Encoded') else body_raw.encode('utf-8')

        text = ''
        conversation_history = '[]'
        active_document_id = ''
        active_document_text = ''
        active_document_filename = ''
        file_obj = None

        active_design_profile = ''
        active_document_stored_name = ''
        if 'multipart/form-data' in ct:
            parsed_mp = _parse_multipart(body_bytes, ct)
            text = parsed_mp['fields'].get('text', '')
            conversation_history = parsed_mp['fields'].get('conversation_history', '[]')
            active_document_id = parsed_mp['fields'].get('active_document_id', '')
            active_document_text = parsed_mp['fields'].get('active_document_text', '')
            active_document_filename = parsed_mp['fields'].get('active_document_filename', '')
            active_design_profile = parsed_mp['fields'].get('active_design_profile', '')
            active_document_stored_name = parsed_mp['fields'].get('active_document_stored_name', '')
            file_obj = parsed_mp['file']
        else:
            try:
                j = json.loads(body_bytes.decode('utf-8'))
                text = j.get('text', '')
                ch = j.get('conversation_history', [])
                conversation_history = ch if isinstance(ch, str) else json.dumps(ch)
                active_document_id = j.get('active_document_id', '')
                active_document_text = j.get('active_document_text', '')
                active_document_filename = j.get('active_document_filename', '')
                active_design_profile = j.get('active_design_profile', '')
                active_document_stored_name = j.get('active_document_stored_name', '')
            except Exception:
                pass

        try:
            history = json.loads(conversation_history or '[]')
        except Exception:
            history = []

        doc_meta = None
        stored_name = None
        raw_doc_text = None
        doc_filename = None
        prior_redesigned = None
        user_instruction = (text or '').strip()
        if user_instruction:
            user_guard = claria_service.guardrail_service.inspect_and_sanitize(user_instruction)
            if user_guard.get('blocked'):
                return _json_response(200, {
                    'type': 'chat',
                    'message': user_guard.get('message', 'The submitted request cannot be processed.'),
                    'guardrail_status': 'BLOCKED',
                    'guardrails': user_guard.get('guardrails', {'status': 'BLOCKED'}),
                    'guardrail_details': user_guard,
                })
        combined_text = text or ''

        if file_obj:
            file_bytes = file_obj['bytes']
            orig_filename = file_obj['filename']
            doc_filename = orig_filename
            pre_rej = file_validation.validate_file_pre_extract(orig_filename, file_bytes)
            if pre_rej:
                return _json_response(200, {
                    'type': 'chat',
                    'message': pre_rej['message'],
                    'rejected': True,
                    'guardrail_status': 'BLOCKED',
                    'guardrail_details': {
                        'guardrails': {
                            'status': 'BLOCKED',
                            'triggered_rule': pre_rej.get('title') or 'Authentication Credentials / Access Keys Rejected',
                            'action': 'BLOCKED_SENSITIVE_CREDENTIALS',
                        }
                    },
                    'rejection_details': pre_rej,
                    'document_metadata': {'filename': orig_filename, 'size_bytes': len(file_bytes)},
                })
            stored_name = f"{uuid.uuid4().hex[:8]}_{_sanitize_filename(orig_filename)}"

            try:
                (TMP_UPLOADS / stored_name).write_bytes(file_bytes)
                s3_client.put_object(Bucket=S3_BUCKET, Key=f'uploads/{stored_name}', Body=file_bytes)
            except Exception:
                pass

            extracted = document_service.extract_text(file_bytes, orig_filename)
            doc_meta = extracted.get('metadata', {})
            q = quote(stored_name)
            doc_meta['stored_name'] = stored_name
            doc_meta['url'] = f'/api/document/{q}'
            doc_meta['view_url'] = f'/api/document/{q}/view'

            post_rej = file_validation.validate_file_post_extract(orig_filename, file_bytes, extracted.get('text', ''), meta=doc_meta)
            if post_rej or doc_meta.get('is_empty', False) or len(file_bytes) == 0:
                msg = post_rej['message'] if post_rej else f"File Not Accepted: '{orig_filename}' is empty."
                return _json_response(200, {
                    'type': 'chat',
                    'message': msg,
                    'rejected': True,
                    'rejection_details': post_rej,
                    'document_metadata': doc_meta,
                })

            file_content = extracted.get('text', '')
            raw_doc_text = file_content
            combined_text = (
                f"[COMMUNICATION DOCUMENT: {orig_filename}]\n"
                f"==================== ORIGINAL COMMUNICATION ====================\n"
                f"{file_content}\n"
                f"===============================================================\n"
            )
            if user_instruction:
                combined_text += f"\nRecipient's Question / Note: {user_instruction}\n"

        # If no new file was uploaded, check if user is refining an active/pending document in THIS conversation
        is_pure_greeting = bool(
            user_instruction
            and re.match(
                r'^(?:hi+|hello+|hey+|hlo|hola|ok|okay|thanks|thank\s+you|bye|good\s+(?:morning|afternoon|evening))[\s!.,?]*$',
                user_instruction,
                re.IGNORECASE,
            )
        )
        has_active_doc = bool((active_document_id and active_document_id.strip()) or (active_document_text and active_document_text.strip()))
        if not file_obj and user_instruction and not is_pure_greeting and (
            has_active_doc
            or (len(user_instruction.split()) <= 60 and _has_refinement_intent(user_instruction, has_active_doc=has_active_doc))
        ):
            rec = (
                governance_store_service.get_document_record(active_document_id.strip())
                if (active_document_id and active_document_id.strip())
                else None
            )
            if rec:
                structured_prev = rec.get('structured_doc') or {}
                if active_document_text and active_document_text.strip():
                    raw_doc_text = active_document_text.strip()
                else:
                    parts = []
                    for el in (structured_prev.get('elements') or []):
                        if el.get('element_type') == 'table' and el.get('rows'):
                            parts.extend(' | '.join(str(c) for c in r) for r in el['rows'])
                        elif el.get('text'):
                            parts.append(el['text'])
                    raw_doc_text = '\n'.join(parts)
                doc_filename = rec.get('filename') or active_document_filename or 'Customer_Communication.pdf'
                active_document_id = rec.get('document_id') or active_document_id
                latest_ver = (rec.get('versions') or [])[-1] if rec.get('versions') else {}
                prior_redesigned = latest_ver.get('redesigned_document')
                doc_meta = {
                    'filename': doc_filename,
                    'stored_name': rec.get('stored_name') or active_document_stored_name or None,
                    'view_url': rec.get('original_view_url') or (f"/api/document/{quote(active_document_stored_name)}/view" if active_document_stored_name else None),
                    'url': rec.get('original_download_url') or (f"/api/document/{quote(active_document_stored_name)}" if active_document_stored_name else None),
                    'design_profile': (rec.get('original_meta') or {}).get('design_profile'),
                }
            elif active_document_text and active_document_text.strip():
                raw_doc_text = active_document_text.strip()
                doc_filename = active_document_filename or 'Customer_Communication.pdf'
                doc_meta = {'filename': doc_filename}
                if active_document_stored_name:
                    stored_name = active_document_stored_name
                    q = quote(stored_name)
                    doc_meta['stored_name'] = stored_name
                    doc_meta['url'] = f'/api/document/{q}'
                    doc_meta['view_url'] = f'/api/document/{q}/view'

            if not (raw_doc_text and raw_doc_text.strip()):
                return _json_response(200, {
                    'type': 'chat',
                    'message': (
                        f"I'm ready to apply your instruction (\"{user_instruction}\")! "
                        "Please attach the customer communication file (PDF, DOCX, TXT) or paste the communication text you would like me to redesign."
                    ),
                })

        if not combined_text.strip() and not (raw_doc_text and raw_doc_text.strip()):
            return _json_response(400, {'detail': 'Please provide a communication text or upload a document.'})

        _total_txt_len = len((user_instruction or '') + (raw_doc_text or ''))
        if not file_obj and _total_txt_len > 60_000:
            return _json_response(413, {
                'type': 'chat',
                'rejected': True,
                'message': f"Input exceeds maximum safe analysis length ({_total_txt_len:,} > 60,000 characters).",
                'guardrails': {'status': 'BLOCKED', 'triggered_rule': 'Payload Token Limit Exceeded'},
            })

        # Fast single-LLM path when we have a document to redesign
        if raw_doc_text and raw_doc_text.strip():
            guard = claria_service.guardrail_service.inspect_and_sanitize(raw_doc_text, is_document=True)
            if guard.get('blocked'):
                return _json_response(200, {
                    'type': 'chat',
                    'message': guard.get('message', 'The submitted communication cannot be processed.'),
                    'guardrail_status': 'BLOCKED',
                    'guardrails': guard.get('guardrails', {'status': 'BLOCKED'}),
                    'guardrail_details': guard,
                })
            clean_source = claria_service._extract_clean_document_text(raw_doc_text, guard.get('sanitized_text', raw_doc_text))

            risk_flags_pre = (guard.get('guardrails') or {}).get('risk_flags') or []
            if file_obj and not user_instruction and not risk_flags_pre:
                return _json_response(200, {
                    'type': 'chat',
                    'awaiting_tone': True,
                    'message': (
                        f"I've received **{doc_filename or 'your document'}**. "
                        "What would you like me to do with this document — which tone should I use, and how would you like it redesigned?"
                    ),
                    'action_buttons': [],
                    'document_metadata': doc_meta,
                    'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                    'guardrail_details': guard,
                    'pending_document': {
                        'filename': doc_filename or 'customer_communication.txt',
                        'raw_text': clean_source,
                        'stored_name': stored_name,
                        'design_profile': (doc_meta or {}).get('design_profile'),
                    },
                })

            parsed_active_design = None
            if active_design_profile:
                try:
                    parsed_active_design = json.loads(active_design_profile) if isinstance(active_design_profile, str) else active_design_profile
                except Exception:
                    parsed_active_design = None
            eff_design_profile = (
                (doc_meta or {}).get('design_profile')
                or parsed_active_design
                or (prior_redesigned or {}).get('source_design')
            )
            if eff_design_profile and isinstance(doc_meta, dict) and not doc_meta.get('design_profile'):
                doc_meta['design_profile'] = eff_design_profile

            if user_instruction:
                if re.match(r'^(?:no|no\s+cancel|cancel|stop|don\'?t\s+proceed)[\s!.,?]*$', user_instruction, re.I):
                    return _json_response(200, {
                        'type': 'chat',
                        'message': "Understood — I won't redesign this document. You can upload another file or tell me what you'd like to do instead.",
                        'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                    })
                intent_res = classify_user_intent(
                    user_instruction,
                    agent_id='claria',
                    has_document=True,
                    is_followup_on_active_doc=not bool(file_obj),
                    conversation_history=history,
                )
                if intent_res['intent'] == 'clarify':
                    return _json_response(200, {
                        'type': 'chat',
                        'message': intent_res['clarification_message'],
                        'document_metadata': doc_meta,
                        'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                    })
                if intent_res['intent'] == 'qa':
                    q_text = user_instruction
                    if intent_res.get('corrections'):
                        q_text = f"{user_instruction}\n(Clarified terms: {intent_res['normalized_text']})"
                    qa_res = claria_service.answer_document_question(clean_source, q_text, conversation_history=history)
                    if doc_meta:
                        qa_res['document_metadata'] = doc_meta
                    qa_res.setdefault('guardrails', guard.get('guardrails', {'status': 'PASSED'}))
                    return _json_response(200, qa_res)

            is_fix_all = bool(user_instruction and re.match(r'^(?:fix\s+all|correct\s+all|redesign\s+fixing)\b', user_instruction, re.I))
            is_explicit_proceed = is_fix_all or bool(user_instruction and re.match(r'^(?:yes|yes\s+proceed|proceed|go\s+ahead|continue|keep\s+(?:it|same|as\s+is))\b', user_instruction, re.I))
            if file_obj and risk_flags_pre and not is_explicit_proceed:
                friendly_labels = {
                    'CURRENCY_INCONSISTENCY': 'Mixed Currencies Detected',
                    'DATE_VALIDATION_FAILURE': 'Invalid Date Found',
                    'RECONCILIATION_ANOMALY': 'Balance Mismatch Found',
                    'DUPLICATE_TRANSACTION': 'Duplicate Transaction Found',
                    'DUPLICATE_TRANSACTION_FLAG': 'Duplicate Transaction Found',
                    'MISSING_MANDATORY_DISCLOSURE': 'Missing Regulatory Disclosure',
                }
                flag_bullets = "\n".join(
                    f"• **{friendly_labels.get(f.get('flag_code'), 'Review Item')}:** {f.get('detail') or f.get('description') or 'Requires review'}"
                    for f in risk_flags_pre if isinstance(f, dict)
                )
                proceed_instr = f"yes proceed: {user_instruction}" if user_instruction else "yes proceed"
                fix_all_instr = f"fix all and redesign: {user_instruction}" if user_instruction else "fix all and redesign"
                return _json_response(200, {
                    'type': 'chat',
                    'awaiting_tone': True,
                    'message': (
                        f"I've received **{doc_filename or 'your document'}**. Before I proceed, **I found the following items for your review**:\n\n"
                        f"{flag_bullets}\n\n"
                        "**Should I proceed?**"
                    ),
                    'action_buttons': [
                        {'label': 'Yes, Proceed', 'instruction': proceed_instr},
                        {'label': 'Yes, Fix All & Redesign', 'instruction': fix_all_instr},
                        {'label': 'No, Cancel', 'instruction': 'no cancel'},
                    ],
                    'document_metadata': doc_meta,
                    'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                    'guardrail_details': guard,
                    'pending_document': {
                        'filename': doc_filename or 'customer_communication.txt',
                        'raw_text': clean_source,
                        'stored_name': stored_name,
                        'design_profile': (doc_meta or {}).get('design_profile'),
                    },
                })

            risk_flags_pre = (guard.get('guardrails') or {}).get('risk_flags') or []
            if risk_flags_pre and not user_instruction:
                flag_bullets = "\n".join(
                    f"• [{f.get('flag_code')}] {f.get('detail') or f.get('description') or 'Requires review'}"
                    for f in risk_flags_pre if isinstance(f, dict)
                )
                return _json_response(200, {
                    'type': 'chat',
                    'message': (
                        "Before I redesign this document, our guardrails detected items that need your confirmation:\n\n"
                        f"{flag_bullets}\n\n"
                        "How would you like me to proceed?\n"
                        "1. Keep all original figures/currencies as-is and redesign now (reply: 'keep same and proceed')\n"
                        "2. Standardize or correct the flagged items (for example, tell me which currency/wording to use)"
                    ),
                    'document_metadata': doc_meta,
                    'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                    'guardrail_details': guard,
                })

            pipeline_source = clean_source
            if is_fix_all:
                pipeline_source, _applied_fixes = _apply_fix_all_corrections(clean_source, risk_flags_pre)
                guard = claria_service.guardrail_service.inspect_and_sanitize(pipeline_source, is_document=True)
                flag_summary = "; ".join(
                    f"{f.get('flag_code')}: {f.get('detail') or f.get('description') or ''}"
                    for f in (risk_flags_pre or []) if isinstance(f, dict)
                )
                extra_note = user_instruction.split(':', 1)[1].strip() if ':' in (user_instruction or '') else ''
                effective_instruction = (
                    "FIX ALL FLAGGED ISSUES & REDESIGN: Redesign this corrected document professionally for clarity "
                    f"(applied corrections: {', '.join(_applied_fixes) or flag_summary}). "
                    + (f"Also apply: {extra_note}" if extra_note else "")
                ).strip()
            else:
                effective_instruction = user_instruction or 'Redesign professionally for clarity while preserving all facts and disclosures.'

            ent_bundle = _run_enterprise_pipeline(
                raw_text=pipeline_source,
                filename=doc_filename or 'customer_communication.txt',
                instruction=effective_instruction,
                doc_meta=doc_meta,
                doc_id=active_document_id if prior_redesigned else None,
                prior_redesigned=prior_redesigned,
                version_reason='Corrected & Redesigned (All Issues Fixed)' if is_fix_all else (f"Tone/Redesign ({effective_instruction[:40]})" if user_instruction else 'Initial redesign'),
                design_profile=eff_design_profile,
            )
            rd = ent_bundle.get('redesigned_document') or {}
            tone_label = rd.get('tone_applied') or 'Professional & Clear'
            summary_line = f"Redesigned in {tone_label} tone"
            if user_instruction:
                summary_line += f" · Instruction applied: \"{user_instruction[:70]}\""

            parsed_stub = {
                'type': 'redesign',
                'what_this_is_about': rd.get('introduction') or rd.get('design_notes') or 'Customer communication redesigned for clarity.',
                'what_you_need_to_do': {
                    'action_required': bool(rd.get('checklist') or rd.get('deadline')),
                    'summary': summary_line,
                },
                'sentence_highlights': [],
            }
            hl_doc = claria_service.build_clarity_highlighted_document(
                raw_text=clean_source,
                parsed=parsed_stub,
                filename=doc_filename or 'Customer_Communication.txt',
            )
            parsed_stub['highlighted_document'] = hl_doc
            if doc_meta:
                parsed_stub['document_metadata'] = doc_meta

            hl_html = hl_doc.get('full_html') or ''
            orig_disp = _display_name(stored_name) if stored_name else (doc_filename or 'Customer_Communication.txt')
            hl_name = f"highlighted_{stored_name or uuid.uuid4().hex[:8]}.html"
            try:
                (TMP_UPLOADS / hl_name).write_text(hl_html, encoding='utf-8')
                s3_client.put_object(
                    Bucket=S3_BUCKET,
                    Key=f'uploads/{hl_name}',
                    Body=hl_html.encode('utf-8'),
                    ContentType='text/html; charset=utf-8',
                    ContentDisposition=f'inline; filename="highlighted_{Path(orig_disp).stem}.html"',
                )
                q = quote(hl_name)
                parsed_stub['highlighted_document']['source_filename'] = orig_disp
                parsed_stub['highlighted_document']['filename'] = f"highlighted_{Path(orig_disp).stem}.html"
                parsed_stub['highlighted_document']['download_url'] = f"/api/document/{q}"
                parsed_stub['highlighted_document']['view_url'] = f"/api/document/{q}/view"
                if doc_meta and doc_meta.get('view_url'):
                    parsed_stub['highlighted_document']['original_view_url'] = doc_meta['view_url']
                    parsed_stub['highlighted_document']['original_download_url'] = doc_meta.get('url')
            except Exception:
                pass

            parsed_stub.update(ent_bundle)
            parsed_stub['guardrails'] = guard.get('guardrails', {'status': 'PASSED'})
            parsed_stub['guardrail_details'] = guard
            return _json_response(200, parsed_stub)

        try:
            result = claria_service.redesign_communication(
                combined_text,
                history,
                raw_document_text=raw_doc_text,
                filename=doc_filename
            )
        except Exception as e:
            import traceback
            traceback.print_exc()
            result = {
                'type': 'chat',
                'message': "I'm ready to assist. Please share the customer notice, letter, or communication you would like to discuss or simplify.",
            }

        if doc_meta:
            result['document_metadata'] = doc_meta

        if result.get('highlighted_document'):
            hl_html = result['highlighted_document'].get('full_html') or ''
            orig_disp = _display_name(stored_name) if stored_name else (doc_filename or 'Customer_Communication.txt')
            hl_name = f"highlighted_{stored_name or uuid.uuid4().hex[:8]}.html"
            try:
                (TMP_UPLOADS / hl_name).write_text(hl_html, encoding='utf-8')
                s3_client.put_object(
                    Bucket=S3_BUCKET,
                    Key=f'uploads/{hl_name}',
                    Body=hl_html.encode('utf-8'),
                    ContentType='text/html; charset=utf-8',
                    ContentDisposition=f'inline; filename="highlighted_{Path(orig_disp).stem}.html"'
                )
                q = quote(hl_name)
                result['highlighted_document']['source_filename'] = orig_disp
                result['highlighted_document']['filename'] = f"highlighted_{Path(orig_disp).stem}.html"
                result['highlighted_document']['download_url'] = f"/api/document/{q}"
                result['highlighted_document']['view_url'] = f"/api/document/{q}/view"
                if doc_meta and doc_meta.get('view_url'):
                    result['highlighted_document']['original_view_url'] = doc_meta['view_url']
                    result['highlighted_document']['original_download_url'] = doc_meta.get('url')
            except Exception:
                pass

        if result.get('type') == 'redesign':
            source_for_ent = raw_doc_text or (result.get('highlighted_document') or {}).get('raw_text') or combined_text
            if source_for_ent.strip():
                ent_bundle = _run_enterprise_pipeline(
                    raw_text=source_for_ent,
                    filename=doc_filename or 'customer_communication.txt',
                    instruction=user_instruction or 'Redesign professionally for clarity while preserving all facts and disclosures.',
                    doc_meta=doc_meta,
                )
                result.update(ent_bundle)

        if 'guardrails' not in result:
            g_src = (raw_doc_text or combined_text or '').strip()
            if g_src:
                from services import guardrail_service as _gs
                result['guardrails'] = _gs.inspect_and_sanitize(g_src, is_document=True).get('guardrails')

        return _json_response(200, result)

    return _json_response(404, {'detail': f'Not found: {raw_path}'})
