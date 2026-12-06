import os
import sys
from pathlib import Path
from typing import Optional
import json
import uuid
from urllib.parse import quote
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Body, Query
from fastapi.responses import FileResponse, HTMLResponse

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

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

router = APIRouter(prefix='/api')
UPLOADS_DIR = Path('/tmp/uploads') if os.path.exists('/tmp') else (Path(__file__).resolve().parent.parent / 'uploads')
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


def _resolve_upload(filename: str) -> Path:
    safe = Path(filename).name
    file_path = UPLOADS_DIR / safe
    if not file_path.exists():
        raise HTTPException(status_code=404, detail='File not found. Please upload it again.')
    return file_path


def _display_name(stored: str) -> str:
    return stored.split('_', 1)[1] if len(stored) > 9 and stored[8] == '_' else stored


@router.get('/health')
def health():
    return {"status": "ok", "agent": "CLARIA", "service": "Customer Communication Intelligence & Redesign Engine"}


@router.get('/document/{filename}/view')
def view_document(filename: str):
    """Opens the uploaded file inside the browser (PDF inline, highlighted HTML direct, Excel/Word/CSV/TXT as HTML)."""
    file_path = _resolve_upload(filename)
    name = _display_name(file_path.name)
    if file_path.suffix.lower() == '.pdf':
        return FileResponse(path=file_path, media_type='application/pdf',
                            headers={'Content-Disposition': f'inline; filename="{name}"'})
    if file_path.name.startswith('highlighted_') and file_path.suffix.lower() in ('.html', '.htm'):
        return HTMLResponse(file_path.read_text(encoding='utf-8', errors='ignore'))
    return HTMLResponse(viewer_service.render_html(file_path, name))


@router.get('/document/{filename}')
def get_document(filename: str):
    """Downloads the original or generated file (.pdf, .docx, .html, etc.)."""
    file_path = _resolve_upload(filename)
    ext = file_path.suffix.lower()
    mtype = None
    if ext == '.pdf':
        mtype = 'application/pdf'
    elif ext == '.docx':
        mtype = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    return FileResponse(path=file_path, media_type=mtype, filename=_display_name(file_path.name))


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
    """Runs full-document intelligence, redesign, fact verification, comparison, export & governance."""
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
        out_dir=UPLOADS_DIR,
        file_prefix=prefix,
        redesigned=redesigned,
        fact_verification=fact_ver,
        comparison=comparison,
        version_label=f"Version {ver_hint} — {version_reason}",
    )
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


REFINEMENT_INTENT_RE = (
    r'\b(?:empath\w*|harsh\w*|soft\w*|warm\w*|gentl\w*|kind\w*|compassion\w*|reassur\w*|'
    r'supportive|polite\w*|respectful|friendly|friendlier|conversational|simpl\w*|plain\s+english|'
    r'easy|easier|clearer|concise|short\w*|brief|formal|corporate|professional|tone|rewrite|'
    r'redesign|rephrase|reword|make\s+it|change\s+the|less\s+harsh|not\s+harsh|too\s+harsh|'
    r'very\s+harsh|intimidating|threatening|strict|cold|senior\w*|audience|refine)\b'
)


