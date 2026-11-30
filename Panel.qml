import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "wwang.library-shelf"
  ipcTarget: "wwang.library-shelf"
  manageIpc: false

  property string activeTab: "shelf"
  property double nowMs: Date.now()
  property bool centredOnBar: false
  property bool showManualForm: false
  property bool showAllGoodreads: false
  property bool showLibraryOverrides: false
  property bool showGoodreadsAdvanced: false
  property string connectingLibrary: ""
  property string manualKind: "loan"
  property string manualFormat: "Physical"
  property int focusedInputs: 0

  property string shelfLibraryFilter: ""
  property string searchFormatFilter: "all"
  property string goodreadsShelfFilter: "all"
  property string confirmingCancelId: ""
  property string pausingHoldId: ""

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.65)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property var summary: lib.summary
  readonly property int urgentCount: summary.urgentCount
  readonly property string urgencyLevel: summary.urgencyLevel
  readonly property color urgencyColor: urgencyLevel === "critical"
    ? urgent
    : (urgencyLevel === "attention" ? accent : foreground)

  readonly property var activeShelfLibs: Model.activeLibraries(summary.loans, summary.readyHolds, summary.waitingHolds)
  readonly property var tripList: Model.tripSummaries(summary.loans, summary.readyHolds, lib.effectivePrefs.returnWarnDays)
  readonly property var filteredReadyHolds: filterByLibrary(summary.readyHolds)
  readonly property var filteredLoans: filterByLibrary(summary.loans)
  readonly property var filteredWaitingHolds: filterByLibrary(summary.waitingHolds)
  readonly property int filteredDueSoonRenewableCount: {
    var count = 0
    for (var i = 0; i < filteredLoans.length; i++) {
      if (filteredLoans[i] && filteredLoans[i].dueSoonRenewable === true) count++
    }
    return count
  }

  readonly property string heroMetaText: {
    var parts = []
    if (summary.readyCount > 0)
      parts.push(strings.tn("app.subtitle.ready", summary.readyCount).arg(Commons.I18n.formatNumber(summary.readyCount)))
    if (summary.totalLoans > 0)
      parts.push(strings.tn("app.subtitle.loans", summary.totalLoans).arg(Commons.I18n.formatNumber(summary.totalLoans)))
    if (summary.totalHolds > 0)
      parts.push(strings.tn("app.subtitle.holds", summary.totalHolds).arg(Commons.I18n.formatNumber(summary.totalHolds)))
    if (parts.length === 0)
      parts.push(strings.t("app.subtitle.empty"))
    return parts.join(" • ")
  }

  readonly property string refreshTooltipText: {
    var base = strings.t("action.refresh")
    var updated = Model.relativeUpdatedLabel(lib.lastSync, root.nowMs, strings, Commons.I18n.formatNumber)
    return updated !== "" ? base + " • " + updated : base
  }

  readonly property var loadedRoot: panel.loadedContent
  readonly property bool anyInputFocused: focusedInputs > 0

  function filterByLibrary(list) {
    var src = Array.isArray(list) ? list : []
    if (shelfLibraryFilter === "") return src
    var out = []
    for (var i = 0; i < src.length; i++) {
      if (src[i].library === shelfLibraryFilter) out.push(src[i])
    }
    return out
  }

  function branchDisplayName(libObj) {
    if (!libObj || !libObj.defaultBranch) return ""
    var code = String(libObj.defaultBranch)
    var list = libObj.branches || []
    for (var i = 0; i < list.length; i++) {
      if (String(list[i].id || "") === code && list[i].name) return String(list[i].name)
    }
    return code
  }

  function searchFormatMeta() {
    var res = lib.searchResults || []
    var counts = { physical: 0, ebook: 0, audiobook: 0 }
    for (var i = 0; i < res.length; i++) {
      var cat = Model.formatCategory(res[i].format, res[i].materialType)
      if (counts[cat] !== undefined) counts[cat]++
    }
    var kinds = (counts.physical > 0 ? 1 : 0) + (counts.ebook > 0 ? 1 : 0) + (counts.audiobook > 0 ? 1 : 0)
    return { counts: counts, multi: kinds > 1 }
  }

  function filteredSearchResultsList() {
    var res = lib.searchResults || []
    if (searchFormatFilter === "all") return res
    var out = []
    for (var i = 0; i < res.length; i++) {
      if (Model.formatCategory(res[i].format, res[i].materialType) === searchFormatFilter)
        out.push(res[i])
    }
    return out
  }

  function goodreadsMeta() {
    var books = lib.goodreadsBooks || []
    var availMap = lib.bookAvailability || ({})
    var toBorrowCount = 0
    var onShelfCount = 0
    var availCount = 0
    var favoritesCount = 0
    var hasToRead = false
    var shelves = ({})
    for (var i = 0; i < books.length; i++) {
      var b = books[i]
      if (!b) continue
      var sh = String(b.shelf || "").toLowerCase()
      if (sh === "favorite" || sh === "read") {
        if (sh === "favorite") favoritesCount++
        continue
      }
      if (sh === "to-read") hasToRead = true
      if (Model.onShelfStatus(b.title, lib.loans, lib.holds) !== "") {
        onShelfCount++
        continue
      }
      toBorrowCount++
      if (sh) shelves[sh] = true
      var av = availMap[b.id]
      if (av && av.availableNow) availCount++
    }
    return {
      toBorrowCount: toBorrowCount,
      onShelfCount: onShelfCount,
      availCount: availCount,
      toBorrowShelves: Object.keys(shelves),
      hasFavorites: favoritesCount > 0,
      favoritesCount: favoritesCount,
      hasToRead: hasToRead
    }
  }

  function filteredGoodreadsList() {
    var books = lib.goodreadsBooks || []
    var availMap = lib.bookAvailability || ({})
    var f = goodreadsShelfFilter
    var out = []
    for (var i = 0; i < books.length; i++) {
      var b = books[i]
      if (!b) continue
      var sh = String(b.shelf || "").toLowerCase()
      var isFinished = (sh === "favorite" || sh === "read")
      var isOnShelf = !isFinished && (Model.onShelfStatus(b.title, lib.loans, lib.holds) !== "")
      if (f === "all") {
        if (!isFinished && !isOnShelf) out.push(b)
      } else if (f === "available") {
        var av = availMap[b.id]
        if (!isFinished && !isOnShelf && av && av.availableNow) out.push(b)
      } else if (f === "on-shelf") {
        if (isOnShelf) out.push(b)
      } else if (f === "favorite") {
        if (sh === "favorite") out.push(b)
      } else if (!isFinished && !isOnShelf && sh === f) {
        out.push(b)
      }
    }
    return out
  }

  function trackFocus(focused) {
    focusedInputs = Math.max(0, focusedInputs + (focused ? 1 : -1))
  }

  function inMiddleOfBar() {
    var win = root.QsWindow.window
    if (!win) return false
    var vertical = root.bar && root.bar.vertical
    var at = root.mapToItem(null, root.width / 2, root.height / 2)
    var span = vertical ? win.height : win.width
    var middle = vertical ? at.y : at.x
    return span > 0 && middle > span / 3 && middle < span * 2 / 3
  }

  function openPanel() {
    root.centredOnBar = root.inMiddleOfBar()
    root.open()
    if (root.centredOnBar) Qt.callLater(function() {
      if (root.opened && root.bar && typeof root.bar.setCenterHoverRevealSuppressed === "function")
        root.bar.setCenterHoverRevealSuppressed(true)
    })
  }

  function togglePanel() {
    if (root.opened) root.close()
    else root.openPanel()
  }

  function switchTab(name) {
    if (name === "shelf" || name === "discover" || name === "accounts") {
      activeTab = name
      confirmingCancelId = ""
      pausingHoldId = ""
      if (loadedRoot && loadedRoot.panelFlick) loadedRoot.panelFlick.contentY = 0
      if (loadedRoot && loadedRoot.keyCatcher) loadedRoot.keyCatcher.forceActiveFocus()
    }
  }

  function runSearch(queryText) {
    var clean = Model.neutralizeMarkup(queryText, 120)
    if (!clean) return
    searchFormatFilter = "all"
    if (loadedRoot && loadedRoot.searchField) loadedRoot.searchField.text = clean
    lib.search(clean)
    if (loadedRoot && loadedRoot.panelFlick) loadedRoot.panelFlick.contentY = 0
    if (loadedRoot && loadedRoot.keyCatcher) loadedRoot.keyCatcher.forceActiveFocus()
  }

  function connectedLibraryMap() {
    var m = ({})
    var list = lib.libraries || []
    for (var i = 0; i < list.length; i++) {
      if (list[i].connected && list[i].enabled) m[list[i].slug] = list[i]
    }
    return m
  }

  function libraryBySlug(slug) {
    var list = lib.libraries || []
    for (var i = 0; i < list.length; i++) {
      if (list[i].slug === slug) return list[i]
    }
    return null
  }

  onActiveShelfLibsChanged: {
    if (shelfLibraryFilter !== "") {
      var found = false
      for (var i = 0; i < activeShelfLibs.length; i++) {
        if (activeShelfLibs[i].slug === shelfLibraryFilter) { found = true; break }
      }
      if (!found) shelfLibraryFilter = ""
    }
  }

  onOpenedChanged: {
    if (!opened) {
      confirmingCancelId = ""
      pausingHoldId = ""
      if (centredOnBar && bar && typeof bar.setCenterHoverRevealSuppressed === "function")
        bar.setCenterHoverRevealSuppressed(false)
    } else {
      nowMs = Date.now()
      lib.nowMs = nowMs
      lib.refresh()
      if (lib.loaded && lib.goodreadsBooks.length === 0
          && (lib.effectivePrefs.goodreadsUser !== "" || lib.effectivePrefs.goodreadsRss !== ""))
        lib.syncGoodreads()
      Qt.callLater(function() {
        if (loadedRoot && loadedRoot.keyCatcher) loadedRoot.keyCatcher.forceActiveFocus()
      })
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  Service {
    id: lib
  }
  property alias service: lib

  Component.onCompleted: {
    lib.refresh()
  }

  IpcHandler {
    target: root.ipcTarget
    function open(): void { root.openPanel() }
    function close(): void { root.close() }
    function show(): void { root.openPanel() }
    function hide(): void { root.close() }
    function toggle(): void { root.togglePanel() }
    function refresh(): string { lib.sync(false, true); return "ok" }
    function tab(name: string): string {
      if (name !== "shelf" && name !== "discover" && name !== "accounts")
        return "unknown tab: " + name
      root.switchTab(name)
      root.openPanel()
      return "ok"
    }
    function status(): string {
      return JSON.stringify({
        readyCount: root.summary.readyCount,
        dueSoonCount: root.summary.dueSoonCount,
        overdueCount: root.summary.overdueCount,
        urgentCount: root.urgentCount,
        totalLoans: root.summary.totalLoans,
        totalHolds: root.summary.totalHolds,
        connectedCount: root.summary.connectedCount
      })
    }
  }

  Timer {
    interval: 30000
    repeat: true
    running: root.opened
    onTriggered: {
      root.nowMs = Date.now()
      lib.nowMs = root.nowMs
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰂺"
    labelText: root.urgentCount > 0 ? Commons.I18n.formatNumber(root.urgentCount) : ""
    slotSize: labelText !== "" ? Style.bar.iconSlot + Style.space(10) + labelText.length * Style.space(7) : Style.bar.iconSlot
    active: root.urgencyLevel === "critical"
    foreground: root.urgencyLevel === "attention" ? root.accent : root.barForeground
    tooltipText: root.opened ? "" : Model.buildBarTooltip(root.summary, strings, Commons.I18n.formatNumber)

    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton || buttonCode === Qt.MiddleButton) lib.sync(false, true)
      else root.togglePanel()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    centerOnBar: root.centredOnBar
    focusTarget: panel.loadedContent ? panel.loadedContent.keyCatcher : null
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(620))

    content: Component {
      PanelKeyCatcher {
        id: keyCatcher
        implicitHeight: headerColumn.implicitHeight + Style.spacing.panelGap + contentColumn.implicitHeight
        anchors.fill: parent
        readonly property alias keyCatcher: keyCatcher
        readonly property alias panelFlick: flick
        readonly property alias searchField: searchInput

        blocked: root.anyInputFocused
        onMoveRequested: function(dx, dy) {
          if (dy !== 0 && flick.interactive) {
            var maxY = Math.max(0, flick.contentHeight - flick.height)
            flick.contentY = Math.max(0, Math.min(maxY, flick.contentY + dy * Style.space(48)))
          } else if (dx !== 0) {
            var tabs = ["shelf", "discover", "accounts"]
            var idx = tabs.indexOf(root.activeTab)
            var next = Math.max(0, Math.min(tabs.length - 1, idx + dx))
            if (next !== idx) root.switchTab(tabs[next])
          }
        }
        onCloseRequested: {
          if (root.confirmingCancelId !== "") root.confirmingCancelId = ""
          else if (root.pausingHoldId !== "") root.pausingHoldId = ""
          else if (root.connectingLibrary !== "") root.connectingLibrary = ""
          else if (root.showManualForm) root.showManualForm = false
          else root.close()
        }
        onTabRequested: function(direction) { root.switchPanel(direction) }
        onTextKey: function(t) {
          var k = t.toLowerCase()
          if (k === "1") root.switchTab("shelf")
          else if (k === "2") root.switchTab("discover")
          else if (k === "3") root.switchTab("accounts")
          else if (k === "r") lib.sync(false, true)
          else if (t === "/") {
            root.switchTab("discover")
            Qt.callLater(function() { if (searchInput) searchInput.forceActiveFocus() })
          }
        }

        // ---- Sticky Header: Hero, Notice Banner, Segmented Tabs -----------
        Column {
          id: headerColumn
          anchors.top: parent.top
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.leftMargin: Style.space(2)
          anchors.rightMargin: Style.space(2)
          spacing: Style.spacing.panelGap

          PanelHero {
            width: parent.width
            foreground: root.foreground
            fontFamily: root.fontFamily
            title: strings.t("app.title")
            meta: root.heroMetaText
            detail: lib.syncing
              ? strings.t("action.syncing")
              : (lib.checkingList ? strings.t("action.checkingList") : (lib.busyAction ? strings.t("action.working") : ""))

            iconComponent: Component {
              PlainText {
                text: "󰂺"
                color: root.urgencyColor
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
              }
            }

            trailingControl: Component {
              Button {
                iconText: "󰑐"
                iconSpinning: lib.syncing
                tooltipText: Model.neutralizeMarkup(root.refreshTooltipText, 120)
                bordered: false
                background: "transparent"
                foreground: root.foreground
                accent: root.accent
                fontFamily: root.fontFamily
                horizontalPadding: Style.spacing.xs
                verticalPadding: Style.spacing.xs
                enabled: !lib.syncing
                opacity: enabled ? 1.0 : 0.65
                onClicked: lib.sync(false, true)
              }
            }
          }

          // Transient notification / error banner
          BorderSurface {
            id: noticeBanner
            readonly property string msg: lib.actionMessage !== "" ? lib.actionMessage : lib.lastError
            readonly property bool isErr: lib.actionMessage !== "" ? lib.actionIsError : (lib.lastError !== "")
            visible: msg !== ""
            width: parent.width
            implicitHeight: Math.max(noticeText.implicitHeight, dismissNoticeBtn.implicitHeight) + Style.spacing.md * 2
            radius: Style.cornerRadius
            color: isErr
              ? Style.hoverFillFor(root.urgent, root.urgent)
              : Style.selectedFillFor(root.foreground, root.accent)
            borderSpec: Border.controlSpec("normal", isErr ? root.urgent : root.accent, root.accent)

            opacity: visible ? 1 : 0
            scale: visible ? 1 : 0.97
            Behavior on opacity { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
            Behavior on scale {
              NumberAnimation { duration: Style.duration(180); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut }
            }

            PlainText {
              id: noticeText
              anchors.left: parent.left
              anchors.right: dismissNoticeBtn.left
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.spacing.md
              anchors.rightMargin: Style.spacing.sm
              text: noticeBanner.msg
              color: noticeBanner.isErr ? root.urgent : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
              elide: Text.ElideNone
            }

            PanelActionButton {
              id: dismissNoticeBtn
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.rightMargin: Style.spacing.sm
              size: Math.round(Style.space(22)) | 1
              iconText: "󰅖"
              tooltipText: Model.neutralizeMarkup(strings.t("label.dismiss"), 60)
              foreground: noticeBanner.isErr ? root.urgent : root.foreground
              fontFamily: root.fontFamily
              onClicked: lib.dismissNotice()
            }
          }

          // Sleek Segmented Tab Track
          BorderSurface {
            id: tabTrack
            width: parent.width
            implicitHeight: tabRow.implicitHeight + Style.space(6)
            radius: Style.cornerRadius
            color: Style.normalFillFor(root.foreground, root.accent)
            borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

            Row {
              id: tabRow
              anchors.fill: parent
              anchors.margins: Style.space(3)
              spacing: Style.space(2)

              Repeater {
                model: [
                  {
                    value: "shelf",
                    icon: "󰂺",
                    label: (root.summary.totalLoans + root.summary.totalHolds) > 0
                      ? strings.t("tab.shelf") + " (" + Commons.I18n.formatNumber(root.summary.totalLoans + root.summary.totalHolds) + ")"
                      : strings.t("tab.shelf")
                  },
                  { value: "discover", icon: "󰍉", label: strings.t("tab.discover") },
                  { value: "accounts", icon: "󰒓", label: strings.t("tab.accounts") }
                ]

                delegate: Button {
                  required property var modelData
                  width: (tabRow.width - tabRow.spacing * 2) / 3
                  text: modelData.label
                  iconText: modelData.icon
                  selected: root.activeTab === modelData.value
                  bordered: false
                  focusable: false
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.bodySmall
                  iconSize: Style.font.bodySmall
                  verticalPadding: Style.spacing.xs
                  onClicked: root.switchTab(modelData.value)
                }
              }
            }
          }

          PanelSeparator { width: parent.width; foreground: root.foreground }
        }

        // ---- Scrollable Body ----------------------------------------------
        Flickable {
          id: flick
          anchors.top: headerColumn.bottom
          anchors.topMargin: Style.spacing.panelGap
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.bottom: parent.bottom
          contentWidth: width
          contentHeight: contentColumn.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          flickableDirection: Flickable.VerticalFlick
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar {
            id: panelScroll
            policy: ScrollBar.AsNeeded
          }

          Column {
            id: contentColumn
            x: LayoutMirroring.enabled ? Style.space(10) : Style.space(2)
            width: flick.width - Style.space(12)
            spacing: Style.spacing.panelGap

            // ===============================================================
            // TAB 1: SHELF (Ready Pickups, Checked Out Loans, Waiting Holds)
            // ===============================================================
            Column {
              visible: root.activeTab === "shelf"
              width: parent.width
              spacing: Style.spacing.panelGap

              // Library-trip callout when a library has both ready pickups & soon-due returns
              Column {
                visible: root.tripList.length > 0
                width: parent.width
                spacing: Style.spacing.xs

                Repeater {
                  model: root.tripList
                  delegate: BorderSurface {
                    required property var modelData
                    readonly property bool isSelected: root.shelfLibraryFilter === modelData.slug
                    width: parent.width
                    implicitHeight: tripRow.implicitHeight + Style.spacing.sm * 2
                    radius: Style.cornerRadius
                    color: isSelected
                      ? Style.selectedFillFor(root.foreground, root.accent)
                      : Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.10)
                    borderSpec: isSelected
                      ? Border.controlSpec("selected", root.foreground, root.accent)
                      : Border.none()

                    MouseArea {
                      anchors.fill: parent
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.shelfLibraryFilter = root.shelfLibraryFilter === modelData.slug ? "" : modelData.slug
                    }

                    RowLayout {
                      id: tripRow
                      anchors.left: parent.left
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      anchors.leftMargin: Style.spacing.md
                      anchors.rightMargin: Style.spacing.md
                      spacing: Style.spacing.sm

                      PlainText {
                        Layout.alignment: Qt.AlignVCenter
                        text: "󱉟"
                        color: root.accent
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.body
                      }

                      PlainText {
                        Layout.fillWidth: true
                        Layout.alignment: Qt.AlignVCenter
                        text: strings.t("status.tripSummary")
                          .arg(modelData.name)
                          .arg(Commons.I18n.formatNumber(modelData.readyCount))
                          .arg(Commons.I18n.formatNumber(modelData.dueSoonCount))
                        color: root.foreground
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                        wrapMode: Text.WordWrap
                      }
                    }
                  }
                }
              }

              // Library filter pills when items span > 1 library
              Flow {
                visible: root.activeShelfLibs.length > 1
                width: parent.width
                spacing: Style.spacing.xs

                Button {
                  text: strings.t("filter.all")
                  selected: root.shelfLibraryFilter === ""
                  bordered: false
                  background: Style.normalFillFor(root.foreground, root.accent)
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  horizontalPadding: Style.spacing.md
                  verticalPadding: Style.spacing.xxs
                  onClicked: root.shelfLibraryFilter = ""
                }

                Repeater {
                  model: root.activeShelfLibs
                  delegate: Button {
                    required property var modelData
                    text: modelData.name + " (" + Commons.I18n.formatNumber(modelData.count) + ")"
                    selected: root.shelfLibraryFilter === modelData.slug
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: root.shelfLibraryFilter = modelData.slug
                  }
                }
              }

              BorderSurface {
                visible: root.summary.readyHolds.length === 0
                  && root.summary.loans.length === 0
                  && root.summary.waitingHolds.length === 0
                width: parent.width
                implicitHeight: emptyShelfCol.implicitHeight + Style.spacing.xl * 2
                radius: Style.cornerRadius
                color: Style.normalFillFor(root.foreground, root.accent)
                borderSpec: Border.none()

                Column {
                  id: emptyShelfCol
                  anchors.fill: parent
                  anchors.margins: Style.spacing.xl
                  spacing: Style.spacing.sm

                  PlainText {
                    width: parent.width
                    text: strings.t("empty.shelf")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                    wrapMode: Text.WordWrap
                    elide: Text.ElideNone
                  }

                  Button {
                    visible: lib.libraries.length === 0 || root.summary.connectedCount === 0
                    text: strings.t("action.openAccounts")
                    iconText: "󰒓"
                    bordered: false
                    background: Style.selectedFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    onClicked: root.switchTab("accounts")
                  }
                }
              }

              // Ready for pickup
              Column {
                visible: root.filteredReadyHolds.length > 0
                width: parent.width
                spacing: Style.spacing.xs

                PanelSectionHeader {
                  text: strings.t("section.readyPickup") + " (" + Commons.I18n.formatNumber(root.filteredReadyHolds.length) + ")"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Repeater {
                  model: root.filteredReadyHolds
                  delegate: ItemRow {
                    required property var modelData
                    width: parent.width
                    formatIcon: Model.formatGlyph(modelData.format, modelData.materialType)
                    title: modelData.title
                    subtitle: [
                      modelData.author,
                      modelData.libraryName,
                      modelData.pickupBranch,
                      modelData.expiryDate ? Model.formatDateLocale(modelData.expiryDate, Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat) : "",
                      Model.humanFormat(modelData.format, strings)
                    ].filter(function(x) { return x !== "" }).join(" • ")
                    badgeText: Model.pickupBadgeText(modelData.daysRemaining, strings, Commons.I18n.formatNumber)
                    urgency: modelData.urgency
                    openUrl: modelData.url
                    dangerIcon: modelData.isManual ? "󰅖" : ""
                    dangerTooltip: modelData.isManual ? strings.t("action.remove") : ""
                    onDangerClicked: lib.removeManualItem(modelData.id)
                  }
                }
              }

              PanelSeparator {
                visible: root.filteredReadyHolds.length > 0 && root.filteredLoans.length > 0
                width: parent.width
                foreground: root.foreground
              }

              // Checked out loans
              Column {
                visible: root.filteredLoans.length > 0
                width: parent.width
                spacing: Style.spacing.xs

                RowLayout {
                  width: parent.width
                  spacing: Style.spacing.sm

                  PanelSectionHeader {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("section.checkedOut") + " (" + Commons.I18n.formatNumber(root.filteredLoans.length) + ")"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                  }

                  Button {
                    id: renewAllBtn
                    visible: root.filteredDueSoonRenewableCount > 0
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("action.renewDueSoon").arg(Commons.I18n.formatNumber(root.filteredDueSoonRenewableCount))
                    tooltipText: Model.neutralizeMarkup(
                      strings.tn("tooltip.renewDueSoon", lib.effectivePrefs.returnWarnDays)
                        .arg(Commons.I18n.formatNumber(lib.effectivePrefs.returnWarnDays)),
                      120
                    )
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: lib.renewAll(root.shelfLibraryFilter)
                  }
                }

                Repeater {
                  model: root.filteredLoans
                  delegate: ItemRow {
                    required property var modelData
                    width: parent.width
                    formatIcon: Model.formatGlyph(modelData.format, modelData.materialType)
                    title: modelData.title
                    subtitle: {
                      var bits = [
                        modelData.author,
                        modelData.libraryName,
                        modelData.dueDate ? Model.formatDateLocale(modelData.dueDate, Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat) : "",
                        Model.humanFormat(modelData.format, strings)
                      ]
                      if (modelData.timesRenewed > 0)
                        bits.push(strings.tn("status.renewalsCount", modelData.timesRenewed).arg(Commons.I18n.formatNumber(modelData.timesRenewed)))
                      var fineTxt = Model.formatFines(modelData.fines)
                      if (fineTxt !== "")
                        bits.push(strings.t("status.fineAmount").arg(fineTxt))
                      if (!modelData.canRenew && !modelData.isManual && modelData.daysRemaining !== null && modelData.daysRemaining <= lib.effectivePrefs.returnWarnDays)
                        bits.push(strings.t("status.notRenewable"))
                      return bits.filter(function(x) { return x !== "" }).join(" • ")
                    }
                    badgeText: Model.dueBadgeText(modelData.daysRemaining, strings, Commons.I18n.formatNumber)
                    urgency: modelData.urgency
                    primaryLabel: modelData.canRenew && !modelData.isManual ? strings.t("action.renew") : ""
                    openUrl: modelData.url
                    openLabel: (modelData.url !== "" && (modelData.hasReaderUrl || modelData.url.indexOf("libbyapp.com") >= 0))
                      ? (Model.formatCategory(modelData.format, modelData.materialType) === "audiobook"
                        ? strings.t("action.listen")
                        : strings.t("action.read"))
                      : ""
                    extraIcon: modelData.isManual ? "󰃳" : ""
                    extraTooltip: modelData.isManual ? strings.t("action.bump14d") : ""
                    dangerIcon: modelData.isManual ? "󰅖" : ""
                    dangerTooltip: modelData.isManual ? strings.t("action.remove") : ""
                    onPrimaryClicked: lib.renewItem(modelData.library, modelData.checkoutId)
                    onExtraClicked: lib.bumpManualItem(modelData.id, 14)
                    onDangerClicked: lib.removeManualItem(modelData.id)
                  }
                }
              }

              PanelSeparator {
                visible: (root.filteredReadyHolds.length > 0 || root.filteredLoans.length > 0) && root.filteredWaitingHolds.length > 0
                width: parent.width
                foreground: root.foreground
              }

              // Waiting on hold (with pause/resume & 2-step cancel confirm)
              Column {
                visible: root.filteredWaitingHolds.length > 0
                width: parent.width
                spacing: Style.spacing.xs

                PanelSectionHeader {
                  text: strings.t("section.waitingHolds") + " (" + Commons.I18n.formatNumber(root.filteredWaitingHolds.length) + ")"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Repeater {
                  model: root.filteredWaitingHolds
                  delegate: Column {
                    id: holdWrap
                    required property var modelData
                    readonly property bool confirmingCancel: root.confirmingCancelId === modelData.id
                    readonly property bool pausingHold: root.pausingHoldId === modelData.id
                    width: parent.width
                    spacing: Style.spacing.xs

                    ItemRow {
                      width: parent.width
                      formatIcon: Model.formatGlyph(holdWrap.modelData.format, holdWrap.modelData.materialType)
                      title: holdWrap.modelData.title
                      subtitle: [
                        holdWrap.modelData.author,
                        holdWrap.modelData.libraryName,
                        holdWrap.modelData.pickupBranch,
                        Model.humanFormat(holdWrap.modelData.format, strings)
                      ].filter(function(x) { return x !== "" }).join(" • ")
                      badgeText: {
                        var h = holdWrap.modelData
                        if (h.isSuspended) {
                          if (h.suspendEndDate)
                            return strings.t("status.pausedUntil").arg(Model.formatDateLocale(h.suspendEndDate, Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat))
                          return strings.t("status.paused")
                        }
                        if (h.holdsPosition > 0) {
                          if (h.previousPosition > h.holdsPosition) {
                            var moved = h.previousPosition - h.holdsPosition
                            return strings.t("status.queueMovedUp")
                              .arg(Commons.I18n.formatNumber(h.holdsPosition))
                              .arg(Commons.I18n.formatNumber(moved))
                          }
                          return strings.t("status.holdPosition").arg(Commons.I18n.formatNumber(h.holdsPosition))
                        }
                        if (h.status === "IN_TRANSIT") return strings.t("status.inTransit")
                        return strings.t("status.waiting")
                      }
                      urgency: "normal"
                      openUrl: holdWrap.modelData.url
                      extraIcon: holdWrap.modelData.isSuspended
                        ? "󰐊"
                        : (holdWrap.modelData.canSuspend ? "󰏤" : "")
                      extraTooltip: holdWrap.modelData.isSuspended
                        ? strings.t("action.resumeHold")
                        : strings.t("action.pauseHold")
                      dangerIcon: (holdWrap.modelData.isManual || holdWrap.modelData.canCancel) ? "󰅖" : ""
                      dangerTooltip: holdWrap.modelData.isManual ? strings.t("action.remove") : strings.t("action.cancelHold")
                      onExtraClicked: {
                        root.confirmingCancelId = ""
                        if (holdWrap.modelData.isSuspended) {
                          root.pausingHoldId = ""
                          lib.resumeHold(holdWrap.modelData.library, holdWrap.modelData.holdId)
                        } else {
                          var libObj = root.libraryBySlug(holdWrap.modelData.library)
                          if (libObj && libObj.provider === "vega") {
                            root.pausingHoldId = ""
                            lib.suspendHold(holdWrap.modelData.library, holdWrap.modelData.holdId, 0)
                          } else {
                            root.pausingHoldId = root.pausingHoldId === holdWrap.modelData.id ? "" : holdWrap.modelData.id
                          }
                        }
                      }
                      onDangerClicked: {
                        root.pausingHoldId = ""
                        if (holdWrap.modelData.isManual) {
                          lib.removeManualItem(holdWrap.modelData.id)
                        } else {
                          root.confirmingCancelId = root.confirmingCancelId === holdWrap.modelData.id ? "" : holdWrap.modelData.id
                        }
                      }
                    }

                    // Inline hold pause duration picker
                    BorderSurface {
                      visible: holdWrap.pausingHold
                      width: parent.width
                      implicitHeight: pauseBarRow.implicitHeight + Style.spacing.xs * 2
                      radius: Style.cornerRadius
                      color: Style.selectedFillFor(root.foreground, root.accent)
                      borderSpec: Border.controlSpec("selected", root.foreground, root.accent)

                      RowLayout {
                        id: pauseBarRow
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: Style.spacing.md
                        anchors.rightMargin: Style.spacing.md
                        spacing: Style.spacing.xs

                        PlainText {
                          Layout.fillWidth: true
                          Layout.alignment: Qt.AlignVCenter
                          text: strings.t("label.pauseFor")
                          color: root.foreground
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                        }

                        Repeater {
                          model: [7, 14, 30]
                          delegate: Button {
                            required property int modelData
                            Layout.alignment: Qt.AlignVCenter
                            text: "+" + Commons.I18n.formatNumber(modelData) + "d"
                            bordered: false
                            background: Style.normalFillFor(root.foreground, root.accent)
                            foreground: root.foreground
                            accent: root.accent
                            fontFamily: root.fontFamily
                            fontSize: Style.font.caption
                            horizontalPadding: Style.spacing.md
                            verticalPadding: Style.spacing.xxs
                            onClicked: {
                              root.pausingHoldId = ""
                              lib.suspendHold(holdWrap.modelData.library, holdWrap.modelData.holdId, modelData)
                            }
                          }
                        }

                        Button {
                          Layout.alignment: Qt.AlignVCenter
                          text: strings.t("action.cancel")
                          bordered: false
                          background: "transparent"
                          foreground: root.dim
                          accent: root.accent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.caption
                          horizontalPadding: Style.spacing.sm
                          verticalPadding: Style.spacing.xxs
                          onClicked: root.pausingHoldId = ""
                        }
                      }
                    }

                    // Inline two-step cancel confirmation guard
                    BorderSurface {
                      visible: holdWrap.confirmingCancel
                      width: parent.width
                      implicitHeight: cancelBarRow.implicitHeight + Style.spacing.xs * 2
                      radius: Style.cornerRadius
                      color: Style.hoverFillFor(root.urgent, root.urgent)
                      borderSpec: Border.controlSpec("normal", root.urgent, root.urgent)

                      RowLayout {
                        id: cancelBarRow
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: Style.spacing.md
                        anchors.rightMargin: Style.spacing.md
                        spacing: Style.spacing.xs

                        PlainText {
                          Layout.fillWidth: true
                          Layout.alignment: Qt.AlignVCenter
                          text: holdWrap.modelData.title
                          color: root.urgent
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                          elide: Text.ElideRight
                          maximumLineCount: 1
                        }

                        Button {
                          Layout.alignment: Qt.AlignVCenter
                          text: strings.t("action.confirmCancel")
                          bordered: false
                          background: Style.hoverFillFor(root.urgent, root.urgent)
                          foreground: root.urgent
                          accent: root.urgent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.caption
                          horizontalPadding: Style.spacing.md
                          verticalPadding: Style.spacing.xxs
                          onClicked: {
                            root.confirmingCancelId = ""
                            lib.cancelHold(holdWrap.modelData.library, holdWrap.modelData.holdId, holdWrap.modelData.metadataId)
                          }
                        }

                        Button {
                          Layout.alignment: Qt.AlignVCenter
                          text: strings.t("action.keepHold")
                          bordered: false
                          background: Style.normalFillFor(root.foreground, root.accent)
                          foreground: root.foreground
                          accent: root.accent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.caption
                          horizontalPadding: Style.spacing.md
                          verticalPadding: Style.spacing.xxs
                          onClicked: root.confirmingCancelId = ""
                        }
                      }
                    }
                  }
                }
              }

              PanelSeparator { width: parent.width; foreground: root.foreground }

              // Manual / Libby footer
              Row {
                width: parent.width
                spacing: Style.spacing.sm

                Button {
                  iconText: root.showManualForm ? "󰅖" : "󰐕"
                  text: root.showManualForm ? strings.t("action.cancel") : strings.t("action.trackItem")
                  bordered: false
                  background: Style.normalFillFor(root.foreground, root.accent)
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.bodySmall
                  onClicked: {
                    root.showManualForm = !root.showManualForm
                    if (!root.showManualForm) keyCatcher.forceActiveFocus()
                  }
                }

                Button {
                  iconText: "󰏌"
                  text: strings.t("action.openLibby")
                  bordered: false
                  background: Style.normalFillFor(root.foreground, root.accent)
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.bodySmall
                  onClicked: lib.openUrl("https://libbyapp.com/shelf/loans")
                }
              }

              BorderSurface {
                visible: root.showManualForm
                width: parent.width
                implicitHeight: manualCol.implicitHeight + Style.spacing.md * 2
                radius: Style.cornerRadius
                color: Style.normalFillFor(root.foreground, root.accent)
                borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

                Column {
                  id: manualCol
                  anchors.fill: parent
                  anchors.margins: Style.spacing.md
                  spacing: Style.spacing.sm

                  TextField {
                    id: manualTitle
                    width: parent.width
                    placeholderText: strings.t("placeholder.title")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                  }

                  Row {
                    width: parent.width
                    spacing: Style.spacing.sm
                    TextField {
                      id: manualAuthor
                      width: (parent.width - Style.spacing.sm) * 0.55
                      placeholderText: strings.t("placeholder.author")
                      foreground: root.foreground
                      accent: root.accent
                      onActiveFocusChanged: root.trackFocus(activeFocus)
                    }
                    TextField {
                      id: manualDue
                      width: (parent.width - Style.spacing.sm) * 0.45
                      placeholderText: strings.t("placeholder.dueDate")
                      foreground: root.foreground
                      accent: root.accent
                      onActiveFocusChanged: root.trackFocus(activeFocus)
                    }
                  }

                  Row {
                    width: parent.width
                    spacing: Style.spacing.xs
                    Repeater {
                      model: [7, 14, 21]
                      delegate: Button {
                        required property int modelData
                        text: "+" + Commons.I18n.formatNumber(modelData) + "d"
                        bordered: false
                        background: Style.normalFillFor(root.foreground, root.accent)
                        foreground: root.foreground
                        accent: root.accent
                        fontFamily: root.fontFamily
                        fontSize: Style.font.caption
                        horizontalPadding: Style.spacing.md
                        verticalPadding: Style.spacing.xxs
                        onClicked: manualDue.text = Model.isoDateOffset(modelData, root.nowMs)
                      }
                    }
                  }

                  ButtonGroup {
                    focusable: false
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    value: root.manualKind
                    options: [
                      { value: "loan", label: strings.t("label.itemKindLoan") },
                      { value: "pickup", label: strings.t("label.itemKindPickup") },
                      { value: "hold", label: strings.t("label.itemKindHold") }
                    ]
                    onChanged: function(v) { root.manualKind = v }
                  }

                  Item {
                    width: parent.width
                    height: Math.max(formatGroup.implicitHeight, saveManualBtn.implicitHeight)

                    ButtonGroup {
                      id: formatGroup
                      anchors.left: parent.left
                      anchors.verticalCenter: parent.verticalCenter
                      focusable: false
                      foreground: root.foreground
                      accent: root.accent
                      fontFamily: root.fontFamily
                      fontSize: Style.font.bodySmall
                      value: root.manualFormat
                      options: [
                        { value: "Physical", label: strings.t("label.formatPhysical") },
                        { value: "Libby", label: strings.t("label.formatLibby") }
                      ]
                      onChanged: function(v) { root.manualFormat = v }
                    }

                    Button {
                      id: saveManualBtn
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: strings.t("action.save")
                      bordered: true
                      selected: true
                      foreground: root.foreground
                      accent: root.accent
                      fontFamily: root.fontFamily
                      fontSize: Style.font.bodySmall
                      onClicked: {
                        lib.addManualItem(manualTitle.text, manualAuthor.text, manualDue.text, root.manualKind, root.manualFormat)
                        manualTitle.text = ""
                        manualAuthor.text = ""
                        manualDue.text = ""
                        root.showManualForm = false
                        keyCatcher.forceActiveFocus()
                      }
                    }
                  }
                }
              }
            }

            // ===============================================================
            // TAB 2: DISCOVER (Search -> Live Availability -> Topics -> GR)
            // ===============================================================
            Column {
              visible: root.activeTab === "discover"
              width: parent.width
              spacing: Style.spacing.panelGap

              Column {
                width: parent.width
                spacing: Style.spacing.sm

                PanelSectionHeader {
                  text: strings.t("section.searchLibraries")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                PlainText {
                  visible: lib.libraries.length === 0
                  width: parent.width
                  text: strings.t("empty.discoverNoLibs")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                Button {
                  visible: lib.libraries.length === 0
                  text: strings.t("action.openAccounts")
                  iconText: "󰒓"
                  bordered: false
                  background: Style.selectedFillFor(root.foreground, root.accent)
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.bodySmall
                  onClicked: root.switchTab("accounts")
                }

                Row {
                  visible: lib.libraries.length > 0
                  width: parent.width
                  spacing: Style.spacing.sm

                  TextField {
                    id: searchInput
                    width: parent.width - searchBtn.implicitWidth - Style.spacing.sm
                    placeholderText: strings.t("placeholder.search")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                    onAccepted: root.runSearch(text)
                  }

                  Button {
                    id: searchBtn
                    iconText: lib.searching ? "󰑐" : "󰍉"
                    iconSpinning: lib.searching
                    text: lib.searching ? strings.t("action.searching") : strings.t("action.search")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    enabled: !lib.searching
                    opacity: enabled ? 1.0 : 0.7
                    onClicked: root.runSearch(searchInput.text)
                  }
                }
              }

              // Cross-library Availability Results (with format filters)
              Column {
                id: resultsSection
                readonly property var fmtMeta: root.searchFormatMeta()
                readonly property var shownResults: root.filteredSearchResultsList()
                visible: lib.searching || lib.searchQuery !== ""
                width: parent.width
                spacing: Style.spacing.xs

                RowLayout {
                  width: parent.width
                  spacing: Style.spacing.sm

                  PanelSectionHeader {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("section.availability")
                      + (!lib.searching && resultsSection.shownResults.length > 0 ? " (" + Commons.I18n.formatNumber(resultsSection.shownResults.length) + ")" : "")
                      + (lib.searchQuery !== "" ? " — " + lib.searchQuery : "")
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    elide: Text.ElideRight
                  }

                  PanelActionButton {
                    id: clearSearchBtn
                    Layout.alignment: Qt.AlignVCenter
                    iconText: "󰅖"
                    tooltipText: Model.neutralizeMarkup(strings.t("action.clearSearch"), 60)
                    foreground: root.dim
                    hoverColor: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    onClicked: {
                      searchInput.text = ""
                      root.searchFormatFilter = "all"
                      lib.clearSearch()
                    }
                  }
                }

                Flow {
                  visible: !lib.searching && resultsSection.fmtMeta.multi
                  width: parent.width
                  spacing: Style.spacing.xs

                  Repeater {
                    model: [
                      { id: "all", label: strings.t("filter.all"), count: lib.searchResults.length },
                      { id: "physical", label: strings.t("filter.physical"), count: resultsSection.fmtMeta.counts.physical },
                      { id: "ebook", label: strings.t("filter.ebook"), count: resultsSection.fmtMeta.counts.ebook },
                      { id: "audiobook", label: strings.t("filter.audiobook"), count: resultsSection.fmtMeta.counts.audiobook }
                    ]
                    delegate: Button {
                      required property var modelData
                      visible: modelData.id === "all" || modelData.count > 0
                      text: modelData.id === "all"
                        ? modelData.label
                        : modelData.label + " (" + Commons.I18n.formatNumber(modelData.count) + ")"
                      selected: root.searchFormatFilter === modelData.id
                      bordered: false
                      background: Style.normalFillFor(root.foreground, root.accent)
                      foreground: root.foreground
                      accent: root.accent
                      fontFamily: root.fontFamily
                      fontSize: Style.font.caption
                      horizontalPadding: Style.spacing.md
                      verticalPadding: Style.spacing.xxs
                      onClicked: root.searchFormatFilter = modelData.id
                    }
                  }
                }

                PlainText {
                  visible: lib.searching
                  width: parent.width
                  text: strings.t("status.searching")
                  color: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                PlainText {
                  visible: !lib.searching && lib.searchQuery !== "" && lib.searchResults.length === 0
                  width: parent.width
                  text: strings.t("status.noSearchResults").arg(lib.searchQuery)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                PlainText {
                  visible: !lib.searching && lib.searchErrors.length > 0
                  width: parent.width
                  text: lib.searchErrors.join(" • ")
                  color: root.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                Repeater {
                  model: resultsSection.shownResults
                  delegate: ItemRow {
                    required property var modelData
                    readonly property var connectedLibs: root.connectedLibraryMap()
                    readonly property bool canHold: (modelData.source === "bibliocommons" || modelData.source === "vega")
                      && String(modelData.metadataId || "").indexOf("hoopla:") !== 0
                      && !!connectedLibs[modelData.library]
                    readonly property string branchTitle: root.branchDisplayName(connectedLibs[modelData.library])
                    width: parent.width
                    formatIcon: Model.formatGlyph(modelData.format, modelData.materialType)
                    title: modelData.title
                    maxTitleLines: 2
                    subtitle: [modelData.libraryName, Model.humanFormat(modelData.format, strings), modelData.callNumber, modelData.author]
                      .filter(function(x) { return x !== "" }).join(" • ")
                    badgeText: {
                      if (modelData.available) {
                        if (modelData.availableCopies === 0 && modelData.totalCopies === 0)
                          return strings.t("status.availableOnline")
                        return strings.tn("status.availableCopies", Math.max(1, modelData.availableCopies))
                          .arg(Commons.I18n.formatNumber(Math.max(1, modelData.availableCopies)))
                      }
                      if (modelData.estimatedWaitDays > 0)
                        return strings.tn("status.waitDays", modelData.estimatedWaitDays)
                          .arg(Commons.I18n.formatNumber(modelData.estimatedWaitDays))
                      return strings.tn("status.waitCopies", modelData.heldCopies)
                        .arg(Commons.I18n.formatNumber(modelData.heldCopies))
                        .arg(Commons.I18n.formatNumber(modelData.totalCopies))
                    }
                    urgency: modelData.available ? "attention" : "normal"
                    primaryLabel: canHold ? strings.t("action.placeHold") : ""
                    primaryTooltip: canHold && branchTitle !== ""
                      ? strings.t("action.placeHold") + " • " + branchTitle
                      : ""
                    openUrl: modelData.url
                    onPrimaryClicked: {
                      var branch = connectedLibs[modelData.library] ? connectedLibs[modelData.library].defaultBranch : ""
                      lib.placeHold(modelData.library, modelData.metadataId, modelData.materialType, branch)
                    }
                  }
                }
              }

              PanelSeparator { width: parent.width; foreground: root.foreground }

              // Reading Topics
              Column {
                width: parent.width
                spacing: Style.spacing.sm

                PanelSectionHeader {
                  text: strings.t("section.researchTopics")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Flow {
                  width: parent.width
                  spacing: Style.spacing.xs

                  Repeater {
                    model: lib.researchTopics
                    delegate: BorderSurface {
                      id: topicChip
                      required property string modelData
                      readonly property bool isCurrent: lib.searchQuery.toLowerCase() === modelData.toLowerCase()
                      radius: Style.cornerRadius
                      implicitWidth: topicRow.implicitWidth + Style.spacing.md * 2
                      implicitHeight: Math.max(topicText.implicitHeight, removeTopicBtn.implicitHeight) + Style.spacing.xs * 2
                      color: chipHover.containsMouse
                        ? Style.hoverFillFor(root.foreground, root.accent)
                        : (isCurrent ? Style.selectedFillFor(root.foreground, root.accent) : Style.normalFillFor(root.foreground, root.accent))
                      borderSpec: chipHover.containsMouse
                        ? Border.controlSpec("hover-cursor", root.foreground, root.accent)
                        : (isCurrent ? Border.controlSpec("selected", root.foreground, root.accent) : Border.none())

                      MouseArea {
                        id: chipHover
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.runSearch(topicChip.modelData)
                      }

                      Row {
                        id: topicRow
                        anchors.centerIn: parent
                        spacing: Style.spacing.xs

                        PlainText {
                          id: topicText
                          text: topicChip.modelData
                          color: root.foreground
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.bodySmall
                          font.bold: topicChip.isCurrent
                          anchors.verticalCenter: parent.verticalCenter
                        }

                        PanelActionButton {
                          id: removeTopicBtn
                          iconText: "󰅖"
                          tooltipText: Model.neutralizeMarkup(strings.t("action.remove") + " " + topicChip.modelData, 80)
                          foreground: root.dim
                          hoverColor: root.urgent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.caption
                          size: Math.round(Style.space(18)) | 1
                          anchors.verticalCenter: parent.verticalCenter
                          onClicked: lib.removeTopic(topicChip.modelData)
                        }
                      }
                    }
                  }
                }

                PlainText {
                  visible: lib.researchTopics.length === 0
                  width: parent.width
                  text: strings.t("empty.topics")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                Row {
                  width: parent.width
                  spacing: Style.spacing.sm

                  TextField {
                    id: topicInput
                    width: parent.width - addTopicBtn.implicitWidth - Style.spacing.sm
                    placeholderText: strings.t("placeholder.topic")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                    onAccepted: {
                      lib.addTopic(text)
                      text = ""
                      keyCatcher.forceActiveFocus()
                    }
                  }

                  Button {
                    id: addTopicBtn
                    iconText: "󰐕"
                    text: strings.t("action.add")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    onClicked: {
                      lib.addTopic(topicInput.text)
                      topicInput.text = ""
                      keyCatcher.forceActiveFocus()
                    }
                  }
                }
              }

              PanelSeparator { width: parent.width; foreground: root.foreground }

              // Goodreads Picks with batch "Check list", availability badges & filters
              Column {
                id: goodreadsSection
                readonly property var meta: root.goodreadsMeta()
                readonly property var shownBooks: root.filteredGoodreadsList()
                width: parent.width
                spacing: Style.spacing.xs

                RowLayout {
                  width: parent.width
                  spacing: Style.spacing.xs

                  PanelSectionHeader {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("section.goodreads")
                      + (goodreadsSection.meta.toBorrowCount > 0 ? " (" + Commons.I18n.formatNumber(goodreadsSection.meta.toBorrowCount) + ")" : "")
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                  }

                  Button {
                    visible: lib.libraries.length > 0 && goodreadsSection.meta.toBorrowCount > 0
                    Layout.alignment: Qt.AlignVCenter
                    iconText: lib.checkingList ? "󰑐" : "󰄬"
                    iconSpinning: lib.checkingList
                    text: lib.checkingList ? strings.t("action.checkingList") : strings.t("action.checkList")
                    tooltipText: Model.neutralizeMarkup(strings.t("tooltip.scanAvailability"), 120)
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    iconSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    enabled: !lib.checkingList
                    opacity: enabled ? 1.0 : 0.7
                    onClicked: lib.checkList()
                  }
                }

                Flow {
                  visible: (goodreadsSection.meta.availCount > 0 && goodreadsSection.meta.availCount < goodreadsSection.meta.toBorrowCount)
                    || goodreadsSection.meta.toBorrowShelves.length > 1
                    || goodreadsSection.meta.onShelfCount > 0
                    || goodreadsSection.meta.hasFavorites
                  width: parent.width
                  spacing: Style.spacing.xs

                  Button {
                    text: goodreadsSection.meta.toBorrowCount > 0
                      ? strings.t("filter.toBorrow") + " (" + Commons.I18n.formatNumber(goodreadsSection.meta.toBorrowCount) + ")"
                      : strings.t("filter.toBorrow")
                    selected: root.goodreadsShelfFilter === "all"
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: root.goodreadsShelfFilter = "all"
                  }

                  Button {
                    visible: goodreadsSection.meta.availCount > 0
                      && goodreadsSection.meta.availCount < goodreadsSection.meta.toBorrowCount
                    text: strings.t("filter.availableNow").arg(Commons.I18n.formatNumber(goodreadsSection.meta.availCount))
                    selected: root.goodreadsShelfFilter === "available"
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: root.goodreadsShelfFilter = "available"
                  }

                  Repeater {
                    model: goodreadsSection.meta.toBorrowShelves.length > 1
                      ? goodreadsSection.meta.toBorrowShelves
                      : []
                    delegate: Button {
                      required property string modelData
                      text: Model.humanShelf(modelData, strings)
                      selected: root.goodreadsShelfFilter === modelData
                      bordered: false
                      background: Style.normalFillFor(root.foreground, root.accent)
                      foreground: root.foreground
                      accent: root.accent
                      fontFamily: root.fontFamily
                      fontSize: Style.font.caption
                      horizontalPadding: Style.spacing.md
                      verticalPadding: Style.spacing.xxs
                      onClicked: root.goodreadsShelfFilter = modelData
                    }
                  }

                  Button {
                    visible: goodreadsSection.meta.onShelfCount > 0
                    text: strings.t("filter.onShelf") + " (" + Commons.I18n.formatNumber(goodreadsSection.meta.onShelfCount) + ")"
                    selected: root.goodreadsShelfFilter === "on-shelf"
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: root.goodreadsShelfFilter = "on-shelf"
                  }

                  Button {
                    visible: goodreadsSection.meta.hasFavorites
                    text: strings.t("filter.favoritesReread") + " (" + Commons.I18n.formatNumber(goodreadsSection.meta.favoritesCount) + ")"
                    selected: root.goodreadsShelfFilter === "favorite"
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: root.goodreadsShelfFilter = "favorite"
                  }
                }

                PlainText {
                  visible: lib.goodreadsBooks.length === 0
                  width: parent.width
                  text: strings.t("empty.goodreads")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                PlainText {
                  visible: lib.goodreadsBooks.length > 0 && goodreadsSection.shownBooks.length === 0
                  width: parent.width
                  text: (root.goodreadsShelfFilter === "all" && goodreadsSection.meta.onShelfCount > 0)
                    ? strings.t("empty.goodreadsAllOnShelf")
                    : strings.t("empty.goodreadsUnread")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                Repeater {
                  model: root.showAllGoodreads ? goodreadsSection.shownBooks.slice(0, 20) : goodreadsSection.shownBooks.slice(0, 4)
                  delegate: ItemRow {
                    required property var modelData
                    readonly property string shelfHit: Model.onShelfStatus(modelData.title, lib.loans, lib.holds)
                    readonly property var availInfo: (lib.bookAvailability && lib.bookAvailability[modelData.id]) || null
                    readonly property bool isFavItem: String(modelData.shelf || "").toLowerCase() === "favorite"
                    width: parent.width
                    formatIcon: availInfo && availInfo.bestFormat
                      ? Model.formatGlyph(availInfo.bestFormat, availInfo.materialType)
                      : "󰂺"
                    title: modelData.title
                    maxTitleLines: 2
                    subtitle: [modelData.author, Model.humanShelf(modelData.shelf, strings)]
                      .filter(function(x) { return x !== "" }).join(" • ")
                    badgeText: {
                      if (isFavItem) return ""
                      if (shelfHit === "loan") return strings.t("status.onShelfLoan")
                      if (shelfHit === "hold") return strings.t("status.onShelfHold")
                      if (availInfo && availInfo.availableNow) {
                        if (availInfo.bestSource === "libby" && availInfo.availableCopies <= 0)
                          return strings.t("status.libbyAvail")
                        return strings.t("status.availShort")
                          .arg(Commons.I18n.formatNumber(Math.max(1, availInfo.availableCopies)))
                          .arg(availInfo.bestLibraryName)
                      }
                      if (availInfo && availInfo.heldCopies > 0) {
                        return strings.t("status.waitShort")
                          .arg(Commons.I18n.formatNumber(availInfo.heldCopies))
                          .arg(availInfo.bestLibraryName)
                      }
                      return ""
                    }
                    urgency: (!isFavItem && (shelfHit !== "" || (availInfo && availInfo.availableNow))) ? "attention" : "normal"
                    primaryLabel: (isFavItem && modelData.author !== "")
                      ? strings.t("action.moreByAuthor")
                      : strings.t("action.check")
                    openUrl: modelData.url
                    onPrimaryClicked: root.runSearch((isFavItem && modelData.author !== "") ? modelData.author : modelData.searchQuery)
                  }
                }

                RowLayout {
                  visible: lib.effectivePrefs.goodreadsUser !== ""
                    && lib.effectivePrefs.goodreadsRss === ""
                    && lib.goodreadsToReadCount > 0
                    && !goodreadsSection.meta.hasToRead
                  width: parent.width
                  spacing: Style.spacing.sm

                  PlainText {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("label.discoverToReadHint")
                      .arg(Commons.I18n.formatNumber(lib.goodreadsToReadCount))
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }

                  Button {
                    Layout.alignment: Qt.AlignVCenter
                    iconText: "󰒓"
                    text: strings.t("action.importInAccounts")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    iconSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: {
                      root.showGoodreadsAdvanced = true
                      root.switchTab("accounts")
                      Qt.callLater(function() {
                        if (loadedRoot && loadedRoot.panelFlick && accountsGoodreadsBox) {
                          var targetY = accountsGoodreadsBox.mapToItem(contentColumn, 0, 0).y
                          var maxY = Math.max(0, loadedRoot.panelFlick.contentHeight - loadedRoot.panelFlick.height)
                          loadedRoot.panelFlick.contentY = Math.max(0, Math.min(maxY, targetY - Style.space(8)))
                        }
                      })
                    }
                  }
                }

                Button {
                  visible: goodreadsSection.shownBooks.length > 4
                  text: root.showAllGoodreads
                    ? strings.t("action.showLess")
                    : strings.t("action.showAll").arg(Commons.I18n.formatNumber(goodreadsSection.shownBooks.length))
                  bordered: false
                  background: Style.normalFillFor(root.foreground, root.accent)
                  foreground: root.foreground
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  onClicked: root.showAllGoodreads = !root.showAllGoodreads
                }
              }
            }

            // ===============================================================
            // TAB 3: ACCOUNTS (Connected Libraries, Add Library, Goodreads, Reminders)
            // ===============================================================
            Column {
              visible: root.activeTab === "accounts"
              width: parent.width
              spacing: Style.spacing.panelGap

              Column {
                width: parent.width
                spacing: Style.spacing.xs

                PanelSectionHeader {
                  text: strings.t("section.libraries")
                    + (lib.libraries.length > 0 ? " (" + Commons.I18n.formatNumber(lib.libraries.length) + ")" : "")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                BorderSurface {
                  visible: lib.libraries.length === 0
                  width: parent.width
                  implicitHeight: emptyLibsTxt.implicitHeight + Style.spacing.lg * 2
                  radius: Style.cornerRadius
                  color: Style.normalFillFor(root.foreground, root.accent)
                  borderSpec: Border.none()

                  PlainText {
                    id: emptyLibsTxt
                    anchors.fill: parent
                    anchors.margins: Style.spacing.lg
                    text: strings.t("empty.libraries")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                    wrapMode: Text.WordWrap
                    elide: Text.ElideNone
                  }
                }

                Repeater {
                  model: lib.libraries
                  delegate: BorderSurface {
                    id: libCard
                    required property var modelData
                    readonly property bool connecting: root.connectingLibrary === modelData.slug
                    property string selectedBranch: modelData.defaultBranch || ""
                    width: parent.width
                    implicitHeight: libCardCol.implicitHeight + Style.spacing.md * 2
                    radius: Style.cornerRadius
                    color: libCard.connecting
                      ? Style.selectedFillFor(root.foreground, root.accent)
                      : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.03)
                    borderSpec: libCard.connecting
                      ? Border.controlSpec("selected", root.foreground, root.accent)
                      : (cardHover.hovered ? Border.controlSpec("hover-cursor", root.foreground, root.accent) : Border.none())

                    HoverHandler { id: cardHover }

                    Rectangle {
                      visible: libCard.modelData.connected && !libCard.connecting
                      anchors.left: parent.left
                      anchors.leftMargin: Style.space(4)
                      anchors.top: parent.top
                      anchors.topMargin: Style.space(6)
                      anchors.bottom: parent.bottom
                      anchors.bottomMargin: Style.space(6)
                      width: Style.space(3)
                      radius: Style.space(1)
                      color: root.accent
                    }

                    Column {
                      id: libCardCol
                      anchors.left: parent.left
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      anchors.leftMargin: (libCard.modelData.connected && !libCard.connecting) ? Style.spacing.lg : Style.spacing.md
                      anchors.rightMargin: Style.spacing.md
                      spacing: Style.spacing.xs

                      RowLayout {
                        width: parent.width
                        spacing: Style.spacing.sm

                        Column {
                          Layout.fillWidth: true
                          spacing: Style.space(2)
                          PlainText {
                            width: parent.width
                            text: libCard.modelData.name
                            color: root.foreground
                            font.family: root.fontFamily
                            font.pixelSize: Style.font.body
                            font.bold: true
                          }
                          PlainText {
                            width: parent.width
                            text: (libCard.modelData.catalogHost || (libCard.modelData.slug + ".bibliocommons.com")) + " • "
                              + (libCard.modelData.connected ? strings.t("status.connected") : strings.t("status.notConnected"))
                              + (libCard.modelData.defaultBranch ? " • " + libCard.modelData.defaultBranch : "")
                            color: libCard.modelData.connected ? root.accent : root.dim
                            font.family: root.fontFamily
                            font.pixelSize: Style.font.caption
                          }
                        }

                        ToggleSwitch {
                          id: libToggle
                          Layout.alignment: Qt.AlignVCenter
                          trackHeight: 22
                          checked: libCard.modelData.enabled
                          foreground: root.foreground
                          accent: root.accent
                          onToggled: lib.toggleLibrary(libCard.modelData.slug, !libCard.modelData.enabled)
                        }

                        PanelActionButton {
                          visible: libCard.modelData.overdriveKey !== ""
                          Layout.alignment: Qt.AlignVCenter
                          iconText: "󰏌"
                          tooltipText: Model.neutralizeMarkup(strings.t("action.openLibby"), 60)
                          foreground: root.dim
                          hoverColor: root.foreground
                          fontFamily: root.fontFamily
                          fontSize: Style.font.bodySmall
                          onClicked: lib.openUrl("https://libbyapp.com/library/" + libCard.modelData.overdriveKey)
                        }

                        PanelActionButton {
                          id: removeLibBtn
                          Layout.alignment: Qt.AlignVCenter
                          iconText: "󰅖"
                          tooltipText: Model.neutralizeMarkup(strings.t("action.removeLibrary") + " " + libCard.modelData.name, 80)
                          foreground: root.dim
                          hoverColor: root.urgent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.bodySmall
                          onClicked: {
                            if (libCard.connecting) root.connectingLibrary = ""
                            lib.removeLibrary(libCard.modelData.slug)
                          }
                        }
                      }

                      Row {
                        spacing: Style.spacing.sm
                        Button {
                          text: libCard.modelData.connected
                            ? strings.t("action.disconnect")
                            : (libCard.connecting ? strings.t("action.cancel") : strings.t("action.connect"))
                          bordered: false
                          background: Style.normalFillFor(root.foreground, root.accent)
                          foreground: root.foreground
                          accent: root.accent
                          fontFamily: root.fontFamily
                          fontSize: Style.font.caption
                          horizontalPadding: Style.spacing.md
                          verticalPadding: Style.spacing.xxs
                          onClicked: {
                            if (libCard.modelData.connected) {
                              lib.removeAccount(libCard.modelData.slug)
                            } else if (libCard.connecting) {
                              root.connectingLibrary = ""
                              keyCatcher.forceActiveFocus()
                            } else {
                              libCard.selectedBranch = libCard.modelData.defaultBranch || ""
                              root.connectingLibrary = libCard.modelData.slug
                              Qt.callLater(function() { cardInput.forceActiveFocus() })
                            }
                          }
                        }
                      }

                      // Inline library card connection form
                      Column {
                        visible: libCard.connecting
                        width: parent.width
                        spacing: Style.spacing.sm

                        PanelSeparator { width: parent.width; foreground: root.foreground }

                        TextField {
                          id: cardInput
                          width: parent.width
                          placeholderText: strings.t("placeholder.cardNumber")
                          foreground: root.foreground
                          accent: root.accent
                          onActiveFocusChanged: root.trackFocus(activeFocus)
                        }

                        TextField {
                          id: pinInput
                          width: parent.width
                          password: true
                          placeholderText: strings.t("placeholder.pin")
                          foreground: root.foreground
                          accent: root.accent
                          onActiveFocusChanged: root.trackFocus(activeFocus)
                          onAccepted: {
                            var typedBranch = customBranchInput.text.trim()
                            var chosenBranch = typedBranch !== ""
                              ? typedBranch
                              : (libCard.modelData.branches && libCard.modelData.branches.length > 0 ? libCard.selectedBranch : "")
                            lib.saveAccount(libCard.modelData.slug, cardInput.text, pinInput.text, chosenBranch)
                            cardInput.text = ""
                            pinInput.text = ""
                            customBranchInput.text = ""
                            root.connectingLibrary = ""
                            keyCatcher.forceActiveFocus()
                          }
                        }

                        PlainText {
                          visible: libCard.modelData.branches && libCard.modelData.branches.length > 0
                          width: parent.width
                          text: strings.t("label.pickupBranch")
                          color: root.dim
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                        }

                        Flow {
                          visible: libCard.modelData.branches && libCard.modelData.branches.length > 0
                          width: parent.width
                          spacing: Style.spacing.xs

                          Repeater {
                            model: (libCard.modelData.branches || []).slice(0, 12)
                            delegate: Button {
                              required property var modelData
                              text: String(modelData.name || modelData.id || "")
                              selected: libCard.selectedBranch === String(modelData.id || "")
                              bordered: false
                              background: Style.normalFillFor(root.foreground, root.accent)
                              foreground: root.foreground
                              accent: root.accent
                              fontFamily: root.fontFamily
                              fontSize: Style.font.caption
                              horizontalPadding: Style.spacing.md
                              verticalPadding: Style.spacing.xxs
                              onClicked: libCard.selectedBranch = String(modelData.id || "")
                            }
                          }
                        }

                        TextField {
                          id: customBranchInput
                          visible: !libCard.modelData.branches || libCard.modelData.branches.length === 0 || libCard.modelData.branches.length > 12
                          width: parent.width
                          placeholderText: strings.t("placeholder.branch")
                          foreground: root.foreground
                          accent: root.accent
                          onActiveFocusChanged: root.trackFocus(activeFocus)
                        }

                        Row {
                          spacing: Style.spacing.sm
                          Button {
                            text: strings.t("action.save")
                            bordered: true
                            selected: true
                            foreground: root.foreground
                            accent: root.accent
                            fontFamily: root.fontFamily
                            fontSize: Style.font.bodySmall
                            onClicked: {
                              var typedBranch = customBranchInput.text.trim()
                              var chosenBranch = typedBranch !== ""
                                ? typedBranch
                                : (libCard.modelData.branches && libCard.modelData.branches.length > 0 ? libCard.selectedBranch : "")
                              lib.saveAccount(libCard.modelData.slug, cardInput.text, pinInput.text, chosenBranch)
                              cardInput.text = ""
                              pinInput.text = ""
                              customBranchInput.text = ""
                              root.connectingLibrary = ""
                              keyCatcher.forceActiveFocus()
                            }
                          }
                          Button {
                            text: strings.t("action.cancel")
                            bordered: false
                            background: Style.normalFillFor(root.foreground, root.accent)
                            foreground: root.foreground
                            accent: root.accent
                            fontFamily: root.fontFamily
                            fontSize: Style.font.bodySmall
                            onClicked: {
                              pinInput.text = ""
                              root.connectingLibrary = ""
                              keyCatcher.forceActiveFocus()
                            }
                          }
                        }
                      }
                    }
                  }
                }
              }

              // Add any BiblioCommons library
              Column {
                width: parent.width
                spacing: Style.spacing.sm

                PanelSectionHeader {
                  text: strings.t("section.addLibrary")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                PlainText {
                  width: parent.width
                  text: strings.t("label.libraryInputHelp")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                  elide: Text.ElideNone
                }

                Row {
                  width: parent.width
                  spacing: Style.spacing.sm
                  TextField {
                    id: newSlugInput
                    width: parent.width - addLibBtn.implicitWidth - Style.spacing.sm
                    placeholderText: strings.t("placeholder.libraryInput")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                    onAccepted: {
                      lib.addLibrary(newSlugInput.text, newNameInput.text, newOdInput.text)
                      newSlugInput.text = ""
                      newNameInput.text = ""
                      newOdInput.text = ""
                      keyCatcher.forceActiveFocus()
                    }
                  }
                  Button {
                    id: addLibBtn
                    iconText: "󰐕"
                    text: strings.t("action.add")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    onClicked: {
                      lib.addLibrary(newSlugInput.text, newNameInput.text, newOdInput.text)
                      newSlugInput.text = ""
                      newNameInput.text = ""
                      newOdInput.text = ""
                      keyCatcher.forceActiveFocus()
                    }
                  }
                }

                Button {
                  iconText: root.showLibraryOverrides ? "󰅀" : "󰅂"
                  text: strings.t("action.manualOverrides")
                  bordered: false
                  background: "transparent"
                  foreground: root.dim
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  iconSize: Style.font.caption
                  horizontalPadding: Style.spacing.xs
                  verticalPadding: Style.spacing.xxs
                  onClicked: root.showLibraryOverrides = !root.showLibraryOverrides
                }

                Row {
                  visible: root.showLibraryOverrides
                  width: parent.width
                  spacing: Style.spacing.sm
                  TextField {
                    id: newNameInput
                    width: (parent.width - Style.spacing.sm) * 0.52
                    placeholderText: strings.t("placeholder.libraryNameOpt")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                  }
                  TextField {
                    id: newOdInput
                    width: (parent.width - Style.spacing.sm) * 0.48
                    placeholderText: strings.t("placeholder.overdriveKeyOpt")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                  }
                }
              }

              PanelSeparator { width: parent.width; foreground: root.foreground }

              // Goodreads source
              Column {
                id: accountsGoodreadsBox
                width: parent.width
                spacing: Style.spacing.sm

                RowLayout {
                  width: parent.width
                  PanelSectionHeader {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("section.goodreadsSource")
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                  }
                  PlainText {
                    visible: lib.goodreadsBooks.length > 0
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.tn("status.booksCached", lib.goodreadsBooks.length)
                      .arg(Commons.I18n.formatNumber(lib.goodreadsBooks.length))
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                Row {
                  width: parent.width
                  spacing: Style.spacing.sm

                  TextField {
                    id: grUserInput
                    width: parent.width - grSaveBtn.implicitWidth - grSyncBtn.implicitWidth - Style.spacing.sm * 2
                    text: lib.effectivePrefs.goodreadsUser
                    placeholderText: strings.t("placeholder.goodreadsUser")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                    onAccepted: {
                      lib.updatePrefs({ goodreadsUser: grUserInput.text, goodreadsRss: grRssInput.text })
                      keyCatcher.forceActiveFocus()
                    }
                  }

                  Button {
                    id: grSaveBtn
                    text: strings.t("action.save")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    onClicked: {
                      lib.updatePrefs({ goodreadsUser: grUserInput.text, goodreadsRss: grRssInput.text })
                      keyCatcher.forceActiveFocus()
                    }
                  }

                  PanelActionButton {
                    id: grSyncBtn
                    iconText: "󰑐"
                    tooltipText: Model.neutralizeMarkup(strings.t("action.syncGoodreads"), 80)
                    foreground: root.foreground
                    hoverColor: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.bodySmall
                    anchors.verticalCenter: parent.verticalCenter
                    enabled: !lib.busyAction
                    onClicked: lib.syncGoodreads()
                  }
                }

                RowLayout {
                  visible: lib.effectivePrefs.goodreadsUser !== ""
                    && lib.effectivePrefs.goodreadsRss === ""
                    && lib.goodreadsToReadCount > 0
                  width: parent.width
                  spacing: Style.spacing.sm

                  PlainText {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    text: strings.t("label.toReadHint")
                      .arg(Commons.I18n.formatNumber(lib.goodreadsToReadCount))
                      .arg(strings.t("action.advancedImport"))
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }

                  Button {
                    Layout.alignment: Qt.AlignVCenter
                    iconText: "󰏌"
                    text: strings.t("action.openGoodreadsExport")
                    bordered: false
                    background: Style.normalFillFor(root.foreground, root.accent)
                    foreground: root.foreground
                    accent: root.accent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    iconSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xxs
                    onClicked: lib.openUrl("https://www.goodreads.com/review/import")
                  }
                }

                Button {
                  iconText: root.showGoodreadsAdvanced ? "󰅀" : "󰅂"
                  text: strings.t("action.advancedImport")
                  bordered: false
                  background: "transparent"
                  foreground: root.dim
                  accent: root.accent
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  iconSize: Style.font.caption
                  horizontalPadding: Style.spacing.xs
                  verticalPadding: Style.spacing.xxs
                  onClicked: root.showGoodreadsAdvanced = !root.showGoodreadsAdvanced
                }

                Column {
                  visible: root.showGoodreadsAdvanced
                  width: parent.width
                  spacing: Style.spacing.sm

                  TextField {
                    id: grRssInput
                    width: parent.width
                    text: lib.effectivePrefs.goodreadsRss
                    placeholderText: strings.t("placeholder.goodreadsRss")
                    foreground: root.foreground
                    accent: root.accent
                    onActiveFocusChanged: root.trackFocus(activeFocus)
                  }

                  Row {
                    width: parent.width
                    spacing: Style.spacing.sm
                    TextField {
                      id: csvPathInput
                      width: parent.width - importCsvBtn.implicitWidth - Style.spacing.sm
                      placeholderText: strings.t("placeholder.csvPath")
                      foreground: root.foreground
                      accent: root.accent
                      onActiveFocusChanged: root.trackFocus(activeFocus)
                    }
                    Button {
                      id: importCsvBtn
                      text: strings.t("action.importCsv")
                      bordered: false
                      background: Style.normalFillFor(root.foreground, root.accent)
                      foreground: root.foreground
                      accent: root.accent
                      fontFamily: root.fontFamily
                      fontSize: Style.font.bodySmall
                      onClicked: {
                        lib.importGoodreadsCsv(csvPathInput.text)
                        keyCatcher.forceActiveFocus()
                      }
                    }
                  }
                }
              }

              PanelSeparator { width: parent.width; foreground: root.foreground }

              // Sync & Reminders
              Column {
                width: parent.width
                spacing: Style.spacing.xs

                PanelSectionHeader {
                  text: strings.t("section.reminders")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                ToggleRow {
                  width: parent.width
                  label: strings.t("label.autoSync")
                  description: strings.t("label.autoSyncHelp")
                  checked: lib.effectivePrefs.autoSync
                  onClicked: lib.updatePrefs({ autoSync: !lib.effectivePrefs.autoSync })
                }

                ToggleRow {
                  width: parent.width
                  label: strings.t("label.notifications")
                  checked: lib.effectivePrefs.notificationsEnabled
                  onClicked: lib.updatePrefs({ notificationsEnabled: !lib.effectivePrefs.notificationsEnabled })
                }

                StepperRow {
                  width: parent.width
                  label: strings.t("label.returnWarnDays")
                  value: lib.effectivePrefs.returnWarnDays
                  minVal: 1
                  maxVal: 14
                  step: 1
                  onChanged: function(v) { lib.updatePrefs({ returnWarnDays: v }) }
                }

                StepperRow {
                  width: parent.width
                  label: strings.t("label.pickupWarnDays")
                  value: lib.effectivePrefs.pickupWarnDays
                  minVal: 1
                  maxVal: 14
                  step: 1
                  onChanged: function(v) { lib.updatePrefs({ pickupWarnDays: v }) }
                }

                StepperRow {
                  width: parent.width
                  label: strings.t("label.syncInterval")
                  value: lib.effectivePrefs.syncIntervalMinutes
                  minVal: 15
                  maxVal: 720
                  step: 15
                  onChanged: function(v) { lib.updatePrefs({ syncIntervalMinutes: v }) }
                }
              }
            }
          }
        }
      }
    }
  }

  component ItemRow: BorderSurface {
    id: rowRoot
    property string title: ""
    property string subtitle: ""
    property string badgeText: ""
    property string urgency: "normal"
    property string formatIcon: ""
    property string primaryLabel: ""
    property string primaryTooltip: ""
    property string openUrl: ""
    property string openLabel: ""
    property string extraIcon: ""
    property string extraTooltip: ""
    property string dangerIcon: ""
    property string dangerTooltip: ""
    property int maxTitleLines: 0

    signal primaryClicked()
    signal extraClicked()
    signal dangerClicked()

    readonly property color toneColor: urgency === "critical"
      ? root.urgent
      : (urgency === "attention" ? root.accent : root.foreground)

    implicitHeight: rowCol.implicitHeight + Style.spacing.sm * 2
    radius: Style.cornerRadius
    color: rowHover.hovered
      ? Style.hoverFillFor(root.foreground, root.accent)
      : (urgency === "normal"
        ? Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.025)
        : Qt.rgba(toneColor.r, toneColor.g, toneColor.b, 0.08))
    borderSpec: rowHover.hovered
      ? Border.controlSpec("hover-cursor", root.foreground, root.accent)
      : Border.none()

    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

    HoverHandler { id: rowHover }

    Rectangle {
      id: accentBar
      visible: rowRoot.urgency === "critical" || rowRoot.urgency === "attention"
      anchors.left: parent.left
      anchors.leftMargin: Style.space(4)
      anchors.top: parent.top
      anchors.topMargin: Style.space(6)
      anchors.bottom: parent.bottom
      anchors.bottomMargin: Style.space(6)
      width: Style.space(3)
      radius: Style.space(1)
      color: rowRoot.toneColor
    }

    Column {
      id: rowCol
      anchors.left: accentBar.visible ? accentBar.right : parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.spacing.md
      anchors.rightMargin: Style.spacing.md
      spacing: Style.spacing.xs

      RowLayout {
        width: parent.width
        spacing: Style.spacing.sm

        PlainText {
          visible: rowRoot.formatIcon !== ""
          Layout.alignment: Qt.AlignVCenter
          text: rowRoot.formatIcon
          color: rowRoot.urgency === "normal" ? root.dim : rowRoot.toneColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        PlainText {
          Layout.fillWidth: true
          Layout.alignment: Qt.AlignVCenter
          text: rowRoot.title
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
          wrapMode: Text.WordWrap
          maximumLineCount: rowRoot.maxTitleLines > 0 ? rowRoot.maxTitleLines : 99
          elide: Text.ElideRight
        }

        Rectangle {
          visible: rowRoot.badgeText !== ""
          Layout.alignment: Qt.AlignVCenter
          implicitWidth: badgeTxt.implicitWidth + Style.spacing.md * 2
          implicitHeight: badgeTxt.implicitHeight + Style.spacing.xxs * 2
          radius: Math.max(Style.cornerRadius, height / 2)
          color: rowRoot.urgency === "normal"
            ? Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.08)
            : Qt.rgba(rowRoot.toneColor.r, rowRoot.toneColor.g, rowRoot.toneColor.b, 0.16)

          PlainText {
            id: badgeTxt
            anchors.centerIn: parent
            text: rowRoot.badgeText
            color: rowRoot.urgency === "normal" ? root.dim : rowRoot.toneColor
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: rowRoot.urgency !== "normal"
          }
        }
      }

      RowLayout {
        width: parent.width
        spacing: Style.spacing.xs
        visible: rowRoot.subtitle !== ""
          || rowRoot.primaryLabel !== ""
          || rowRoot.openUrl !== ""
          || rowRoot.extraIcon !== ""
          || rowRoot.dangerIcon !== ""

        PlainText {
          Layout.fillWidth: true
          Layout.alignment: Qt.AlignVCenter
          text: rowRoot.subtitle
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          maximumLineCount: 1
          elide: Text.ElideRight
        }

        Button {
          visible: rowRoot.primaryLabel !== ""
          Layout.alignment: Qt.AlignVCenter
          text: rowRoot.primaryLabel
          tooltipText: Model.neutralizeMarkup(rowRoot.primaryTooltip, 100)
          bordered: false
          background: Style.normalFillFor(root.foreground, root.accent)
          foreground: root.foreground
          accent: root.accent
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          horizontalPadding: Style.spacing.md
          verticalPadding: Style.spacing.xxs
          onClicked: rowRoot.primaryClicked()
        }

        Button {
          visible: rowRoot.openUrl !== "" && rowRoot.openLabel !== ""
          Layout.alignment: Qt.AlignVCenter
          iconText: "󰏌"
          text: rowRoot.openLabel
          tooltipText: Model.neutralizeMarkup(strings.t("action.open"), 60)
          bordered: false
          background: Style.normalFillFor(root.foreground, root.accent)
          foreground: root.foreground
          accent: root.accent
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          iconSize: Style.font.caption
          horizontalPadding: Style.spacing.md
          verticalPadding: Style.spacing.xxs
          onClicked: lib.openUrl(rowRoot.openUrl)
        }

        PanelActionButton {
          visible: rowRoot.extraIcon !== ""
          Layout.alignment: Qt.AlignVCenter
          iconText: rowRoot.extraIcon
          tooltipText: Model.neutralizeMarkup(rowRoot.extraTooltip, 80)
          foreground: root.dim
          hoverColor: root.accent
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: rowRoot.extraClicked()
        }

        PanelActionButton {
          visible: rowRoot.openUrl !== "" && rowRoot.openLabel === ""
          Layout.alignment: Qt.AlignVCenter
          iconText: "󰏌"
          tooltipText: Model.neutralizeMarkup(strings.t("action.open"), 60)
          foreground: root.dim
          hoverColor: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: lib.openUrl(rowRoot.openUrl)
        }

        PanelActionButton {
          visible: rowRoot.dangerIcon !== ""
          Layout.alignment: Qt.AlignVCenter
          iconText: rowRoot.dangerIcon
          tooltipText: Model.neutralizeMarkup(rowRoot.dangerTooltip, 80)
          foreground: root.dim
          hoverColor: root.urgent
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: rowRoot.dangerClicked()
        }
      }
    }
  }

  component ToggleRow: BorderSurface {
    id: toggleRowRoot
    property string label: ""
    property string description: ""
    property bool checked: false
    signal clicked()

    implicitHeight: toggleContent.implicitHeight + Style.spacing.sm * 2
    radius: Style.cornerRadius
    color: toggleHover.hovered
      ? Style.hoverFillFor(root.foreground, root.accent)
      : Style.normalFillFor(root.foreground, root.accent)
    borderSpec: toggleHover.hovered
      ? Border.controlSpec("hover-cursor", root.foreground, root.accent)
      : Border.none()

    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

    HoverHandler { id: toggleHover }

    MouseArea {
      anchors.fill: parent
      cursorShape: Qt.PointingHandCursor
      onClicked: toggleRowRoot.clicked()
    }

    RowLayout {
      id: toggleContent
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.spacing.md
      anchors.rightMargin: Style.spacing.md
      spacing: Style.spacing.md

      Column {
        Layout.fillWidth: true
        Layout.alignment: Qt.AlignVCenter
        spacing: Style.space(2)

        PlainText {
          width: parent.width
          text: toggleRowRoot.label
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
        }

        PlainText {
          visible: toggleRowRoot.description !== ""
          width: parent.width
          text: toggleRowRoot.description
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
          elide: Text.ElideNone
        }
      }

      ToggleSwitch {
        Layout.alignment: Qt.AlignVCenter
        trackHeight: 22
        checked: toggleRowRoot.checked
        interactive: false
        foreground: root.foreground
        accent: root.accent
      }
    }
  }

  component StepperRow: RowLayout {
    id: stepRoot
    property string label: ""
    property int value: 1
    property int minVal: 1
    property int maxVal: 14
    property int step: 1
    signal changed(int nextVal)

    spacing: Style.spacing.xs

    PlainText {
      Layout.fillWidth: true
      Layout.alignment: Qt.AlignVCenter
      text: stepRoot.label
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }

    PanelActionButton {
      Layout.alignment: Qt.AlignVCenter
      iconText: "󰍴"
      bordered: true
      foreground: root.foreground
      hoverColor: root.accent
      fontFamily: root.fontFamily
      fontSize: Style.font.bodySmall
      enabled: stepRoot.value > stepRoot.minVal
      onClicked: {
        var next = Math.max(stepRoot.minVal, stepRoot.value - stepRoot.step)
        if (next !== stepRoot.value) stepRoot.changed(next)
      }
    }

    PlainText {
      Layout.alignment: Qt.AlignVCenter
      Layout.preferredWidth: Style.space(28)
      horizontalAlignment: Text.AlignHCenter
      text: Commons.I18n.formatNumber(stepRoot.value)
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
    }

    PanelActionButton {
      Layout.alignment: Qt.AlignVCenter
      iconText: "󰐕"
      bordered: true
      foreground: root.foreground
      hoverColor: root.accent
      fontFamily: root.fontFamily
      fontSize: Style.font.bodySmall
      enabled: stepRoot.value < stepRoot.maxVal
      onClicked: {
        var next = Math.min(stepRoot.maxVal, stepRoot.value + stepRoot.step)
        if (next !== stepRoot.value) stepRoot.changed(next)
      }
    }
  }
}
