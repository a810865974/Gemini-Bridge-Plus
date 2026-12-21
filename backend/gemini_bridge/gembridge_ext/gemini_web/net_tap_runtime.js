// Dual-protocol read-only network stream tap for Gemini Web (StreamGenerate + processSession WebChannel).
// Adapted from gemini-web-bot (MIT License, Copyright (c) 2026 M0tasy).
// v5: Symbol-hidden host/API (zero window.__gwb* globals), WeakMap XHR metadata,
// stale-GET error timestamp guard, strict cross-turn rid/rcid isolation, overflow guard, and resilient Base64/Protobuf/CJK framing.
function createNetTapRuntime(version = 5) {
  const MAX_TURNS = 16
  const MAX_COMPLETED_RIDS = 16
  const MAX_PARSER_BUF_CHARS = 8 * 1024 * 1024
  const HOST_SYM = Symbol.for('__lp_nt_host__')
  const API_SYM = Symbol.for('__lp_nt_api__')

  function cleanGeminiText(text) {
    if (typeof text !== 'string' || !text) return ''
    const sanitized = text.replace(/\u0000/g, '')
    if (!sanitized) return ''
    const codeArtifactRe = /```(?:python|javascript|text)\?code_(?:reference|stdout)&code_event_index=\d+\r?\n[\s\S]*?```\r?\n?/g
    const codeMarkerRe = /```(python|javascript|text)\?code_(?:reference|stdout)&code_event_index=\d+/g
    const citeRe = /\[cite(?:_start|_end|:[^\]\n]*)\]/g
    const actionCardRe = /https?:\/\/googleusercontent\.com\/action_card_content\/[^\s<>)"']+/gi

    function stripMarkers(input) {
      if (!input.includes('[cite') && !input.includes('action_card_content/')) return input
      const lines = input.split('\n')
      let inFence = false
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].trimStart().startsWith('```')) {
          inFence = !inFence
          continue
        }
        if (!inFence) {
          lines[i] = lines[i].replace(citeRe, '').replace(actionCardRe, '')
        }
      }
      return lines.join('\n')
    }

    let cleaned = stripMarkers(sanitized.replace(codeArtifactRe, '')).trim()
    if (!cleaned && sanitized.trim()) {
      cleaned = stripMarkers(sanitized.replace(codeMarkerRe, '```$1')).trim()
    }
    return cleaned
  }

  function extractInnerPayload(inner) {
    if (!Array.isArray(inner)) return null
    const cid = Array.isArray(inner[1]) && typeof inner[1][0] === 'string' ? inner[1][0] : null
    const rid = Array.isArray(inner[1]) && typeof inner[1][1] === 'string' ? inner[1][1] : null
    const cands = Array.isArray(inner[4]) ? inner[4] : null
    const cand = cands && Array.isArray(cands[0]) ? cands[0] : null
    const rcid = cand && typeof cand[0] === 'string' ? cand[0] : null

    const textParts = []
    if (cand && Array.isArray(cand[1])) {
      for (const part of cand[1]) {
        if (typeof part === 'string' && part.length > 0) {
          textParts.push(part)
        }
      }
    }
    const rawText = textParts.join('\n')

    let thoughts = ''
    if (cand && Array.isArray(cand[37]) && Array.isArray(cand[37][0]) && typeof cand[37][0][0] === 'string') {
      thoughts = cand[37][0][0]
    }

    return {
      cid,
      rid,
      rcid,
      rawText,
      text: cleanGeminiText(rawText),
      thoughts,
    }
  }

  function parseWrbLine(line, onPayload) {
    const trimmed = line.trim()
    if (!trimmed || trimmed === ")]}'" || /^\d+$/.test(trimmed)) return
    let outer
    try {
      outer = JSON.parse(trimmed)
    } catch {
      return
    }
    if (!Array.isArray(outer)) return
    for (const item of outer) {
      if (!Array.isArray(item) || item[0] !== 'wrb.fr' || typeof item[2] !== 'string') continue
      try {
        const inner = JSON.parse(item[2])
        const parsed = extractInnerPayload(inner)
        if (parsed) onPayload(parsed)
      } catch {
        // Ignore non-generation wrb.fr frames
      }
    }
  }

  function createStreamGenerateParser(onPayload, onOverflow = null) {
    let buf = ''
    let started = false
    let overflowed = false
    return {
      isOverflowed() {
        return overflowed
      },
      push(chunk) {
        if (!chunk || overflowed) return
        buf += chunk
        if (!started && (buf.length >= 4 || buf.includes('\n'))) {
          buf = buf.replace(/^\)\]\}'\r?\n?/, '')
          started = true
        }
        let nlIdx
        while ((nlIdx = buf.indexOf('\n')) !== -1) {
          const line = buf.slice(0, nlIdx)
          buf = buf.slice(nlIdx + 1)
          parseWrbLine(line, onPayload)
        }
        if (buf.length > MAX_PARSER_BUF_CHARS) {
          overflowed = true
          buf = ''
          if (typeof onOverflow === 'function') onOverflow()
        }
      },
      flush() {
        if (overflowed) {
          buf = ''
          return
        }
        if (!started) {
          buf = buf.replace(/^\)\]\}'\r?\n?/, '')
          started = true
        }
        if (buf.trim()) {
          parseWrbLine(buf, onPayload)
        }
        buf = ''
      },
    }
  }

  function scanBalancedJson(str, startIdx) {
    const open = str[startIdx]
    const close = open === '[' ? ']' : open === '{' ? '}' : ''
    if (!close) return -1
    let depth = 0
    let inStr = false
    let esc = false
    for (let i = startIdx; i < str.length; i++) {
      const ch = str[i]
      if (inStr) {
        if (esc) {
          esc = false
        } else if (ch === '\\') {
          esc = true
        } else if (ch === '"') {
          inStr = false
        }
        continue
      }
      if (ch === '"') {
        inStr = true
      } else if (ch === open) {
        depth++
      } else if (ch === close) {
        depth--
        if (depth === 0) return i + 1
      }
    }
    return -1
  }

  function base64ToBytes(b64) {
    if (typeof b64 !== 'string' || b64.length < 4) return null
    const norm = b64.replace(/-/g, '+').replace(/_/g, '/')
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(norm)) return null
    if (norm.length % 4 !== 0) return null
    try {
      if (typeof atob === 'function') {
        const bin = atob(norm)
        const out = new Uint8Array(bin.length)
        for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
        return out
      }
      if (typeof Buffer !== 'undefined') {
        return new Uint8Array(Buffer.from(norm, 'base64'))
      }
    } catch {
      return null
    }
    return null
  }

  function pbReadVarint(bytes, pos, end) {
    let val = 0
    let shift = 0
    let count = 0
    while (pos < end) {
      const b = bytes[pos++]
      count += 1
      if (count > 10) return [0, -1]
      if (count === 10 && b > 1) return [0, -1]
      if (shift <= 49) {
        val += (b & 0x7f) * Math.pow(2, shift)
      }
      if ((b & 0x80) === 0) return [val, pos]
      shift += 7
    }
    return [0, -1]
  }

  function pbParseFields(bytes, start = 0, end = bytes.length) {
    const fields = []
    let pos = start
    while (pos < end) {
      const [tag, p1] = pbReadVarint(bytes, pos, end)
      if (p1 < 0 || p1 > end || tag === 0) return null
      const fieldNum = Math.floor(tag / 8)
      const wireType = tag & 7
      if (fieldNum <= 0) return null
      pos = p1
      if (wireType === 0) {
        const [v, p2] = pbReadVarint(bytes, pos, end)
        if (p2 < 0 || p2 > end) return null
        pos = p2
        fields.push({ f: fieldNum, t: 0, v })
      } else if (wireType === 2) {
        const [len, p2] = pbReadVarint(bytes, pos, end)
        if (p2 < 0 || len < 0 || p2 + len > end) return null
        fields.push({ f: fieldNum, t: 2, s: p2, e: p2 + len })
        pos = p2 + len
      } else if (wireType === 5) {
        if (pos + 4 > end) return null
        pos += 4
      } else if (wireType === 1) {
        if (pos + 8 > end) return null
        pos += 8
      } else {
        return null
      }
    }
    return fields
  }

  function pbUtf8Strict(bytes, s, e) {
    try {
      return new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(s, e))
    } catch {
      return null
    }
  }

  function hasBinaryControlChars(str) {
    return /[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(str)
  }

  function pbExtractTextField(bytes, tf) {
    const nested = pbParseFields(bytes, tf.s, tf.e)
    if (nested && nested.length >= 1 && nested.length <= 4) {
      const f1 = nested.find((x) => x.f === 1 && x.t === 2)
      if (f1 && f1.e > f1.s) {
        const innerStr = pbUtf8Strict(bytes, f1.s, f1.e)
        if (innerStr !== null && !hasBinaryControlChars(innerStr)) {
          const rawStr = pbUtf8Strict(bytes, tf.s, tf.e)
          const onlySingleF1 = nested.length === 1 && f1.e === tf.e
          if (onlySingleF1 || rawStr === null || hasBinaryControlChars(rawStr)) {
            return innerStr
          }
        }
      }
    }
    const direct = pbUtf8Strict(bytes, tf.s, tf.e)
    if (direct === null || hasBinaryControlChars(direct)) return ''
    return direct
  }

  function decodeProcessSessionProto(b64) {
    const bytes = base64ToBytes(b64)
    if (!bytes || bytes.length === 0) return {}
    const top = pbParseFields(bytes, 0, bytes.length)
    if (!top) return {}

    if (top.length === 1 && top[0].f === 1 && top[0].t === 2 && top[0].e === top[0].s) {
      return { ack: true }
    }
    const f2 = top.find((x) => x.f === 2 && x.t === 2)
    if (!f2) {
      if (top.length === 1 && top[0].f === 4 && top[0].t === 2 && top[0].e === top[0].s) {
        return { end: true }
      }
      return {}
    }

    const body = pbParseFields(bytes, f2.s, f2.e)
    if (!body) return {}
    const f7 = body.find((x) => x.f === 7 && x.t === 2)
    if (!f7) return {}
    const f7Fields = pbParseFields(bytes, f7.s, f7.e)
    if (!f7Fields) return {}
    const candWrap = f7Fields.find((x) => x.f === 1 && x.t === 2)
    if (!candWrap) return {}
    const candFields = pbParseFields(bytes, candWrap.s, candWrap.e)
    if (!candFields) return {}

    const flagField = candFields.find((x) => x.f === 1 && x.t === 0)
    const done = Boolean(flagField && flagField.v === 1)

    const wrap4 = candFields.find((x) => x.f === 4 && x.t === 2)
    if (!wrap4) return { done }
    const wrap4Fields = pbParseFields(bytes, wrap4.s, wrap4.e)
    if (!wrap4Fields) return { done }
    const innerField = wrap4Fields.find((x) => x.f === 4 && x.t === 2)
    if (!innerField) return { done }
    const innerFields = pbParseFields(bytes, innerField.s, innerField.e)
    if (!innerFields) return { done }

    let cid = null
    let rid = null
    let rcid = null
    const textParts = []
    let thoughts = ''

    const idField = innerFields.find((x) => x.f === 2 && x.t === 2)
    if (idField) {
      const idSub = pbParseFields(bytes, idField.s, idField.e) || []
      const cF = idSub.find((x) => x.f === 1 && x.t === 2)
      const rF = idSub.find((x) => x.f === 2 && x.t === 2)
      if (cF) cid = pbUtf8Strict(bytes, cF.s, cF.e)
      if (rF) rid = pbUtf8Strict(bytes, rF.s, rF.e)
    }

    const cand5List = innerFields.filter((x) => x.f === 5 && x.t === 2)
    const cand5 = cand5List[0]
    if (cand5) {
      const cSub = pbParseFields(bytes, cand5.s, cand5.e) || []
      const rcF = cSub.find((x) => x.f === 1 && x.t === 2)
      if (rcF) rcid = pbUtf8Strict(bytes, rcF.s, rcF.e)
      const textFields = cSub.filter((x) => x.f === 2 && x.t === 2)
      for (const tf of textFields) {
        const part = pbExtractTextField(bytes, tf)
        if (part) textParts.push(part)
      }
      const thField = cSub.find((x) => x.f === 38 && x.t === 2)
      if (thField) {
        const thSub = pbParseFields(bytes, thField.s, thField.e) || []
        const th1 = thSub.find((x) => x.f === 1 && x.t === 2)
        if (th1) {
          thoughts = pbExtractTextField(bytes, th1)
        }
      }
    }

    const rawText = textParts.join('\n')
    const text = cleanGeminiText(rawText)
    let pbDiag = null
    if (!text) {
      const innerNums = innerFields.map((x) => x.f).slice(0, 12).join(',')
      pbDiag = `pb(in=[${innerNums}],c5=${cand5List.length},th=${thoughts.length})`
    }
    const parsed = cid || rid || rcid || text || thoughts
      ? { cid, rid, rcid, rawText, text, thoughts, pbDiag }
      : null
    return { done, parsed, pbDiag }
  }

  function classifyWebChannelPayload(payload) {
    if (Array.isArray(payload) && payload.length === 1 && payload[0] === 'noop') {
      return { noop: true }
    }
    if (Array.isArray(payload) && payload.length === 1 && payload[0] === 'close') {
      return { close: true }
    }
    if (payload && typeof payload === 'object' && !Array.isArray(payload) && payload.__sm__) {
      let msg = 'processSession status error'
      try {
        msg = JSON.stringify(payload.__sm__).slice(0, 300)
      } catch {}
      return { error: msg }
    }
    if (!Array.isArray(payload) || payload.length === 0) return {}
    const msg = payload[0]
    if (typeof msg === 'string') {
      if (msg.length >= 4 && msg.length % 4 === 0 && /^[A-Za-z0-9+/_-]+={0,2}$/.test(msg)) {
        return decodeProcessSessionProto(msg)
      }
      return {}
    }
    if (
      Array.isArray(msg) &&
      msg.length === 4 &&
      msg[0] === null &&
      msg[1] === null &&
      msg[2] === null &&
      Array.isArray(msg[3]) &&
      msg[3].length === 0
    ) {
      return { end: true }
    }
    if (Array.isArray(msg) && msg.length === 1 && Array.isArray(msg[0]) && msg[0].length === 0) {
      return { ack: true }
    }
    if (!Array.isArray(msg) || msg.length < 2 || !Array.isArray(msg[1]) || msg[1].length < 7) {
      return {}
    }
    const cands = msg[1][6]
    if (!Array.isArray(cands) || !Array.isArray(cands[0]) || cands[0].length < 4) {
      return {}
    }
    const done = cands[0][0] === 1 || String(cands[0][0]) === '1'
    const wrap = cands[0][3]
    let parsed = null
    if (Array.isArray(wrap) && wrap.length >= 4 && wrap[3] != null) {
      const inner = typeof wrap[3] === 'string' ? (() => { try { return JSON.parse(wrap[3]) } catch { return null } })() : wrap[3]
      parsed = extractInnerPayload(inner)
    }
    return { done, parsed }
  }

  function createProcessSessionParser(onEvent, onOverflow = null) {
    let buf = ''
    let overflowed = false
    function drain() {
      if (overflowed) {
        buf = ''
        return
      }
      while (true) {
        buf = buf.replace(/^\s+/, '')
        if (!buf) return
        const m = /^(\d+)\r?\n/.exec(buf)
        if (!m) {
          if (buf[0] === '[') {
            const endIdx = scanBalancedJson(buf, 0)
            if (endIdx === -1) break
            const raw = buf.slice(0, endIdx)
            buf = buf.slice(endIdx)
            handleFrame(raw)
            continue
          }
          const nextNl = buf.indexOf('\n')
          const nextBr = buf.indexOf('[')
          let skipTo = -1
          if (nextNl !== -1 && (nextBr === -1 || nextNl < nextBr)) skipTo = nextNl + 1
          else if (nextBr !== -1) skipTo = nextBr
          if (skipTo > 0) {
            buf = buf.slice(skipTo)
            continue
          }
          break
        }

        const headerLen = m[0].length
        const frameLen = Number(m[1])
        if (!Number.isFinite(frameLen) || frameLen <= 0 || frameLen > MAX_PARSER_BUF_CHARS) {
          buf = buf.slice(headerLen)
          continue
        }

        if (buf.length > headerLen && (buf[headerLen] === '[' || buf[headerLen] === '{')) {
          const balEnd = scanBalancedJson(buf, headerLen)
          if (balEnd !== -1) {
            const raw = buf.slice(headerLen, balEnd)
            buf = buf.slice(balEnd)
            handleFrame(raw)
            continue
          }
          break
        }

        if (buf.length <= headerLen) break

        const nextNl = buf.indexOf('\n', headerLen)
        if (nextNl !== -1) {
          buf = buf.slice(nextNl + 1)
          continue
        }
        break
      }
      if (buf.length > MAX_PARSER_BUF_CHARS) {
        overflowed = true
        buf = ''
        if (typeof onOverflow === 'function') onOverflow()
      }
    }

    function handleFrame(raw) {
      let parsedFrame = null
      try {
        parsedFrame = JSON.parse(raw)
      } catch {
        return
      }
      if (!Array.isArray(parsedFrame)) return
      for (const pair of parsedFrame) {
        if (!Array.isArray(pair) || pair.length < 2) continue
        try {
          const ev = classifyWebChannelPayload(pair[1])
          if (ev.noop || ev.close || ev.ack || ev.done || ev.end || ev.error || ev.parsed) {
            onEvent(ev)
          }
        } catch {}
      }
    }

    return {
      push(chunk) {
        if (!chunk || overflowed) return
        buf += chunk
        drain()
      },
      flush() {
        drain()
        buf = ''
      },
    }
  }

  function classifyUrl(url) {
    if (typeof url !== 'string' || !url) return null
    if (/BardFrontendService\/StreamGenerate/i.test(url)) return 'stream_generate'
    if (/\/v1\/processSession\b/i.test(url)) return 'process_session'
    return null
  }

  let turnGenSeq = 0

  function createTurn(taskId) {
    turnGenSeq += 1
    return {
      taskId,
      gen: turnGenSeq,
      streamReqSeq: 0,
      startedAt: Date.now(),
      lastChunkAt: 0,
      lastTextAt: 0,
      protocol: null,
      sawRequest: false,
      sawActivity: false,
      chunkCount: 0,
      text: '',
      thoughts: '',
      cid: null,
      rid: null,
      rcid: null,
      allowRid: null,
      ignoreRcid: null,
      done: false,
      end: false,
      incomplete: false,
      error: null,
      errorAt: 0,
      httpStatus: 0,
      doneAt: 0,
      diag: [],
      _cancelReader: null,
    }
  }

  function pushDiag(turn, msg) {
    if (!turn || !Array.isArray(turn.diag) || !msg) return
    const item = String(msg).slice(0, 140)
    if (turn.diag.length > 0 && turn.diag[turn.diag.length - 1] === item) return
    turn.diag.push(item)
    if (turn.diag.length > 24) turn.diag.shift()
  }

  const turns = new Map()
  const completedRids = []
  let activeTurn = null

  function rememberCompletedRid(rid) {
    if (!rid || typeof rid !== 'string') return
    if (!completedRids.includes(rid)) {
      completedRids.push(rid)
      while (completedRids.length > MAX_COMPLETED_RIDS) completedRids.shift()
    }
  }

  function cancelTurnReader(turn) {
    if (!turn || typeof turn._cancelReader !== 'function') return
    const fn = turn._cancelReader
    turn._cancelReader = null
    try { fn() } catch {}
  }

  function markTurnOverflow(turn) {
    if (!turn || turn.done) return
    turn.incomplete = true
    turn.error = 'net_tap_buffer_overflow'
    turn.errorAt = Date.now()
  }

  function applyPayloadToTurn(turn, payload, isDoneFrame = false) {
    if (!turn || !payload || turn.done || turn.incomplete) return
    // Enforce RID/RCID consistency before mutating any turn field (prevents cross-stream mixing).
    if (payload.rid) {
      if (completedRids.includes(payload.rid) && payload.rid !== turn.allowRid) return
      if (turn.rid && payload.rid !== turn.rid) return
    }
    if (turn.ignoreRcid && payload.rcid && payload.rcid === turn.ignoreRcid) return
    const now = Date.now()
    turn.sawActivity = true
    turn.lastChunkAt = now
    turn.chunkCount += 1
    turn.error = null
    turn.errorAt = 0
    if (payload.cid) turn.cid = payload.cid
    if (payload.rid && !turn.rid) turn.rid = payload.rid
    if (payload.rcid) turn.rcid = payload.rcid
    if (payload.thoughts && payload.thoughts.length >= turn.thoughts.length) {
      turn.thoughts = payload.thoughts
    }
    if (payload.text && payload.text.length > 0) {
      const suspiciousShrink = !isDoneFrame && turn.text.length >= 120 && payload.text.length < turn.text.length * 0.5
      if (!suspiciousShrink) {
        if (payload.text !== turn.text) {
          turn.text = payload.text
          turn.lastTextAt = now
        }
      }
    }
  }

  function beginTurn(taskId, opts = null) {
    const allowRid = opts && typeof opts.allowRid === 'string' && opts.allowRid ? opts.allowRid : null
    const ignoreRcid = opts && typeof opts.ignoreRcid === 'string' && opts.ignoreRcid ? opts.ignoreRcid : null
    if (activeTurn) {
      cancelTurnReader(activeTurn)
      if (activeTurn.rid) {
        rememberCompletedRid(activeTurn.rid)
      }
    }
    const id = String(taskId || `turn_${Date.now()}`)
    const prevSame = turns.get(id)
    if (prevSame) cancelTurnReader(prevSame)
    const turn = createTurn(id)
    turn.allowRid = allowRid
    turn.ignoreRcid = ignoreRcid
    turns.delete(id)
    turns.set(id, turn)
    while (turns.size > MAX_TURNS) {
      const oldestKey = turns.keys().next().value
      if (oldestKey && oldestKey !== id) {
        cancelTurnReader(turns.get(oldestKey))
        turns.delete(oldestKey)
      } else break
    }
    activeTurn = turn
    return { ok: true, taskId: id, startedAt: turn.startedAt, gen: turn.gen }
  }

  function getTurn(taskId, opts = null) {
    const turn = taskId ? turns.get(String(taskId)) : activeTurn
    if (!turn) return { installed: true, version, found: false }
    const now = Date.now()
    const summaryOnly = Boolean(opts && opts.summaryOnly)
    return {
      installed: true,
      version,
      found: true,
      summaryOnly,
      taskId: turn.taskId,
      protocol: turn.protocol,
      sawRequest: turn.sawRequest,
      sawActivity: turn.sawActivity,
      chunkCount: turn.chunkCount,
      textLength: turn.text.length,
      thoughtsLength: turn.thoughts.length,
      text: summaryOnly ? '' : turn.text,
      thoughts: summaryOnly ? '' : turn.thoughts,
      cid: turn.cid,
      rid: turn.rid,
      rcid: turn.rcid,
      done: turn.done,
      end: turn.end,
      incomplete: turn.incomplete,
      error: turn.error,
      errorAgeMs: turn.errorAt ? Math.max(0, now - turn.errorAt) : 0,
      httpStatus: turn.httpStatus,
      startedAt: turn.startedAt,
      lastChunkAt: turn.lastChunkAt,
      doneAt: turn.doneAt,
      doneAgeMs: turn.doneAt ? Math.max(0, now - turn.doneAt) : 0,
      textQuietMs: turn.lastTextAt ? Math.max(0, now - turn.lastTextAt) : 0,
      diag: summaryOnly ? undefined : turn.diag.slice(),
    }
  }

  function clearTurn(taskId) {
    const id = String(taskId || '')
    const existing = turns.get(id)
    if (existing) {
      cancelTurnReader(existing)
      if (existing.rid) {
        rememberCompletedRid(existing.rid)
      }
    }
    if (activeTurn && activeTurn.taskId === id) {
      activeTurn = null
    }
    turns.delete(id)
    return { ok: true }
  }

  function isFreshForTurn(reqGen, turn, boundGen = 0) {
    return Boolean(
      turn &&
      turn.sawRequest &&
      !turn.done &&
      turn.protocol === 'process_session' &&
      ((reqGen > 0 && reqGen === turn.gen) || (boundGen > 0 && boundGen === turn.gen))
    )
  }

  function initStreamGenerateTurn(boundTurn, reqStartedAt) {
    cancelTurnReader(boundTurn)
    boundTurn.streamReqSeq += 1
    boundTurn.protocol = 'stream_generate'
    boundTurn.sawRequest = true
    boundTurn.error = null
    boundTurn.errorAt = 0
    boundTurn.lastChunkAt = reqStartedAt
    return boundTurn.streamReqSeq
  }

  function finalizeStreamGenerateTurn(boundTurn, parser) {
    if (!boundTurn.error && !boundTurn.incomplete && !parser.isOverflowed()) {
      if (boundTurn.text.length > 0) {
        boundTurn.done = true
        boundTurn.end = true
        if (!boundTurn.doneAt) boundTurn.doneAt = Date.now()
      } else if (boundTurn.sawActivity) {
        boundTurn.end = true
      }
    }
  }

  function initProcessSessionPostTurn(turn, reqStartedAt) {
    turn.protocol = turn.protocol || 'process_session'
    turn.sawRequest = true
    turn.error = null
    turn.errorAt = 0
    turn.lastChunkAt = reqStartedAt
  }

  function handleProcessSessionEvent(ev, ctx = null) {
    const turn = activeTurn
    if (!turn || turn.done || turn.incomplete) return
    if (!turn.sawRequest && !ev.ack) return
    if (turn.protocol && turn.protocol !== 'process_session') return

    const reqGen = (ctx && typeof ctx.reqGen === 'number') ? ctx.reqGen : 0
    const boundGen = (ctx && typeof ctx.boundGen === 'number') ? ctx.boundGen : 0
    let isSameGen = (reqGen > 0 && reqGen === turn.gen) || (boundGen > 0 && boundGen === turn.gen)
    const now = Date.now()
    if (ev.noop || ev.close) {
      if (turn.sawRequest) turn.lastChunkAt = now
      return
    }
    if (ev.ack) {
      if (turn.sawRequest) {
        turn.protocol = 'process_session'
        turn.sawActivity = true
        turn.lastChunkAt = now
      }
      return
    }
    if (ev.error) {
      if (!isSameGen && !turn.sawActivity) return
      turn.protocol = 'process_session'
      turn.error = ev.error
      turn.errorAt = now
      turn.lastChunkAt = now
      return
    }

    if (turn.ignoreRcid && ev.parsed?.rcid && ev.parsed.rcid === turn.ignoreRcid) {
      pushDiag(turn, `drop_rcid:${ev.parsed.rcid.slice(-8)}`)
      return
    }
    const frameRid = ev.parsed?.rid || null
    if (frameRid) {
      if (completedRids.includes(frameRid) && frameRid !== turn.allowRid) {
        pushDiag(turn, `drop_done_rid:${frameRid.slice(-8)}`)
        return
      }
      if (turn.rid && frameRid !== turn.rid) {
        const hasNewPayload = Boolean(ev.parsed?.text || ev.parsed?.thoughts)
        if (!turn.text && (turn.end || hasNewPayload)) {
          if (!completedRids.includes(turn.rid)) {
            completedRids.push(turn.rid)
            if (completedRids.length > 16) completedRids.shift()
          }
          pushDiag(turn, `adopt_rid:${frameRid.slice(-8)}`)
          turn.rid = frameRid
          turn.rcid = null
          turn.end = false
          turn.thoughts = ''
        } else {
          pushDiag(turn, `drop_rid:${frameRid.slice(-8)}!=${turn.rid.slice(-8)}`)
          return
        }
      }
    }

    if (ev.parsed) {
      const hasIdentity = Boolean(frameRid || (isSameGen && (ev.parsed.text || ev.parsed.thoughts)))
      if (!isSameGen && !frameRid) {
        pushDiag(turn, `drop_gen:t=${(ev.parsed.text || '').length}`)
        return
      }
      turn.protocol = 'process_session'
      applyPayloadToTurn(turn, ev.parsed, Boolean(ev.done))
      if (ev.parsed.pbDiag) pushDiag(turn, `${ev.parsed.pbDiag},rid=${(frameRid || '').slice(-6)},done=${ev.done ? 1 : 0}`)
      else pushDiag(turn, `ok:t=${(ev.parsed.text || '').length},rid=${(frameRid || '').slice(-6)},done=${ev.done ? 1 : 0}`)
      if (ctx && hasIdentity) ctx.boundGen = turn.gen
      if (hasIdentity) isSameGen = true
    } else if (ev.pbDiag) {
      pushDiag(turn, `${ev.pbDiag},noparse,done=${ev.done ? 1 : 0}`)
    }

    if (ev.done && (turn.text.length > 0 || ev.parsed?.text)) {
      if (!frameRid && !isSameGen) return
      turn.protocol = 'process_session'
      turn.sawActivity = true
      turn.done = true
      if (!turn.doneAt) turn.doneAt = now
      turn.lastChunkAt = now
    } else if (ev.end && (turn.text.length > 0 || turn.sawActivity)) {
      // Un-RID'd end frames from a prior-generation GET must not prematurely finalize a new turn.
      if (!frameRid && !isSameGen) return
      turn.end = true
      if (turn.text.length > 0) {
        turn.done = true
        if (!turn.doneAt) turn.doneAt = now
      }
      turn.lastChunkAt = now
    }
  }

  const xhrCleanups = new WeakMap()
  const xhrMeta = new WeakMap()

  function cleanupXhr(xhr) {
    const fn = xhrCleanups.get(xhr)
    if (fn) {
      try { fn() } catch {}
      xhrCleanups.delete(xhr)
    }
  }

  function onFetch(origFetch, ctx, args) {
    const input = args[0]
    const init = args[1]
    const reqStartedAt = Date.now()
    let url = ''
    let method = 'GET'
    try {
      url = typeof input === 'string' ? input : (input && input.url) || String(input || '')
      method = String((init && init.method) || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase()
    } catch {}

    const kind = classifyUrl(url)
    const reqGen = activeTurn ? activeTurn.gen : 0
    const boundTurn = kind === 'stream_generate' && activeTurn && !activeTurn.done ? activeTurn : null
    let streamSeq = 0

    if (kind === 'stream_generate' && boundTurn) {
      streamSeq = initStreamGenerateTurn(boundTurn, reqStartedAt)
    } else if (kind === 'process_session' && method === 'POST' && activeTurn && !activeTurn.done) {
      initProcessSessionPostTurn(activeTurn, reqStartedAt)
    }

    const promise = origFetch.apply(ctx, args)

    const shouldTapStreamGen = kind === 'stream_generate' && Boolean(boundTurn)
    const shouldTapWebChannelGet = kind === 'process_session' && method === 'GET'
    const shouldCheckWebChannelPost = kind === 'process_session' && method === 'POST' && Boolean(activeTurn && !activeTurn.done)
    const postTurn = shouldCheckWebChannelPost ? activeTurn : null

    if (shouldTapStreamGen || shouldTapWebChannelGet || shouldCheckWebChannelPost) {
      promise.then(
        (res) => {
          try {
            if (!res) return
            const status = Number(res.status) || 0
            if (shouldCheckWebChannelPost && postTurn) {
              if (status >= 400 && !postTurn.done) {
                postTurn.httpStatus = status
                postTurn.error = `processSession POST HTTP ${status}`
                postTurn.errorAt = Date.now()
              }
              return
            }
            if (typeof res.clone !== 'function') return
            if (shouldTapStreamGen && boundTurn) {
              if (boundTurn.streamReqSeq !== streamSeq) return
              boundTurn.httpStatus = status
              if (status >= 400) {
                boundTurn.error = `StreamGenerate HTTP ${status}`
                boundTurn.errorAt = Date.now()
                return
              }
            } else if (shouldTapWebChannelGet && status >= 400) {
              if (isFreshForTurn(reqGen, activeTurn)) {
                activeTurn.httpStatus = status
                activeTurn.error = `processSession HTTP ${status}`
                activeTurn.errorAt = Date.now()
              }
              return
            }

            const cloned = res.clone()
            if (!cloned.body || typeof cloned.body.getReader !== 'function') return
            const reader = cloned.body.getReader()
            const decoder = new TextDecoder()

            if (shouldTapStreamGen && boundTurn) {
              let cancelled = false
              boundTurn._cancelReader = () => {
                cancelled = true
                reader.cancel().catch(() => {})
              }
              const parser = createStreamGenerateParser(
                (payload) => {
                  if (!cancelled && boundTurn.streamReqSeq === streamSeq) {
                    applyPayloadToTurn(boundTurn, payload)
                  }
                },
                () => {
                  if (!cancelled && boundTurn.streamReqSeq === streamSeq) {
                    markTurnOverflow(boundTurn)
                  }
                }
              )
              ;(async () => {
                try {
                  while (!cancelled && boundTurn.streamReqSeq === streamSeq) {
                    const { done, value } = await reader.read()
                    if (done) break
                    parser.push(decoder.decode(value, { stream: true }))
                  }
                  if (!cancelled && boundTurn.streamReqSeq === streamSeq) {
                    parser.push(decoder.decode())
                    parser.flush()
                    finalizeStreamGenerateTurn(boundTurn, parser)
                  }
                } catch (err) {
                  if (!cancelled && boundTurn.streamReqSeq === streamSeq && !boundTurn.done) {
                    boundTurn.error = `StreamGenerate read error: ${err?.message || String(err)}`
                    boundTurn.errorAt = Date.now()
                  }
                } finally {
                  if (boundTurn.streamReqSeq === streamSeq) {
                    boundTurn._cancelReader = null
                  }
                  reader.cancel().catch(() => {})
                }
              })()
            } else if (shouldTapWebChannelGet) {
              const evCtx = { reqGen, boundGen: 0 }
              const parser = createProcessSessionParser(
                (ev) => handleProcessSessionEvent(ev, evCtx),
                () => {
                  if (isFreshForTurn(reqGen, activeTurn, evCtx.boundGen)) markTurnOverflow(activeTurn)
                }
              )
              ;(async () => {
                try {
                  while (true) {
                    const { done, value } = await reader.read()
                    if (done) break
                    parser.push(decoder.decode(value, { stream: true }))
                  }
                  parser.push(decoder.decode())
                  parser.flush()
                } catch (err) {
                  // Long-poll reconnects are normal for WebChannel, but record for stall diagnostics
                  if (isFreshForTurn(reqGen, activeTurn, evCtx.boundGen)) {
                    pushDiag(activeTurn, `wc_get_err:${String(err?.name || err?.message || err || 'err').slice(0, 60)}`)
                  }
                } finally {
                  reader.cancel().catch(() => {})
                }
              })()
            }
          } catch {}
        },
        (err) => {
          try {
            if (shouldTapStreamGen && boundTurn && boundTurn.streamReqSeq === streamSeq && !boundTurn.done) {
              boundTurn.error = `StreamGenerate network error: ${err?.message || String(err)}`
              boundTurn.errorAt = Date.now()
            } else if (shouldCheckWebChannelPost && postTurn && !postTurn.done) {
              postTurn.error = `processSession POST network error: ${err?.message || String(err)}`
              postTurn.errorAt = Date.now()
            }
          } catch {}
        }
      )
    }

    return promise
  }

  function onXhrOpen(xhr, method, url) {
    cleanupXhr(xhr)
    try {
      xhrMeta.set(xhr, {
        method: String(method || 'GET').toUpperCase(),
        url: String(url || ''),
      })
    } catch {}
  }

  function onXhrSend(xhr) {
    cleanupXhr(xhr)
    try {
      const meta = xhrMeta.get(xhr) || { method: 'GET', url: '' }
      const url = meta.url
      const method = meta.method
      const reqStartedAt = Date.now()
      const kind = classifyUrl(url)
      if (!kind) return
      const reqGen = activeTurn ? activeTurn.gen : 0

      if (kind === 'stream_generate' && activeTurn && !activeTurn.done) {
        const boundTurn = activeTurn
        const streamSeq = initStreamGenerateTurn(boundTurn, reqStartedAt)
        const parser = createStreamGenerateParser(
          (payload) => {
            if (boundTurn.streamReqSeq === streamSeq) applyPayloadToTurn(boundTurn, payload)
          },
          () => {
            if (boundTurn.streamReqSeq === streamSeq) markTurnOverflow(boundTurn)
          }
        )
        let offset = 0
        const consume = () => {
          try {
            if (boundTurn.streamReqSeq !== streamSeq) return
            if (Number(xhr.status) >= 400) return
            if (xhr.responseType && xhr.responseType !== 'text') return
            const txt = typeof xhr.responseText === 'string' ? xhr.responseText : ''
            if (txt.length > offset) {
              parser.push(txt.slice(offset))
              offset = txt.length
            }
          } catch {}
        }
        const onLoad = () => {
          if (boundTurn.streamReqSeq !== streamSeq) return
          const st = Number(xhr.status) || 0
          boundTurn.httpStatus = st
          if (st >= 400) {
            boundTurn.error = `StreamGenerate HTTP ${st}`
            boundTurn.errorAt = Date.now()
            return
          }
          consume()
          parser.flush()
          finalizeStreamGenerateTurn(boundTurn, parser)
        }
        const onErr = () => {
          if (boundTurn.streamReqSeq === streamSeq && !boundTurn.done) {
            boundTurn.error = 'StreamGenerate XHR error'
            boundTurn.errorAt = Date.now()
          }
        }
        const teardown = () => {
          xhrCleanups.delete(xhr)
          xhr.removeEventListener('progress', consume)
          xhr.removeEventListener('load', onLoad)
          xhr.removeEventListener('error', onErr)
          xhr.removeEventListener('abort', teardown)
          xhr.removeEventListener('timeout', onErr)
          xhr.removeEventListener('loadend', teardown)
        }
        xhr.addEventListener('progress', consume)
        xhr.addEventListener('load', onLoad)
        xhr.addEventListener('error', onErr)
        xhr.addEventListener('abort', teardown)
        xhr.addEventListener('timeout', onErr)
        xhr.addEventListener('loadend', teardown)
        xhrCleanups.set(xhr, teardown)
      } else if (kind === 'process_session') {
        if (method === 'POST' && activeTurn && !activeTurn.done) {
          const postTurn = activeTurn
          initProcessSessionPostTurn(postTurn, reqStartedAt)
          const onPostLoad = () => {
            const st = Number(xhr.status) || 0
            if (st >= 400 && !postTurn.done) {
              postTurn.httpStatus = st
              postTurn.error = `processSession POST HTTP ${st}`
              postTurn.errorAt = Date.now()
            }
          }
          const onPostErr = () => {
            if (!postTurn.done) {
              postTurn.error = 'processSession POST XHR error'
              postTurn.errorAt = Date.now()
            }
          }
          const teardownPost = () => {
            xhrCleanups.delete(xhr)
            xhr.removeEventListener('load', onPostLoad)
            xhr.removeEventListener('abort', teardownPost)
            xhr.removeEventListener('error', onPostErr)
            xhr.removeEventListener('timeout', onPostErr)
            xhr.removeEventListener('loadend', teardownPost)
          }
          xhr.addEventListener('load', onPostLoad)
          xhr.addEventListener('abort', teardownPost)
          xhr.addEventListener('error', onPostErr)
          xhr.addEventListener('timeout', onPostErr)
          xhr.addEventListener('loadend', teardownPost)
          xhrCleanups.set(xhr, teardownPost)
        } else if (method === 'GET') {
          const evCtx = { reqGen, boundGen: 0 }
          const parser = createProcessSessionParser(
            (ev) => handleProcessSessionEvent(ev, evCtx),
            () => {
              if (isFreshForTurn(reqGen, activeTurn, evCtx.boundGen)) markTurnOverflow(activeTurn)
            }
          )
          let offset = 0
          const consume = () => {
            try {
              if (Number(xhr.status) >= 400) return
              if (xhr.responseType && xhr.responseType !== 'text') return
              const txt = typeof xhr.responseText === 'string' ? xhr.responseText : ''
              if (txt.length > offset) {
                parser.push(txt.slice(offset))
                offset = txt.length
              }
            } catch {}
          }
          const onLoad = () => {
            const st = Number(xhr.status) || 0
            if (st >= 400) {
              if (isFreshForTurn(reqGen, activeTurn, evCtx.boundGen)) {
                activeTurn.httpStatus = st
                activeTurn.error = `processSession HTTP ${st}`
                activeTurn.errorAt = Date.now()
              }
              return
            }
            consume()
            parser.flush()
          }
          const teardown = () => {
            xhrCleanups.delete(xhr)
            xhr.removeEventListener('progress', consume)
            xhr.removeEventListener('load', onLoad)
            xhr.removeEventListener('abort', teardown)
            xhr.removeEventListener('error', teardown)
            xhr.removeEventListener('loadend', teardown)
          }
          xhr.addEventListener('progress', consume)
          xhr.addEventListener('load', onLoad)
          xhr.addEventListener('abort', teardown)
          xhr.addEventListener('error', teardown)
          xhr.addEventListener('loadend', teardown)
          xhrCleanups.set(xhr, teardown)
        }
      }
    } catch {}
  }

  function attachToGlobals(globalObj) {
    if (!globalObj) return false
    const curApi = globalObj[API_SYM]
    if (curApi && curApi.version === version) {
      return false
    }

    const runtimeFacade = {
      version,
      onFetch,
      onXhrOpen,
      onXhrSend,
    }

    const apiObj = { version, beginTurn, getTurn, clearTurn }
    const existingHost = globalObj[HOST_SYM]
    if (existingHost) {
      existingHost.active = runtimeFacade
      Object.defineProperty(globalObj, API_SYM, {
        value: apiObj,
        writable: true,
        configurable: true,
        enumerable: false,
      })
      return true
    }

    const host = {
      origFetch: typeof globalObj.fetch === 'function' ? globalObj.fetch : null,
      origXhrOpen: globalObj.XMLHttpRequest?.prototype?.open || null,
      origXhrSend: globalObj.XMLHttpRequest?.prototype?.send || null,
      active: runtimeFacade,
    }
    Object.defineProperty(globalObj, HOST_SYM, {
      value: host,
      writable: false,
      configurable: true,
      enumerable: false,
    })

    if (host.origFetch) {
      globalObj.fetch = function () {
        const cur = host.active
        if (cur && typeof cur.onFetch === 'function') {
          return cur.onFetch(host.origFetch, this, arguments)
        }
        return host.origFetch.apply(this, arguments)
      }
    }

    if (host.origXhrOpen && host.origXhrSend) {
      const XHR = globalObj.XMLHttpRequest
      XHR.prototype.open = function (method, url) {
        const cur = host.active
        if (cur && typeof cur.onXhrOpen === 'function') {
          cur.onXhrOpen(this, method, url)
        }
        return host.origXhrOpen.apply(this, arguments)
      }
      XHR.prototype.send = function () {
        const cur = host.active
        if (cur && typeof cur.onXhrSend === 'function') {
          cur.onXhrSend(this)
        }
        return host.origXhrSend.apply(this, arguments)
      }
    }

    Object.defineProperty(globalObj, API_SYM, {
      value: apiObj,
      writable: true,
      configurable: true,
      enumerable: false,
    })
    return true
  }

  return {
    version,
    cleanGeminiText,
    extractInnerPayload,
    createStreamGenerateParser,
    createProcessSessionParser,
    beginTurn,
    getTurn,
    clearTurn,
    attachToGlobals,
  }
}
