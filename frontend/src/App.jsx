import { ACCEPT_ATTR, guardSingleFile, guardFileList } from './utils/filePolicy.js'
import { useState, useEffect, useRef } from 'react'
import ClariaSidebar from './components/ClariaSidebar.jsx'
import ClariaResultCard from './components/ClariaResultCard.jsx'
import DocumentViewer from './components/DocumentViewer.jsx'
import { redesignCommunication, toViewerDoc } from './services/api.js'

const SESSIONS_KEY = 'claria_sessions'

function generateId() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2)
}

function shorten(text, max) {
  return text.length > max ? text.slice(0, max) + '\u2026' : text
}

const GENERIC_CHAT_INPUTS = new Set([
  'hi', 'hello', 'hey', 'hola', 'hii', 'hiii', 'heyy', 'yo', 'sup',
  'how are you', 'how are u', 'how r u', 'how r you', 'how are you doing',
  'how are u doing', 'hows it going', 'how is it going', 'whats up',
  'good morning', 'good afternoon', 'good evening', 'greetings',
  'hi there', 'hello there', 'hey there', 'ok', 'okay', 'thanks', 'thank you'
])

function isGenericGreeting(text) {
  if (!text) return true
  const cleaned = text.trim().toLowerCase().replace(/[^\w\s]/g, '').replace(/\s+/g, ' ')
  if (cleaned.length <= 2) return true
  if (GENERIC_CHAT_INPUTS.has(cleaned)) return true
  return /^(?:hi+|h[ea]y+|h[ea]llo+|hlo|hola|greetings?|yo+|sup|namaste)(?:\s+(?:there|claria|agent|bot|all|team|friend|buddy))?$/.test(cleaned) ||
         /^(?:(?:hi+|h[ea]y+|h[ea]llo+|hlo)\s+)?(?:how|hw)\s+(?:r|are|re)\s+(?:u|you|yu)(?:\s+doing)?$/.test(cleaned) ||
         /^(?:hru|whats?\s+up|hows?\s+it\s+going|hows?\s+u)$/.test(cleaned)
}


