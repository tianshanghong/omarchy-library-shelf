.pragma library

var MAX_ITEMS = 200
var MAX_TOPICS = 50
var MAX_LIBRARIES = 20
var MAX_SEARCH_RESULTS = 40

var ALLOWED_HOSTS = {
  "gateway.bibliocommons.com": true,
  "thunder.api.overdrive.com": true,
  "www.goodreads.com": true,
  "libbyapp.com": true
}

function clamp(v, lo, hi) {
  var n = Number(v)
  if (!isFinite(n)) return lo
  return Math.max(lo, Math.min(hi, n))
}

function neutralizeMarkup(value, maxLen) {
  if (value === undefined || value === null) return ""
  var limit = maxLen > 0 ? maxLen : 200
  var text = String(value)
  if (text.length > limit * 4) text = text.slice(0, limit * 4)

  var entities = { amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'", nbsp: " " }
  for (var pass = 0; pass < 3; pass++) {
    var decoded = text
      .replace(/&#(\d{1,7});/g, function(_, num) {
        var cp = parseInt(num, 10)
        return (cp > 0 && cp < 0x110000) ? String.fromCodePoint(cp) : _
      })
      .replace(/&#x([0-9a-f]{1,6});/gi, function(_, num) {
        var cp = parseInt(num, 16)
        return (cp > 0 && cp < 0x110000) ? String.fromCodePoint(cp) : _
      })
      .replace(/&([a-z]+);/gi, function(whole, name) {
        var hit = entities[String(name).toLowerCase()]
        return hit === undefined ? whole : hit
      })
    if (decoded === text) break
    text = decoded
  }

  text = text.replace(/<\s*(script|style)[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, " ")
  text = text.replace(/<[a-zA-Z!/][^>]*>/g, " ")
  text = text.replace(/</g, "\u2039").replace(/>/g, "\u203a")
  text = text.replace(/[\x00-\x1f\x7f-\x9f]+/g, " ")
  text = text.replace(/\s+/g, " ").trim()
  if (text.length > limit) text = text.slice(0, limit - 1).trim() + "…"
  return text
}

function isAllowedHost(host, extraHosts) {
  var h = String(host || "").toLowerCase().replace(/\.$/, "")
  if (!h || h === "localhost" || /^\d+\.\d+\.\d+\.\d+$/.test(h) || h.indexOf(":") !== -1) return false
  if (ALLOWED_HOSTS[h]) return true
  if (extraHosts && extraHosts[h] === true) return true
  if (h.length > ".bibliocommons.com".length && h.slice(-".bibliocommons.com".length) === ".bibliocommons.com") return true
  if (h.length > ".overdrive.com".length && h.slice(-".overdrive.com".length) === ".overdrive.com") return true
  if (h.length > ".iiivega.com".length && h.slice(-".iiivega.com".length) === ".iiivega.com") return true
  return false
}

