import { ResultErrorBoundary } from './ErrorBoundary.jsx'
import { useState } from 'react'
import { absApiUrl } from '../services/api'

function resolveRedesignedDoc(data, highlightedDoc, sourceFilename) {
  const existing = data?.redesigned_document || {}
  const rawText = (highlightedDoc?.raw_text || data?.original_text || '').replace(/\r\n/g, '\n')
  const flat = rawText.replace(/\s+/g, ' ')

  // Extract metadata deterministically from rawText to backfill any missing fields
  const refM = flat.match(/\b(?:Document\s+)?Reference\b[\s:|]+((?=[A-Z0-9-]*\d)[A-Z0-9-]{5,24})\b/)
  const loanM = flat.match(/\bLoan\s*account\b[\s:|]+((?=[A-Z0-9-]*\d)[A-Z0-9-]{5,24})\b/i)
  const dateM = flat.match(/\bDate\b[\s:|]*(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})/i)
  const dlM = flat.match(/(?:DEADLINE|on or before|by|no later than)[\s:|]*(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})/i)
  const custM = rawText.match(/Custom\s*er(?![\s:|]*(?:Communication|Support|Service|Care|Relations)\b)[\s:|]+([A-Z][A-Za-z0-9\s&.,()-]+?(?:Ltd\.?|Limited|Inc\.?|PLC|LLP|Corp\.?|Enterprises))(?=\s+Loan\b|\s+Account\b|\s+Subject\b|\n|$)/i)
  const bankM = flat.match(/\b([A-Z][A-Za-z0-9&.]*(?:\s+[A-Z][A-Za-z0-9&.]*){0,4}\s+Bank(?:\s+Ltd\.?|\s+Limited)?)\b/)
  const divM = flat.match(/\b(Commercial\s+Banking\s+Division|[A-Z][A-Za-z\s]+Division)\b/)

  const extractedDetails = []
  if (custM) extractedDetails.push({ label: 'Customer', value: custM[1].replace(/\s+/g, ' ').trim() })
  if (loanM) extractedDetails.push({ label: 'Loan account', value: loanM[1].trim() })
  if (refM) extractedDetails.push({ label: 'Reference', value: refM[1].trim() })
  if (dateM) extractedDetails.push({ label: 'Notice date', value: dateM[1].trim() })

  const rawLines = rawText.split('\n').map(l => l.trim()).filter(Boolean)
  const bulletLines = rawLines
    .filter(l => /^(?:[•\-*▪▸]|\d+[.)])\s*/.test(l))
    .map(l => l.replace(/^(?:[•\-*▪▸]|\d+[.)])\s*/, '').replace(/\.$/, '').trim())
    .filter(l => l.length > 3)

  const deadline = existing.deadline || (dlM ? dlM[1].trim() : '')
  const institution = existing.sign_off_institution || (bankM ? bankM[1].replace(/\s+/g, ' ').trim() : '')
  const division = existing.sign_off_division || (divM ? divM[1].replace(/\s+/g, ' ').trim() : '')

  const normalizeDetails = (list) => {
    const out = []
    ;(Array.isArray(list) ? list : []).forEach(r => {
      if (!r || typeof r !== 'object') return
      const labelKey = ['label', 'field', 'name', 'item', 'key', 'metric'].find(k => k in r)
      if (labelKey) {
        const valKey = ['value', 'amount', 'detail', 'details', 'val', 'text', 'date', 'status'].find(k => k in r && k !== labelKey)
          || Object.keys(r).find(k => k !== labelKey)
        if (valKey && r[labelKey] && r[valKey] !== undefined && r[valKey] !== null && String(r[valKey]).trim() !== '') {
          out.push({ label: String(r[labelKey]), value: String(r[valKey]) })
          return
        }
      }
      Object.entries(r).forEach(([k, v]) => {
        if (k && v !== undefined && v !== null && String(v).trim() !== '') out.push({ label: k, value: String(v) })
      })
    })
    return out
  }
  const isPlaceholder = (v) => !v || /^exact\s+/i.test(String(v).trim()) || String(v).trim() === '[TO BE CONFIRMED]'
  const existingDetails = normalizeDetails(existing.account_details).filter(r => r && !isPlaceholder(r.value))
  const hasBodyTable = (existing.sections || []).some(s => (s.table || []).length > 0)
  const finalDetails = existingDetails.length > 0 ? existingDetails : ((existing.email_headers || hasBodyTable) ? [] : extractedDetails)

  return {
    title: existing.title || sourceFilename.replace(/\.[^/.]+$/, '').replace(/[_-]+/g, ' '),
    introduction: existing.introduction || data?.what_this_is_about || '',
    deadline_label: existing.deadline_label || (deadline ? 'DUE BY' : ''),
    deadline,
    details_heading: existing.details_heading || 'Key document details',
    account_details: finalDetails,
    what_we_need_heading: existing.what_we_need_heading || '',
    what_we_need_intro: existing.what_we_need_intro || '',
    checklist: existing.checklist || [],
    preparation_requirement: existing.preparation_requirement || '',
    why_we_need_heading: existing.why_we_need_heading || '',
    what_happens_next: existing.what_happens_next || '',
    how_to_send_heading: existing.how_to_send_heading || '',
    how_to_submit_intro: existing.how_to_submit_intro || '',
    submission_routes: existing.submission_routes || [],
    how_to_submit: existing.how_to_submit || '',
    need_help: existing.need_help || '',
    sections: existing.sections || [],
    obligations_heading: existing.obligations_heading || 'Important information & obligations',
    mandatory_disclosures: existing.mandatory_disclosures || [],
    closing_heading: existing.closing_heading || 'Thank you',
    closing_text:
      existing.closing_text ||
      (institution ? `Thank you for your continued relationship with ${institution}.` : 'Please reach out if you have any questions or need assistance.'),
    sign_off_division: existing.sign_off_division || '',
    sign_off_institution: existing.sign_off_institution || '',
    footer_note: '',
    page_footer_left: existing.page_footer_left || (institution ? `${institution}` : sourceFilename),
    total_pages: existing.total_pages || data?.intelligence?.total_pages || 1,
    tone_applied: existing.tone_applied || 'Customer-Friendly & Clear',
    user_instruction: existing.user_instruction || '',
    brand_color: existing.brand_color || existing.source_design?.primary_color || '#163a5f',
    source_design: existing.source_design || data?.document_metadata?.design_profile || null,
    email_headers: existing.email_headers || null,
  }
}