function _stripGreetingPrefix(raw, aiResponse) {
  const _isBlocked = Boolean(
    aiResponse && (
      aiResponse.rejected ||
      aiResponse.rejection_details ||
      aiResponse.guardrail_status === 'BLOCKED' ||
      aiResponse.guardrail_details?.blocked ||
      aiResponse.guardrails?.status === 'BLOCKED' ||
      aiResponse.guardrail_details?.guardrails?.status === 'BLOCKED'
    )
  )
  if (_isBlocked) {
    const g = aiResponse.guardrails || aiResponse.guardrail_details?.guardrails || {}
    const actionTitle = g.action === 'BLOCKED_PROMPT_INJECTION'
      ? 'Prompt Injection'
      : g.action === 'BLOCKED_SENSITIVE_CREDENTIALS'
        ? 'Sensitive Credentials'
        : g.action === 'BLOCKED_UNWANTED_CONTENT'
          ? 'Unsafe Request'
          : ''
    const rawAction = String(
      aiResponse.rejection_details?.title ||
      actionTitle ||
      g.triggered_rule ||
      aiResponse.guardrail_details?.reason ||
      g.action ||
      'Security Policy'
    )
      .replace(/^BLOCKED_/i, '')
      .replace(/\([^)]*\)/g, ' ')
      .replace(/\[[^\]]*\]/g, ' ')
      .replace(/[_-]+/g, ' ')
      .replace(/^(?:Security(?:\s*&\s*Credential)?|AI Safety)\s+Guardrail\s+Block:\s*/i, '')
      .replace(/[()\[\]:;,.!?/]+/g, ' ')
      .trim()
    const dangling = new Set(['a', 'an', 'the', 'of', 'for', 'with', 'and', 'or', 'in', 'on', 'to', 'by', 'at', 'from', 'as', 'is'])
    const words = rawAction.split(/\s+/).filter(Boolean).slice(0, 3)
    while (words.length > 1 && dangling.has(words[words.length - 1].toLowerCase())) words.pop()
    const cleanT = words.map(w => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()).join(' ') || 'Request'
    const out = /blocked/i.test(cleanT) ? cleanT : `${cleanT} Blocked`
    return out.split(/\s+/).slice(0, 4).join(' ')
  }
  const full = String(raw || '')
    .replace(/\s*[—–]+\s*$/g, '')
    .replace(/\s+(?:for|to|from)\s+(?:valued\s+customer|customer|client|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*$/i, '')
    .trim()
  if (!full) return ''
  if (full.length > 60000) return 'Payload Too Large'
  if (/(.)\1{9,}/.test(full) || (full.length > 45 && !/\s/.test(full))) return 'Invalid Input'

  const subjMatch = full.match(/(?:^|\n)\s*(?:subject|title|topic|re)\s*:\s*([^\n]{4,60})/i)
  if (subjMatch && subjMatch[1] && !/^(?:dear|hello|hi|hey)\b/i.test(subjMatch[1].trim())) {
    return subjMatch[1]
      .trim()
      .replace(/\s+(?:for|to|from)\s+(?:valued\s+customer|customer|client|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*$/i, '')
      .replace(/[,:;.!?-]+$/, '')
      .split(/\s+/)
      .slice(0, 4)
      .join(' ')
  }

  let cleaned = full.replace(/\s+/g, ' ')
  for (let i = 0; i < 4; i++) {
    const prev = cleaned
    cleaned = cleaned
      .replace(/^(?:dear|hello|hi|hey|good\s+(?:morning|afternoon|evening)|greetings|to\s+whom\s+it\s+may\s+concern)\b[^\n,.!?]*[,:.!?\n]*\s*/i, '')
      .replace(/^(?:(?:we|i)\s+hope\b[^.!?\n]*[.!?\n]*\s*)/i, '')
      .replace(/^(?:i\s+am\s+writing\s+to\s+[^.!?\n]*|please\s+find\s+(?:attached|below)\s+|thank\s+you\s+for\s+[^.!?\n]*[.!?\n]*\s*)/i, '')
      .replace(/^(?:can\s+you|please|kindly|could\s+you|would\s+you|i\s+want\s+to|i\s+need\s+to|help\s+me|make\s+this|make|rewrite|turn)\s+/i, '')
      .replace(/^(?:this|the|my|our|it|in|a|an)\s+/i, '')
      .trim()
    if (cleaned === prev) break
  }

  if (/^(?:dear|hello|hi|hey)\b/i.test(cleaned) || /hope\s+you(?:'re|\s+are)\s+doing\s+well/i.test(cleaned)) return ''

  const stop = new Set(['a', 'an', 'the', 'this', 'that', 'for', 'of', 'with', 'and', 'or', 'in', 'on', 'to', 'as', 'is', 'it', 'by', 'at', 'from'])
  const noParens = cleaned.replace(/\([^)]*\)/g, ' ').replace(/\[[^\]]*\]/g, ' ')
  const rawWords = noParens.replace(/[,:;.!?()\[\]]+/g, ' ').trim().split(/\s+/).filter(Boolean)
  const meaningful = rawWords.filter(w => !stop.has(w.toLowerCase()))
  const pick = (meaningful.length >= 2 ? meaningful : rawWords).slice(0, 4)
  while (pick.length > 1 && stop.has(pick[pick.length - 1].toLowerCase())) pick.pop()
  return pick.map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')
}

function _extractAiSemanticTitle(aiResponse) {
  if (!aiResponse || typeof aiResponse !== 'object') return ''
  if (
    aiResponse.rejected ||
    aiResponse.rejection_details ||
    aiResponse.guardrail_status === 'BLOCKED' ||
    aiResponse.guardrail_details?.blocked ||
    aiResponse.guardrails?.status === 'BLOCKED' ||
    aiResponse.guardrail_details?.guardrails?.status === 'BLOCKED'
  ) {
    return _stripGreetingPrefix('', aiResponse)
  }
  const titleFields = [
    aiResponse.redesigned_document?.title,
    aiResponse.basic?.title,
    aiResponse.omnichannel_payload?.campaign_name,
    Array.isArray(aiResponse.channels?.email?.subject_lines) ? aiResponse.channels.email.subject_lines[0] : aiResponse.channels?.email?.subject_lines,
    aiResponse.comparison_title,
    aiResponse.review_title,
    aiResponse.statement_title,
    aiResponse.migration_title,
    aiResponse.model_title,
    aiResponse.document_title,
    aiResponse.metadata?.title,
    aiResponse.dublin_core?.title,
    aiResponse.primary_category,
    aiResponse.primary_topic,
    Array.isArray(aiResponse.taxonomy) ? aiResponse.taxonomy[0]?.name : '',
    aiResponse.title,
  ]
  const prosePattern = /^(?:(?:the|this)\s+(?:document|file|text|notice|statement|message|content|draft|report)\s+(?:contains|has|shows|includes|lacks|is|presents|exhibits|reveals|requires)|there\s+are|several|multiple|overall|the\s+provided)/i
  for (const raw of titleFields) {
    if (typeof raw !== 'string' || !raw.trim()) continue
    const firstClause = raw.split(/[.!?\n—–]/)[0].trim()
    if (prosePattern.test(firstClause) || firstClause.split(/\s+/).length > 9) continue
    const clean = _stripGreetingPrefix(firstClause)
    if (clean && !prosePattern.test(clean) && clean.split(/\s+/).length >= 2) {
      return clean.split(/\s+/).slice(0, 4).join(' ')
    }
  }
  return ''
}


function formatSmartTitle(text, fileName) {
  text = _stripGreetingPrefix(text)

  // If user supplied text prompt, strip filler prefixes
  if (text && !isGenericGreeting(text)) {
    let clean = text.trim().replace(/\s+/g, ' ')
    clean = clean.replace(/^(?:can you|please|kindly|could you|would you|i want to|i need to|help me|can u|plz)\s+/i, '')
    clean = clean.replace(/^(?:rewrite|redesign|simplify|draft|review|check|improve|format|analyze)\s+(?:this|the|my|our)?\s*/i, '')
    clean = clean.replace(/^(?:document|communication|message|letter|notice|email|copy|text|draft)\s+(?:for|on|about|regarding)?\s*/i, '')
    clean = clean.replace(/^[?:!.,-\s]+/, '')
    if (clean.length > 2) {
      const capitalized = clean.charAt(0).toUpperCase() + clean.slice(1)
      return shorten(capitalized, 42)
    }
  }

  return 'New conversation'
}

function getClariaPreview(messages) {
  if (!messages || messages.length === 0) return 'Previous customer communication breakdown.'
  const aiMsg = messages.find(m => m.role === 'ai')
  if (aiMsg?.content?.what_this_is_about) {
    return shorten(aiMsg.content.what_this_is_about, 85)
  }
  const fileMsg = messages.find(m => m.file?.name)
  if (fileMsg?.file?.name) {
    return `Attached communication: ${fileMsg.file.name}`
  }
  const userMsg = messages.find(m => m.role === 'user' && m.content && !isGenericGreeting(m.content))
  if (userMsg?.content) {
    return shorten(userMsg.content, 85)
  }
  if (aiMsg?.content?.message) {
    return shorten(aiMsg.content.message, 85)
  }
  return 'Customer communication redesign & analysis.'
}

function titleFromResult(result) {
  const _aiTitle = _extractAiSemanticTitle(result)
  if (_aiTitle) return _aiTitle
  if (result && (result.rejected || result.rejection_details || result.guardrail_status === 'BLOCKED' || result.guardrail_details?.blocked || result.guardrails?.status === 'BLOCKED')) {
    return _stripGreetingPrefix('', result)
  }
  if (!result || result.type === 'chat') return null
  const docTitle = result.redesigned_document?.title
  if (docTitle && typeof docTitle === 'string' && !/^(?:dear|hello|hi|hey)\b/i.test(docTitle.trim())) {
    const cleanDoc = _stripGreetingPrefix(docTitle, result)
    if (cleanDoc && cleanDoc.split(/\s+/).length >= 2) return shorten(cleanDoc)
  }
  if (result.what_this_is_about) {
    const firstPart = result.what_this_is_about.split(/[.—]/)[0].trim()
    const clean = _stripGreetingPrefix(firstPart, result)
    if (clean && clean.split(/\s+/).length >= 2) {
      return shorten(clean)
    }
  }
  return null
}

function loadSessions() {
  try {
    const raw = localStorage.getItem(SESSIONS_KEY)
    const list = raw ? JSON.parse(raw) : []
    return list
      .filter(s => (s.messages || []).length > 0)
      .map(s => {
        let title = s.title || 'New conversation'
        // Filter out any corrupt HTML responses from earlier CloudFront 403 errors
        // and repair any legacy "notice.txt" short-prompt responses stored in localStorage
        let lastValidDocMsg = null
        const messages = (s.messages || [])
          .filter(m => {
            const str = typeof m.content === 'string' ? m.content : (typeof m.content?.message === 'string' ? m.content.message : '')
            return !str.includes('<!doctype') && !str.includes('<html')
          })
          .map(m => {
            if (m.role === 'ai' && m.content?.type === 'redesign') {
              const rawTxt = (m.content?.highlighted_document?.raw_text || '').trim()
              const srcName = m.content?.highlighted_document?.source_filename || ''
              const isShortPromptStub = (srcName === 'notice.txt' && rawTxt.split(/\s+/).length < 22 && !m.content?.redesigned_document)
              if (!isShortPromptStub && rawTxt.split(/\s+/).length >= 15) {
                lastValidDocMsg = m
              } else if (isShortPromptStub) {
                if (lastValidDocMsg?.content?.highlighted_document) {
                  return {
                    ...m,
                    document_metadata: lastValidDocMsg.document_metadata,
                    content: {
                      ...lastValidDocMsg.content,
                      what_this_is_about: m.content.what_this_is_about || lastValidDocMsg.content.what_this_is_about,
                      what_you_need_to_do: m.content.what_you_need_to_do || lastValidDocMsg.content.what_you_need_to_do,
                    },
                  }
                }
                return {
                  ...m,
                  content: {
                    type: 'chat',
                    message: [m.content?.what_this_is_about, m.content?.what_you_need_to_do?.summary].filter(Boolean).join('\n\n') || 'Ready to redesign your document.',
                  },
                }
              }
            }
            return m
          })

        // Upgrade unlocked sessions: prefer AI topic, or smart-stripped prompt/filename
        const _hasValidSavedTitle = s.title && !/^(?:new conversation|taxonomy consultation|untitled|dear\b|hello\b|hi\b|hey\b)/i.test(String(s.title).trim())
        if (!s.titleLocked && !_hasValidSavedTitle) {
          const lastRedesign = [...messages].reverse().find(m => m.role === 'ai' && m.content?.type === 'redesign')
          const rt = lastRedesign ? titleFromResult(lastRedesign.content) : null
          if (rt) {
            title = rt
          } else {
            const topicMsg = messages.find(m => m.role === 'user' && ((m.content && !isGenericGreeting(m.content)) || m.file?.name))
            if (topicMsg) {
              title = formatSmartTitle(topicMsg.content, topicMsg.file?.name)
            } else if (isGenericGreeting(title)) {
              title = 'New conversation'
            }
          }
        }

        return { ...s, title, messages }
      })
      .filter(s => (s.messages || []).length > 0)
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
  } catch {
    return []
  }
}

function saveSessions(sessions) {
  try {
    const valid = (sessions || []).filter(s => (s.messages || []).length > 0)
    localStorage.setItem(SESSIONS_KEY, JSON.stringify(valid))
  } catch {
    // ignore
  }
}

export default function App() {
  const [view, setView] = useState('home') // 'home' | 'chat'
  const [sessions, setSessions] = useState(loadSessions)
  const [currentSessionId, setCurrentSessionId] = useState(null)
  const [messages, setMessages] = useState([])
  const [inputText, setInputText] = useState('')
  const [homeInputText, setHomeInputText] = useState('')
  const [attachedFile, setAttachedFile] = useState(null)

  useEffect(() => {
    const extractFiles = (dt) => {
      if (!dt) return []
      if (dt.files && dt.files.length > 0) return Array.from(dt.files)
      if (dt.items) {
        return Array.from(dt.items).filter(it => it.kind === 'file').map(it => it.getAsFile()).filter(Boolean)
      }
      return []
    }
    const onDragOver = (e) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) e.preventDefault()
    }
    const onDrop = (e) => {
      const files = extractFiles(e.dataTransfer)
      if (files.length > 0) {
        e.preventDefault()
        const _ok = guardSingleFile(files[0]); if (_ok) setAttachedFile(_ok)
      }
    }
    const onPaste = (e) => {
      const files = extractFiles(e.clipboardData)
      if (files.length > 0) {
        e.preventDefault()
        const _ok = guardSingleFile(files[0]); if (_ok) setAttachedFile(_ok)
      }
    }
    window.addEventListener('dragover', onDragOver)
    window.addEventListener('drop', onDrop)
    window.addEventListener('paste', onPaste)
    return () => {
      window.removeEventListener('dragover', onDragOver)
      window.removeEventListener('drop', onDrop)
      window.removeEventListener('paste', onPaste)
    }
  }, [])
  const [isThinking, setIsThinking] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [editingTitle, setEditingTitle] = useState(false)
  const [titleDraft, setTitleDraft] = useState('')
  const [viewerDoc, setViewerDoc] = useState(null)
  const [copiedMsgId, setCopiedMsgId] = useState(null)
  const [editingMsgId, setEditingMsgId] = useState(null)
  const [editingText, setEditingText] = useState('')
  const [editingSize, setEditingSize] = useState(null)

  function handleCopyUserText(msgId, text) {
    const clean = String(text || '').trim()
    if (!clean) return
    navigator.clipboard?.writeText(clean).catch(() => {})
    setCopiedMsgId(msgId)
    setTimeout(() => setCopiedMsgId(prev => (prev === msgId ? null : prev)), 1500)
  }

  function handleStartEditUserText(msgId, text, e) {
    const clean = String(text || '').trim()
    if (!clean) return
    const grp = e?.currentTarget?.closest('.userMsgGroup')
    const textEl = grp?.querySelector('.bubble.user > div > div:last-child, .bubble.user > div:last-child')
    const tRect = textEl?.getBoundingClientRect()
    setEditingSize(tRect ? { innerWidth: tRect.width, height: tRect.height } : null)
    setEditingMsgId(msgId)
    setEditingText(clean)
  }

  function handleSaveEditUserText(msgIdx, newText) {
    const clean = String(newText || '').trim()
    if (!clean || isThinking) return
    const truncated = messages.slice(0, msgIdx)
    setEditingMsgId(null)
    setEditingText('')
    setEditingSize(null)
    setMessages(truncated)
    setSessions(prev => prev.map(s => {
      if (s.id !== currentSessionId) return s
      const nextTitle = (msgIdx === 0 && !s.titleLocked) ? formatSmartTitle(clean, null) : s.title
      return { ...s, title: nextTitle, messages: truncated }
    }))
    handleSend(clean, null, currentSessionId, truncated)
  }

  function openDocument(meta) {
    let target = meta || {}
    if (!target.view_url && !target.viewUrl && !target.url) {
      const aiWithDoc = messages.find(m => m.document_metadata?.view_url || m.content?.document_metadata?.view_url)
      const found = aiWithDoc?.document_metadata || aiWithDoc?.content?.document_metadata
      if (found) {
        target = { ...target, ...found }
      }
    }
    setViewerDoc(toViewerDoc(target))
  }
  useEffect(() => {
    setViewerDoc(null)
  }, [currentSessionId])

  const homeFileInputRef = useRef(null)
  const chatFileInputRef = useRef(null)
  const messagesContainerRef = useRef(null)
  const sessionsRef = useRef(sessions)
  const prevLastRoleRef = useRef(null)
  const sessionJustChangedRef = useRef(false)

  useEffect(() => {
    sessionsRef.current = sessions
    saveSessions(sessions)
  }, [sessions])

  // Scroll logic: On session load -> TOP; On new AI reply -> TOP of response; On user message/thinking -> bottom
  useEffect(() => {
    const el = messagesContainerRef.current
    if (!el) return

    if (sessionJustChangedRef.current) {
      sessionJustChangedRef.current = false
      const timer = setTimeout(() => {
        const aiBubbles = el.querySelectorAll('.bubble.ai')
        const lastAi = aiBubbles[aiBubbles.length - 1]
        if (lastAi) {
          const elRect = el.getBoundingClientRect()
          const bubbleRect = lastAi.getBoundingClientRect()
          const targetTop = el.scrollTop + (bubbleRect.top - elRect.top) - 18
          el.scrollTo({ top: Math.max(0, targetTop), behavior: 'smooth' })
        } else {
          el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
        }
      }, 50)
      prevLastRoleRef.current = messages[messages.length - 1]?.role
      return () => clearTimeout(timer)
    }

    const lastMsg = messages[messages.length - 1]
    const currentLastRole = lastMsg?.role
    const isNewAiReply = currentLastRole === 'ai' && (prevLastRoleRef.current === 'thinking' || lastMsg?.isNew)

    if (isNewAiReply) {
      const timer = setTimeout(() => {
        if (!el) return
        const aiBubbles = el.querySelectorAll('.bubble.ai')
        const lastAiBubble = aiBubbles[aiBubbles.length - 1]
        if (lastAiBubble) {
          const elRect = el.getBoundingClientRect()
          const bubbleRect = lastAiBubble.getBoundingClientRect()
          const targetTop = el.scrollTop + (bubbleRect.top - elRect.top) - 18
          el.scrollTo({ top: Math.max(0, targetTop), behavior: 'smooth' })
        }
      }, 50)
      prevLastRoleRef.current = currentLastRole
      return () => clearTimeout(timer)
    } else if (currentLastRole === 'user' || isThinking) {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    }

    prevLastRoleRef.current = currentLastRole
  }, [messages, isThinking])

  // Current session object
  const currentSession = sessions.find(s => s.id === currentSessionId)

  const goHome = () => {
    setCurrentSessionId(null)
    setMessages([])
    setAttachedFile(null)
    setView('home')
  }

  const openNewChat = (initialText = '', file = null) => {
    sessionJustChangedRef.current = true
    if (initialText || file) {
      const newId = generateId()
      const newSession = {
        id: newId,
        title: formatSmartTitle(initialText, file?.name),
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        date: 'TODAY',
        messages: []
      }
      setSessions(prev => [newSession, ...prev])
      setCurrentSessionId(newId)
      setMessages([])
      setView('chat')
      setDrawerOpen(false)
      setEditingTitle(false)
      handleSend(initialText, file, newId)
    } else {
      // Blank draft: NO empty session stored in history until user actually sends a message!
      setCurrentSessionId(null)
      setMessages([])
      setView('chat')
      setDrawerOpen(false)
      setEditingTitle(false)
    }
  }

  const selectSession = (sessionId) => {
    const s = sessions.find(item => item.id === sessionId)
    if (!s) return
    sessionJustChangedRef.current = true
    setCurrentSessionId(s.id)
    setMessages(s.messages || [])
    setView('chat')
    setDrawerOpen(false)
    setEditingTitle(false)
    setTimeout(() => {
      const el = messagesContainerRef.current
      if (el) {
        const aiBubbles = el.querySelectorAll('.bubble.ai')
        const lastAi = aiBubbles[aiBubbles.length - 1]
        if (lastAi) {
          const elRect = el.getBoundingClientRect()
          const bubbleRect = lastAi.getBoundingClientRect()
          const targetTop = el.scrollTop + (bubbleRect.top - elRect.top) - 18
          el.scrollTo({ top: Math.max(0, targetTop), behavior: 'smooth' })
        } else {
          el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
        }
      }
    }, 60)
  }

  const renameSession = (id, newTitle) => {
    setSessions(prev => prev.map(s => s.id === id ? { ...s, title: newTitle, titleLocked: true } : s))
  }

  const deleteSession = (id) => {
    const idx = sessionsRef.current.findIndex(s => s.id === id)
    const next = sessionsRef.current.filter(s => s.id !== id)
    sessionsRef.current = next
    saveSessions(next)
    setSessions(next)

    if (id === currentSessionId) {
      if (next.length > 0) {
        const nextSess = next[idx >= 0 && idx < next.length ? idx : next.length - 1]
        sessionJustChangedRef.current = true
        setCurrentSessionId(nextSess.id)
        setMessages(nextSess.messages || [])
        setView('chat')
        setDrawerOpen(false)
        setEditingTitle(false)
      } else {
        setCurrentSessionId(null)
        setMessages([])
        setView('chat')
        setDrawerOpen(false)
        setEditingTitle(false)
      }
    }
  }

  function commitTitle() {
    const v = titleDraft.trim()
    if (currentSessionId && v && v !== currentSession?.title) {
      renameSession(currentSessionId, v)
    }
    setEditingTitle(false)
  }

  const handleSend = async (textToSend, fileToSend, targetSessionId = currentSessionId, baseMessagesOverride = null) => {
    let content = (textToSend !== undefined ? textToSend : inputText).trim()
    let file = fileToSend !== undefined ? fileToSend : attachedFile

    if (/^(?:retry|try\s+again|resend|re-?run)[\s!.,?]*$/i.test(content) && !file && window.__lastAgentSubmit) {
      content = window.__lastAgentSubmit.text || content
      file = window.__lastAgentSubmit.file || null
    } else if (content || file) {
      window.__lastAgentSubmit = { text: content, file: file || null }
    }

    if (!content && !file) return

    const isFreshSession = !targetSessionId
    const activeId = targetSessionId || generateId()
    if (view === 'home' || isFreshSession) {
      setCurrentSessionId(activeId)
      setView('chat')
    }

    const initialSessionTitle = formatSmartTitle(content, file?.name)
    const newSession = {
      id: activeId,
      title: initialSessionTitle,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      date: 'TODAY',
      updatedAt: Date.now(),
      messages: []
    }

    setInputText('')
    setAttachedFile(null)

    const userMessage = {
      id: generateId(),
      role: 'user',
      content: content,
      file: file ? { name: file.name, size: file.size } : null,
      timestamp: new Date().toLocaleTimeString()
    }

    const baseMsgs = baseMessagesOverride !== null ? baseMessagesOverride : ((!isFreshSession && currentSession && currentSession.id === activeId) ? (currentSession.messages || []) : [])
    const nextMessages = [...baseMsgs, userMessage]
    setMessages(nextMessages)
    setIsThinking(true)

    setSessions(prev => {
      const existing = prev.find(s => s.id === activeId)
      const updated = existing
        ? { ...existing, updatedAt: Date.now(), messages: nextMessages }
        : { ...newSession, messages: nextMessages }
      return [updated, ...prev.filter(s => s.id !== activeId)]
    })

    const isRetryOrRefine = !file && /\b(retry|try again|re-?analyze|redo|more specific|be more specific|more detail|deeper)\b/i.test(content || '')
    const priorFileMsg = isRetryOrRefine
      ? [...nextMessages].reverse().find(m => m.role === 'user' && typeof File !== 'undefined' && m.file instanceof File)
      : null
    const effectiveFile = file || priorFileMsg?.file || null
    const lastDocMsg = !effectiveFile
      ? [...nextMessages].reverse().find(
          m => m.role === 'ai' && (m.content?.type === 'redesign' || m.content?.pending_document?.raw_text)
        )
      : null
    const activeDocumentId = lastDocMsg?.content?.document_id || ''
    const activeDocumentText =
      lastDocMsg?.content?.pending_document?.raw_text ||
      lastDocMsg?.content?.highlighted_document?.raw_text ||
      ''
    const activeDocumentFilename =
      lastDocMsg?.content?.pending_document?.filename ||
      lastDocMsg?.content?.highlighted_document?.source_filename ||
      lastDocMsg?.document_metadata?.filename ||
      lastDocMsg?.content?.document_metadata?.filename ||
      ''
    const activeDesignProfile =
      lastDocMsg?.content?.pending_document?.design_profile ||
      lastDocMsg?.content?.redesigned_document?.source_design ||
      lastDocMsg?.document_metadata?.design_profile ||
      lastDocMsg?.content?.document_metadata?.design_profile ||
      null
    const activeDocumentStoredName =
      lastDocMsg?.content?.pending_document?.stored_name ||
      lastDocMsg?.document_metadata?.stored_name ||
      lastDocMsg?.content?.document_metadata?.stored_name ||
      ''

    // Build memory history
    const historyPayload = nextMessages
      .filter(m => m.role === 'user' || m.role === 'ai')
      .slice(-6)
      .map(m => ({
        role: m.role,
        content: typeof m.content === 'string'
          ? m.content
          : JSON.stringify({
              type: m.content?.type,
              what_this_is_about: m.content?.what_this_is_about,
              what_you_need_to_do: m.content?.what_you_need_to_do,
              message: m.content?.message,
              highlights: (m.content?.highlighted_document?.watchout_items || m.content?.sentence_highlights || []).slice(0, 12).map(h => ({
                category: h.category,
                text: h.verbatim_text || h.verbatim_sentence,
                note: h.note || h.plain_meaning,
              })),
            }).slice(0, 2400)
      }))

    try {
      const [responseData] = await Promise.all([
        redesignCommunication({
          file: effectiveFile,
          text: content,
          conversationHistory: historyPayload,
          activeDocumentId,
          activeDocumentText,
          activeDocumentFilename,
          activeDesignProfile,
          activeDocumentStoredName,
        }),
        new Promise(res => setTimeout(res, 900))
      ])

      const docMeta = responseData.document_metadata
      const updatedUserMsg = docMeta && userMessage.file
        ? { ...userMessage, file: { ...userMessage.file, ...docMeta } }
        : userMessage

      const aiMessage = {
        id: generateId(),
        role: 'ai',
        content: responseData,
        document_metadata: docMeta,
        isNew: true,
        timestamp: new Date().toLocaleTimeString()
      }

      const finalMessages = [...nextMessages.slice(0, -1), updatedUserMsg, aiMessage]
      setMessages(finalMessages)

      // Auto title session and move to 1st in recent list
      setSessions(prev => {
        const target = prev.find(s => s.id === activeId)
        if (!target) return prev
        let updatedTitle = target.title
        if (!target.titleLocked) {
          const resultTitle = titleFromResult(responseData)
          if (resultTitle) {
            updatedTitle = resultTitle
          } else if (content && !isGenericGreeting(content)) {
            updatedTitle = formatSmartTitle(content)
          }
        }
        const updated = {
          ...target,
          title: updatedTitle,
          updatedAt: Date.now(),
          messages: finalMessages,
        }
        return [updated, ...prev.filter(s => s.id !== activeId)]
      })
    } catch (err) {
      const errorMessage = {
        id: generateId(),
        role: 'ai',
        content: {
          type: 'chat',
          message: `CLARIA encountered an error: ${err.message || 'Please check your connection.'}`
        },
        isNew: true,
        timestamp: new Date().toLocaleTimeString()
      }
      setMessages([...nextMessages, errorMessage])
    } finally {
      setIsThinking(false)
    }
  }

  return (
    <div className="app">
      <div className="aurora"></div>

      {/* ==================== HOME VIEW ==================== */}
      {view === 'home' && (
        <section id="home">
          <header>
            <div className="word" onClick={goHome} style={{ cursor: 'pointer' }}>CLARIA</div>
            <button className="enter" onClick={() => openNewChat()} type="button">
              ENTER WORKSPACE ↗
            </button>
          </header>

          <main className="home">
            <div className="eyebrow">CUSTOMER COMMUNICATIONS REDESIGN</div>
            <h1>
              Long message.<br />
              <span>Clear meaning.</span>
            </h1>
            <p className="sub">
              An enterprise AI space transforming complex, legal, and intimidating communications into crystal-clear clarity and immediate next actions.
            </p>

            <div className="promptGlow">
              <div className="prompt">
                <input
                  ref={homeFileInputRef}
                  className="fileInput"
                  type="file" accept={ACCEPT_ATTR}
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    const _ok = guardSingleFile(f); if (_ok) setAttachedFile(_ok)
                    e.target.value = ''
                  }}
                />
                <button
                  className="startAttach"
                  type="button"
                  aria-label="Add file"
                  title="Attach communication (PDF, DOCX, TXT)"
                  onClick={() => homeFileInputRef.current?.click()}
                >
                  <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="m21.4 11.6-8.9 8.9a6 6 0 0 1-8.5-8.5l9.3-9.3a4 4 0 0 1 5.7 5.7l-9.3 9.3a2 2 0 0 1-2.8-2.8l8.6-8.6" />
                  </svg>
                </button>

                <input
                  value={homeInputText}
                  onChange={(e) => setHomeInputText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      openNewChat(homeInputText, attachedFile)
                      setHomeInputText('')
                    }
                  }}
                  placeholder="Paste customer communication or attach a file..."
                  aria-label="Start redesign"
                />

                <button
                  className="send"
                  type="button"
                  aria-label="Send"
                  onClick={() => {
                    openNewChat(homeInputText, attachedFile)
                    setHomeInputText('')
                  }}
                >
                  <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M5 12h13" />
                    <path d="m13 7 5 5-5 5" />
                  </svg>
                </button>
              </div>
            </div>

            {attachedFile && (
              <div style={{ display: 'flex', justifyContent: 'center', width: '100%', marginTop: '12px' }}>
                <div className="filePill show">
                  <span>📎 Attached · {attachedFile.name}</span>
                  <button
                    type="button"
                    onClick={() => setAttachedFile(null)}
                    style={{ background: 'none', border: 0, color: '#f87171', cursor: 'pointer', fontWeight: 800, fontSize: '14px' }}
                  >
                    ✕
                  </button>
                </div>
              </div>
            )}

            <div className="recentGroup">
              <div className={`recentHead recentOnly${sessions.length === 0 ? ' recentEmpty' : ''}`}>
                <span>RECENT CONVERSATIONS</span>
              </div>

              <div className="cards">
                {sessions.length > 0 ? (
                  sessions.slice(0, 3).map((s) => (
                    <button key={s.id} className="card" onClick={() => selectSession(s.id)} type="button">
                      <small>{s.date} · {s.timestamp}</small>
                      <b>{s.title}</b>
                      <p>
                        {getClariaPreview(s.messages)}
                      </p>
                    </button>
                  ))
                ) : (
                  <div className="card emptyCard">
                    <small>NOTHING YET</small>
                    <b>No conversations yet</b>
                    <p>Type a message or attach a file above to begin.</p>
                  </div>
                )}
                {sessions.length > 3 && (
                  <button
                    type="button"
                    className="seeMoreOnly"
                    onClick={() => { setDrawerOpen(window.innerWidth <= 768); setView('chat'); }}
                  >
                    SEE MORE <span>+</span>
                  </button>
                )}
              </div>
            </div>
          </main>
        </section>
      )}

      {/* ==================== CHAT WORKSPACE ==================== */}
      {view === 'chat' && (
        <section className={`chatPage ${drawerOpen ? 'drawerOpen' : ''}`}>
          <div className={`layout${viewerDoc ? ' withViewer' : ''}`}>
            {/* Sidebar with Always-Visible Rename & Delete Buttons */}
            <ClariaSidebar
              sessions={sessions}
              currentSessionId={currentSessionId}
              onNew={() => openNewChat()}
              onLoad={(id) => selectSession(id)}
              onClose={() => setDrawerOpen(false)}
              isOpen={drawerOpen}
              onRename={renameSession}
              onDelete={deleteSession}
            />

            {/* Main Chat Area */}
            <main className="chat">
              <div className="chatHead">
                <div>
                  {editingTitle ? (
                    <input
                      autoComplete="off"
                      autoFocus
                      className="titleInput"
                      value={titleDraft}
                      maxLength={60}
                      onChange={e => setTitleDraft(e.target.value)}
                      onBlur={commitTitle}
                      onKeyDown={e => {
                        if (e.key === 'Enter') commitTitle()
                        if (e.key === 'Escape') setEditingTitle(false)
                      }}
                    />
                  ) : (
                    <b
                      className={currentSession ? 'titleEditable' : ''}
                      title={currentSession ? 'Click to rename' : ''}
                      onClick={() => {
                        if (!currentSession) return
                        setTitleDraft(currentSession.title)
                        setEditingTitle(true)
                      }}
                    >
                      {currentSession?.title || 'New conversation'}
                    </b>
                  )}
                  <small>ENTERPRISE INTELLIGENCE WORKSPACE</small>
                </div>
                <div className="mobileActions" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <button
                    className="mobileMenu"
                    type="button"
                    aria-label="Open recent conversations"
                    onClick={() => setDrawerOpen(o => !o)}
                  >
                    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M5 7h14M5 12h14M5 17h14" />
                    </svg>
                    <span>RECENT</span>
                  </button>
                  <button className="ghost" onClick={goHome} type="button">
                    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m3 10 9-7 9 7" />
                      <path d="M5 9v11h14V9" />
                      <path d="M9 20v-6h6v6" />
                    </svg>
                    <span style={{ marginLeft: '7px' }}>HOME</span>
                  </button>
                </div>
              </div>

              {/* Messages feed: Auto-scrolls to the TOP of the AI card! */}
              <div className="messages" aria-live="polite" ref={messagesContainerRef}>
                {messages.length === 0 && !isThinking && (
                  <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', textAlign: 'center', color: '#849bb4', maxWidth: '520px', margin: '0 auto', padding: '24px' }}>
                    <div style={{ display: 'inline-flex', padding: '13px', borderRadius: '14px', background: 'rgba(7, 140, 255, 0.1)', border: '1px solid rgba(7, 140, 255, 0.25)', color: '#38bdf8', marginBottom: '14px' }}>
                      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                        <polyline points="14 2 14 8 20 8" />
                        <line x1="16" y1="13" x2="8" y2="13" />
                        <line x1="16" y1="17" x2="8" y2="17" />
                      </svg>
                    </div>
                    <b style={{ display: 'block', color: '#fff', fontSize: '18px' }}>Start a new clarity redesign with CLARIA</b>
                    <p style={{ fontSize: '14.5px', lineHeight: '1.65', marginTop: '10px', marginBottom: 0 }}>
                      Attach a customer letter, overdue notice, or policy update — or paste text below — to rewrite it in an empathetic, plain-English layout while preserving every date, amount, and legal disclosure.
                    </p>
                  </div>
                )}

                {messages.map((m, idx) => {
                  const hasUserText = m.role === 'user' && m.content && String(m.content).trim() && !m.content.startsWith('[Uploaded Communication:') && !m.content.startsWith('[File:')
                  const isEditing = editingMsgId === m.id
                  if (m.role === 'user') {
                    return (
                      <div key={m.id} className="userMsgGroup">
                        <div className={`bubble user${m.file ? ' userBubbleWithFile' : ''}`}>
                          <div>
                            {m.file && (
                              <button
                                type="button"
                                className="userFileCard"
                                onClick={() => openDocument(m.file)}
                                title="Open document"
                              >
                                <div className="userFileHeader">
                                  <div className="userFileLeft">
                                    <span className="userFileIcon" aria-hidden="true">
                                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                                        <polyline points="14 2 14 8 20 8" />
                                      </svg>
                                    </span>
                                    <div className="userFileInfo">
                                      <span className="userFileName" title={m.file.name}>{m.file.name}</span>
                                      <span className="userFileMeta">
                                        {m.file.size ? `${(m.file.size / 1024).toFixed(1)} KB` : 'DOCUMENT'}
                                      </span>
                                    </div>
                                  </div>
                                  <span className="userFileViewBtn">Open</span>
                                </div>
                              </button>
                            )}
                            {isEditing ? (
                              <div
                                className="userInlineWrap"
                                style={{
                                  marginTop: m.file ? '8px' : '0',
                                  ...(editingSize ? { minWidth: `${editingSize.innerWidth}px`, minHeight: `${editingSize.height}px` } : {}),
                                }}
                              >
                                <div className="userInlineMirror" aria-hidden="true">{editingText + '\u200b'}</div>
                                <textarea
                                  className="userInlineTextarea"
                                  value={editingText}
                                  onFocus={e => {
                                    const len = e.currentTarget.value.length
                                    e.currentTarget.setSelectionRange(len, len)
                                  }}
                                  onChange={e => setEditingText(e.target.value)}
                                  onKeyDown={e => {
                                    if (e.key === 'Enter' && !e.shiftKey) {
                                      e.preventDefault()
                                      handleSaveEditUserText(idx, editingText)
                                    } else if (e.key === 'Escape') {
                                      setEditingMsgId(null)
                                      setEditingText('')
                                      setEditingSize(null)
                                    }
                                  }}
                                  autoFocus
                                />
                              </div>
                            ) : (
                              hasUserText && (
                                <div style={{ marginTop: m.file ? '8px' : '0' }}>{m.content}</div>
                              )
                            )}
                          </div>
                        </div>
                        {hasUserText && (
                          <div className="userMsgActions">
                            {isEditing ? (
                              <>
                                <button
                                  type="button"
                                  className="userInlineCancelBtn"
                                  onClick={() => {
                                    setEditingMsgId(null)
                                    setEditingText('')
                                    setEditingSize(null)
                                  }}
                                >
                                  Cancel
                                </button>
                                <button
                                  type="button"
                                  className="userInlineSaveBtn"
                                  disabled={!editingText.trim()}
                                  onClick={() => handleSaveEditUserText(idx, editingText)}
                                >
                                  Send
                                </button>
                              </>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  className={`userMsgActionBtn${copiedMsgId === m.id ? ' copied' : ''}`}
                                  onClick={() => handleCopyUserText(m.id, m.content)}
                                  title={copiedMsgId === m.id ? 'Copied' : 'Copy'}
                                  aria-label="Copy"
                                >
                                  {copiedMsgId === m.id ? (
                                    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                                      <polyline points="20 6 9 17 4 12" />
                                    </svg>
                                  ) : (
                                    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                                      <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                                      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                                    </svg>
                                  )}
                                </button>
                                <button
                                  type="button"
                                  className="userMsgActionBtn"
                                  onClick={e => handleStartEditUserText(m.id, m.content, e)}
                                  title="Edit"
                                  aria-label="Edit"
                                >
                                  <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                                    <path d="M12 20h9" />
                                    <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" />
                                  </svg>
                                </button>
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    )
                  }
                  return (
                    <div key={m.id} className="bubble ai">
                      <ClariaResultCard
                        data={m.content}
                        documentMetadata={m.document_metadata || m.content?.document_metadata}
                        onOpenDocument={openDocument}
                        onApplyTone={(instruction) => handleSend(instruction, null)}
                      />
                    </div>
                  )
                })}

                {isThinking && (
                  <div className="thinking">
                    <span className="thinkName">CLARIA</span>
                    <span className="bars">
                      <i></i><i></i><i></i><i></i>
                    </span>
                  </div>
                )}
              </div>

              {/* Composer */}
              <div className="composerArea">
                {attachedFile && (
                  <div style={{ display: 'flex', justifyContent: 'center', width: '100%', margin: '0 auto 10px' }}>
                    <div className="attachedRow composerAttached">
                      <span className="attachChip">
                        <span className="attachName">{attachedFile.name}</span>
                        <button
                          type="button"
                          className="attachRemove"
                          aria-label={`Remove ${attachedFile.name}`}
                          onClick={() => { setAttachedFile(null); if (chatFileInputRef.current) chatFileInputRef.current.value = '' }}
                        >
                          ×
                        </button>
                      </span>
                    </div>
                  </div>
                )}
                <div className="composer">
                  <form onSubmit={(e) => { e.preventDefault(); handleSend(); }}>
                    <input
                      ref={chatFileInputRef}
                      className="fileInput"
                      type="file" accept={ACCEPT_ATTR}
                      onChange={(e) => {
                        const f = e.target.files?.[0]
                        const _ok = guardSingleFile(f); if (_ok) setAttachedFile(_ok)
                        e.target.value = ''
                      }}
                    />
                    <button
                      className="plus"
                      type="button"
                      aria-label="Add file"
                      title="Attach file (PDF, Word, TXT)"
                      onClick={() => chatFileInputRef.current?.click()}
                    >
                      <svg className="icon" viewBox="0 0 24 24" width="18" height="18">
                        <path d="m21.4 11.6-8.9 8.9a6 6 0 0 1-8.5-8.5l9.3-9.3a4 4 0 0 1 5.7 5.7l-9.3 9.3a2 2 0 0 1-2.8-2.8l8.6-8.6" />
                      </svg>
                    </button>
                    <input
                      value={inputText}
                      onChange={(e) => setInputText(e.target.value)}
                      placeholder="Message CLARIA or attach customer communication..."
                      maxLength={1000}
                      autoComplete="off"
                      aria-label="Message"
                    />
                    <button className="chatSend" type="submit" aria-label="Send" disabled={isThinking}>
                      <svg className="icon" viewBox="0 0 24 24" width="18" height="18">
                        <path d="M5 12h13" />
                        <path d="m13 7 5 5-5 5" />
                      </svg>
                    </button>
                  </form>
                </div>
                <div className="fine">
                  ENTERPRISE BFSI · CLARIA COMMUNICATIONS AUDITOR · ZERO HALLUCINATIONS · SECURE &amp; SANITIZED
                </div>
              </div>
            </main>
            <DocumentViewer doc={viewerDoc} onClose={() => setViewerDoc(null)} />
          </div>
        </section>
      )}
    </div>
  )
}