function safeExternalUrl(raw, extraHosts) {
  var s = String(raw || "").trim()
  if (!s || /[\s\x00-\x1f]/.test(s)) return ""
  var m = s.match(/^https:\/\/([^\/:?#]+)([^\s]*)$/i)
  if (!m) return ""
  var authority = m[1]
  if (authority.indexOf("@") !== -1) return ""
  if (!isAllowedHost(authority, extraHosts)) return ""
  return "https://" + authority.toLowerCase() + m[2]
}

function parseIsoDateParts(isoDate) {
  var m = String(isoDate || "").trim().match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!m) return null
  var y = parseInt(m[1], 10)
  var mo = parseInt(m[2], 10)
  var d = parseInt(m[3], 10)
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null
  return { year: y, month: mo, day: d }
}

function daysUntil(isoDate, nowMs) {
  var parts = parseIsoDateParts(isoDate)
  if (!parts) return null
  var now = new Date(nowMs || Date.now())
  var todayUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  var targetUtc = Date.UTC(parts.year, parts.month - 1, parts.day)
  return Math.round((targetUtc - todayUtc) / 86400000)
}

function formatDateLocale(isoDate, localeObj, formatEnum) {
  var parts = parseIsoDateParts(isoDate)
  if (!parts) return ""
  var dt = new Date(parts.year, parts.month - 1, parts.day, 12, 0, 0)
  if (localeObj && typeof localeObj.toString === "function") {
    try {
      var fmt = (formatEnum !== undefined && formatEnum !== null) ? formatEnum : 1
      return dt.toLocaleDateString(localeObj, fmt)
    } catch (e) {}
  }
  return parts.year + "-" + (parts.month < 10 ? "0" : "") + parts.month + "-" + (parts.day < 10 ? "0" : "") + parts.day
}

function parseJsonSafe(raw) {
  try {
    var parsed = JSON.parse(String(raw || ""))
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed
  } catch (e) {}
  return null
}

function sanitizeLoan(raw, isManual, extraHosts) {
  if (!raw || typeof raw !== "object") return null
  return {
    id: neutralizeMarkup(raw.id || "", 80),
    checkoutId: neutralizeMarkup(raw.checkoutId || "", 80),
    metadataId: neutralizeMarkup(raw.metadataId || "", 80),
    library: neutralizeMarkup(raw.library || "", 32),
    libraryName: neutralizeMarkup(raw.libraryName || raw.library || "", 60),
    title: neutralizeMarkup(raw.title || "Untitled", 180),
    author: neutralizeMarkup(raw.author || "", 100),
    dueDate: String(raw.dueDate || "").slice(0, 10),
    status: neutralizeMarkup(raw.status || "CHECKED_OUT", 40).toUpperCase(),
    materialType: neutralizeMarkup(raw.materialType || "PHYSICAL", 24).toUpperCase(),
    format: neutralizeMarkup(raw.format || "", 32),
    timesRenewed: Math.max(0, parseInt(raw.timesRenewed || 0, 10) || 0),
    fines: Math.max(0, Number(raw.fines || 0) || 0),
    canRenew: raw.canRenew === true,
    hasReaderUrl: raw.hasReaderUrl === true,
    isManual: !!isManual,
    url: safeExternalUrl(raw.url || "", extraHosts)
  }
}

function sanitizeHold(raw, isManual, extraHosts) {
  if (!raw || typeof raw !== "object") return null
  var kind = String(raw.kind || "").toLowerCase()
  var status = neutralizeMarkup(raw.status || (kind === "pickup" ? "READY_FOR_PICKUP" : "NOT_YET_AVAILABLE"), 40).toUpperCase()
  var isSuspended = raw.isSuspended === true || status === "SUSPENDED"
  return {
    id: neutralizeMarkup(raw.id || "", 80),
    holdId: neutralizeMarkup(raw.holdId || "", 80),
    metadataId: neutralizeMarkup(raw.metadataId || "", 80),
    library: neutralizeMarkup(raw.library || "", 32),
    libraryName: neutralizeMarkup(raw.libraryName || raw.library || "", 60),
    title: neutralizeMarkup(raw.title || "Untitled", 180),
    author: neutralizeMarkup(raw.author || "", 100),
    status: status,
    expiryDate: String(raw.expiryDate || raw.dueDate || "").slice(0, 10),
    holdPlacedDate: String(raw.holdPlacedDate || "").slice(0, 10),
    holdsPosition: Math.max(0, parseInt(raw.holdsPosition || 0, 10) || 0),
    previousPosition: Math.max(0, parseInt(raw.previousPosition || 0, 10) || 0),
    pickupBranch: neutralizeMarkup(raw.pickupBranch || "", 80),
    materialType: neutralizeMarkup(raw.materialType || "PHYSICAL", 24).toUpperCase(),
    format: neutralizeMarkup(raw.format || "", 32),
    canCancel: raw.canCancel === true,
    canSuspend: !isManual && status !== "READY_FOR_PICKUP" && (raw.canSuspend === true || isSuspended),
    isSuspended: isSuspended,
    suspendEndDate: String(raw.suspendEndDate || "").slice(0, 10),
    isManual: !!isManual,
    url: safeExternalUrl(raw.url || "", extraHosts)
  }
}

function sanitizeGoodreadsBook(raw) {
  if (!raw || typeof raw !== "object") return null
  var title = neutralizeMarkup(raw.title || "", 180)
  if (!title) return null
  return {
    id: neutralizeMarkup(raw.id || title, 80),
    title: title,
    author: neutralizeMarkup(raw.author || "", 100),
    shelf: neutralizeMarkup(raw.shelf || "to-read", 40),
    rating: clamp(raw.rating || 0, 0, 5),
    url: safeExternalUrl(raw.url || ""),
    searchQuery: neutralizeMarkup(raw.searchQuery || title, 110)
  }
}

function sanitizeSearchResult(raw, extraHosts) {
  if (!raw || typeof raw !== "object") return null
  return {
    source: neutralizeMarkup(raw.source || "bibliocommons", 24),
    library: neutralizeMarkup(raw.library || "", 32),
    libraryName: neutralizeMarkup(raw.libraryName || "", 60),
    overdriveKey: neutralizeMarkup(raw.overdriveKey || "", 32),
    metadataId: neutralizeMarkup(raw.metadataId || "", 64),
    title: neutralizeMarkup(raw.title || "Untitled", 140),
    author: neutralizeMarkup(raw.author || "", 100),
    format: neutralizeMarkup(raw.format || "", 24),
    materialType: neutralizeMarkup(raw.materialType || "PHYSICAL", 24),
    available: raw.available === true,
    availableCopies: Math.max(0, parseInt(raw.availableCopies || 0, 10) || 0),
    totalCopies: Math.max(0, parseInt(raw.totalCopies || 0, 10) || 0),
    heldCopies: Math.max(0, parseInt(raw.heldCopies || 0, 10) || 0),
    estimatedWaitDays: Math.max(0, parseInt(raw.estimatedWaitDays || 0, 10) || 0),
    callNumber: neutralizeMarkup(raw.callNumber || "", 48),
    url: safeExternalUrl(raw.url || "", extraHosts)
  }
}

function parseStatus(raw) {
  var data = parseJsonSafe(raw)
  if (!data) return { ok: false, hasState: false, error: "Invalid status JSON" }
  var isError = data.ok === false
  if (isError && !Array.isArray(data.libraries)) {
    return {
      ok: false,
      hasState: false,
      error: neutralizeMarkup(data.error || "Operation failed", 180)
    }
  }

  var libs = []
  var libHosts = ({})
  var rawLibs = Array.isArray(data.libraries) ? data.libraries : []
  for (var i = 0; i < rawLibs.length && libs.length < MAX_LIBRARIES; i++) {
    var l = rawLibs[i]
    if (!l || typeof l !== "object" || !l.slug) continue
    var provider = String(l.provider || "").toLowerCase() === "vega" ? "vega" : "bibliocommons"
    var defaultHost = provider === "bibliocommons" ? (neutralizeMarkup(l.slug, 32) + ".bibliocommons.com") : ""
    var catalogHost = neutralizeMarkup(l.catalogHost || defaultHost, 120).toLowerCase().replace(/\.$/, "")
    if (catalogHost) libHosts[catalogHost] = true
    var safeBranches = []
    if (Array.isArray(l.branches)) {
      for (var bi = 0; bi < l.branches.length && safeBranches.length < 40; bi++) {
        var b = l.branches[bi]
        if (!b || typeof b !== "object") continue
        var bid = neutralizeMarkup(b.id || "", 24)
        var bname = neutralizeMarkup(b.name || b.id || "", 80)
        if (bid || bname) safeBranches.push({ id: bid || bname, name: bname || bid })
      }
    }
    libs.push({
      slug: neutralizeMarkup(l.slug, 32),
      provider: provider,
      catalogHost: catalogHost,
      name: neutralizeMarkup(l.name || l.slug, 80),
      shortName: neutralizeMarkup(l.shortName || l.slug, 40),
      overdriveKey: neutralizeMarkup(l.overdriveKey || "", 32),
      defaultBranch: neutralizeMarkup(l.defaultBranch || "", 24),
      branches: safeBranches,
      enabled: l.enabled !== false,
      custom: l.custom === true,
      connected: l.connected === true
    })
  }

  var loans = []
  var rawLoans = Array.isArray(data.loans) ? data.loans : []
  for (var j = 0; j < rawLoans.length && loans.length < MAX_ITEMS; j++) {
    var lo = sanitizeLoan(rawLoans[j], false, libHosts)
    if (lo) loans.push(lo)
  }

  var holds = []
  var rawHolds = Array.isArray(data.holds) ? data.holds : []
  for (var k = 0; k < rawHolds.length && holds.length < MAX_ITEMS; k++) {
    var ho = sanitizeHold(rawHolds[k], false, libHosts)
    if (ho) holds.push(ho)
  }

  var rawManual = Array.isArray(data.manualItems) ? data.manualItems : []
  for (var m = 0; m < rawManual.length && m < MAX_ITEMS; m++) {
    var mi = rawManual[m]
    if (!mi || typeof mi !== "object") continue
    var kind = String(mi.kind || "loan").toLowerCase()
    if (kind === "loan") {
      var mLoan = sanitizeLoan(mi, true, libHosts)
      if (mLoan) loans.push(mLoan)
    } else {
      var mHold = sanitizeHold(mi, true, libHosts)
      if (mHold) holds.push(mHold)
    }
  }

  var grBooks = []
  var rawGr = Array.isArray(data.goodreadsBooks) ? data.goodreadsBooks : []
  for (var g = 0; g < rawGr.length && grBooks.length < MAX_ITEMS; g++) {
    var gb = sanitizeGoodreadsBook(rawGr[g])
    if (gb) grBooks.push(gb)
  }

  var topics = []
  var rawTopics = Array.isArray(data.researchTopics) ? data.researchTopics : []
  for (var t = 0; t < rawTopics.length && topics.length < MAX_TOPICS; t++) {
    var tp = neutralizeMarkup(rawTopics[t], 60)
    if (tp) topics.push(tp)
  }

  var prefsIn = (data.prefs && typeof data.prefs === "object") ? data.prefs : {}
  var prefs = {
    goodreadsUser: neutralizeMarkup(prefsIn.goodreadsUser !== undefined ? prefsIn.goodreadsUser : "", 64),
    goodreadsRss: safeExternalUrl(prefsIn.goodreadsRss || ""),
    returnWarnDays: Math.round(clamp(prefsIn.returnWarnDays !== undefined ? prefsIn.returnWarnDays : 3, 1, 14)),
    pickupWarnDays: Math.round(clamp(prefsIn.pickupWarnDays !== undefined ? prefsIn.pickupWarnDays : 2, 1, 14)),
    autoSync: prefsIn.autoSync !== false,
    syncIntervalMinutes: Math.round(clamp(prefsIn.syncIntervalMinutes !== undefined ? prefsIn.syncIntervalMinutes : 60, 15, 720)),
    notificationsEnabled: prefsIn.notificationsEnabled !== false
  }

  var rawAvail = (data.bookAvailability && typeof data.bookAvailability === "object" && !Array.isArray(data.bookAvailability))
    ? data.bookAvailability
    : {}
  var bookAvail = ({})
  var availKeys = Object.keys(rawAvail)
  for (var ak = 0; ak < availKeys.length && ak < 100; ak++) {
    var bk = neutralizeMarkup(availKeys[ak], 120)
    var bv = rawAvail[availKeys[ak]]
    if (!bk || !bv || typeof bv !== "object") continue
    bookAvail[bk] = {
      checkedAt: String(bv.checkedAt || "").slice(0, 32),
      availableNow: bv.availableNow === true,
      bestSource: neutralizeMarkup(bv.bestSource || "", 24),
      bestLibrary: neutralizeMarkup(bv.bestLibrary || "", 32),
      bestLibraryName: neutralizeMarkup(bv.bestLibraryName || "", 60),
      bestFormat: neutralizeMarkup(bv.bestFormat || "", 24),
      availableCopies: Math.max(0, parseInt(bv.availableCopies || 0, 10) || 0),
      totalCopies: Math.max(0, parseInt(bv.totalCopies || 0, 10) || 0),
      heldCopies: Math.max(0, parseInt(bv.heldCopies || 0, 10) || 0),
      estimatedWaitDays: Math.max(0, parseInt(bv.estimatedWaitDays || 0, 10) || 0),
      metadataId: neutralizeMarkup(bv.metadataId || "", 64),
      materialType: neutralizeMarkup(bv.materialType || "", 24),
      url: safeExternalUrl(bv.url || "", libHosts)
    }
  }

  var actionMsg = neutralizeMarkup(data.actionMessage || (isError ? data.error : "") || "", 180)
  return {
    ok: !isError,
    hasState: true,
    error: isError ? neutralizeMarkup(data.error || data.actionMessage || "Operation failed", 180) : "",
    libraries: libs,
    loans: loans,
    holds: holds,
    goodreadsBooks: grBooks,
    goodreadsToReadCount: Math.max(0, parseInt(data.goodreadsToReadCount || 0, 10) || 0),
    bookAvailability: bookAvail,
    researchTopics: topics,
    prefs: prefs,
    stateRevision: Math.max(0, Number(data.stateRevision || 0)),
    lastSync: String(data.lastSync || ""),
    lastGoodreadsSync: String(data.lastGoodreadsSync || ""),
    goodreadsError: neutralizeMarkup(data.goodreadsError || "", 180),
    lastError: neutralizeMarkup(data.lastError || "", 180),
    actionMessage: actionMsg,
    actionOk: !isError && data.actionOk !== false
  }
}

function parseSearch(raw, extraHosts) {
  var data = parseJsonSafe(raw)
  if (!data) return { ok: false, query: "", results: [], errors: ["Invalid search JSON"] }
  if (data.ok === false) {
    return {
      ok: false,
      query: "",
      results: [],
      errors: [neutralizeMarkup(data.error || "Search failed", 140)]
    }
  }
  var out = []
  var list = Array.isArray(data.results) ? data.results : []
  for (var i = 0; i < list.length && out.length < MAX_SEARCH_RESULTS; i++) {
    var s = sanitizeSearchResult(list[i], extraHosts)
    if (s) out.push(s)
  }
  var errs = []
  var rawErrs = Array.isArray(data.errors) ? data.errors : []
  for (var j = 0; j < rawErrs.length && errs.length < 4; j++) {
    var em = neutralizeMarkup(rawErrs[j], 100)
    if (em) errs.push(em)
  }
  return {
    ok: true,
    query: neutralizeMarkup(data.query || "", 120),
    results: out,
    errors: errs
  }
}

function computeSummary(loans, holds, libraries, prefs, nowMs) {
  var p = prefs || {}
  var returnWarn = clamp(p.returnWarnDays !== undefined ? p.returnWarnDays : 3, 1, 14)
  var pickupWarn = clamp(p.pickupWarnDays !== undefined ? p.pickupWarnDays : 2, 1, 14)

  var readyHolds = []
  var waitingHolds = []
  var sortedLoans = []
  var readyCount = 0
  var dueSoonCount = 0
  var overdueCount = 0
  var criticalCount = 0
  var renewableCount = 0
  var dueSoonRenewableCount = 0

  var loanList = Array.isArray(loans) ? loans : []
  for (var i = 0; i < loanList.length; i++) {
    var item = Object.assign({}, loanList[i])
    var d = daysUntil(item.dueDate, nowMs)
    item.daysRemaining = d
    if (d !== null && d < 0) {
      item.urgency = "critical"
      overdueCount++
      criticalCount++
    } else if (d !== null && d <= returnWarn) {
      item.urgency = d <= 1 ? "critical" : "attention"
      dueSoonCount++
      if (d <= 1) criticalCount++
    } else {
      item.urgency = "normal"
    }
    var canRenewReal = item.canRenew === true && !item.isManual
    item.dueSoonRenewable = canRenewReal && d !== null && d <= returnWarn
    if (canRenewReal) renewableCount++
    if (item.dueSoonRenewable) dueSoonRenewableCount++
    sortedLoans.push(item)
  }

  sortedLoans.sort(function(a, b) {
    var da = a.daysRemaining === null ? 9999 : a.daysRemaining
    var db = b.daysRemaining === null ? 9999 : b.daysRemaining
    if (da !== db) return da - db
    return String(a.title).localeCompare(String(b.title))
  })

  var holdList = Array.isArray(holds) ? holds : []
  for (var j = 0; j < holdList.length; j++) {
    var hold = Object.assign({}, holdList[j])
    var hd = daysUntil(hold.expiryDate, nowMs)
    hold.daysRemaining = hd
    if (hold.status === "READY_FOR_PICKUP") {
      readyCount++
      hold.urgency = (hd !== null && hd <= 1) ? "critical" : (hd === null || hd <= pickupWarn ? "attention" : "attention")
      if (hd !== null && hd <= 1) criticalCount++
      readyHolds.push(hold)
    } else {
      hold.urgency = "normal"
      waitingHolds.push(hold)
    }
  }

  readyHolds.sort(function(a, b) {
    var da = a.daysRemaining === null ? 9999 : a.daysRemaining
    var db = b.daysRemaining === null ? 9999 : b.daysRemaining
    return da - db
  })
  waitingHolds.sort(function(a, b) {
    if (!!a.isSuspended !== !!b.isSuspended) return a.isSuspended ? 1 : -1
    var pa = a.holdsPosition > 0 ? a.holdsPosition : 9999
    var pb = b.holdsPosition > 0 ? b.holdsPosition : 9999
    return pa - pb
  })

  var connectedCount = 0
  var libList = Array.isArray(libraries) ? libraries : []
  for (var k = 0; k < libList.length; k++) {
    if (libList[k].enabled && libList[k].connected) connectedCount++
  }

  var urgentCount = readyCount + dueSoonCount + overdueCount
  var urgencyLevel = criticalCount > 0 ? "critical" : (urgentCount > 0 ? "attention" : "normal")

  return {
    readyHolds: readyHolds,
    loans: sortedLoans,
    waitingHolds: waitingHolds,
    readyCount: readyCount,
    dueSoonCount: dueSoonCount,
    overdueCount: overdueCount,
    urgentCount: urgentCount,
    renewableCount: renewableCount,
    dueSoonRenewableCount: dueSoonRenewableCount,
    totalLoans: sortedLoans.length,
    totalHolds: holdList.length,
    connectedCount: connectedCount,
    urgencyLevel: urgencyLevel
  }
}

function buildBarTooltip(summary, strings, formatNumber) {
  var header = neutralizeMarkup(strings.t("tooltip.header"), 80)
  var parts = []
  if (summary.readyCount > 0)
    parts.push(strings.tn("tooltip.ready", summary.readyCount).arg(formatNumber(summary.readyCount)))
  if (summary.overdueCount > 0)
    parts.push(strings.tn("tooltip.overdue", summary.overdueCount).arg(formatNumber(summary.overdueCount)))
  if (summary.dueSoonCount > 0)
    parts.push(strings.tn("tooltip.dueSoon", summary.dueSoonCount).arg(formatNumber(summary.dueSoonCount)))
  if (parts.length === 0) {
    if (summary.totalLoans > 0 || summary.totalHolds > 0) {
      if (summary.totalLoans > 0)
        parts.push(strings.tn("tooltip.loans", summary.totalLoans).arg(formatNumber(summary.totalLoans)))
      if (summary.totalHolds > 0)
        parts.push(strings.tn("tooltip.holds", summary.totalHolds).arg(formatNumber(summary.totalHolds)))
    } else {
      parts.push(strings.t("tooltip.allClear"))
    }
  }
  return neutralizeMarkup(header + " — " + parts.join(" • "), 180)
}

function relativeUpdatedLabel(isoTimestamp, nowMs, strings, formatNumber) {
  if (!isoTimestamp) return ""
  var parsed = Date.parse(String(isoTimestamp))
  if (!isFinite(parsed)) return ""
  var mins = Math.max(0, Math.floor(((nowMs || Date.now()) - parsed) / 60000))
  if (mins < 1) return strings.t("status.updatedJustNow")
  if (mins < 60) return strings.tn("status.updatedMinutes", mins).arg(formatNumber(mins))
  var hrs = Math.floor(mins / 60)
  return strings.tn("status.updatedHours", hrs).arg(formatNumber(hrs))
}

function dueBadgeText(days, strings, formatNumber) {
  if (days === null || days === undefined) return ""
  if (days < 0) return strings.tn("status.overdue", Math.abs(days)).arg(formatNumber(Math.abs(days)))
  if (days === 0) return strings.t("status.dueToday")
  if (days === 1) return strings.t("status.dueTomorrow")
  return strings.tn("status.dueInDays", days).arg(formatNumber(days))
}

function pickupBadgeText(days, strings, formatNumber) {
  if (days === null || days === undefined) return strings.t("status.ready")
  if (days < 0) return strings.t("status.pickupExpired")
  if (days === 0) return strings.t("status.pickupToday")
  if (days === 1) return strings.t("status.pickupTomorrow")
  return strings.tn("status.pickupInDays", days).arg(formatNumber(days))
}

function humanFormat(fmt, strings) {
  var code = String(fmt || "").toUpperCase().trim()
  if (code === "BK" || code === "BOOK" || code === "PBK" || code === "PHYSICAL") return strings.t("format.book")
  if (code === "EBOOK" || code === "DIGITAL") return strings.t("format.ebook")
  if (code === "EAUDIOBOOK" || code === "AUDIOBOOK") return strings.t("format.audiobook")
  if (code === "BOOK_CD") return strings.t("format.audioCd")
  if (code === "LARGE_PRINT") return strings.t("format.largePrint")
  if (code === "GRAPHIC_NOVEL") return strings.t("format.graphicNovel")
  return neutralizeMarkup(fmt, 32)
}

function humanShelf(shelf, strings) {
  var s = String(shelf || "").toLowerCase().trim()
  if (s === "favorite") return strings.t("shelf.favorite")
  if (s === "currently-reading") return strings.t("shelf.currentlyReading")
  if (s === "to-read") return strings.t("shelf.toRead")
  if (s === "read") return strings.t("shelf.read")
  return neutralizeMarkup(shelf, 32)
}

function _normTitle(t) {
  var s = neutralizeMarkup(t || "", 200).split(/[:(（]/)[0].toLowerCase()
  return s.replace(/['’]/g, "").replace(/[^a-z0-9\u3400-\u9fff\uf900-\ufaff]+/g, " ").trim()
}

function onShelfStatus(title, loans, holds) {
  var needle = _normTitle(title)
  if (needle.length < 3) return ""
  var loanList = Array.isArray(loans) ? loans : []
  for (var i = 0; i < loanList.length; i++) {
    var lt = _normTitle(loanList[i] && loanList[i].title)
    if (lt.length >= 3 && lt === needle) return "loan"
  }
  var holdList = Array.isArray(holds) ? holds : []
  for (var j = 0; j < holdList.length; j++) {
    var ht = _normTitle(holdList[j] && holdList[j].title)
    if (ht.length >= 3 && ht === needle) return "hold"
  }
  return ""
}

function formatCategory(fmt, materialType) {
  var code = String(fmt || "").toUpperCase().trim()
  var mat = String(materialType || "").toUpperCase().trim()
  if (code === "EAUDIOBOOK" || code === "AUDIOBOOK" || code === "BOOK_CD" || code.indexOf("AUDIO") !== -1)
    return "audiobook"
  if (code === "EBOOK" || code === "DIGITAL" || code === "LIBBY" || mat === "DIGITAL")
    return "ebook"
  if (code === "BK" || code === "BOOK" || code === "PBK" || code === "PHYSICAL" || code === "LARGE_PRINT" || code === "GRAPHIC_NOVEL" || mat === "PHYSICAL")
    return "physical"
  return "other"
}

function formatGlyph(fmt, materialType) {
  var cat = formatCategory(fmt, materialType)
  if (cat === "audiobook") return "󰋋"
  if (cat === "ebook") return "󰓶"
  return "󰂺"
}

function formatFines(amount) {
  var val = Number(amount || 0)
  if (!isFinite(val) || val <= 0) return ""
  return "$" + val.toFixed(2)
}

function tripSummaries(loans, readyHolds, returnWarnDays) {
  var warn = clamp(returnWarnDays !== undefined ? returnWarnDays : 3, 1, 14)
  var byLib = ({})
  var readyList = Array.isArray(readyHolds) ? readyHolds : []
  for (var i = 0; i < readyList.length; i++) {
    var r = readyList[i]
    if (!r || !r.library || r.library === "manual" || r.materialType === "DIGITAL") continue
    if (!byLib[r.library]) byLib[r.library] = { slug: r.library, name: r.libraryName || r.library, readyCount: 0, dueSoonCount: 0 }
    byLib[r.library].readyCount++
  }
  var loanList = Array.isArray(loans) ? loans : []
  for (var j = 0; j < loanList.length; j++) {
    var l = loanList[j]
    if (!l || !l.library || l.library === "manual" || l.materialType === "DIGITAL") continue
    if (l.daysRemaining === null || l.daysRemaining === undefined || l.daysRemaining > warn) continue
    if (!byLib[l.library]) continue
    byLib[l.library].dueSoonCount++
  }
  var out = []
  var keys = Object.keys(byLib)
  for (var k = 0; k < keys.length; k++) {
    var entry = byLib[keys[k]]
    if (entry.readyCount > 0 && entry.dueSoonCount > 0) out.push(entry)
  }
  return out
}

function activeLibraries(loans, readyHolds, waitingHolds) {
  var byLib = ({})
  var groups = [loans, readyHolds, waitingHolds]
  for (var g = 0; g < groups.length; g++) {
    var list = Array.isArray(groups[g]) ? groups[g] : []
    for (var i = 0; i < list.length; i++) {
      var item = list[i]
      if (!item || !item.library) continue
      if (!byLib[item.library]) {
        byLib[item.library] = { slug: item.library, name: item.libraryName || item.library, count: 0 }
      }
      byLib[item.library].count++
    }
  }
  var out = Object.keys(byLib).map(function(k) { return byLib[k] })
  out.sort(function(a, b) {
    if (b.count !== a.count) return b.count - a.count
    return String(a.name).localeCompare(String(b.name))
  })
  return out
}

function isoDateOffset(days, nowMs) {
  var d = new Date(nowMs || Date.now())
  d.setDate(d.getDate() + (parseInt(days || 0, 10) || 0))
  var m = d.getMonth() + 1
  var day = d.getDate()
  return d.getFullYear() + "-" + (m < 10 ? "0" : "") + m + "-" + (day < 10 ? "0" : "") + day
}