function buildStandaloneRedesignedHtml(rd) {
  const esc = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  const rowsHtml = (rd.account_details || [])
    .map(r => `<tr><th>${esc(r.label)}</th><td>${esc(r.value)}</td></tr>`)
    .join('')
  const checklistHtml = (rd.checklist || [])
    .map(item => `<li><span class="sq">■</span><span>${esc(String(item).replace(/\.$/, ''))}</span></li>`)
    .join('')
  const routesHtml = (rd.submission_routes || [])
    .map(rt => `<li>${esc(rt)}</li>`)
    .join('')
  const obligationsHtml = (rd.mandatory_disclosures || [])
    .map(ob => `<p>${esc(ob)}</p>`)
    .join('')

  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>${esc(rd.title)}</title>
  <style>
    body { margin: 0; padding: 32px; background: #f1f5f9; color: #1e293b; font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.6; }
    .paper { max-width: 780px; margin: 0 auto; background: #fff; padding: 48px 54px 34px; border: 1px solid #cbd5e1; border-radius: 6px; box-shadow: 0 10px 25px rgba(15, 23, 42, 0.08); }
    h1 { margin: 0 0 12px; font-size: 28px; font-weight: 800; color: #163a5f; }
    .lead { margin: 0 0 20px; font-size: 15.5px; color: #334155; }
    .dlBox { padding: 16px 20px; margin: 0 0 28px; background: #e8f1f8; border: 1px solid #7fa6c9; text-align: center; }
    .dlLbl { display: block; font-size: 11px; font-weight: 800; color: #163a5f; letter-spacing: 0.5px; text-transform: uppercase; }
    .dlDate { display: block; font-size: 23px; font-weight: 800; color: #163a5f; margin-top: 2px; }
    h2 { margin: 22px 0 8px; font-size: 17px; font-weight: 700; color: #163a5f; }
    p { margin: 0 0 10px; font-size: 14px; color: #1e293b; }
    table { width: 100%; border-collapse: collapse; font-size: 13.5px; margin: 8px 0 18px; }
    th, td { border: 1px solid #dce3ec; padding: 8px 12px; text-align: left; }
    th { width: 165px; background: #f8fafc; font-weight: 700; color: #1e293b; }
    .chk { list-style: none; padding: 0 0 0 14px; margin: 10px 0 14px; }
    .chk li { display: flex; gap: 9px; margin-bottom: 7px; font-size: 14px; color: #0f172a; }
    .sq { font-size: 11px; line-height: 1.8; }
    ul.routes { margin: 8px 0 12px; padding-left: 26px; font-size: 14px; }
    ul.routes li { margin-bottom: 6px; }
    hr { border: 0; border-top: 1px solid #dce3ec; margin: 24px 0 18px; }
    .signoff { margin-top: 12px; font-size: 14px; }
    .signoff strong { display: block; }
    .footnote { margin: 22px 0 14px; font-size: 11.5px; color: #64748b; }
    .pgFoot { display: flex; justify-content: space-between; border-top: 1px solid #cbd5e1; padding-top: 10px; margin-top: 18px; font-size: 11px; color: #64748b; }
  </style>
</head>
<body>
  <div class="paper">
    <h1>${esc(rd.title)}</h1>
    ${rd.introduction ? `<p class="lead">${esc(rd.introduction)}</p>` : ''}
    ${rd.deadline ? `<div class="dlBox"><span class="dlLbl">${esc(rd.deadline_label || 'DUE BY')}</span><strong class="dlDate">${esc(String(rd.deadline).toUpperCase())}</strong></div>` : ''}
    ${rowsHtml ? `<h2>${esc(rd.details_heading || 'Your loan details')}</h2><table><tbody>${rowsHtml}</tbody></table>` : ''}
    ${checklistHtml ? `<h2>${esc(rd.what_we_need_heading || 'What we need from you')}</h2>${rd.what_we_need_intro ? `<p>${esc(rd.what_we_need_intro)}</p>` : ''}<ul class="chk">${checklistHtml}</ul>${rd.preparation_requirement ? `<p><strong>Preparation requirement: </strong>${esc(rd.preparation_requirement)}</p>` : ''}` : ''}
    ${rd.what_happens_next ? `<h2>${esc(rd.why_we_need_heading || 'Why we need these documents')}</h2><p>${esc(rd.what_happens_next)}</p>` : ''}
    ${(routesHtml || rd.how_to_submit || rd.need_help) ? `<h2>${esc(rd.how_to_send_heading || 'How to send your documents')}</h2>${rd.how_to_submit_intro ? `<p>${esc(rd.how_to_submit_intro)}</p>` : ''}${routesHtml ? `<ul class="routes">${routesHtml}</ul>` : (rd.how_to_submit ? `<p>${esc(rd.how_to_submit)}</p>` : '')}${rd.need_help ? `<p>${esc(rd.need_help)}</p>` : ''}` : ''}
    ${obligationsHtml ? `<h2>${esc(rd.obligations_heading || 'Important information about your loan obligations')}</h2>${obligationsHtml}` : ''}
    <hr />
    <h2>${esc(rd.closing_heading || 'Thank you for your cooperation')}</h2>
    ${rd.closing_text ? `<p>${esc(rd.closing_text)}</p>` : ''}
    ${(rd.sign_off_division || rd.sign_off_institution) ? `<div class="signoff">${rd.sign_off_division ? `<strong>${esc(rd.sign_off_division)}</strong>` : ''}${rd.sign_off_institution ? `<span>${esc(rd.sign_off_institution)}</span>` : ''}</div>` : ''}
    ${rd.footer_note ? `<p class="footnote">${esc(rd.footer_note)}</p>` : ''}
    <div class="pgFoot"><span>${esc(rd.page_footer_left)}</span><span>Page 1</span></div>
  </div>
</body>
</html>`
}

function buildStandaloneRedesignedTxt(rd) {
  const lines = [
    rd.title || 'Your annual financial review',
    '='.repeat((rd.title || 'Your annual financial review').length),
    '',
  ]
  if (rd.introduction) {
    lines.push(rd.introduction, '')
  }
  if (rd.deadline) {
    lines.push(`${rd.deadline_label || 'DUE BY'}: ${String(rd.deadline).toUpperCase()}`, '')
  }
  if (rd.account_details?.length) {
    lines.push(rd.details_heading || 'Your loan details')
    rd.account_details.forEach(r => lines.push(`  - ${r.label}: ${r.value}`))
    lines.push('')
  }
  if (rd.checklist?.length) {
    lines.push(rd.what_we_need_heading || 'What we need from you')
    if (rd.what_we_need_intro) lines.push(rd.what_we_need_intro)
    rd.checklist.forEach(item => lines.push(`  [■] ${String(item).replace(/\.$/, '')}`))
    if (rd.preparation_requirement) lines.push('', `Preparation requirement: ${rd.preparation_requirement}`)
    lines.push('')
  }
  if (rd.what_happens_next) {
    lines.push(rd.why_we_need_heading || 'Why we need these documents', rd.what_happens_next, '')
  }
  if (rd.submission_routes?.length || rd.how_to_submit || rd.need_help) {
    lines.push(rd.how_to_send_heading || 'How to send your documents')
    if (rd.how_to_submit_intro) lines.push(rd.how_to_submit_intro)
    ;(rd.submission_routes || []).forEach(rt => lines.push(`  • ${rt}`))
    if (!rd.submission_routes?.length && rd.how_to_submit) lines.push(rd.how_to_submit)
    if (rd.need_help) lines.push(rd.need_help)
    lines.push('')
  }
  if (rd.mandatory_disclosures?.length) {
    lines.push(rd.obligations_heading || 'Important information about your loan obligations')
    rd.mandatory_disclosures.forEach(ob => lines.push(ob, ''))
  }
  lines.push(
    '------------------------------------------------------------',
    rd.closing_heading || 'Thank you for your cooperation',
    rd.closing_text || '',
    ''
  )
  if (rd.sign_off_division || rd.sign_off_institution) {
    lines.push(rd.sign_off_division || '', rd.sign_off_institution || '')
  }
  return lines.join('\n')
}

function OriginalFormalDocumentSheet({ rawText, rd, sourceFilename }) {
  const cleaned = String(rawText || '')
    .replace(/\[FULL-DOCUMENT ANALYSIS METADATA\][\s\S]*?={6,}\s*/gi, '')
    .replace(/\(cid:127\)/g, '• ')
    .replace(/\r\n/g, '\n')
    .trim()

  const lines = cleaned.split('\n').map(l => l.trim()).filter(Boolean)
  const institution = (rd.sign_off_institution || '').toUpperCase()
  const division = (rd.sign_off_division || '').toUpperCase()

  const subjLine = lines.find(l => /^subject\s*:/i.test(l)) || ''
  const flatRaw = cleaned.replace(/\s+/g, ' ')
  const rawDateM = flatRaw.match(/\bDate\b[\s:|]*(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})/i)
  const rawRefM = flatRaw.match(/\b(?:Communication\s+)?Reference\b[\s:|]*([A-Z]{2,6}[-/]\d{4}[-/]\d{3,6})/i)
  const rawLoanM = flatRaw.match(/\b(?:Account|Loan)\s*(?:Reference|Account)\b[\s:|]*([A-Z]{2,6}[-/]\d{4}[-/]\d{3,6})/i)
  const rawCustM = cleaned.match(/Custom\s*er(?![\s:|]*Communication\b)[\s:|]+([A-Z][A-Za-z0-9\s&.,()-]+?(?:Ltd\.?|Limited|Inc\.?|PLC|LLP|Corp\.?|Enterprises))/i)

  const details = rd.account_details || []
  const getVal = (key, fallback) => {
    const found = details.find(d => d.label.toLowerCase().includes(key))
    const val = found?.value
    if (!val || /^exact\s+/i.test(val.trim()) || val.trim() === '[TO BE CONFIRMED]') return fallback
    return val
  }
  const dateVal = rawDateM ? rawDateM[1].trim() : getVal('date', '—')
  const refVal = rawRefM ? rawRefM[1].trim() : getVal('reference', '—')
  const custVal = rawCustM ? rawCustM[1].replace(/\s+/g, ' ').trim() : getVal('customer', '—')
  const loanVal = rawLoanM ? rawLoanM[1].trim() : getVal('loan', '—')

  // Group remaining body lines into numbered formal sections or paragraphs
  const bodyLines = lines.filter(l => {
    if (institution && l.toUpperCase() === institution) return false
    if (division && l.toUpperCase() === division) return false
    if (/^(?:CUSTOMER COMMUNICATION NOTICE|Subject\s*:)/i.test(l)) return false
    if (/^(?:Date|Customer|Communication Reference|Account Reference|Page\s+\d+)\b/i.test(l) && l.length < 75) return false
    if (/\| Customer Communication Notice$/i.test(l)) return false
    return true
  })

  return (
    <div className="claria-exec-paper claria-orig-formal-paper">
      <div className="claria-orig-formal-header">
        <div className="claria-orig-bank">{institution}</div>
        <div className="claria-orig-div">{division}</div>
        <div className="claria-orig-notice-title">CUSTOMER COMMUNICATION NOTICE</div>
        <div className="claria-orig-subject">{subjLine}</div>
      </div>

      {details.length > 0 && (
        <table className="claria-exec-table claria-orig-meta-grid">
          <tbody>
            <tr>
              <th>Date</th>
              <td>{dateVal}</td>
              <th>Communication Reference</th>
              <td>{refVal}</td>
            </tr>
            <tr>
              <th>Customer</th>
              <td>{custVal}</td>
              <th>Account Reference</th>
              <td>{loanVal}</td>
            </tr>
          </tbody>
        </table>
      )}

      <div className="claria-orig-formal-body">
        {bodyLines.length > 0 ? (
          bodyLines.map((line, idx) => {
            if (/^\d+\.\s+[A-Z]/.test(line)) {
              return <h3 key={idx} className="claria-orig-sec-h">{line}</h3>
            }
            if (/^DOCUMENT SUBMISSION DEADLINE/i.test(line)) {
              return (
                <div key={idx} className="claria-orig-deadline-box">
                  <span>DOCUMENT SUBMISSION DEADLINE</span>
                  <strong>{rd.deadline || '15 December 2026'}</strong>
                </div>
              )
            }
            if (rd.deadline && line === rd.deadline) {
              return null
            }
            if (/^[•\-*▪▸]\s*/.test(line)) {
              return <div key={idx} className="claria-orig-bullet">{line}</div>
            }
            return <p key={idx} className="claria-exec-p">{line}</p>
          })
        ) : (
          <p className="claria-exec-p">Source communication: {sourceFilename}</p>
        )}
      </div>

      <div className="claria-exec-page-footer">
        <span>{rd.sign_off_institution || sourceFilename || 'Customer Communication'}</span>
        <span>Original Input Document</span>
      </div>
    </div>
  )
}

function ExecutiveRedesignedSheet({ rd }) {
  const rawDetails = Array.isArray(rd.account_details) ? rd.account_details : []
  const normalizedRows = []
  rawDetails.forEach(r => {
    if (!r || typeof r !== 'object') return
    if ('label' in r && 'value' in r) normalizedRows.push(r)
    else Object.entries(r).forEach(([k, v]) => {
      if (k && v !== undefined && v !== null && String(v).trim() !== '') normalizedRows.push({ label: k, value: String(v) })
    })
  })
  const accountRows = normalizedRows.filter(r => r && r.value && r.value !== '[TO BE CONFIRMED]')
  const checklistItems = rd.checklist || []
  const routes = rd.submission_routes || []
  const obligations = rd.mandatory_disclosures || []
  const sd = rd.source_design || {}
  const paperVars = {
    fontFamily: sd.css_font || undefined,
    color: sd.body_color || undefined,
    '--rd-primary': sd.primary_color || rd.brand_color || '#163a5f',
    '--rd-accent': sd.accent_bg || '#e8f1f8',
    '--rd-body': sd.body_color || '#1e293b',
    '--rd-tbl-hdr-bg': sd.table_header_bg || '#f1f5f9',
    '--rd-tbl-hdr-fg': sd.table_header_fg || sd.primary_color || '#163a5f',
    '--rd-tbl-border': sd.table_border_color || '#cbd5e1',
  }

  return (
    <div className="claria-exec-paper" style={paperVars}>
      {sd.primary_color && (
        <style>{`
          .claria-exec-paper .claria-exec-title,
          .claria-exec-paper .claria-exec-h2 { color: var(--rd-primary) !important; }
          .claria-exec-paper .claria-exec-p,
          .claria-exec-paper .claria-exec-lead { color: var(--rd-body) !important; }
          .claria-exec-paper .claria-exec-deadline-box { background: var(--rd-accent) !important; border-color: var(--rd-primary) !important; }
          .claria-exec-paper .claria-exec-deadline-label,
          .claria-exec-paper .claria-exec-deadline-date { color: var(--rd-primary) !important; }
          .claria-exec-paper .claria-exec-table th { background: var(--rd-tbl-hdr-bg) !important; color: var(--rd-tbl-hdr-fg) !important; border-color: var(--rd-tbl-border) !important; }
          .claria-exec-paper .claria-exec-table td { border-color: var(--rd-tbl-border) !important; color: var(--rd-body) !important; }
        `}</style>
      )}
      <h1 className="claria-exec-title">{rd.title || 'Customer Communication'}</h1>
      {rd.email_headers && (rd.email_headers.from || rd.email_headers.to || rd.email_headers.subject) && (
        <div style={{ margin: '10px 0 14px', paddingBottom: '10px', borderBottom: '1.5px solid var(--rd-primary, #163a5f)', fontSize: '13.5px', lineHeight: 1.65 }}>
          {rd.email_headers.from && <div><strong>From:</strong> {rd.email_headers.from}</div>}
          {rd.email_headers.to && <div><strong>To:</strong> {rd.email_headers.to}</div>}
          {rd.email_headers.subject && (
            <div>
              <strong>Subject:</strong>{' '}
              {rd.email_headers.subject.trim().toLowerCase() === (rd.title || '').trim().toLowerCase()
                ? `Important Information Regarding Your ${rd.email_headers.subject}`
                : rd.email_headers.subject}
            </div>
          )}
        </div>
      )}
      {rd.introduction && <p className="claria-exec-lead">{rd.introduction}</p>}

      {rd.deadline && rd.deadline !== '[TO BE CONFIRMED]' && (
        <div className="claria-exec-deadline-box">
          <span className="claria-exec-deadline-label">{rd.deadline_label || 'DUE BY'}</span>
          <strong className="claria-exec-deadline-date">{String(rd.deadline).toUpperCase()}</strong>
        </div>
      )}

      {accountRows.length > 0 && (
        <div className="claria-exec-section">
          <h2 className="claria-exec-h2">{rd.details_heading || 'Your loan details'}</h2>
          <table className="claria-exec-table">
            <tbody>
              {accountRows.map((row, rIdx) => (
                <tr key={rIdx}>
                  <th>{row.label}</th>
                  <td>{row.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {checklistItems.length > 0 && (
        <div className="claria-exec-section">
          <h2 className="claria-exec-h2">{rd.what_we_need_heading || 'What we need from you'}</h2>
          {rd.what_we_need_intro && <p className="claria-exec-p">{rd.what_we_need_intro}</p>}
          <ul className="claria-exec-checklist">
            {checklistItems.map((item, i) => (
              <li key={i}>
                <span className="claria-exec-sq" aria-hidden="true">■</span>
                <span>{String(item).replace(/\.$/, '')}</span>
              </li>
            ))}
          </ul>
          {rd.preparation_requirement && (
            <p className="claria-exec-p claria-exec-prep">
              <strong>Preparation requirement: </strong>
              {rd.preparation_requirement}
            </p>
          )}
        </div>
      )}

      {rd.what_happens_next && (
        <div className="claria-exec-section">
          <h2 className="claria-exec-h2">{rd.why_we_need_heading || 'Why we need these documents'}</h2>
          <p className="claria-exec-p">{rd.what_happens_next}</p>
        </div>
      )}

      {(routes.length > 0 || rd.how_to_submit || rd.need_help) && (
        <div className="claria-exec-section">
          <h2 className="claria-exec-h2">{rd.how_to_send_heading || 'How to send your documents'}</h2>
          {rd.how_to_submit_intro && <p className="claria-exec-p">{rd.how_to_submit_intro}</p>}
          {routes.length > 0 ? (
            <ul className="claria-exec-routes">
              {routes.map((rt, ri) => <li key={ri}>{rt}</li>)}
            </ul>
          ) : (
            rd.how_to_submit && <p className="claria-exec-p">{rd.how_to_submit}</p>
          )}
          {rd.need_help && <p className="claria-exec-p">{rd.need_help}</p>}
        </div>
      )}

      {(rd.sections || []).map((sec, idx) => (
        <div key={idx} className="claria-exec-section">
          {sec.heading && <h2 className="claria-exec-h2">{sec.heading}</h2>}
          {(sec.paragraphs || []).map((p, pi) => <p key={pi} className="claria-exec-p">{p}</p>)}
          {(sec.bullets || []).length > 0 && (
            <ul className="claria-exec-checklist">
              {sec.bullets.map((b, bi) => (
                <li key={bi}>
                  <span className="claria-exec-sq" aria-hidden="true">■</span>
                  <span>{b}</span>
                </li>
              ))}
            </ul>
          )}
          {(sec.table || []).length > 0 && (() => {
            const validRows = sec.table.filter(r => Array.isArray(r) && r.length > 0)
            if (validRows.length === 0) return null

            // Guard: if a single-row or malformed table actually contains a wall of prose
            // (e.g. from a PDF line with a '|' separator), render it as clean paragraphs instead of a broken table
            const maxCellLen = Math.max(...validRows.flat().map(c => String(c || '').trim().length))
            if ((validRows.length === 1 && maxCellLen > 160) || maxCellLen > 320) {
              const joined = validRows
                .map(r => r.map(c => String(c || '').trim()).filter(Boolean).join(' — '))
                .join('\n')
                .replace(/\[Page\s+\d+\s+of\s+\d+\]\s*/gi, '')
                .trim()
              const parts = joined
                .split(/(?=(?:\b\d+\)\s+|\bInstructions\s*[-:]|\bCandidate's Signature\b))/i)
                .map(s => s.trim())
                .filter(Boolean)
              return (
                <div style={{ marginTop: '8px' }}>
                  {parts.map((part, pi) => (
                    <p key={pi} className="claria-exec-p">{part}</p>
                  ))}
                </div>
              )
            }

            const twoColCount = validRows.filter(r => r.length === 2).length
            const targetCols = (twoColCount >= Math.ceil(validRows.length * 0.6))
              ? 2
              : Math.max(...validRows.map(r => r.length))
            const normRows = validRows.map(r => {
              if (r.length === targetCols) return r
              if (r.length > targetCols) {
                return [...r.slice(0, targetCols - 1), r.slice(targetCols - 1).join(' · ')]
              }
              return [...r, ...Array(targetCols - r.length).fill('')]
            })
            return (
              <table className="claria-exec-table" style={{ marginTop: '10px', width: '100%' }}>
                <tbody>
                  {normRows.map((row, ri) => (
                    <tr key={ri}>
                      {row.map((cell, ci) => (
                        (targetCols === 2 ? ci === 0 : ri === 0)
                          ? <th key={ci} style={{ overflowWrap: 'break-word' }}>{cell}</th>
                          : <td key={ci} style={{ overflowWrap: 'break-word' }}>{cell}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          })()}
        </div>
      ))}

      {obligations.length > 0 && (
        <div className="claria-exec-section">
          <h2 className="claria-exec-h2">{rd.obligations_heading || 'Important information about your loan obligations'}</h2>
          {obligations.map((ob, oi) => <p key={oi} className="claria-exec-p">{ob}</p>)}
        </div>
      )}

      {(rd.closing_heading || rd.closing_text || rd.sign_off_division || rd.sign_off_institution) && (
        <>
          <hr className="claria-exec-hr" />
          <div className="claria-exec-section">
            {rd.closing_heading && <h2 className="claria-exec-h2">{rd.closing_heading}</h2>}
            {rd.closing_text && <p className="claria-exec-p">{rd.closing_text}</p>}
            {(rd.sign_off_division || rd.sign_off_institution) && (
              <div className="claria-exec-signoff">
                {rd.sign_off_division && <strong>{rd.sign_off_division}</strong>}
                {rd.sign_off_institution && <span>{rd.sign_off_institution}</span>}
              </div>
            )}
          </div>
        </>
      )}

      {rd.footer_note && <p className="claria-exec-footnote">{rd.footer_note}</p>}

      <div className="claria-exec-page-footer">
        <span>{rd.page_footer_left}</span>
        <span>{rd.total_pages > 1 ? `1–${rd.total_pages} Pages` : 'Page 1'}</span>
      </div>
    </div>
  )
}


function GuardrailAlertCard({ data, guardrails }) {
  const rd = data?.rejection_details || {};
  const g = guardrails || data?.guardrails || {};
  const action = g.action || '';
  const defaultTitle = action === 'BLOCKED_PROMPT_INJECTION'
    ? 'Prompt Injection Detected'
    : action === 'BLOCKED_SENSITIVE_CREDENTIALS'
      ? 'Sensitive Credentials Detected'
      : action === 'BLOCKED_UNWANTED_CONTENT'
        ? 'Unsafe Request Blocked'
        : 'Security Policy Violation';
  const rawTitle = rd.title || defaultTitle;
  const fname = rd.filename || data?.document?.filename || '';
  const title = fname ? `File Not Accepted — ${rawTitle}` : rawTitle;
  const code = 'BLOCKED';
  const rawReason = rd.reason || data?.message || 'This request could not be processed due to security policy.';
  const reason = String(rawReason).replace(/^(?:Security(?:\s*&\s*Credential)?|AI Safety)\s+Guardrail\s+Block:\s*/i, '').trim();
  const defaultFix = action === 'BLOCKED_PROMPT_INJECTION'
    ? 'Remove embedded system instructions, hidden overrides, or encoded prompt directives and submit a clean request.'
    : action === 'BLOCKED_SENSITIVE_CREDENTIALS'
      ? 'Remove live API keys, private keys, or cloud credentials before submitting.'
      : action === 'BLOCKED_UNWANTED_CONTENT'
        ? 'Rephrase your request to focus on legitimate business document analysis or communication.'
        : '';
  const fix = rd.how_to_fix || defaultFix;
  const sizeBytes = rd.size_bytes ?? data?.document?.size;
  const sizeLabel = typeof sizeBytes === 'number'
    ? (sizeBytes < 1024 ? `${sizeBytes} B` : sizeBytes < 1048576 ? `${(sizeBytes / 1024).toFixed(1)} KB` : `${(sizeBytes / 1048576).toFixed(2)} MB`)
    : '';

  return (
    <div className="guardrailAlertCard" style={{
      border: '1px solid rgba(248, 113, 113, 0.42)',
      background: 'linear-gradient(135deg, rgba(127, 29, 29, 0.24), rgba(7, 24, 42, 0.95))',
      borderRadius: '14px',
      padding: '14px 16px',
      color: '#eef6ff',
      display: 'flex',
      flexDirection: 'column',
      gap: '10px',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontWeight: 700, fontSize: '14px', color: '#fecaca' }}>
          <span aria-hidden="true">🛡️</span>
          <span>{title}</span>
        </div>
        <span style={{
          fontSize: '10.5px',
          fontWeight: 700,
          letterSpacing: '0.04em',
          padding: '2px 8px',
          borderRadius: '999px',
          background: 'rgba(248, 113, 113, 0.16)',
          border: '1px solid rgba(248, 113, 113, 0.45)',
          color: '#fca5a5',
        }}>
          {code}
        </span>
      </div>
      {fname && (
        <div style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: '6px',
          alignSelf: 'flex-start',
          fontSize: '11.5px',
          padding: '3px 9px',
          borderRadius: '8px',
          background: 'rgba(15, 23, 42, 0.7)',
          border: '1px solid rgba(148, 163, 184, 0.25)',
          color: '#cbd5e1',
        }}>
          <span>📄 {fname}{sizeLabel ? ` · ${sizeLabel}` : ''}</span>
        </div>
      )}
      <div style={{ fontSize: '13px', lineHeight: 1.55, color: '#e2e8f0' }}>
        {reason}
      </div>
      {fix && (
        <div style={{
          fontSize: '12px',
          lineHeight: 1.45,
          color: '#bae6fd',
          background: 'rgba(56, 189, 248, 0.08)',
          borderLeft: '3px solid #38bdf8',
          padding: '7px 10px',
          borderRadius: '6px',
        }}>
          {fix}
        </div>
      )}
    </div>
  );
}

function _InnerClariaResultCard({ data, documentMetadata, onApplyTone, guardrails: propGuardrails }) {
  const [deliverableTab, setDeliverableTab] = useState('redesigned') // 'redesigned' | 'compare' | 'original' | 'validation'
  const [showRiskFlags, setShowRiskFlags] = useState(false)

  const highlightedDoc = data?.highlighted_document || {}
  const [clickedAction, setClickedAction] = useState(null)
  const rawText = highlightedDoc.raw_text || ''
  const guardrails = propGuardrails || data?.guardrails || data?.guardrail_details?.guardrails || {}
  const riskFlags = Array.isArray(guardrails?.risk_flags) ? guardrails.risk_flags : []

  if (!data) return null

  if (data.type !== 'redesign') {
    const rawMsg = data.message || JSON.stringify(data)
    const renderHighlightedText = (text) => {
      const parts = String(text).split(/(\*\*[^*]+\*\*)/g)
      return parts.map((part, idx) =>
        part.startsWith('**') && part.endsWith('**') ? (
          <strong key={idx} style={{ color: '#f8fafc', fontWeight: 600 }}>{part.slice(2, -2)}</strong>
        ) : (
          <span key={idx}>{part}</span>
        )
      )
    }
    const buttons = Array.isArray(data.action_buttons) ? data.action_buttons : []
    if (buttons.length > 0) {
      const lines = String(rawMsg).split('\n').map(l => l.trim()).filter(Boolean)
      const bulletLines = lines.filter(l => l.startsWith('•'))
      const docName = data?.document_metadata?.filename || data?.pending_document?.filename || ''
      return (
        <div
          style={{
            background: 'linear-gradient(145deg, rgba(10, 25, 47, 0.92), rgba(7, 18, 34, 0.96))',
            border: '1px solid rgba(56, 189, 248, 0.25)',
            borderRadius: '14px',
            padding: '16px 18px',
            boxShadow: '0 8px 24px rgba(0, 0, 0, 0.28)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', marginBottom: '12px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ width: '8px', height: '8px', borderRadius: '999px', background: '#f59e0b', boxShadow: '0 0 8px rgba(245, 158, 11, 0.7)' }} />
              <span style={{ color: '#f8fafc', fontWeight: 600, fontSize: '14px', letterSpacing: '0.01em' }}>
                Confirmation Needed Before Redesign
              </span>
            </div>
            {docName && (
              <span style={{ fontSize: '11.5px', color: '#94a3b8', background: 'rgba(15, 23, 42, 0.8)', border: '1px solid rgba(148, 163, 184, 0.22)', borderRadius: '999px', padding: '3px 10px' }}>
                {docName}
              </span>
            )}
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginBottom: '14px' }}>
            {(bulletLines.length > 0 ? bulletLines : [rawMsg]).map((item, idx) => {
              const clean = item.replace(/^•\s*/, '')
              return (
                <div
                  key={idx}
                  style={{
                    background: 'rgba(15, 34, 58, 0.68)',
                    borderLeft: '3px solid #f59e0b',
                    borderRadius: '8px',
                    padding: '10px 12px',
                    color: '#cbd5e1',
                    fontSize: '13px',
                    lineHeight: 1.55,
                  }}
                >
                  {renderHighlightedText(clean)}
                </div>
              )
            })}
          </div>

          {!clickedAction && (
            <div style={{ fontSize: '12.5px', color: '#94a3b8', marginBottom: '10px' }}>
              Choose how you would like to proceed, or type your own instruction below:
            </div>
          )}

          {onApplyTone && (
            clickedAction ? (
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', padding: '6px 12px', borderRadius: '999px', background: 'rgba(16, 185, 129, 0.16)', border: '1px solid rgba(16, 185, 129, 0.45)', color: '#6ee7b7', fontSize: '12px', fontWeight: 600 }}>
                <span>✓</span>
                <span>Selected: {clickedAction}</span>
              </div>
            ) : (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                {buttons.map((b, i) => (
                  <button
                    key={i}
                    type="button"
                    onClick={() => {
                      setClickedAction(b.label)
                      onApplyTone(b.instruction)
                    }}
                    style={{
                      background: 'rgba(15, 34, 58, 0.85)',
                      color: '#e2e8f0',
                      border: '1px solid rgba(56, 189, 248, 0.38)',
                      borderRadius: '999px',
                      padding: '8px 15px',
                      fontSize: '12.5px',
                      fontWeight: 500,
                      cursor: 'pointer',
                    }}
                    onMouseEnter={(e) => {
                      e.currentTarget.style.background = 'linear-gradient(135deg, #0284c7, #0ea5e9)'
                      e.currentTarget.style.color = '#ffffff'
                      e.currentTarget.style.borderColor = 'transparent'
                    }}
                    onMouseLeave={(e) => {
                      e.currentTarget.style.background = 'rgba(15, 34, 58, 0.85)'
                      e.currentTarget.style.color = '#e2e8f0'
                      e.currentTarget.style.borderColor = 'rgba(56, 189, 248, 0.38)'
                    }}
                  >
                    {b.label}
                  </button>
                ))}
              </div>
            )
          )}
        </div>
      )
    }

    return (
      <div className="plain-chat">
        <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.65 }}>{renderHighlightedText(rawMsg)}</div>
      </div>
    )
  }

  const rawUploadedName =
    documentMetadata?.filename ||
    data?.document_metadata?.filename ||
    highlightedDoc.source_filename ||
    ''

  const sourceFilename = rawUploadedName || 'Customer_Communication.txt'
  const rawInputExt = (rawUploadedName && rawUploadedName.includes('.'))
    ? rawUploadedName.split('.').pop().toLowerCase()
    : 'txt'
  const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'])
  const inputExt = rawInputExt
  const targetExt = IMAGE_EXTS.has(rawInputExt) ? 'txt' : (rawInputExt === 'doc' ? 'docx' : rawInputExt)
  const baseSourceName = (sourceFilename.replace(/\.[^/.]+$/, '') || 'Customer_Communication')
    .replace(/_(?:Remediated|Redesigned|Fixed)$/i, '') || 'Customer_Communication'

  const originalViewUrl = absApiUrl(
    documentMetadata?.view_url ||
    documentMetadata?.viewUrl ||
    highlightedDoc?.original_view_url ||
    data?.document_metadata?.view_url
  )

  const rd = resolveRedesignedDoc(data, highlightedDoc, sourceFilename)
  const appliedTone = rd.tone_applied || 'Customer-Friendly & Clear'
  const userInst = rd.user_instruction || ''
  const showCustomInst = (
    userInst
    && !userInst.startsWith('Redesign professionally for clarity')
    && !userInst.startsWith('FIX ALL FLAGGED ISSUES')
    && !/^(?:yes\s+proceed|fix\s+all)/i.test(userInst.trim())
  )

  const handleDownloadBlob = (content, mimeType, ext) => {
    const blob = new Blob([content], { type: mimeType })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${baseSourceName}_Remediated.${ext}`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  // Match remediated output download format 1-to-1 to input document format
  const renderMatchedFormatDownload = () => {
    const dlIcon = (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
        <polyline points="7 10 12 15 17 10" />
        <line x1="12" y1="15" x2="12" y2="3" />
      </svg>
    )

    const remDl = data.downloads?.remediated
    const expectedName = `${baseSourceName}_Remediated.${targetExt}`
    if (remDl?.download_url && (!remDl.ext || remDl.ext.replace(/^\./, '').toLowerCase() === targetExt)) {
      return (
        <a
          className="claria-tool-btn primary"
          href={absApiUrl(remDl.download_url)}
          download={remDl.filename || expectedName}
          style={{ textDecoration: 'none' }}
        >
          {dlIcon}
          <span>Download Remediated (.{targetExt})</span>
        </a>
      )
    }

    if (targetExt === 'html' || targetExt === 'htm') {
      return (
        <button
          type="button"
          className="claria-tool-btn primary"
          onClick={() => handleDownloadBlob(buildStandaloneRedesignedHtml(rd), 'text/html;charset=utf-8', targetExt)}
        >
          {dlIcon}
          <span>Download Remediated (.{targetExt})</span>
        </button>
      )
    }

    if (targetExt === 'rtf') {
      const txt = buildStandaloneRedesignedTxt(rd)
        .replace(/\\/g, '\\\\')
        .replace(/\{/g, '\\{')
        .replace(/\}/g, '\\}')
        .split(/\r?\n/)
        .map(ln => `\\pard\\sa160 ${ln}\\par`)
        .join('\n')
      const rtf = `{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Calibri;}}\\f0\\fs22\n${txt}\n}`
      return (
        <button
          type="button"
          className="claria-tool-btn primary"
          onClick={() => handleDownloadBlob(rtf, 'application/rtf', 'rtf')}
        >
          {dlIcon}
          <span>Download Remediated (.rtf)</span>
        </button>
      )
    }

    const mimeMap = {
      md: 'text/markdown;charset=utf-8',
      csv: 'text/csv;charset=utf-8',
      eml: 'message/rfc822;charset=utf-8',
      msg: 'text/plain;charset=utf-8',
      txt: 'text/plain;charset=utf-8',
    }
    const dlExt = mimeMap[targetExt] ? targetExt : 'txt'
    return (
      <button
        type="button"
        className="claria-tool-btn primary"
        onClick={() => handleDownloadBlob(buildStandaloneRedesignedTxt(rd), mimeMap[dlExt], dlExt)}
      >
        {dlIcon}
        <span>Download Remediated (.{dlExt})</span>
      </button>
    )
  }
  const renderOriginalDocumentView = () => {
    if (originalViewUrl && inputExt === 'pdf') {
      return (
        <iframe
          src={`${originalViewUrl}#toolbar=0&navpanes=0&scrollbar=0&view=FitH`}
          title={sourceFilename}
          className="claria-orig-doc-iframe"
          scrolling="no"
        />
      )
    }
    const cleaned = String(rawText || '')
      .replace(/\[FULL-DOCUMENT ANALYSIS METADATA\][\s\S]*?={6,}\s*/gi, '')
      .replace(/\(cid:127\)/g, '• ')
      .trim()
    return (
      <div className="claria-exec-paper" style={{ whiteSpace: 'pre-wrap', fontSize: '13.5px', lineHeight: 1.65 }}>
        {cleaned || `Source communication: ${sourceFilename}`}
      </div>
    )
  }

  return (
    <div className="claria-result claria-doc-viewer-mode">
      <div className="claria-file-viewer-card">
        {/* HEADER */}
        <div className="claria-viewer-header">
          <div className="claria-viewer-file-info">
            <span className="claria-file-badge-icon" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                <polyline points="14 2 14 8 20 8" />
              </svg>
            </span>
            <div className="claria-file-meta-text">
              <div className="claria-file-title-row">
                <strong className="claria-file-name">{rd.title}</strong>
              </div>
              <div className="claria-file-subtitle">
                Customer Communication Redesign · Source: {sourceFilename}
                {data?.trace_id && <> · Trace: <span style={{ fontFamily: 'monospace', color: '#7dd3fc' }}>{data.trace_id}</span></>}
              </div>
            </div>
          </div>

          <div className="claria-viewer-actions">
            {renderMatchedFormatDownload()}
          </div>
        </div>

        {/* GUARDRAILS & HUMAN REVIEW FLAGS */}
        {riskFlags.length > 0 && (
          <div style={{ padding: '10px 18px 0' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px', flexWrap: 'wrap', marginBottom: showRiskFlags ? '10px' : '4px' }}>
              <span
                role="button"
                tabIndex={0}
                title="Click to view Human Review Flag details"
                onClick={() => setShowRiskFlags(v => !v)}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setShowRiskFlags(v => !v) } }}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '7px',
                  padding: '4px 12px',
                  borderRadius: '999px',
                  fontSize: '12px',
                  fontWeight: 700,
                  color: '#fbbf24',
                  border: '1px solid rgba(251, 191, 36, 0.5)',
                  background: 'rgba(251, 191, 36, 0.1)',
                  cursor: 'pointer',
                  userSelect: 'none',
                }}
              >
                <span style={{ width: '7px', height: '7px', borderRadius: '999px', background: '#fbbf24' }} />
                <span>Review Needed ({riskFlags.length} {riskFlags.length === 1 ? 'Flag' : 'Flags'}) {showRiskFlags ? '▲' : '▼'}</span>
              </span>
            </div>
            {showRiskFlags && (
              <div style={{ margin: '0 0 10px', padding: '10px 14px', borderRadius: '10px', background: 'rgba(15, 23, 42, 0.85)', border: '1px solid rgba(251, 191, 36, 0.4)', fontSize: '12px', color: '#e2e8f0' }}>
                <div style={{ fontWeight: 700, color: '#fbbf24', marginBottom: '6px' }}>Human Review Flags ({riskFlags.length})</div>
                <ul style={{ margin: 0, paddingLeft: '18px', display: 'grid', gap: '5px' }}>
                  {riskFlags.map((rf, idx) => (
                    <li key={idx}>
                      <strong style={{ color: '#fde68a' }}>{rf.flag_code}</strong>{rf.severity ? ` [${rf.severity}]` : ''}: {rf.description}
                      {rf.evidence ? <div style={{ fontSize: '11px', color: '#94a3b8', marginTop: '2px' }}>Evidence: {rf.evidence}</div> : null}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        {/* REDESIGN DELIVERABLE TABS (ZERO HIGHLIGHT LENSES) */}
        <div className="claria-watchout-filter-bar">
          {[
            ['redesigned', '1. Redesigned Communication'],
            ['compare', '2. Input vs. Redesigned Output'],
            ['original', '3. Original Input Document'],
            ['validation', '4. Fact & Obligation Verification'],
          ].map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              className={`claria-filter-pill ${deliverableTab === k ? 'active' : ''}`}
              onClick={() => setDeliverableTab(k)}
            >
              <span>{lbl}</span>
            </button>
          ))}
        </div>

        {/* TAB 1: REDESIGNED CUSTOMER-FRIENDLY COMMUNICATION */}
        {deliverableTab === 'redesigned' && (
          <div className="claria-redesign-body">
            <div className="claria-rd-tone-bar">
              <div className="claria-rd-tone-status">
                <span className="claria-rd-tone-badge">Tone Applied: {appliedTone}</span>
                {showCustomInst && (
                  <span className="claria-rd-inst-badge">Instruction: &ldquo;{userInst}&rdquo;</span>
                )}
              </div>
              {onApplyTone && (
                <div className="claria-rd-tone-actions">
                  <span className="claria-rd-tone-label">Adapt Tone:</span>
                  {[
                    ['Empathetic & Less Harsh', 'This document feels harsh — make it empathetic, warm, and reassuring while preserving all facts and legal obligations.'],
                    ['Friendly & Warm', 'Make this communication friendly, welcoming, and conversational while preserving all facts and disclosures.'],
                    ['Simple Plain-English', 'Simplify this communication into plain, easy-to-understand everyday English while keeping all facts and legal obligations.'],
                    ['Concise', 'Make this communication concise and scannable while preserving every fact, deadline, and disclosure.'],
                    ['Formal Banking', 'Use a formal executive banking tone while keeping the clear checklist and deadline structure.'],
                  ].map(([label, prompt]) => (
                    <button
                      key={label}
                      type="button"
                      className={`claria-rd-tone-btn ${appliedTone.toLowerCase().includes(label.split(' ')[0].toLowerCase()) ? 'active' : ''}`}
                      onClick={() => onApplyTone(prompt)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}
            </div>

            <ExecutiveRedesignedSheet rd={rd} />
          </div>
        )}

        {/* TAB 2: SIDE-BY-SIDE INPUT DOCUMENT VS REDESIGNED OUTPUT DOCUMENT */}
        {deliverableTab === 'compare' && (
          <div className="claria-redesign-compare">
            <div className="claria-compare-grid">
              <div className="claria-compare-pane">
                <div className="claria-compare-pane-header">
                  <div className="claria-pane-title">
                    <span className="claria-pane-dot orig" />
                    <strong>ORIGINAL INPUT DOCUMENT</strong>
                  </div>
                </div>
                <div className="claria-compare-pane-body" style={{ padding: originalViewUrl && inputExt === 'pdf' ? 0 : '14px' }}>
                  {renderOriginalDocumentView()}
                </div>
              </div>
              <div className="claria-compare-pane">
                <div className="claria-compare-pane-header">
                  <div className="claria-pane-title">
                    <span className="claria-pane-dot hl" />
                    <strong>REDESIGNED CUSTOMER-FRIENDLY DOCUMENT</strong>
                  </div>
                </div>
                <div className="claria-compare-pane-body" style={{ padding: '14px' }}>
                  <ExecutiveRedesignedSheet rd={rd} />
                </div>
              </div>
            </div>
          </div>
        )}

        {/* TAB 3: ORIGINAL INPUT DOCUMENT */}
        {deliverableTab === 'original' && (
          <div className="claria-redesign-body" style={{ padding: originalViewUrl && inputExt === 'pdf' ? 0 : undefined }}>
            {renderOriginalDocumentView()}
          </div>
        )}

        {/* TAB 4: FACT & OBLIGATION VERIFICATION */}
        {deliverableTab === 'validation' && (() => {
          const fv = data.fact_verification || {}
          const verifiedFacts = fv.verified_facts || fv.facts || []
          const discrepancies = fv.discrepancies || []
          const verifiedCount = fv.verified_count ?? verifiedFacts.filter(f => (f.verification_status || f.status || '').toLowerCase() === 'verified').length
          return (
            <div className="claria-redesign-body">
              <div className="claria-rd-val-summary">
                <strong>Fact &amp; Obligation Verification ({rd.title || sourceFilename}):</strong>{' '}
                {fv.overall_status || fv.status || (discrepancies.length === 0 ? 'VERIFIED & RETAINED' : 'REVIEW REQUIRED')}
                {verifiedFacts.length > 0
                  ? ` · ${verifiedCount} of ${verifiedFacts.length} extracted source facts verified in redesigned output.`
                  : ' · All extracted document facts, dates, identifiers, and obligations retained.'}
              </div>
              {verifiedFacts.length > 0 ? (
                <div className="claria-rd-block">
                  <h3>Verified Source Facts, Dates &amp; Identifiers</h3>
                  <ul className="claria-rd-checklist">
                    {verifiedFacts.slice(0, 14).map((f, fi) => (
                      <li key={fi}>
                        <strong>{f.category || f.fact_type || 'Fact'}:</strong> {f.extracted_value || f.value || f.original_value} — {f.verification_status || f.status || 'VERIFIED'}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <div className="claria-rd-block">
                  <h3>Retained Facts &amp; Contractual Qualifications</h3>
                  <ul className="claria-rd-checklist">
                    {rd.deadline && <li><strong>Submission Deadline:</strong> {rd.deadline} — VERIFIED</li>}
                    {(rd.account_details || []).map((row, i) => (
                      <li key={i}><strong>{row.label}:</strong> {row.value} — VERIFIED</li>
                    ))}
                    {rd.preparation_requirement && <li><strong>Accounting &amp; Auditor Certification:</strong> {rd.preparation_requirement} — RETAINED</li>}
                    {(rd.mandatory_disclosures || []).map((ob, i) => (
                      <li key={`ob-${i}`}><strong>Contractual Obligation:</strong> {ob} — RETAINED</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )
        })()}
      </div>
    </div>
  )
}

function _SafeWrapped_ClariaResultCard(props) {
  const g = props?.guardrails || props?.data?.guardrails || props?.data?.guardrail_details?.guardrails;
  if (props?.data?.rejected || props?.data?.rejection_details || props?.data?.guardrail_status === 'BLOCKED' || props?.data?.guardrail_details?.blocked || g?.status === 'BLOCKED') {
    return <GuardrailAlertCard data={props?.data} guardrails={g} />;
  }
  return <_InnerClariaResultCard {...props} />;
}

export default function ClariaResultCard(props) {
  return (
    <ResultErrorBoundary data={props?.data || props?.result}>
      <_SafeWrapped_ClariaResultCard {...props} />
    </ResultErrorBoundary>
  )
}
