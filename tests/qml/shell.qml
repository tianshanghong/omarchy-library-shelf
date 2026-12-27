import Quickshell
import QtQuick
import qs.Commons as Commons
import "Model.js" as Model

ShellRoot {
  Item {
    id: harness

    property int failures: 0
    function check(name, got, want) {
      if (String(got) === String(want)) {
        console.log("  ok   " + name)
      } else {
        failures++
        console.log("  FAIL " + name + ": got " + JSON.stringify(got)
                    + ", wanted " + JSON.stringify(want))
      }
    }

    function isoOffset(days) {
      var d = new Date()
      d.setDate(d.getDate() + days)
      var m = d.getMonth() + 1
      var day = d.getDate()
      return d.getFullYear() + "-" + (m < 10 ? "0" : "") + m + "-" + (day < 10 ? "0" : "") + day
    }

    Component.onCompleted: {
      console.log("theme palette")
      var fg = Commons.Color.foreground
      check("foreground matches Commons.Color.foreground",
            String(Qt.rgba(barPanel.foreground.r, barPanel.foreground.g, barPanel.foreground.b, 1)),
            String(Qt.rgba(fg.r, fg.g, fg.b, 1)))

      console.log("markup and URL safety")
      var tracker = '<img src="https://example.invalid/tracker">Clean <b>Title</b> &lt;a href="https://evil.invalid"&gt;bad&lt;/a&gt;'
      var safeTitle = Model.neutralizeMarkup(tracker, 200)
      check("neutralizeMarkup removes angle brackets", safeTitle.indexOf("<") === -1 && safeTitle.indexOf(">") === -1, true)
      check("neutralizeMarkup drops tracker host", safeTitle.indexOf("example.invalid") === -1 && safeTitle.indexOf("evil.invalid") === -1, true)
      check("neutralizeMarkup keeps visible text", safeTitle, "Clean Title bad")

      check("safeExternalUrl accepts BiblioCommons", Model.safeExternalUrl("https://seattle.bibliocommons.com/v2/record/S30C1"), "https://seattle.bibliocommons.com/v2/record/S30C1")
      check("safeExternalUrl accepts iiivega", Model.safeExternalUrl("https://demo.na1.iiivega.com/search/card?id=fg1"), "https://demo.na1.iiivega.com/search/card?id=fg1")
      check("safeExternalUrl accepts Libby", Model.safeExternalUrl("https://libbyapp.com/shelf/loans"), "https://libbyapp.com/shelf/loans")
      check("safeExternalUrl blocks http", Model.safeExternalUrl("http://seattle.bibliocommons.com/"), "")
      check("safeExternalUrl blocks javascript", Model.safeExternalUrl("javascript:alert(1)"), "")
      check("safeExternalUrl blocks unknown host", Model.safeExternalUrl("https://evil.invalid/x"), "")
      check("safeExternalUrl accepts configured custom host via extraHosts", Model.safeExternalUrl("https://catalog.examplelibrary.org/search/card?id=fg1", { "catalog.examplelibrary.org": true }), "https://catalog.examplelibrary.org/search/card?id=fg1")
      check("safeExternalUrl blocks unconfigured custom host", Model.safeExternalUrl("https://other.examplelibrary.org/search/card?id=fg1", { "catalog.examplelibrary.org": true }), "")

      console.log("locale date formatting, formats & helpers")
      var formatted = Model.formatDateLocale("2026-12-05", Qt.locale("en_US"), Locale.ShortFormat)
      check("formatDateLocale produces locale-formatted string (not raw ISO)", formatted.length > 0 && formatted !== "2026-12-05", true)
      check("isoDateOffset formats 7 days ahead", Model.isoDateOffset(7, Date.now()).length, 10)
      check("humanFormat maps BK to Book", Model.humanFormat("BK", testStrings), "Book")
      check("humanFormat maps EBOOK to eBook", Model.humanFormat("EBOOK", testStrings), "eBook")
      check("humanShelf maps favorite", Model.humanShelf("favorite", testStrings), "Favorite")
      check("humanShelf maps currently-reading", Model.humanShelf("currently-reading", testStrings), "Currently reading")
      check("formatCategory detects ebook", Model.formatCategory("EBOOK", "DIGITAL"), "ebook")
      check("formatCategory detects audiobook", Model.formatCategory("EAUDIOBOOK", "DIGITAL"), "audiobook")
      check("formatCategory detects physical", Model.formatCategory("BK", "PHYSICAL"), "physical")
      check("formatGlyph ebook vs audio vs book", Model.formatGlyph("EBOOK", "DIGITAL") !== Model.formatGlyph("BK", "PHYSICAL"), true)
      check("formatFines formats dollar amount", Model.formatFines(1.5), "$1.50")
      check("formatFines empty on zero", Model.formatFines(0), "")

      console.log("service snapshot, trip summaries & panel UI")
      var svc = barPanel.service
      var dueTomorrow = isoOffset(1)
      var dueLater = isoOffset(12)
      var readyToday = isoOffset(0)
      var resumeDate = isoOffset(14)
      var snapshot = {
        ok: true,
        libraries: [
          { slug: "seattle", provider: "bibliocommons", catalogHost: "seattle.bibliocommons.com", name: "The Seattle Public Library", shortName: "SPL", overdriveKey: "seattle", defaultBranch: "CEN", branches: [{ id: "CEN", name: "Central Library" }], enabled: true, custom: false, connected: true },
          { slug: "tpl", name: "Toronto Public Library", shortName: "TPL", overdriveKey: "toronto", defaultBranch: "TRL", branches: [], enabled: true, custom: false, connected: false },
          { slug: "demo", provider: "vega", catalogHost: "catalog.examplelibrary.org", name: "Example Public Library", shortName: "Example", overdriveKey: "", defaultBranch: "MAIN", branches: [{ id: "MAIN", name: "Main <b>Branch</b>" }], enabled: true, custom: true, connected: false }
        ],
        loans: [
          {
            id: "seattle:checkout:1",
            checkoutId: "1",
            metadataId: "S30C1",
            library: "seattle",
            libraryName: "SPL",
            title: '<img src="https://example.invalid/tracker">Designing Data-Intensive Applications',
            author: "Martin Kleppmann",
            dueDate: dueTomorrow,
            status: "CHECKED_OUT",
            materialType: "PHYSICAL",
            format: "BK",
            timesRenewed: 1,
            fines: 0.75,
            canRenew: false,
            hasReaderUrl: false,
            url: "https://seattle.bibliocommons.com/v2/record/S30C1"
          },
          {
            id: "seattle:checkout:2",
            checkoutId: "2",
            metadataId: "S30C4",
            library: "seattle",
            libraryName: "SPL",
            title: "Project Hail Mary",
            author: "Andy Weir",
            dueDate: dueLater,
            status: "CHECKED_OUT",
            materialType: "DIGITAL",
            format: "EAUDIOBOOK",
            timesRenewed: 0,
            fines: 0,
            canRenew: false,
            hasReaderUrl: true,
            url: "https://libbyapp.com/shelf/loans"
          }
        ],
        holds: [
          {
            id: "seattle:hold:2",
            holdId: "2",
            metadataId: "S30C2",
            library: "seattle",
            libraryName: "SPL",
            title: "Antifragile",
            author: "Nassim Taleb",
            status: "READY_FOR_PICKUP",
            expiryDate: readyToday,
            holdsPosition: 0,
            previousPosition: 0,
            pickupBranch: "Central Library",
            materialType: "PHYSICAL",
            format: "BK",
            canCancel: true,
            canSuspend: false,
            isSuspended: false,
            suspendEndDate: "",
            url: "https://seattle.bibliocommons.com/v2/record/S30C2"
          },
          {
            id: "seattle:hold:3",
            holdId: "3",
            metadataId: "S30C3",
            library: "seattle",
            libraryName: "SPL",
            title: "The Pragmatic Programmer",
            author: "David Thomas",
            status: "NOT_YET_AVAILABLE",
            expiryDate: "",
            holdsPosition: 4,
            previousPosition: 7,
            pickupBranch: "Central Library",
            materialType: "PHYSICAL",
            format: "BK",
            canCancel: true,
            canSuspend: true,
            isSuspended: false,
            suspendEndDate: "",
            url: "https://seattle.bibliocommons.com/v2/record/S30C3"
          },
          {
            id: "tpl:hold:4",
            holdId: "4",
            metadataId: "T4",
            library: "tpl",
            libraryName: "TPL",
            title: "Deep Work",
            author: "Cal Newport",
            status: "SUSPENDED",
            expiryDate: "",
            holdsPosition: 9,
            previousPosition: 0,
            pickupBranch: "Reference Library",
            materialType: "PHYSICAL",
            format: "BK",
            canCancel: true,
            canSuspend: true,
            isSuspended: true,
            suspendEndDate: resumeDate,
            url: "https://tpl.bibliocommons.com/v2/record/T4"
          }
        ],
        manualItems: [],
        goodreadsBooks: [
          { id: "gr:1", title: "Designing Data-Intensive Applications: Big Ideas", author: "Martin Kleppmann", shelf: "currently-reading", rating: 5, url: "https://www.goodreads.com/book/show/23463279", searchQuery: "Designing Data-Intensive Applications Martin Kleppmann" },
          { id: "gr:2", title: "Staff Engineer", author: "Will Larson", shelf: "to-read", rating: 0, url: "https://www.goodreads.com/book/show/56481725", searchQuery: "Staff Engineer Will Larson" },
          { id: "gr:fav", title: "Finished Favorite Book", author: "Favorite Author", shelf: "favorite", rating: 5, url: "https://www.goodreads.com/book/show/999", searchQuery: "Finished Favorite Book" }
        ],
        goodreadsToReadCount: 120,
        bookAvailability: {
          "gr:2": {
            checkedAt: new Date().toISOString(),
            availableNow: true,
            bestSource: "bibliocommons",
            bestLibrary: "seattle",
            bestLibraryName: "SPL",
            bestFormat: "BK",
            availableCopies: 2,
            totalCopies: 4,
            heldCopies: 0,
            estimatedWaitDays: 0,
            metadataId: "S30C9",
            materialType: "PHYSICAL",
            url: "https://seattle.bibliocommons.com/v2/record/S30C9"
          }
        },
        researchTopics: ["Distributed Systems"],
        prefs: { goodreadsUser: "123456-reader", goodreadsRss: "", returnWarnDays: 3, pickupWarnDays: 2, autoSync: true, syncIntervalMinutes: 60, notificationsEnabled: true },
        lastSync: new Date().toISOString(),
        goodreadsError: "<b>Goodreads</b> profile blocked (HTTP 202)"
      }

      check("applyStatus accepts snapshot", svc.applyStatus(JSON.stringify(snapshot)), true)
      check("goodreadsError neutralizes markup and stays separate from lastError", svc.goodreadsError + "|" + svc.lastError, "Goodreads profile blocked (HTTP 202)|")
      check("urgentCount includes ready hold + due soon loan", barPanel.urgentCount, 2)
      check("urgencyLevel is critical when due <= 1 day", barPanel.urgencyLevel, "critical")
      check("loan title in model is neutralized", svc.loans[0].title, "Designing Data-Intensive Applications")
      check("loan carries fines and hasReaderUrl", svc.loans[0].fines + ":" + svc.loans[1].hasReaderUrl, "0.75:true")
      check("hold carries previousPosition and isSuspended", svc.holds[1].previousPosition + ":" + svc.holds[2].isSuspended, "7:true")
      check("goodreadsToReadCount stored", svc.goodreadsToReadCount, 120)
      check("bookAvailability parsed", svc.bookAvailability["gr:2"].availableNow, true)
      check("tripSummaries detects library with ready + due soon", barPanel.tripList.length, 1)
      check("activeShelfLibs finds two libraries", barPanel.activeShelfLibs.length, 2)
      check("autoSyncActive enabled when card connected", svc.autoSyncActive, true)
      check("onShelfStatus matches active loan", Model.onShelfStatus(svc.goodreadsBooks[0].title, svc.loans, svc.holds), "loan")
      check("onShelfStatus ignores short strings", Model.onShelfStatus("Go", svc.loans, svc.holds), "")
      check("vega library provider and catalogHost preserved", svc.libraries[2].provider + ":" + svc.libraries[2].catalogHost, "vega:catalog.examplelibrary.org")
      check("parseStatus neutralizes branch name markup", svc.libraries[2].branches[0].name, "Main Branch")
      check("svc openUrl allows configured vega host? check safeExternalUrl", Model.safeExternalUrl("https://catalog.examplelibrary.org/search/card?id=1", svc._libraryHostsMap()), "https://catalog.examplelibrary.org/search/card?id=1")
      var vegaSearchParsed = Model.parseSearch(JSON.stringify({ ok: true, query: "Test", results: [{ source: "vega", library: "demo", libraryName: "Example", metadataId: "123", title: "Book", author: "Author", format: "BK", materialType: "PHYSICAL", available: true, availableCopies: 1, totalCopies: 2, heldCopies: 0, callNumber: "QA 1", url: "https://catalog.examplelibrary.org/search/card?id=fg1" }], errors: [] }), svc._libraryHostsMap())
      check("parseSearch preserves configured vega record URL", vegaSearchParsed.results[0].url, "https://catalog.examplelibrary.org/search/card?id=fg1")

      var dueSoonSummary = Model.computeSummary([
        { id: "s:1", library: "seattle", title: "Due Soon", dueDate: dueTomorrow, canRenew: true, isManual: false },
        { id: "s:2", library: "seattle", title: "Fresh", dueDate: dueLater, canRenew: true, isManual: false },
        { id: "m:1", library: "manual", title: "Manual", dueDate: dueTomorrow, canRenew: true, isManual: true }
      ], [], svc.libraries, { returnWarnDays: 3 }, Date.now())
      check("dueSoonRenewableCount excludes far-future and manual loans", dueSoonSummary.dueSoonRenewableCount, 1)
      check("renewableCount still counts both real renewable loans", dueSoonSummary.renewableCount, 2)
      svc.loans = [
        { id: "seattle:c1", checkoutId: "c1", library: "seattle", libraryName: "SPL", title: "Soon A", dueDate: dueTomorrow, canRenew: true, isManual: false, status: "CHECKED_OUT", materialType: "PHYSICAL", format: "BK" },
        { id: "tpl:c2", checkoutId: "c2", library: "tpl", libraryName: "TPL", title: "Soon B", dueDate: dueTomorrow, canRenew: true, isManual: false, status: "CHECKED_OUT", materialType: "PHYSICAL", format: "BK" },
        { id: "seattle:c3", checkoutId: "c3", library: "seattle", libraryName: "SPL", title: "Fresh C", dueDate: dueLater, canRenew: true, isManual: false, status: "CHECKED_OUT", materialType: "PHYSICAL", format: "BK" }
      ]
      check("filteredDueSoonRenewableCount sees both due-soon loans across libraries", barPanel.filteredDueSoonRenewableCount, 2)
      barPanel.shelfLibraryFilter = "seattle"
      check("filteredDueSoonRenewableCount respects shelfLibraryFilter", barPanel.filteredDueSoonRenewableCount, 1)
      barPanel.shelfLibraryFilter = ""
      svc.applyStatus(JSON.stringify(snapshot))

      barPanel.openPanel()
      check("panel opens", barPanel.opened, true)
      check("loadedContent instantiated", !!barPanel.loadedRoot, true)

      svc.searchQuery = "Staff Engineer"
      svc.searchResults = [
        {
          source: "bibliocommons", library: "seattle", libraryName: "SPL", overdriveKey: "seattle",
          metadataId: "S30C9", title: "Staff Engineer", author: "Will Larson",
          format: "BK", materialType: "PHYSICAL", available: true, availableCopies: 2,
          totalCopies: 4, heldCopies: 0, estimatedWaitDays: 0, callNumber: "658 LAR",
          url: "https://seattle.bibliocommons.com/v2/record/S30C9"
        },
        {
          source: "libby", library: "seattle", libraryName: "SPL (Libby)", overdriveKey: "seattle",
          metadataId: "OD1", title: "Staff Engineer", author: "Will Larson",
          format: "EBOOK", materialType: "DIGITAL", available: true, availableCopies: 1,
          totalCopies: 2, heldCopies: 0, estimatedWaitDays: 0, callNumber: "",
          url: "https://libbyapp.com/library/seattle/generated-0/page-1/OD1"
        }
      ]
      barPanel.switchTab("discover")
      check("switchTab switches to discover", barPanel.activeTab, "discover")
      check("default To borrow excludes on-shelf and finished favorites", barPanel.filteredGoodreadsList().length, 1)
      barPanel.goodreadsShelfFilter = "on-shelf"
      check("on-shelf filter shows active borrowed picks", barPanel.filteredGoodreadsList().length, 1)
      barPanel.goodreadsShelfFilter = "favorite"
      check("favorite filter shows finished favorite when selected", barPanel.filteredGoodreadsList().length, 1)
      barPanel.goodreadsShelfFilter = "all"
      check("searchFormatMeta detects multiple formats", barPanel.searchFormatMeta().multi, true)
      barPanel.searchFormatFilter = "ebook"
      check("format filter narrows search results", barPanel.filteredSearchResultsList().length, 1)
      svc.clearSearch()
      check("clearSearch resets query and results", svc.searchQuery + ":" + svc.searchResults.length, ":0")
      barPanel.switchTab("accounts")
      check("switchTab switches to accounts", barPanel.activeTab, "accounts")
      svc.applyStatus(JSON.stringify({ ok: false, error: "Place hold failed: pickup branch missing" }))
      check("failed action flashes actionIsError without setting lastError", svc.actionIsError + ":" + svc.actionMessage + ":" + svc.lastError, "true:Place hold failed: pickup branch missing:")
      svc.lastError = "seattle: stale error"
      svc.dismissNotice()
      check("dismissNotice clears actionMessage, lastError, and actionIsError", svc.actionMessage + ":" + svc.lastError + ":" + svc.actionIsError, "::false")
      svc.enqueueStdin("update-prefs", { returnWarnDays: 5 })
      check("unified mutation queue serializes stdin behind clear-error", svc.busyAction + ":" + svc._mutQueue.length + ":" + (svc._mutQueue[0] ? svc._mutQueue[0].kind : ""), "true:1:stdin")
      svc.sync(false, false)
      svc.sync(false, false)
      check("sync queues behind active mutation and coalesces duplicates", svc.syncing + ":" + svc._mutQueue.length + ":" + (svc._mutQueue[1] ? svc._mutQueue[1].kind : ""), "true:2:sync")
      var revNew = JSON.parse(JSON.stringify(snapshot))
      revNew.stateRevision = 5
      revNew.prefs.returnWarnDays = 6
      check("applyStatus accepts newer stateRevision", svc.applyStatus(JSON.stringify(revNew)), true)
      check("stateRevision updated to 5", svc.stateRevision, 5)
      var revStale = JSON.parse(JSON.stringify(snapshot))
      revStale.stateRevision = 4
      revStale.prefs.returnWarnDays = 2
      svc.applyStatus(JSON.stringify(revStale))
      check("stale stateRevision snapshot does not overwrite newer prefs", svc.stateRevision + ":" + svc.effectivePrefs.returnWarnDays, "5:6")
      var discPartialFail = {
        ok: false,
        stateRevision: 6,
        error: "Disconnected SPL, but failed to clear keyring credentials: keyring locked",
        actionMessage: "Disconnected SPL, but failed to clear keyring credentials: keyring locked",
        actionOk: false,
        libraries: [
          { slug: "seattle", provider: "bibliocommons", catalogHost: "seattle.bibliocommons.com", name: "The Seattle Public Library", shortName: "SPL", overdriveKey: "seattle", defaultBranch: "CEN", branches: [], enabled: true, custom: false, connected: false }
        ],
        loans: [],
        holds: [],
        manualItems: [],
        goodreadsBooks: [],
        goodreadsToReadCount: 0,
        bookAvailability: {},
        researchTopics: [],
        prefs: snapshot.prefs,
        lastSync: snapshot.lastSync,
        lastGoodreadsSync: "",
        goodreadsError: "",
        lastError: ""
      }
      check("partial-failure disconnect payload returns false", svc.applyStatus(JSON.stringify(discPartialFail)), false)
      check("partial-failure disconnect applies wiped state and revision", svc.stateRevision + ":" + svc.loans.length + ":" + svc.holds.length + ":" + svc.libraries[0].connected, "6:0:0:false")
      check("partial-failure disconnect surfaces persistent error banner", svc.actionIsError + ":" + (svc.actionMessage.indexOf("keyring locked") !== -1), "true:true")
      var revZero = JSON.parse(JSON.stringify(snapshot))
      revZero.stateRevision = 0
      svc.applyStatus(JSON.stringify(revZero))
      check("legacy stateRevision 0 snapshot cannot overwrite disconnected state", svc.stateRevision + ":" + svc.loans.length, "6:0")
      svc.flash("Held at SPL", false)
      check("success flash clears actionIsError", svc.actionIsError + ":" + svc.actionMessage, "false:Held at SPL")
      barPanel.trackFocus(true)
      check("anyInputFocused true when tracked", barPanel.anyInputFocused, true)
      barPanel.trackFocus(false)
      check("anyInputFocused false when blurred", barPanel.anyInputFocused, false)
      barPanel.switchTab("shelf")
      check("switchTab switches back to shelf", barPanel.activeTab, "shelf")

      barPanel.close()
      check("panel closes", barPanel.opened, false)

      console.log(failures === 0 ? "ALL OK" : failures + " FAILED")
      Qt.exit(failures === 0 ? 0 : 1)
    }
  }

  Commons.Translations {
    id: testStrings
    directory: Qt.resolvedUrl("i18n")
  }

  BarPanel {
    id: barPanel
  }
}
