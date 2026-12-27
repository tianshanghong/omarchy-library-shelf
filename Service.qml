import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "Model.js" as Model

Item {
  id: root

  readonly property string pluginDir: decodeURIComponent(String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "")).replace(/\/$/, "")
  readonly property string helperPath: pluginDir + "/backend/library_shelf.py"

  property bool loaded: false
  property bool syncing: false
  property bool searching: false
  property bool checkingList: false
  property bool busyAction: false

  property var libraries: []
  property var loans: []
  property var holds: []
  property var goodreadsBooks: []
  property int goodreadsToReadCount: 0
  property var bookAvailability: ({})
  property var researchTopics: []
  property var prefs: ({
    goodreadsUser: "",
    goodreadsRss: "",
    returnWarnDays: 3,
    pickupWarnDays: 2,
    autoSync: true,
    syncIntervalMinutes: 60,
    notificationsEnabled: true
  })

  property int stateRevision: 0
  property string lastSync: ""
  property string lastGoodreadsSync: ""
  property string goodreadsError: ""
  property string lastError: ""

  property string searchQuery: ""
  property var searchResults: []
  property var searchErrors: []

  property string actionMessage: ""
  property bool actionIsError: false

  property double nowMs: Date.now()

  // Single source of truth for preferences persisted in backend state.json.
  readonly property var effectivePrefs: {
    var p = prefs || {}
    return {
      goodreadsUser: String(p.goodreadsUser || ""),
      goodreadsRss: String(p.goodreadsRss || ""),
      returnWarnDays: (p.returnWarnDays !== undefined && p.returnWarnDays !== null) ? Number(p.returnWarnDays) : 3,
      pickupWarnDays: (p.pickupWarnDays !== undefined && p.pickupWarnDays !== null) ? Number(p.pickupWarnDays) : 2,
      autoSync: p.autoSync !== false,
      syncIntervalMinutes: (p.syncIntervalMinutes !== undefined && p.syncIntervalMinutes !== null) ? Number(p.syncIntervalMinutes) : 60,
      notificationsEnabled: p.notificationsEnabled !== false
    }
  }

  readonly property var summary: Model.computeSummary(loans, holds, libraries, effectivePrefs, nowMs)
  readonly property int connectedCount: summary.connectedCount
  readonly property bool autoSyncActive: effectivePrefs.autoSync === true && connectedCount > 0

  function _same(a, b) {
    return JSON.stringify(a) === JSON.stringify(b)
  }

  function _clearActionFeedback() {
    if (actionIsError) {
      actionMessage = ""
      actionIsError = false
      flashTimer.stop()
    }
  }

  function flash(message, isError) {
    var clean = Model.neutralizeMarkup(message, 180)
    if (!clean) return
    actionMessage = clean
    actionIsError = isError === true
    if (actionIsError) {
      flashTimer.stop()
    } else {
      flashTimer.restart()
    }
  }

  function dismissNotice() {
    var prevPersistedError = lastError
    actionMessage = ""
    lastError = ""
    actionIsError = false
    flashTimer.stop()
    if (prevPersistedError !== "") {
      enqueueAction(["clear-error", "--expected=" + prevPersistedError])
    }
  }

  function _applyParsedState(parsed) {
    if (root.stateRevision > 0 && parsed.stateRevision < root.stateRevision) {
      return false
    }
    if (parsed.stateRevision > 0) root.stateRevision = parsed.stateRevision
    loaded = true
    if (!_same(libraries, parsed.libraries)) libraries = parsed.libraries
    if (!_same(loans, parsed.loans)) loans = parsed.loans
    if (!_same(holds, parsed.holds)) holds = parsed.holds
    if (!_same(goodreadsBooks, parsed.goodreadsBooks)) goodreadsBooks = parsed.goodreadsBooks
    goodreadsToReadCount = parsed.goodreadsToReadCount || 0
    if (!_same(bookAvailability, parsed.bookAvailability)) bookAvailability = parsed.bookAvailability || ({})
    if (!_same(researchTopics, parsed.researchTopics)) researchTopics = parsed.researchTopics
    if (!_same(prefs, parsed.prefs)) prefs = parsed.prefs
    lastSync = parsed.lastSync
    lastGoodreadsSync = parsed.lastGoodreadsSync
    goodreadsError = parsed.goodreadsError || ""
    lastError = parsed.lastError
    return true
  }

  function applyStatus(raw) {
    var parsed = Model.parseStatus(raw)
    if (!parsed.ok) {
      if (parsed.hasState) {
        _applyParsedState(parsed)
      }
      var errMsg = parsed.error || parsed.actionMessage
      if (errMsg) {
        flash(errMsg, true)
      }
      return false
    }
    _applyParsedState(parsed)
    if (parsed.actionMessage) flash(parsed.actionMessage, !parsed.actionOk)
    return true
  }

  function _libraryHostsMap() {
    var m = ({})
    var list = libraries || []
    for (var i = 0; i < list.length; i++) {
      var h = String((list[i] && list[i].catalogHost) || "").toLowerCase().replace(/\.$/, "")
      if (h !== "") m[h] = true
    }
    return m
  }

  function applyProcessOutput(stdoutText, stderrText, exitCode) {
    if (String(stdoutText || "").trim() === "" && exitCode !== 0) {
      var err = Model.neutralizeMarkup(stderrText || ("Backend exited with code " + exitCode), 180)
      flash(err, true)
      return false
    }
    return applyStatus(stdoutText)
  }

  function applySearch(raw, stderrText, exitCode) {
    if (searchQuery === "") return
    if (String(raw || "").trim() === "" && exitCode !== undefined && exitCode !== 0) {
      var err = Model.neutralizeMarkup(stderrText || ("Search failed (exit " + exitCode + ")"), 180)
      searchResults = []
      searchErrors = [err]
      flash(err, true)
      return
    }
    var parsed = Model.parseSearch(raw, _libraryHostsMap())
    if (parsed.query !== "") searchQuery = parsed.query
    searchResults = parsed.results || []
    searchErrors = parsed.errors || []
    if (!parsed.ok && parsed.errors && parsed.errors.length > 0) {
      flash(parsed.errors[0], true)
    }
  }

  function clearSearch() {
    _pendingSearch = ""
    searchQuery = ""
    searchResults = []
    searchErrors = []
    searching = false
  }

  function refresh() {
    if (pluginDir === "" || statusProcess.running) return
    statusProcess.command = ["python3", "-B", helperPath, "status"]
    statusProcess.running = true
  }

  function sync(notify, forceGoodreads) {
    if (pluginDir === "") return
    if (syncing) return
    if (!notify) _clearActionFeedback()
    var args = ["sync"]
    if (notify) args.push("--notify")
    if (forceGoodreads) args.push("--force-goodreads")
    _mutQueue = _mutQueue.concat([{ kind: "sync", args: args }])
    _updateBusy()
    _pumpMutations()
  }

  function search(query) {
    var clean = Model.neutralizeMarkup(query, 120)
    if (!clean || pluginDir === "") return
    searchQuery = clean
    searching = true
    if (searchProcess.running) {
      _pendingSearch = clean
      return
    }
    searchProcess.command = ["python3", "-B", helperPath, "search", "--query=" + clean, "--include-libby"]
    searchProcess.running = true
  }

  function renewItem(librarySlug, checkoutId) {
    enqueueAction(["renew", "--library=" + String(librarySlug), "--checkout-id=" + String(checkoutId)])
  }

  function renewAll(librarySlug) {
    var maxDays = Math.max(1, Math.min(14, parseInt(effectivePrefs.returnWarnDays || 3, 10) || 3))
    var args = ["renew-all", "--max-days=" + String(maxDays)]
    if (librarySlug) args.push("--library=" + String(librarySlug))
    enqueueAction(args)
  }

  function placeHold(librarySlug, metadataId, materialType, branchId) {
    var args = [
      "place-hold",
      "--library=" + String(librarySlug),
      "--metadata-id=" + String(metadataId),
      "--material-type=" + String(materialType || "PHYSICAL")
    ]
    if (branchId) args.push("--branch=" + String(branchId))
    enqueueAction(args)
  }

  function cancelHold(librarySlug, holdId, metadataId) {
    var args = [
      "cancel-hold",
      "--library=" + String(librarySlug),
      "--hold-id=" + String(holdId)
    ]
    if (metadataId) args.push("--metadata-id=" + String(metadataId))
    enqueueAction(args)
  }

  function suspendHold(librarySlug, holdId, days) {
    enqueueAction([
      "suspend-hold",
      "--library=" + String(librarySlug),
      "--hold-id=" + String(holdId),
      "--days=" + String(days || 14)
    ])
  }

  function resumeHold(librarySlug, holdId) {
    enqueueAction([
      "suspend-hold",
      "--library=" + String(librarySlug),
      "--hold-id=" + String(holdId),
      "--resume"
    ])
  }

  function bumpManualItem(id, days) {
    enqueueAction(["manual-bump", "--id=" + String(id), "--days=" + String(days || 14)])
  }

  function checkList() {
    if (pluginDir === "" || checkingList) return
    checkingList = true
    checkListProcess.command = ["python3", "-B", helperPath, "check-list", "--limit=10"]
    checkListProcess.running = true
  }

  function removeAccount(librarySlug) {
    enqueueAction(["remove-account", "--library=" + String(librarySlug)])
  }

  function toggleLibrary(librarySlug, enabled) {
    enqueueAction(["toggle-library", "--library=" + String(librarySlug), "--enabled=" + (enabled ? "true" : "false")])
  }

  function addLibrary(slugOrUrl, name, overdriveKey) {
    var cleanSlug = String(slugOrUrl || "").trim()
    if (!cleanSlug) return
    var args = ["add-library", "--slug=" + cleanSlug]
    if (name && String(name).trim() !== "")
      args.push("--name=" + String(name).trim())
    if (overdriveKey && String(overdriveKey).trim() !== "")
      args.push("--overdrive-key=" + String(overdriveKey).trim().toLowerCase())
    enqueueAction(args)
  }

  function removeLibrary(librarySlug) {
    enqueueAction(["remove-library", "--library=" + String(librarySlug)])
  }

  function addTopic(topic) {
    var clean = Model.neutralizeMarkup(topic, 60)
    if (!clean) return
    enqueueAction(["topic-add", "--topic=" + clean])
  }

  function removeTopic(topic) {
    enqueueAction(["topic-remove", "--topic=" + String(topic)])
  }

  function removeManualItem(id) {
    enqueueAction(["manual-remove", "--id=" + String(id)])
  }

  function syncGoodreads() {
    enqueueAction(["goodreads-sync"])
  }

  function importGoodreadsCsv(csvPath) {
    var clean = String(csvPath || "").trim()
    if (!clean) return
    enqueueAction(["goodreads-import", "--csv=" + clean])
  }

  function saveAccount(librarySlug, username, pin, branch) {
    enqueueStdin("save-account", {
      library: String(librarySlug),
      username: String(username),
      pin: String(pin),
      branch: String(branch || "")
    })
  }

  function addManualItem(title, author, dueDate, kind, format) {
    enqueueStdin("manual-add", {
      title: String(title || ""),
      author: String(author || ""),
      dueDate: String(dueDate || ""),
      kind: String(kind || "loan"),
      format: String(format || "Physical")
    })
  }

  function updatePrefs(patchObj) {
    enqueueStdin("update-prefs", patchObj || {})
  }

  function openUrl(rawUrl) {
    var safe = Model.safeExternalUrl(rawUrl, _libraryHostsMap())
    if (!safe) {
      flash("Blocked non-HTTPS or unrecognized link", true)
      return false
    }
    Util.execArgv(["xdg-open", safe])
    return true
  }

  // ---- Internal process orchestration --------------------------------------

  property var _mutQueue: []
  property bool _mutInFlight: false
  property bool _syncInFlight: false
  property string _stdinPayload: ""
  property string _pendingSearch: ""

  function _hasQueuedSync() {
    for (var i = 0; i < _mutQueue.length; i++) {
      if (_mutQueue[i] && _mutQueue[i].kind === "sync") return true
    }
    return false
  }

  function _hasQueuedNonSync() {
    for (var i = 0; i < _mutQueue.length; i++) {
      if (_mutQueue[i] && _mutQueue[i].kind !== "sync") return true
    }
    return false
  }

  function _updateBusy() {
    syncing = _syncInFlight || syncProcess.running || _hasQueuedSync()
    busyAction = (_mutInFlight && !_syncInFlight) || actionProcess.running || stdinProcess.running || _hasQueuedNonSync()
  }

  function enqueueAction(args) {
    if (pluginDir === "") return
    if (!args || args[0] !== "clear-error") _clearActionFeedback()
    _mutQueue = _mutQueue.concat([{ kind: "argv", args: args }])
    _updateBusy()
    _pumpMutations()
  }

  function enqueueStdin(subcmd, obj) {
    if (pluginDir === "") return
    _clearActionFeedback()
    _mutQueue = _mutQueue.concat([{ kind: "stdin", subcmd: subcmd, payload: JSON.stringify(obj) }])
    _updateBusy()
    _pumpMutations()
  }

  function _pumpMutations() {
    if (_mutInFlight || syncProcess.running || actionProcess.running || stdinProcess.running || _mutQueue.length === 0) return
    var next = _mutQueue[0]
    _mutQueue = _mutQueue.slice(1)
    _mutInFlight = true
    _syncInFlight = next.kind === "sync"
    if (next.kind === "sync") {
      syncProcess.command = ["python3", "-B", helperPath].concat(next.args)
      syncProcess.running = true
    } else if (next.kind === "stdin") {
      _stdinPayload = next.payload
      stdinProcess.command = ["python3", "-B", helperPath, next.subcmd]
      stdinProcess.running = true
    } else {
      actionProcess.command = ["python3", "-B", helperPath].concat(next.args)
      actionProcess.running = true
    }
    _updateBusy()
  }

  Timer {
    id: flashTimer
    interval: 4500
    onTriggered: root.actionMessage = ""
  }

  Timer {
    id: clockTimer
    interval: 30000
    repeat: true
    running: true
    onTriggered: root.nowMs = Date.now()
  }

  // Disclosed background sync timer: runs ONLY when enabled and at least one library card is connected.
  Timer {
    id: backgroundSyncTimer
    interval: Math.max(15, Math.min(720, Number(root.effectivePrefs.syncIntervalMinutes || 60))) * 60000
    repeat: true
    running: root.autoSyncActive
    onTriggered: root.sync(true, false)
  }

  Process {
    id: statusProcess
    stdout: StdioCollector { id: statusStdout; waitForEnd: true }
    stderr: StdioCollector { id: statusStderr; waitForEnd: true }
    onExited: function(code) {
      root.applyProcessOutput(statusStdout.text, statusStderr.text, code)
    }
  }

  Process {
    id: syncProcess
    stdout: StdioCollector { id: syncStdout; waitForEnd: true }
    stderr: StdioCollector { id: syncStderr; waitForEnd: true }
    onExited: function(code) {
      root._mutInFlight = false
      root._syncInFlight = false
      root.applyProcessOutput(syncStdout.text, syncStderr.text, code)
      root._updateBusy()
      root._pumpMutations()
    }
  }

  Process {
    id: searchProcess
    stdout: StdioCollector { id: searchStdout; waitForEnd: true }
    stderr: StdioCollector { id: searchStderr; waitForEnd: true }
    onExited: function(code) {
      root.applySearch(searchStdout.text, searchStderr.text, code)
      if (root._pendingSearch !== "") {
        var nextQ = root._pendingSearch
        root._pendingSearch = ""
        root.search(nextQ)
      } else {
        root.searching = false
      }
    }
  }

  Process {
    id: checkListProcess
    stdout: StdioCollector { id: checkListStdout; waitForEnd: true }
    stderr: StdioCollector { id: checkListStderr; waitForEnd: true }
    onExited: function(code) {
      root.checkingList = false
      root.applyProcessOutput(checkListStdout.text, checkListStderr.text, code)
    }
  }

  Process {
    id: actionProcess
    stdout: StdioCollector { id: actionStdout; waitForEnd: true }
    stderr: StdioCollector { id: actionStderr; waitForEnd: true }
    onExited: function(code) {
      root._mutInFlight = false
      root._syncInFlight = false
      root.applyProcessOutput(actionStdout.text, actionStderr.text, code)
      root._updateBusy()
      root._pumpMutations()
    }
  }

  Process {
    id: stdinProcess
    stdinEnabled: true
    stdout: StdioCollector { id: stdinStdout; waitForEnd: true }
    stderr: StdioCollector { id: stdinStderr; waitForEnd: true }
    onStarted: {
      write(root._stdinPayload + "\n")
      root._stdinPayload = ""
    }
    onExited: function(code) {
      root._stdinPayload = ""
      root._mutInFlight = false
      root._syncInFlight = false
      root.applyProcessOutput(stdinStdout.text, stdinStderr.text, code)
      root._updateBusy()
      root._pumpMutations()
    }
  }
}