@router.post('/redesign')
async def redesign(
    file: Optional[UploadFile] = File(None),
    text: Optional[str] = Form(None),
    conversation_history: Optional[str] = Form('[]'),
    active_document_id: Optional[str] = Form(None),
    active_document_text: Optional[str] = Form(None),
    active_document_filename: Optional[str] = Form(None),
    active_design_profile: Optional[str] = Form(None),
):
    import re as _re
    try:
        history = json.loads(conversation_history or '[]')
    except json.JSONDecodeError:
        history = []

    doc_meta = None
    stored_name = None
    raw_doc_text = None
    doc_filename = None
    prior_redesigned = None
    user_instruction = (text or '').strip()
    combined_text = text or ''

    if file:
        file_name = file.filename or 'document'
        doc_filename = file_name
        file_bytes = await file.read()
        pre_rej = file_validation.validate_file_pre_extract(file_name, file_bytes)
        if pre_rej:
            return {
                'type': 'chat',
                'message': pre_rej['message'],
                'rejected': True,
                'rejection_details': pre_rej,
                'document_metadata': {'filename': file_name, 'size_bytes': len(file_bytes)},
            }
        stored_name = f"{uuid.uuid4().hex[:8]}_{Path(file_name).name}"
        try:
            (UPLOADS_DIR / stored_name).write_bytes(file_bytes)
        except Exception:
            stored_name = None

        extracted = document_service.extract_text(file_bytes, file_name)
        doc_meta = extracted.get('metadata', {})
        if stored_name:
            q = quote(stored_name)
            doc_meta['stored_name'] = stored_name
            doc_meta['url'] = f'/api/document/{q}'
            doc_meta['view_url'] = f'/api/document/{q}/view'

        post_rej = file_validation.validate_file_post_extract(file_name, file_bytes, extracted.get('text', ''), meta=doc_meta)
        if post_rej or doc_meta.get('is_empty', False) or len(file_bytes) == 0:
            return {
                'type': 'chat',
                'message': post_rej['message'] if post_rej else f"File Not Accepted: '{file_name}' is empty.",
                'rejected': True,
                'rejection_details': post_rej,
                'document_metadata': doc_meta,
            }

        file_content = extracted.get('text', '')
        raw_doc_text = file_content
        combined_text = (
            f"[COMMUNICATION DOCUMENT: {file_name}]\n"
            f"==================== ORIGINAL COMMUNICATION ====================\n"
            f"{file_content}\n"
            f"===============================================================\n"
        )
        if user_instruction:
            combined_text += f"\nRecipient's Question / Note: {user_instruction}\n"

    if user_instruction:
        user_guard = claria_service.guardrail_service.inspect_and_sanitize(user_instruction)
        if user_guard.get('blocked'):
            return {
                'type': 'chat',
                'message': user_guard.get('message', 'The submitted request cannot be processed.'),
                'guardrail_status': 'BLOCKED',
                'guardrails': user_guard.get('guardrails', {'status': 'BLOCKED'}),
                'guardrail_details': user_guard,
            }

    # If no new file was uploaded, check if we have an active/pending document in this conversation
    is_pure_greeting = bool(
        user_instruction
        and _re.match(
            r'^(?:hi+|hello+|hey+|hlo|hola|ok|okay|thanks|thank\s+you|bye|good\s+(?:morning|afternoon|evening))[\s!.,?]*$',
            user_instruction,
            _re.IGNORECASE,
        )
    )
    has_active_doc_ctx = bool((active_document_id and active_document_id.strip()) or (active_document_text and active_document_text.strip()))

    if not file and user_instruction and not is_pure_greeting and (
        has_active_doc_ctx
        or (len(user_instruction.split()) <= 60 and _re.search(REFINEMENT_INTENT_RE, user_instruction, _re.IGNORECASE))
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
                'stored_name': rec.get('stored_name'),
                'view_url': rec.get('original_view_url'),
                'url': rec.get('original_download_url'),
                'design_profile': (rec.get('original_meta') or {}).get('design_profile'),
            }
        elif active_document_text and active_document_text.strip():
            raw_doc_text = active_document_text.strip()
            doc_filename = active_document_filename or 'Customer_Communication.pdf'
            doc_meta = {'filename': doc_filename}
        if not (raw_doc_text and raw_doc_text.strip()):
            return {
                'type': 'chat',
                'message': (
                    f"I'm ready to apply your instruction (\"{user_instruction}\")! "
                    "Please attach the customer communication file (PDF, DOCX, TXT) or paste the communication text you would like me to redesign."
                ),
            }

    if not combined_text.strip() and not (raw_doc_text and raw_doc_text.strip()):
        raise HTTPException(status_code=400, detail='Please provide a communication text or upload a document.')

    # Fast single-LLM path when we have a document to redesign (avoids double Bedrock timeout on Lambda)
    if raw_doc_text and raw_doc_text.strip():
        guard = claria_service.guardrail_service.inspect_and_sanitize(raw_doc_text)
        if guard.get('blocked'):
            return {
                'type': 'chat',
                'message': guard.get('message', 'The submitted communication cannot be processed.'),
                'guardrail_status': 'BLOCKED',
                'guardrails': guard.get('guardrails', {'status': 'BLOCKED'}),
                'guardrail_details': guard,
            }
        clean_source = claria_service._extract_clean_document_text(raw_doc_text, guard.get('sanitized_text', raw_doc_text))

        # If user uploaded ONLY a file without specifying a tone/instruction, ask what to do, which tone, and how to redesign (no preset options)
        risk_flags_pre = (guard.get('guardrails') or {}).get('risk_flags') or []
        if file and not user_instruction:
            msg_text = (
                f"I've received **{doc_filename or 'your document'}**. "
                "What would you like me to do with this document — which tone should I use, and how would you like it redesigned?"
            )
            action_buttons = []
            if risk_flags_pre:
                friendly_labels = {
                    'CURRENCY_INCONSISTENCY': 'Mixed Currencies Detected',
                    'DATE_VALIDATION_FAILURE': 'Invalid Date Found',
                    'RECONCILIATION_ANOMALY': 'Balance Mismatch Found',
                    'DUPLICATE_TRANSACTION': 'Duplicate Transaction Found',
                    'MISSING_MANDATORY_DISCLOSURE': 'Missing Regulatory Disclosure',
                }
                flag_bullets = "\n".join(
                    f"• **{friendly_labels.get(f.get('flag_code'), 'Review Item')}:** {f.get('detail') or f.get('description') or 'Requires review'}"
                    for f in risk_flags_pre if isinstance(f, dict)
                )
                action_buttons.append({'label': 'Keep as-is & Redesign', 'instruction': 'keep same and proceed'})
                codes = {f.get('flag_code') for f in risk_flags_pre if isinstance(f, dict)}
                if 'CURRENCY_INCONSISTENCY' in codes:
                    cur_detail = " ".join(str(f.get('detail') or '') for f in risk_flags_pre if f.get('flag_code') == 'CURRENCY_INCONSISTENCY')
                    import re as _re_cur
                    found_curs = list(dict.fromkeys(_re_cur.findall(r'\b[A-Z]{3}\b', cur_detail))) or ['INR', 'USD']
                    for c in found_curs[:3]:
                        action_buttons.append({'label': f'Standardize to {c}', 'instruction': f'standardize all currencies to {c} and proceed'})
                if 'DATE_VALIDATION_FAILURE' in codes:
                    action_buttons.append({'label': 'Flag Invalid Date & Redesign', 'instruction': 'keep invalid date flagged for review and proceed'})
                if 'RECONCILIATION_ANOMALY' in codes:
                    action_buttons.append({'label': 'Add Balance Note & Redesign', 'instruction': 'add a balance verification note and proceed'})
                if 'MISSING_MANDATORY_DISCLOSURE' in codes:
                    action_buttons.append({'label': 'Add Disclosure & Redesign', 'instruction': 'include a standard regulatory disclosure note and proceed'})
                msg_text = (
                    f"I've received **{doc_filename or 'your document'}**. Before I redesign it, **I found the following items that need your confirmation**:\n\n"
                    f"{flag_bullets}\n\n"
                    "**How would you like me to proceed?** Click an option below or type your instruction (and preferred tone)."
                )
            return {
                'type': 'chat',
                'awaiting_tone': True,
                'message': msg_text,
                'action_buttons': action_buttons,
                'document_metadata': doc_meta,
                'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                'guardrail_details': guard,
                'pending_document': {
                    'filename': doc_filename or 'customer_communication.txt',
                    'raw_text': clean_source,
                    'stored_name': stored_name,
                    'design_profile': (doc_meta or {}).get('design_profile'),
                },
            }

        parsed_active_design = None
        if active_design_profile:
            try:
                parsed_active_design = json.loads(active_design_profile)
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
            intent_res = classify_user_intent(
                user_instruction,
                agent_id='claria',
                has_document=True,
                is_followup_on_active_doc=not bool(file),
                conversation_history=history,
            )
            if intent_res['intent'] == 'clarify':
                return {
                    'type': 'chat',
                    'message': intent_res['clarification_message'],
                    'document_metadata': doc_meta,
                    'guardrails': guard.get('guardrails', {'status': 'PASSED'}),
                }
            if intent_res['intent'] == 'qa':
                q_text = user_instruction
                if intent_res.get('corrections'):
                    q_text = f"{user_instruction}\n(Clarified terms: {intent_res['normalized_text']})"
                qa_res = claria_service.answer_document_question(clean_source, q_text, conversation_history=history)
                if doc_meta:
                    qa_res['document_metadata'] = doc_meta
                qa_res.setdefault('guardrails', guard.get('guardrails', {'status': 'PASSED'}))
                return qa_res

        risk_flags_pre = (guard.get('guardrails') or {}).get('risk_flags') or []
        if risk_flags_pre and not user_instruction:
            flag_bullets = "\n".join(
                f"• [{f.get('flag_code')}] {f.get('detail') or f.get('description') or 'Requires review'}"
                for f in risk_flags_pre if isinstance(f, dict)
            )
            return {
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
            }

        effective_instruction = user_instruction or 'Redesign professionally for clarity while preserving all facts and disclosures.'

        ent_bundle = _run_enterprise_pipeline(
            raw_text=clean_source,
            filename=doc_filename or 'customer_communication.txt',
            instruction=effective_instruction,
            doc_meta=doc_meta,
            doc_id=active_document_id if prior_redesigned else None,
            prior_redesigned=prior_redesigned,
            version_reason=f"Tone/Redesign ({effective_instruction[:40]})" if user_instruction else 'Initial redesign',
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
        orig_disp = _display_name(stored_name) if stored_name else (doc_filename or 'Customer_Communication.pdf')
        hl_name = f"highlighted_{stored_name or uuid.uuid4().hex[:8]}.html"
        try:
            (UPLOADS_DIR / hl_name).write_text(hl_html, encoding='utf-8')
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
        risk_flags = parsed_stub['guardrails'].get('risk_flags') or []
        if risk_flags:
            flag_notes = [
                f"⚠ Guardrail Review Flag [{f.get('flag_code')}]: {f.get('detail') or f.get('description') or f.get('message') or 'Anomalous financial data detected'} (Requires human review)"
                for f in risk_flags if isinstance(f, dict)
            ]
            rd_out = parsed_stub.get('redesigned_document') or {}
            existing_disc = list(rd_out.get('mandatory_disclosures') or [])
            for fn in flag_notes:
                if fn not in existing_disc:
                    existing_disc.append(fn)
            rd_out['mandatory_disclosures'] = existing_disc
            parsed_stub['redesigned_document'] = rd_out
            parsed_stub['what_you_need_to_do'] = {
                'action_required': True,
                'summary': f"{parsed_stub['what_you_need_to_do'].get('summary', '')} · ⚠ {len(flag_notes)} Guardrail Risk Flag(s) require human review.",
            }
        return parsed_stub

    result = claria_service.redesign_communication(
        combined_text,
        history,
        raw_document_text=raw_doc_text,
        filename=doc_filename
    )
    if doc_meta:
        result['document_metadata'] = doc_meta

    if result.get('highlighted_document'):
        hl_html = result['highlighted_document'].get('full_html') or ''
        orig_disp = _display_name(stored_name) if stored_name else (doc_filename or 'Customer_Communication.pdf')
        hl_name = f"highlighted_{stored_name or uuid.uuid4().hex[:8]}.html"
        try:
            (UPLOADS_DIR / hl_name).write_text(hl_html, encoding='utf-8')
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
        source_for_ent = raw_doc_text or (result.get('highlighted_document') or {}).get('raw_text') or ''
        if source_for_ent.strip():
            ent_bundle = _run_enterprise_pipeline(
                raw_text=source_for_ent,
                filename=doc_filename or 'customer_communication.txt',
                instruction=(text or '').strip() or 'Redesign professionally for clarity while preserving all facts and disclosures.',
                doc_meta=doc_meta,
            )
            result.update(ent_bundle)

    return result


@router.post('/documents/{doc_id}/refine')
def refine_document(doc_id: str, payload: dict = Body(...)):
    """Iterative conversational refinement on an active document without restarting."""
    rec = governance_store_service.get_document_record(doc_id)
    if not rec:
        raise HTTPException(status_code=404, detail='Document not found.')
    instruction = str(payload.get('instruction') or '').strip()
    if not instruction:
        raise HTTPException(status_code=400, detail='Refinement instruction is required.')

    latest = (rec.get('versions') or [])[-1] if rec.get('versions') else {}
    prior_red = latest.get('redesigned_document')
    structured = rec.get('structured_doc') or {}
    raw_text = '\n'.join(el.get('text', '') for el in (structured.get('elements') or []))

    ent = _run_enterprise_pipeline(
        raw_text=raw_text,
        filename=rec.get('filename', 'document.txt'),
        instruction=instruction,
        doc_meta={
            'filename': rec.get('filename'),
            'sha256': rec.get('sha256'),
            'stored_name': rec.get('stored_name'),
            'view_url': rec.get('original_view_url'),
            'url': rec.get('original_download_url'),
        },
        doc_id=doc_id,
        prior_redesigned=prior_red,
        version_reason=f"Refinement ({instruction[:36]})",
        creator=rec.get('creator', 'Document Creator'),
    )
    return {'type': 'redesign_update', **ent}


@router.post('/documents/{doc_id}/correct')
def correct_document(doc_id: str, payload: dict = Body(...)):
    """Applies ONLY user-approved/edited corrections (YES) or records NO decision preserving version."""
    rec = governance_store_service.get_document_record(doc_id)
    if not rec:
        raise HTTPException(status_code=404, detail='Document not found.')
    decision_mode = str(payload.get('confirm') or 'yes').strip().lower()
    corrections = payload.get('corrections') or []
    actor = str(payload.get('actor') or 'Editor').strip()

    latest = (rec.get('versions') or [])[-1] if rec.get('versions') else None
    if not latest:
        raise HTTPException(status_code=400, detail='No redesigned version found.')

    if decision_mode == 'no':
        gov_res = governance_store_service.record_approval_action(
            doc_id=doc_id,
            decision='preserve_no_correction',
            reviewer_name=actor,
            reviewer_role='Editor',
            comments='User chose NO — preserved current redesigned version and kept discrepancy findings available.',
            version_number=latest['version_number'],
        )
        return {'type': 'correction_preserved', 'preserved': True, 'governance': gov_res}

    updated_red, decision_log = redesign_engine_service.apply_selected_corrections(
        latest['redesigned_document'],
        corrections,
    )
    structured = rec.get('structured_doc') or {}
    fact_ver = document_intelligence_service.verify_output_facts(
        structured.get('source_facts') or [],
        updated_red.get('plain_text') or '',
    )
    comparison = redesign_engine_service.compare_original_vs_redesigned(structured, updated_red, fact_ver)
    ver_num = len(rec.get('versions') or []) + 1
    prefix = f"{doc_id}_v{ver_num}_{uuid.uuid4().hex[:5]}"
    exports = document_export_service.generate_all_outputs(
        out_dir=UPLOADS_DIR,
        file_prefix=prefix,
        redesigned=updated_red,
        fact_verification=fact_ver,
        comparison=comparison,
        version_label=f"Version {ver_num} — Approved corrections",
    )
    gov = governance_store_service.create_or_add_version(
        doc_id=doc_id,
        original_meta={'filename': rec.get('filename'), 'sha256': rec.get('sha256')},
        structured_doc=structured,
        redesigned=updated_red,
        fact_verification=fact_ver,
        comparison=comparison,
        downloads=exports['downloads'],
        quality_validation=exports['quality_validation'],
        instruction='Applied approved user corrections',
        version_reason='Approved corrections',
        creator=rec.get('creator', 'Document Creator'),
    )
    governance_store_service.append_audit_event(
        doc_id=doc_id,
        action='Applied Approved Corrections',
        actor=actor,
        role='Editor',
        details=f"Processed {len(decision_log)} issue decision(s); created Version {gov['version_number']}.",
        version_number=gov['version_number'],
    )
    return {
        'type': 'correction_applied',
        'document_id': doc_id,
        'version_number': gov['version_number'],
        'version_label': gov['version_label'],
        'decision_log': decision_log,
        'redesigned_document': updated_red,
        'fact_verification': fact_ver,
        'comparison': comparison,
        'downloads': exports['downloads'],
        'quality_validation': exports['quality_validation'],
        'governance': gov,
    }


@router.get('/documents/{doc_id}/compare')
def compare_versions(doc_id: str, v1: int = Query(0), v2: int = Query(0)):
    """Compares Original (0) vs any version, or any two versions."""
    rec = governance_store_service.get_document_record(doc_id)
    if not rec:
        raise HTTPException(status_code=404, detail='Document not found.')
    vers = rec.get('versions') or []
    if not vers:
        raise HTTPException(status_code=400, detail='No versions available.')

    target_v2 = next((v for v in vers if v['version_number'] == v2), vers[-1])
    if v1 == 0:
        return {
            'document_id': doc_id,
            'left_label': 'Original Document',
            'right_label': target_v2['version_label'],
            'left_text': '\n'.join(el.get('text', '') for el in (rec.get('structured_doc', {}).get('customer_elements') or [])),
            'right_text': target_v2['redesigned_document'].get('plain_text', ''),
            'comparison': target_v2['comparison'],
            'fact_verification': target_v2['fact_verification'],
        }

    target_v1 = next((v for v in vers if v['version_number'] == v1), vers[0])
    fake_struct = {
        'customer_elements': [
            {'element_type': 'paragraph', 'text': ln}
            for ln in (target_v1['redesigned_document'].get('plain_text') or '').splitlines() if ln.strip()
        ],
        'total_pages': rec.get('total_pages', 1),
    }
    cmp_res = redesign_engine_service.compare_original_vs_redesigned(
        fake_struct,
        target_v2['redesigned_document'],
        target_v2['fact_verification'],
    )
    return {
        'document_id': doc_id,
        'left_label': target_v1['version_label'],
        'right_label': target_v2['version_label'],
        'left_text': target_v1['redesigned_document'].get('plain_text', ''),
        'right_text': target_v2['redesigned_document'].get('plain_text', ''),
        'comparison': cmp_res,
        'fact_verification': target_v2['fact_verification'],
    }


@router.post('/documents/{doc_id}/approve')
def approve_document(doc_id: str, payload: dict = Body(...)):
    """Human approval workflow enforcing role-based separation of duties."""
    decision = str(payload.get('decision') or '').strip()
    reviewer_name = str(payload.get('reviewer_name') or '').strip() or 'Compliance Reviewer'
    reviewer_role = str(payload.get('reviewer_role') or 'Compliance Reviewer').strip()
    comments = str(payload.get('comments') or '').strip()
    ver_num = payload.get('version_number')

    res = governance_store_service.record_approval_action(
        doc_id=doc_id,
        decision=decision,
        reviewer_name=reviewer_name,
        reviewer_role=reviewer_role,
        comments=comments,
        version_number=ver_num,
    )
    if res.get('error'):
        raise HTTPException(status_code=403, detail=res['error'])
    return res


@router.get('/documents/{doc_id}')
def get_document_details(doc_id: str):
    rec = governance_store_service.get_document_record(doc_id)
    if not rec:
        raise HTTPException(status_code=404, detail='Document not found.')
    return rec


@router.post('/documents/{doc_id}/adapt-channel')
def adapt_document_channel(doc_id: str, payload: dict = Body(...)):
    """Adapts an active redesigned communication to a specific delivery channel (Email, SMS, Push, WhatsApp, CS Script)."""
    rec = governance_store_service.get_document_record(doc_id)
    if not rec:
        raise HTTPException(status_code=404, detail='Document not found.')
    latest = (rec.get('versions') or [])[-1] if rec.get('versions') else None
    if not latest:
        raise HTTPException(status_code=400, detail='No redesigned version found.')
    channel = str(payload.get('channel') or 'email').strip()
    adapted = redesign_engine_service.adapt_for_channel(
        latest['redesigned_document'],
        channel=channel,
        structured_doc=rec.get('structured_doc'),
    )
    governance_store_service.append_audit_event(
        doc_id=doc_id,
        action='Multi-Channel Adaptation',
        actor=str(payload.get('actor') or 'Editor'),
        role='Editor',
        details=f"Adapted Version {latest['version_number']} for channel: {adapted['channel']}.",
        version_number=latest['version_number'],
    )
    return adapted


@router.get('/dashboard')
def dashboard(
    status: str = Query(''),
    doc_type: str = Query(''),
    severity: str = Query(''),
    search: str = Query(''),
):
    return governance_store_service.get_dashboard_metrics(
        status_filter=status,
        doc_type_filter=doc_type,
        severity_filter=severity,
        search=search,
    )

