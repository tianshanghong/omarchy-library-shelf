import QtQuick

// Offscreen stand-in for qs.Ui's KeyboardPanel used by tests/qml_logic.py.
// Mirrors the public API of KeyboardPanel without requiring a Wayland compositor.
Item {
  id: root

  required property Item anchorItem
  required property QtObject bar
  property var owner: null
  property bool open: false
  property bool centerOnBar: false
  property Item focusTarget: null
  property int contentWidth: 360
  property int contentHeight: 400
  property Component content: null
  property bool contentRequested: false
  readonly property Item loadedContent: contentLoader.item
  readonly property real loadedContentHeight: contentLoader.item ? contentLoader.item.implicitHeight : 0

  default property alias contentItem: contentHolder.children

  width: contentWidth
  height: contentHeight

  function ensureContent() {
    if (content) contentRequested = true
    return contentLoader.item
  }

  function fittedContentWidth(w, cap) {
    var desired = Math.max(1, Number(w) || 1)
    return Math.round(cap !== undefined && Number(cap) > 0 ? Math.min(desired, Number(cap)) : desired)
  }

  function fittedContentHeight(h, cap) {
    var desired = Math.max(1, Number(h) || 1)
    return Math.round(cap !== undefined && Number(cap) > 0 ? Math.min(desired, Number(cap)) : desired)
  }

  Item {
    id: contentHolder
    anchors.fill: parent

    Loader {
      id: contentLoader
      anchors.fill: parent
      active: !!root.content && (root.open || root.contentRequested)
      sourceComponent: root.content
    }
  }
}
