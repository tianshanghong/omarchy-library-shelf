import QtQuick
import qs.Commons
import qs.Commons as Commons

// Plain-text wrapper required by Omarchy plugin safety rules so untrusted
// library, Goodreads, or branch metadata can never trigger Qt AutoText markup.
Text {
  textFormat: Text.PlainText
  color: Commons.Color.foreground
  font.family: Style.font.family
  font.pixelSize: Style.font.body
  elide: Text.ElideRight
}
