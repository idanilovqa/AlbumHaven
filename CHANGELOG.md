# Changelog

## 0.12.245 - 2027-01-02

- The first scan of a new library finishes sooner, and saving tags or covers no longer waits up to 40 seconds at its end.
- Saving tags, joining or splitting albums of an artist with many connected albums now updates only the gallery entries that changed, instead of writing all of them again.
- Light themes: on a switch with two words, such as Grouped and Flat, the word that is not selected is now easy to read.
- When something cannot be saved, the error message now shows at once, even when the page has no free spot for it. Before, it could stay hidden.
- Tests: the phone case that holds a finger on the gallery waits for the page that is already on its way.
- Tests: the phone case that returns to a playing song judges when the song was drawn.

## 0.12.244 - 2027-01-01

- Covers: a cover you chose is no longer lost when its drive or network folder does not answer during a scan. If the file was really gone and comes back unchanged, the album shows it again; if you rename the album's folder, the cover moves along.
- Covers: albums that already lost a chosen cover this way get it back if the same picture is still in the album's own folder. The app looks for it once, in the background.
- Saving tags while a scan stores many changed albums now usually waits about half a second instead of one to two seconds.
- A first scan of a new library shows its first albums sooner.
- Searching while a new library's first scan is running is faster.
- If the library changes while the app is starting, it now finishes preparing artist relations by itself instead of stopping with an error.
- The "Can't connect to the server" screen is now black, with the message and a Retry button shaped like a record. The record grows when you point at it or press it, and turns once on a click.
- Opening an album before its details have loaded now shows the cover already on screen instead of requesting it again.
- Phone: when a song in the queue no longer exists, the app skips it and plays the next one. Before, one missing song kept the whole queue from playing.
- The Last.fm total on an open Integrations page now counts a listen as soon as it is scrobbled, instead of only after the page is opened again.
- Tests: a measure over its target also records what the computer and the server did meanwhile.

## 0.12.243 - 2026-12-30

- Removing a folder with thousands of songs while the app is running no longer holds up the library for many seconds.
- Edit Tags: a save after the app stood idle for a while is quicker.
- Titles, performers and start times of CUE tracks saved while a library scan runs are no longer undone in the app by that scan. A CUE sheet removed while a scan runs no longer comes back.
- Tests: on GitHub's Windows machines, a test's browser keeps its temporary profile on the work drive, and the artist-family measurement also records when the found gallery is on screen.

## 0.12.242 - 2026-12-30

- When the app cannot load at all, its start screen says "Can't connect to the server" and has a Retry button. It also keeps trying on its own and opens as soon as the server answers.
- Phone: the "Offline" and "Server unavailable" line at the top goes away by itself shortly after the server answers in time again.
- Phone: the app no longer says "Server unavailable" while the server is only slow to confirm the account.
- Phone: opening the app without the server when nothing saved can be shown (signed out, or the saved library is over a week old) shows "Can't connect to the server" with Retry, not Android's error page.
- Phone: holding a button down no longer selects its label and opens Android's Copy and Share menu.
- Tests: the Android tests against the real server take less of the test phone's processor, start each class with the network back, and record a lost connection.

## 0.12.240 - 2026-12-30

- Player: the Space key now always pauses and resumes the song, also after a button was clicked. In a text field it still types a space. The album art no longer stays highlighted after a click.
- If the app stops during a tag save and the songs are moved before the next start, the save is now settled on the moved songs. A save that is finished late never replaces tags changed since; only when another program wrote exactly the value the save asked for can the app not tell the two apart.
- Edit Queue: a failed save that the app finishes later leaves the queue by itself. When another program changed the song in between, the entry stays until it is discarded.
- Saving a cover while the same album's tags are being saved no longer fails because the two saves block each other.

## 0.12.239 - 2026-12-30

- Gallery: it no longer scrolls behind Album Details, Settings, Edit Tags, Cover Look Up, Loose Tracks, a full-size cover or a confirmation, and it is at its place when the window closes.
- Phone: after a confirmation such as "Keep editing" is closed, the app no longer takes a window for open.
- A song or an album keeps its ratings, loves, plays and chosen cover when its files or folder are moved or renamed outside the app. A changed title or artist in the tags is not covered yet. A cover follows only when the picture in the new folder is the same one.
- Edit Tags: when a save fails partway, each song that was already changed gets back the tags it had.
- After a start or a reconnected drive, the app reads only the albums that changed, and a save waits only for the album it touches.
- The first cover from the web after a start no longer waits for the security certificates to load.

## 0.12.238 - 2026-12-29

- Phone: after a return to the app on a slow phone, the player shows the time the song is at now, not the time it was at a second or two before. This needs the new version of the Android app.
- Phone and tablet: a tap no longer flashes the browser's own highlight colour on any control, on the sign-in and password pages too.
- Album details: the buttons at the top stay in place while the window refreshes after a save, so a click on Close no longer misses.
- Edit Tags: an Album Rating can now be saved on an album that is one file with a CUE sheet.
- Gallery: albums found by a quick scan no longer stay missing when something is saved at the same moment.

## 0.12.237 - 2026-12-29

- Tests only, no change to the app: a local test run on Windows no longer shows an empty white panel over the screen. Chrome's hidden test windows open off the screen; CI, headed and debug runs are unchanged. The check that cover lookup diagnostics run side by side no longer depends on how fast the machine is.

## 0.12.236 - 2026-12-29

- Edit Tags: when files were renamed or replaced after the editor was opened, a save no longer writes into another song. The app says that nothing was saved and reads the files again.
- A tag saved while the app reads through the library is no longer shown with its old value afterwards.
- Edit Tags opens a folder also when a file disappears from it while it is being read.
- A tag save that was interrupted, and whose files were all deleted afterwards, no longer stops the app's recovery at every start.
- Repair Album: a title or an album artist whose letters were read wrongly is now corrected in the files too, not only on the screen.
- Repair Album: a title you have corrected with another program in the meantime stays as you wrote it, and the app reads the file again.
- An album that was stored under a wrongly read name takes the right one the next time its files are read or saved. Its cover, rating and versions stay with it, and no second album appears.
- Gallery: a change made by a scan or on another device shows right away while covers are being searched, not only when the search has ended.

## 0.12.235 - 2026-12-28

- Gallery: when another gallery view is chosen while more albums are loading, the albums that were on their way are asked for again instead of staying away until the next scroll.

## 0.12.234 - 2026-12-28

- Covers: when automatic covers have been found, an open artist page or search reads only the changed albums' covers instead of loading the whole page again.
- Covers: a cover the app found by itself while it looks through a music folder is no longer replaced by the older one, as long as the album's files have not changed.
- While the app looks through a whole music folder for changes, saving no longer waits for minutes. A tag save in that folder can still wait for some seconds.
- Looking through a whole music folder for changes takes less than half the time when little has changed.
- Problematic Files: the list keeps its place after a repair.
- Phone: the menu icon and the back arrow stand level with the title.
- Settings: while the list of problematic files loads, album preloads that have not been sent yet wait for it. A click on an album never waits.

## 0.12.233 - 2026-12-27

- Android: when you come back to the app after music played in the background, the player shows the current song and time at once. Before, it ran through every song and position played in the meantime. If the album has ended, its last song stands there as finished.
- If the app could not reach its database right after a start, it stopped looking for changes in your music folders until the next restart. It now goes on.
- Android: coming back after a long time away no longer freezes the page or loads it again because of those old positions.

## 0.12.232 - 2026-12-27

- Server: FastAPI 0.168.5 and Starlette 1.11.2, the current versions of the web framework.
- Server: a request whose Host header is not one plain name or address is refused, and access is always decided from the page that answers.
- Server: very long lists of byte ranges are ignored, and the size of a JSON request is limited: 64 KB before sign-in, 48 MB after.
- Covers: images from the web are fetched from public addresses only and shown only when they are real pictures (JPEG, PNG, GIF, WebP, AVIF and similar). SVG files are no longer accepted.
- Covers: a proxy set only in the Windows settings is no longer used for these images; one set in the environment still is. A proxy or image server on your own network must be named in `ALBUM_HAVEN_OUTBOUND_PRIVATE_HOSTS` (see `.env.example`).
- Server: every page tells the browser that no other site may show it in a frame. `ALBUM_HAVEN_HSTS_SECONDS` can also tell browsers to use only HTTPS; it is off by default.
- Last.fm: with `ALBUM_HAVEN_SECRETS_KEY` set, connections are saved encrypted, and those saved earlier are encrypted at the next start. Keep the key: without it, accounts must connect Last.fm again.
- Settings: where the server names the folders open to the library (`ALBUM_HAVEN_LIBRARY_BROWSE_BASES`), a new library folder must be inside one of them. Folders saved earlier stay.
- Sign-in: wrong passwords from one IPv6 connection are counted together.
- Server: `MUSIC_APP_HOST` sets the address it listens on, and the sign-in secret can be replaced without breaking open pages (`ALBUM_HAVEN_AUTH_HMAC_PREVIOUS_SECRET`).
- Server: the old address `/refresh`, which started a scan when opened, is gone. The app's own scan buttons are unchanged.
- Android: the page inside the Sandbox app can no longer be inspected over USB. Debug builds still allow it.
- Server: the Python packages are pinned to the versions the tests run on.
- Start of the app: a memory clean-up a few seconds after a start no longer holds up a page opened at that moment.

## 0.12.231 - 2026-12-27

- Galleries: when nothing in the library has changed for a day, an open page no longer loads its whole view again on opening and every 25 seconds after that.
- Start of the app: the browser loads about 160 KB less, because the script it gets no longer carries comments.
- Cover previews: moving them to another folder can no longer delete them when the old and new folder are really the same place, or when one lies inside the other.
- Android: music goes on when the network changes just as the app sends a request, and a seek or the next song pressed at that moment is no longer lost.

## 0.12.230 - 2026-12-27

- Full rescan: at its end only the albums that changed are written into the gallery. Before, one change wrote every album again, so the app answers sooner while a rescan finishes.
- Full rescan: the artist connections are saved in small portions, so searches and pages beside it wait less.
- Full rescan: an artist's album count in the gallery is corrected if it was wrong.
- Saving the playback position and opening Problematic Files no longer wait while the app catches up on the changes of a whole library folder.
- Edit Tags: a save no longer sets off a recalculation of the whole gallery while an earlier change is still being worked in.
- Covers: an album without a cover is also searched without the edition in its title, such as "Deluxe Edition". A manual lookup asks for that title last.
- Covers: the Bandcamp search opens only pages that can be the album, and keeps a cover it has found when a later page takes too long.
- Covers: the first automatic search after a start no longer loses seconds of its search time to preparing the secure connection.
- Covers: a search with nothing found is tried again after 12 hours, or after one hour when a provider failed.
- Covers: an album folder without a picture takes the front cover from its "Scans" folder when that picture is nearly square. Albums whose files did not change get it with the next Full Rescan.
- Start: old album exclusions are looked up directly. Before, every album was read for them.
- Android: an app update that Android saved under another name installs, and an unfinished download left behind is removed.
- Playback: a song you start right after reloading the page goes on where it stopped, also when you press Play very early.

## 0.12.229 - 2026-12-27

- Phones: the header's title and the line under it stand in the same place on every screen.

## 0.12.228 - 2026-12-27

- Full rescan: the scan lets pages and presses go first while it loads the stored files, groups them into albums and saves what it found. Before, a small request could wait about a second for it. A few single waits of up to about six tenths of a second remain in each rescan.
- Covers: a cover you choose while the app is saving an automatic one for the same album stays. Before, the automatic one could replace it.
- Full rescan in the separate background worker: the scan steps aside for pages again and reads the stored files once.
- Full rescan in the separate background worker: the app knows that a scan has ended also when the worker's message about it does not arrive, and galleries and searches no longer take over part of the scan's work while it runs.
- Tests: the time a small request takes during a full rescan now has limits of its own, one set for each step of the scan.

## 0.12.227 - 2026-12-26

- Edit Tags: a save now waits about three seconds for a file that another program holds, such as a virus scanner. Before, it failed at once.
- Edit Tags: when a write stops in the middle of a file, nothing more is written into that file. The message names it and asks you to check that it still plays; the other files are put back.
- Edit Tags: the same holds after the app was stopped during a save. A file that may be only half written is left alone at the next start, and Log History says why. A file another program changed in between is left alone and named too.
- Full rescan: the list of stored files is read page by page through its index. Before, every page read all files of the library's folders.
- Full rescan in the separate background worker: closing the app while the scan groups the stored files into albums no longer waits until all of them are grouped.
- Saves and galleries that touch hundreds of artist names look up their aliases faster.
- Log: a wait for the library's write lock names the work that waited.
- Tests: a tap in the Android tests can no longer turn into a long press.

## 0.12.226 - 2026-12-26

- Saved library: a page opened from the saved copy now always has the script that says "Offline" and refuses edits, also when the browser cannot load it. An artist never opened before says by name that it cannot load; before, the saved library could show in its place.
- Saved library: a page from the saved copy accepts no edits until that script runs. If it never runs, the page stays read-only and shows the Offline line.
- Pages saved before this update get the script in the background, so opening the library takes no longer than before.
- On a server that takes longer than ten seconds to answer, the older picture of a cover still shows first.

## 0.12.225 - 2026-12-26

- Covers: after a cover is saved, a page loads only that album again and puts the new cover on its card and in Album Details, also in another tab or on another device. Before, it loaded the whole gallery view. Whatever the page cannot place for certain still loads the view.
- Player: a page reloaded right after a pause keeps its Play button and plays on from the same place. Before, it could show "Playing in another tab" over its own song.
- Problematic Files: an album whose problem has changed since the list loaded is shown under its new problem. Before, that list could say "Nothing found."
- Moving generated previews to another folder no longer reads more and more of the preview list as it goes on after an earlier, smaller move.
- Tests: a page test no longer waits up to four minutes for a browser that has already closed.

## 0.12.224 - 2026-12-26

- Players: the player bar and the compact player load the small cover instead of the original, so a song with a very large cover no longer costs a big download and a big picture in a small box.
- Offline: where the saved library holds only the original of a cover, it is shown in place of the small one. Saving a cover in the app drops the older pictures kept of it, so a slow server cannot bring the old cover back.
- Covers that exist only online are drawn from a small picture on the gallery's cards, once the gallery has loaded, and in Album Details; the full-size viewer still opens the whole one.
- The cover for a phone's media card: when the server takes longer than a second for it, one log line says where the time went. It names no file and no title.
- Tests: the Problematic Files tests wait until the list holds a change just saved, not only until it can be read.

## 0.12.223 - 2026-12-25

- Server: an error logged while requests are being answered no longer holds them. Its log lines name each file, line and function, without the source text; reading that text from a cold disk had held every request for over two seconds. The harmless Windows error of a connection the browser closed is left out of the log however the server is started.
- Edit Tags: the small artwork beside the folder loads the small cover instead of the original, so the window no longer stands still for a moment after it opens on an album with a very large cover. A cover saved a moment ago is shown there at once.
- Tests: more of the times a performance case judges are rows of its report, and what a case had noted before it failed is kept.
- Tests: a gallery clock ends when the artist's gallery is on the screen, not when the page merely holds its cards. The two start-up ends of the artist tree are read on the page's own clock.
- Tests: 25 time limits and ten memory limits come down to what the last ten full checks allow. None goes up.
- CI: each performance target records the machine's speed before and after its cases, and the full check lists every limit beside the slowest recorded value.

## 0.12.222 - 2026-12-25

- Saved library: when the server takes connections but answers none, a page opened from the saved copy finishes loading, its images and covers answered by the copy. Before, it stayed loading until the browser gave up after minutes.
- Slow database statements that reserve files for writing now say in the server's log who asked (a tag save, the folder watcher or the removal of duplicate copies) and whether for more files than one reservation locks.
- Tests: a measured wait ends in the frame in which its condition holds, not at Playwright's next look up to a second later. Conditions, places and limits are unchanged.
- Tests: the selected start-up's artist tree is recorded in the frame in which its gallery first shows, so a slow look no longer meets the complete tree that the page rightly asks for later.
- CI: the heavy gates find the right one of two full checks started in the same second, so they take over what it proved. The printed Postgres log names every slow plan and prints a file reservation's plan whole.

## 0.12.221 - 2026-12-25

- Artist Info: when the gallery draws its rows again while an artist's panel is open (an album was added, or the window got narrower), the panel stays joined to its "i" button. Before, the button looked closed until the next scroll or resize.
- CI: the full check, the heavy gates and the coverage run use PostgreSQL 18, started beside the installation of the dependencies.
- CI: a heavy gates run takes over ordinary functional cases and Python contracts that passed on their first attempt in the full check of exactly the same code, and names each one. Measured targets and everything that checks a time always run.
- Tests: the bounded-interaction guard for changed paths says which contracts each path selected or why none, refuses a file that is not a list of paths, and follows changed SQL text to the modules that run it.

## 0.12.220 - 2026-12-25

- Artist tree: a rebuild of the tree waits while a row is pressed, so the press still opens its artist.
- Artist view: an answer dropped because of an edit made during its load is asked for once more, so a click on an artist is not lost.
- Album details: the buttons over the cover stay in place when a save redraws the open album, so a press held on one still works.
- Offline copy: an address that was never kept shows that the server cannot be reached instead of another address's kept library, also when the copy's own script did not run.
- Server start: building the Loose Tracks store and replaying waiting library changes use database connections of their own, so the start-up warm-up no longer waits up to 10 s for one. The cover source lookup takes a connection only while it works and tries again when that fails at the start.
- Stopping the server: background work queued during the stop ends with one log line instead of an error; the next start picks the changes up.
- Tests: a component run whose cases all passed no longer fails because a leftover Chrome helper process was not recognised.

## 0.12.219 - 2026-12-25

- Stopping or cancelling a scan: a scan that is already saving its result stops between the steps of that save and has its running database statement cancelled, instead of holding the stop until the whole save has finished. A cancelled save writes nothing. A scan cancelled or stopped while it is still reading its saved file list leaves that read between two pages instead of finishing it.
- No other change while the app runs its background work in the server, which is the default. The next three changes apply only with the background worker switched on (`ALBUM_HAVEN_BACKGROUND_MODE=worker`).
- Background worker: after a full rescan the library watcher is re-armed by the worker that runs it, and "Library watcher needs attention" clears only once that watcher runs again. Before, the message cleared while the worker's watcher was told nothing. Where no watcher is configured, the scan clears the message itself, as before.
- Background worker: a change too large for one message from the worker to the server (a scan or cover update naming very many albums or paths) is sent in parts and applied whole. Before, such a message was refused and the server did not hear of the change.
- Tests: a new measured case checks that the server still answers quickly while a full rescan runs in the background worker process, and a run fails when the test app had to kill its worker at its stop. The existing search-during-scan case now also records how long a simple request takes during the scan. A scan-job test no longer depends on another test having set up the log level first.

## 0.12.218 - 2026-12-25

- Library menu: an open menu keeps the rows it opened with until it closes, so a status update no longer changes a row under a click already on its way ("Go to Library Status Page" could become Full Rescan). A reopened menu shows the current state.
- Library menu: a cover row that is out of date says so and sends nothing: "Album cover scan is already running." for Fetch Album Covers after a cover scan began, and "No album cover scan is running." for Cancel Album Cover Scan after it ended.
- Status: while the library is busy, status is read once a second with the Library menu open or closed; the ten-times-faster reads with the menu open are removed.
- Player: a song whose waveform cannot be built within the decoder's bound (for example a VBR MP3 without a length header) shows no waveform, as before, and the server answers "Waveform unavailable" instead of an internal error.
- Background worker (only with `ALBUM_HAVEN_BACKGROUND_MODE=worker`, on Windows): the worker now really lowers its CPU priority, and a refused hand-over of its standard input is logged with the Windows error while the start goes on.
- Tests and CI: the production-parity check treats property definers, handle evaluations and functions passed by name as writes; in-page recorders stop when their case has read them; a failing attempt keeps its first failed step, its state-changing requests and each tab's long tasks; an Android connected leg keeps its device log; a bounded-interaction contract measured against its own registry keeps its counts.

## 0.12.217 - 2026-12-24

- Artist view after a tag save: a card whose album's relations are still waiting to be published is marked as settling, so the view asks again and shows the saved result instead of keeping the old cards.
- Stopping the server: the start-up catch-up of library changes checks for the stop between drives, batches of folders, roots and files, so a stop no longer waits up to 10 s for it. A stopped pass saves nothing and the next start reads the same changes again.
- Server log: start-up recovery logs each step's own time and the warm-up logs its start; the line for a slow status request names the step it waited in.
- CI: a performance target that breaks its hard ceiling fails on its first attempt, and a later passing attempt is reported as diagnosis only. The bounded-interaction gate keeps its stages' JUnit files and rejects an `offset 0` subquery joined as a set (BI-21). The Android emulator and its system image are installed and proved before an emulator starts. Recorded performance maxima include two more full runs.
- Heavy gates: a gate with a functional stage runs its lanes side by side, one job per lane, each gate has its own verdict job, and the dispatch helper counts runner slots in jobs.
- Tests: fixes for tests that could fail on timing alone: the listen outbox checkpoint, the cover-cache seed for albums sharing a cover query, the held MusicBrainz response, saved-loop repeat, the phone rating read, the status page opened from the Library menu, and the wheel to the gallery's loaded end. A silent worker command and a slow Admin open now name what happened.

## 0.12.216 - 2026-12-24

- No change while the app runs its background work in the server, which is the default. The changes below apply only with the background worker switched on (`ALBUM_HAVEN_BACKGROUND_MODE=worker`).
- Background worker: a scan's Full Rescan and cover-retry options travel with its job. Cover runs (Fetch Covers, the automatic batch after a scan or a library change, and Cancel) work in the worker on its own copy of the library; the server shows their progress and reloads covers from the worker's announcements. The server keeps no in-memory copy of the library; the status album count comes from the stored count.
- Background worker: the MusicBrainz attention backfill, the MusicBrainz artist sync and the cover source identity pass run in the worker.

## 0.12.215 - 2026-12-24

- Problematic Files: when a later page of the list fails to load, the list says "Unable to load problematic albums." under its last row instead of "Loading more results…", and shows the usual toast once. It asks again when you scroll at the end of the list or read the list again, never by itself.
- Loose Tracks: a row the browser has not drawn yet takes the height it has once drawn, so the library-wide list no longer starts about a third too tall and shrinks as it is scrolled.
- Library changes: publishing relations looks names and connection keys up without reading everything written since the last vacuum (migration 0491 turns the pending lists of eight relation indexes off), and replaced relation entries are deleted by key. A long catch-up's batches no longer slow down as it goes.
- Edit Tags: a save that moves a track to another album finds the artist's album of that title by key (migration 0490 adds the index), a blank-Album save reads its album's tracks through the album index alone, and a keyed missing-albums read looks each named album up by its key.
- Server log: the line for a request answered later than 1 s also says how much processor time the server and its event loop had in that time.
- Tests: every application module is imported once before the first Python test; a crashed Chrome names its crashing thread's frames in the component and phone suites too, and its evidence names an error by its code or class, never by its message; attached logs keep query parameter names and drop their values; FTC-UTIL-PROBLEMS-001 watches the Rules row from before Yes; the whole-scope rewrite is measured with its own header as the only header row; the journal replay test records what each batch reads.

## 0.12.213 - 2026-12-24

- Edit Tags: a save finds its tracks, folder files, artists and relation rows by key and updates them by id, so its work no longer depends on how recently the database refreshed its statistics. An edit that changes the artist stores the split artist and its credits as a complete build does, also when the Album tag is blank. An edit of a track that has no current file row is refused and names the track.
- First scan and large rescans: a whole-library save of more than 500 tracks, and more than four times the tracks the database knows of, refreshes the statistics of its tables as it goes, at most seven times (migration 0486). Its reads stay a fixed number of rows per album instead of growing with the square of the albums. Any other save is unchanged.
- Search: submitting an exact artist name that is outside the loaded part of the artist tree reads the tree around that name once and selects the artist without waiting for the search answer. Two artists of that name select nothing, as before.
- Loose Tracks: after a search is cleared, the found track stays whole inside the list while the rows above it settle to their real height. It could end above the list's top edge.
- Background worker: stopping it wakes its job listener at once instead of waiting out up to a second of its read, so every stop and restart of the app is that much shorter.
- Tests: the side bar player tests never pause their clock in the past; the album-close measure waits, outside its timing, until no picture is loading and the Close button is steady, and prints where a slow close's time went; the seek test prints one line per seek and a breakdown for a slow one; the tag-edit size contracts read their statement breakdown through the statistics function and fail under their own name when that read fails; the without-statistics tests' seed saves without the bulk save's statistics refresh; the preview move's read contract vacuums its table before it measures.

## 0.12.212 - 2026-12-24

- No change to the app. This release changes the pull-request pipeline and tests only.
- CI limits: the hosted ("ci") performance ceilings follow the values recorded in eleven full runs instead of the local budgets: 116 time ceilings come down (a ceiling is 1.5 times the slowest recorded value, or that value plus 50 ms), and 13 memory and response-size ceilings get hosted values of their own. A check fails any hosted ceiling above its limit; a replay keeps every recorded value under its ceiling and shows how often runner variation alone would break one (four values in four of the eleven runs). The local budgets do not change.
- CI: the Cloud Verification Gate lists the measured times that left their target, with the recorded maximum beside each. The run model places the Python, Android and JavaScript jobs by minutes it measures itself. On main, a GitHub read answered with a server error is asked again before the run gives up reusing the pull request's jobs. The component job runs its three specs that assert elapsed time alone, after the shared pass. Two manual workflows measure the tests: coverage with the tests that run each line, and mutation testing for five named owners.
- Tests: bounded-interaction evidence carries the measured counts at both sizes; a functional lane compiles its test files and Node modules once; a worker's browser sign-in is marked in the invocation timings; the notification-history performance case reports a slow value with its number instead of a wait timeout; a slow Python seed skips the marks its albums already made, and the Python shard weights follow it.

## 0.12.211 - 2026-12-24

- Status: the status poll no longer waits while a library change catch-up publishes. Reading the watcher's health takes a lock of its own; in one test run, five polls had waited 5 to 16 s.
- Account, admin and sign-in pages render off the request loop, so rendering one no longer pauses other requests.
- Library changes: a catch-up that runs long logs its progress every minute.
- Live updates: stopping the server wakes its change listener at once instead of waiting out its read.
- Problematic Files: saving a cover task reads the album id from its key only after the key matched (migration 0482). A normal task's save could otherwise fail on the id cast; this was possible, never observed.
- CI: Python, functional, phone and Android unit jobs get copies that start in the second wave, placed by measured time. On main, downloads from the reused pull-request run read its whole artifact list, and missing Python contract evidence fails by shard name. A heavy-gates run with a long case list starts its jobs. The Android heap step waits for a root shell; the update gate keeps a failed case's reports.
- Tests: an isolated test app starts faster (both ports are checked at once, and unchanged cover files are not decoded again), each functional invocation marks where its time goes, and cases put back the account, Last.fm and playback handover state they change; the offline line is tested to never gain a button; a failed completion snapshot no longer ends a passed Playwright run.

## 0.12.210 - 2026-12-23

- Offline line: when the device comes back online, the line keeps saying "You're offline" until the server answers, then goes. It no longer says "Can't reach the server" for a moment while the server answers. It says the server is unavailable only once a check made since the device came back fails: at once for a refused connection, and after two unanswered checks (up to about 20 s) when the server holds the connection silently. The Android app shows the same.
- Android: a page that does not load shows "Can't connect to the server" with Retry, and the app loads it again on its own: at once when a network returns or the app comes to the front, otherwise after 2, 4, 8 and 16 s and then every 30 s, one attempt at a time and never in the background. A certificate the app refuses has its own screen and is retried only on the front or a new network.
- Covers: a new cover appears without waiting for its preview to be recorded (one cover waited 5.6 s for that in a test run). Recording a preview wakes the preview relocation worker only when a move is requested or running, and the worker reads its state without counting the whole preview inventory, so new covers no longer cost work that grows with the library.
- View rail: opening and closing it restyles only what draws with its width. It looks the same, and playback stays responsive while it moves.
- First scan: reading the relation sources (featured credits and the like) looks each file, album and owner up by key, in one measured first scan of 5,000 albums and 15,000 files, that read took under 1 s instead of 18 s.
- Edit Tags: saving where many albums share a title is faster. The fold rule pairs only the albums that can fold (at most two tracks, or a twin of the same title, artist, year and size), so its work no longer grows with the square of the same-title albums (1,000 of them took 773 ms a save). A completed save reads its folds in one statement, and a save that moves no album skips the structural groups.
- CI: the pull-request pipeline plans its waves by job from times on one reference machine, applies the test database's migrations in one session without their NOTICE lines, and reports each functional job's CPU load and memory. A functional target that cannot be planned is skipped and named in the summary. A split performance target takes its cases from the registry, and a performance run fails on a test that no target claims or a registered case without a result, keeping first the cause of an attempt that failed on its own. A shard's fixture-state setup counts as its own cost. FTC-TAGS-036 to 041 run alone on their runner. The cached raw performance library image is keyed without the app code, as its cache is, so an app change no longer fails its restore.
- Tests: a crashed Chrome keeps its exception, module and offset (never the dump), and a component or phone test whose Chrome goes away reports its exit code; a killed Codex review script fails by name; the Android update leg ends with the app uninstalled and prints the app's whole crash stack; FTC-MBID-003 checks the MusicBrainz tab without waiting for the site; FTC-IAR-W05 reads the visible albums in one evaluation; the worker process test starts from a database of its own; the ASGI test loop starts with its default executor warm; and the progressive waveform, Library Corrections history, FTC-TAGS-039 fold gate, FTC-PREVIEW-STORAGE-001 preview move and Problematic Files filtered-answer tests no longer race. The bounded-interaction guard discovers event-loop task loops and measures the MusicBrainz enrichment worker and the corrections writer.

## 0.12.209 - 2026-12-22

- Faster opening and browsing on large libraries: the screens and requests that read the whole library on every open now read only what they show. This fixes the high findings of the whole-library reads audit. The gallery, sidebar, Home counts, artist tree, rules, cover lookup and repair screens read one page or one album through an index. The artist tree loads a window of artists around the one shown instead of the whole tree. Ten new migrations (0368, 0369, 0371, 0372, 0374, 0377–0381) add the indexes, counts and statistics these reads use.
- Gallery: the first start after this update rebuilds the artist list once, behind the usual pending state. The artist count can change slightly, because the rebuild files every album as a complete build does.
- Loose Tracks loads 100 tracks at a time (was 200) and loads the next page as you scroll, so the first page reads no more rows at 20,000 tracks than at a few hundred.
- On first start, an empty library starts its first scan again, and a library whose gallery has never been prepared shows it about 3 seconds sooner. A library of 101 to 200 artists shows every artist in the sidebar again, not only the first 100, so an artist a scan adds there appears in the list.
- Republishing a whole gallery scope numbers its artist tree by row address, so 20,000 new artists read about 10 rows each instead of every row against every row.
- The status poll reads whether the Artists tree lags the gallery from one marker row instead of every published gallery scope, and a gallery builder upgrade removes the previous version's published scopes (migration 0461).
- Waveforms look up ffmpeg off the request loop, so building or refilling a waveform no longer pauses other requests.
- Problematic Files: when the background worker prepares the index, the web process now also learns that the filter reason counts are ready, instead of treating them as still being prepared.
- Cover Look Up: an open window shows pictures added to or removed from its folder. While it is open and the page is visible, it asks every 3 seconds whether the folder's listing changed, and reads the gallery again only when it did.
- Background worker: a process that stopped uncleanly is found within a minute (its row records the process start time; migration 0460) and its running jobs are queued again at once, instead of waiting for their leases to expire. A stalled worker keeps its leases, and a stale attempt cannot change its job.
- Background worker: when its library watcher cannot recover at 3 checks in a row, the launcher restarts the worker only, at most 3 times in 6 hours. /health names the process behind each problem. The worker is stopped through its stdin, and its child processes never inherit that pipe.
- Watcher: a root that was not mounted at start is checked once a minute, watched when it can be read again, and caught up on its own; its warning then clears. A failed root catch-up is retried with the 15-minute catch-up. Nothing starts a full scan.
- Server stop: open live-update streams close as soon as any stop begins, so they no longer hold up a stop through the control pipe.
- Media writes: overlapping reservations are checked once per enqueue, and the reservations table is vacuumed after each release (migration 0462), so a released whole-root reservation no longer slows every later one.
- Tests: each route's row-count check now gives the same count on every run. Seeds are vacuumed and analyzed before measuring, and the cover lookup checks start from a clean in-memory task list.
- Tests: the cover inventory check expects the listing's version, which only a publish moves.

## 0.12.208 - 2026-12-22

- Gallery: it no longer waits forever when a page request was overtaken by a view the page had already applied itself, for example right after a tag save.
- Gallery: scrolling up fast no longer moves the card you are looking at by about 26 px when the previous page arrives (FTC-GALLERY-NAV-031).
- Search: a search that found nothing, or only a loose track, keeps its answer. It no longer goes back to "Searching" after a status update, and it never reopens a Loose Tracks page you closed.
- Cover Look Up: a cover chosen while its search is still running ends as "Art chosen", not "No covers found".
- Playback statistics: an open page shows a listen as soon as it is saved, also one sent after an outage.
- Android: when the phone cannot reach the server, or needs to be online to make its update key, the Update row says "Can't connect to the server. Try again later." instead of "Update failed. Try again". A temporary key failure is no longer reported as an unsupported device.
- Server: the traceback of a caught error is written outside the event loop, so it no longer holds up other requests. The page templates share one environment, with no visible change.
- CI: a push to main reuses the jobs its own pull request already proved for exactly the same files, and runs every other job; any doubt runs everything. A restored library image moves its database server past the image's transaction ids, and the trusted scripts come from the checkout instead of an anonymous download.
- Tests: a listen kept offline and sent by the open page (FTC-PLAYBACK-OFFLINE-011), streamed answers in the path check (FTC-PATH-VIS-002), and three component specs for the fixes above. Fixed pauses became waits for a state, component shards run on two workers and close their browser safely, and the Android update test starts once the emulator is online. No budget, ceiling or assertion was relaxed.

## 0.12.207 - 2026-12-22

- Cover Look Up: reopening it while a downloaded cover is still being saved shows the new cover as selected, not the earlier one. The card stays while the save runs, goes away if the save matched another file in the folder, and an open lookup reads the folder once when the save completes.
- MusicBrainz: a job that meets a brief outage of a local mirror is retried, up to six attempts over about 15 minutes, instead of failing for good. A malformed answer still fails at once. Assigning an artist by hand during the outage now says the provider is unavailable, not that the artist was not found.
- Problematic Files: an open list picks up a changed album that it could miss until something else changed, when another pass was evaluating at that moment. Nothing is handed over while a library scan runs, in the web server or in the worker.
- Album Details: opening Cover Look Up, or the server confirming a saved cover, no longer redraws the page when the covers shown are already right.
- Faster reads and scans, with the same results. After a restart, the first read of each stored cover no longer locks its row or waits for a commit when nothing changed. Library roots are read outside their snapshot lock, so several cover requests no longer queue behind one database read. A library's first full scan clears outdated featured-artist credits in linear time: 0.25 s at 15,000 credits, where it took 238 s at 8,000.
- Diagnostics: a request that waits over 500 ms for a database connection logs a warning, at most one per pool in 10 seconds. The "Slow request" warning names the route template instead of the path, which could carry an album's key or a download token, and says how full the worker-thread pool was when the request arrived. A Problematic Files pass that evaluated changes logs its elapsed and CPU time. Edit Tags save timings carry CPU time beside each phase's wall time. The cover-lookup performance target prints the last Album Details redraws.
- Tests: the Android relay's upstream socket makes its descriptor before the test's close can reach it, which had aborted the API 36 shell tests. No budget, ceiling or assertion changed.

## 0.12.206 - 2026-12-22

- CI only, no change to the app. No case, budget, ceiling, timeout or assertion changed; every case still runs exactly once.
  - The 424 functional E2E cases run as 56 packs on 33 runners of about 10.5 min each, so a 1.4x slower runner stays under 15 min. The 53 cases that run alone keep their own runner.
  - Start order: the short jobs (JavaScript, Components, Node on Windows, Python, Production Parity, Phone and the ownership check) wait for a 45 s job, so the long jobs take the first slots. The Cloud Verification Gate fails when that job did not succeed while one of its jobs should run.
  - The production-calibration performance library is cached at two levels: the prepared library, as before, and the raw library as loaded, keyed without the app code. After an app change a shard restores the raw library and only prepares it. Three builds from two app commits and from no app gave identical data. A restore refuses journal transaction ids its server has not reached.
  - gallery-artwork-diversity caches its 512 derived artwork variants on the pinned generator's inputs; every check still runs on the cached copy.
  - One ownership check per run lists every functional case and performance target, instead of one per job; the gate fails unless it succeeded whenever either suite ran.
  - Android's sandbox unit tests run in their own job; promotion requires both jobs by name and still accepts runs from before the split.
  - The Components job sets up Python with Jinja for the component fixture server, and the shard validator reads the Playwright listing from a file and refuses a cut-off one.

## 0.12.205 - 2026-12-22

- CI and tests only, no change to the app: the functional E2E golden image is now frozen only once the app's one-time start-up backfills (file identity and folder file counts) are complete, read from their own rows in the database, so no case pays for them and a backfill that has not started yet never counts as done. The settled start must also mark no track file missing. The settle runs no scan: a quick scan marked all 6,083 seeded tracks without a file missing and dropped 336 albums from the projection (run 50984334316). On the one shard that proves the image settled, a second start must write nothing new, and a third start's Full Rescan lists, table by table, what only a Full Rescan writes, once per run, and reports how that list differs from the measured one in tests/ci/functional-full-rescan-writes.json. The playback-cache preparation reads a file's folder from its private path, as the app's own readers do. Each image is vacuumed and analyzed before it is cloned: a clone copies the dead rows but not the counters autovacuum reads. A media restore reads the writable tree once, reuses the source's stored hashes while the source is unchanged, and checks only the paths it changed. A start report names at most three folders per write. The functional fixture stays fixtures-v1.0.30. No assertion, budget or timeout changed.

## 0.12.204 - 2026-12-22

- Tests and CI, plus log lines that only debug builds of the Android app write; the app itself does not change. No budget, ceiling or assertion was relaxed.
  - Flaky browser tests fixed at their cause: the gallery's previous-page check keeps one wheel outstanding and follows the card the app anchors on (FTC-GALLERY-NAV-031; its 25.8125 px failure stays open), the album search after a scan goes toward the album (FTC-TAGS-013), the phone track-table pinch waits for the scroll to rest, Settings contrast is measured again when its panel redraws, and Album Details reads both cover states at one moment (FTC-COVERS-046). Watcher fixtures stop the app before deleting its media.
  - New coverage: notifications on a cold load and a watcher album appearing in the open gallery (FTC-COVERS-035, FTC-COVERS-018), and the gallery's anchor rule. The 82 phone, admin and sign-in browser tests that had no case id now have one.
  - The Node tests run once with a report per test, JavaScript coverage is reported without a threshold, and a focused heavy-gate case id runs every test that carries it. Python tests share costly datasets and no longer wait out long real timers; a guard names any test that replays every migration without need.
  - The phone and Phase 7 browser suites restore their fixture between tests instead of seeding it again, one reset at a time.
  - Diagnostics: performance targets that passed only on a recovery run, how a test's Chrome exited, the slowest journal-replay batch, and, on the CI database server, lock waits over 200 ms and statements over 500 ms, never with their values. That server also looks for deadlocks after 200 ms instead of 1 s.
  - No uploaded Playwright report can carry the web server environment, and a test keeps repository secrets off workflow and job level and off steps that run tests.
  - Cover lookup tests end their preview downloads with the test, and the bounded-interaction check reports the same path on every run.
  - CI only: Android instrumentation runs as five parallel jobs (API 29 playback, API 29 network and downloads, API 36 shell and update, API 36 battery, API 36 real server), each selecting its tests by a `CiJobs.kt` annotation; a guard fails a job when a test it selects reports no result in a flavor, and fails the workflow when a test belongs to no job. The in-app update cases run first on their job's fresh emulator: one `ANDROID_USER_HOME` now serves keytool, Gradle and the emulator, and promotion now refuses a release APK whose compiled update certificate isn't the channel's.
  - Android: debug builds log why a return was or was not covered by the saved picture, and why an update state was or was not sent to the page; the return tests watch for black pixels, and one owner holds the test port.

## 0.12.203 - 2026-12-22

- Covers: a library scan no longer erases a cover saved while it runs. The cover lookup runs during scans and saves its choice to Postgres only. A progressive scan batch, published while the scan was still walking, wrote back the album's cover as the walk had read it before that save, often none, and the album lost its new cover (seen as FTC-COVERS-027 failures when the fetch landed inside the scan). The batch now takes, under the inventory lock, every cover saved after the scan began, as the full scan save already did. A cover not changed during the scan is written as before. No case, budget, timeout or assertion changed.

## 0.12.201 - 2026-12-22

- CI only, no change to the app (owner questions 40, 41, 47, 55 and 59). The functional E2E cases run as 38 packs on 22 runners. The 53 cases that check a time budget or load the CPU run alone, each on its own runner, and a scan fails any such case left untagged. Components, Phone and Phase 7 run in shards. The production-calibration performance shards restore a cached, prepared synthetic library on a cache hit, and build it on a miss without waiting for any other job. No case, budget, ceiling, timeout or assertion changed; every case still runs exactly once.

## 0.12.200 - 2026-12-21

- Password screening that can't finish no longer reads as a rejected password. When the breached-password check times out or fails, account invitations, password reset and the account password form now answer 503 with a warning: "Password screening is temporarily unavailable, so the password was not saved. Try the same password again in a moment." The form stays on screen. Before, these pages said to choose a different password, though the password was never judged (FTC-PATH-VIS-002). Each password the policy doesn't accept now logs a WARNING with only a reason code (`length`, `policy-rule`, `breached`, `screening-timeout`, `screening-error`), never the password or its digest. The 3 s screening deadline is unchanged.
- The cover and track reference boundary no longer decodes and scans large bodies on the event loop. A response or request body of 200 KB or more is decoded, scanned, rewritten and re-encoded in the threadpool; smaller bodies are handled as before. On a 2.9 MB poll answer the scans had held the loop for 256 ms on a loaded runner.
- A local cover delete that the file system refuses still answers 503, and now logs the error's type, `errno` and Windows error code (32 is a file still open elsewhere), never the cover's path (FTC-COVERS-037).
- Test harness: a start-up progress sample taken while the page is still being parsed, before the overlay's bar and label exist, now counts as no overlay yet instead of failing the read (FTC-GALLERY-STARTUP-009). No assertion changed.

## 0.12.199 - 2026-12-21

- CI and test harness only, no change to the app (owner-approved triage, question 32). No case, budget, ceiling, timeout or assertion changed, and no test measures anywhere new.
  - Fixes: the gallery scroll wait re-measures when a data re-render (such as a post-save refresh) moved the gallery after its start position was read, instead of waiting on a stale position (FTC-TAGS-067). Scan-status waits share one poll loop with an injectable clock. The Album Details CD placement read reports NaN positions until layout settles instead of throwing inside its settle poll. The slow-test watchdog binds its own sleep and clock, so a test that patches the `time` module no longer stalls it. The ASGI event-loop watchdog no longer counts a stall whose every sample is the loop idle in the Windows proactor's wait, provided the loop thread used less CPU than the limit. The cover-preview backfill tests assert order on the backfill's own clock, not wall-clock windows. The isolated E2E app screens passwords against its own provider fixture, never the public Pwned Passwords service (FTC-PATH-VIS-002). FTC-PREVIEW-STORAGE-001/002 stops the app before removing its watched media. The dedicated Python-test Postgres servers moved from ports 55433 and 5544x to 15433 and 1544x, below Windows' dynamic range, where per-boot exclusions refused the bind.
  - Diagnostics: each functional lane's Postgres server log (crash and termination lines included), UTC start and end times on lane, phase and invocation lines, an invocation result line naming its exit status and which cases reached a result, a reason for each case left without one, the wrapper's start line, one `[managed-app-stop-killed]` line per stopped survivor with the PIDs actually killed, watcher-cleanup reason codes with their counts, `netsh` port exclusions when a test Postgres fails to start, FTC-GALLERY-NAV-031's per-frame anchor samples, taken only on the diagnostic rerun of a failed case and attached when its drift check fails, FTC-PLAYBACK-LASTFM-019's stored listen parts when its total is out of range, and FTC-GALLERY-STARTUP-005Q's longest tasks and frame phases.
  - Owner-approved additions (questions 43 and 46): the cover-lookup provider deadline test proves the deadline from the order of events instead of elapsed time, and FTC-PREVIEW-STORAGE logs when the search's own answer arrived inside its measured gallery interval (`[preview-relocation-search-timing]`). The interval, its ends and its budget are unchanged.

## 0.12.198 - 2026-12-21

- Android: returning to the app never shows the black screen behind the page (owner report, 2026-12-19: it came back several times within two hours on the production build). Since 0.12.46 the picture of the page as you left it covered a return for at most 1 s, and never while the page reloaded from its saved copy. So a page still waking up showed black after that second, and a page Android had frozen or ended in the background (the app stays awake for a day only while a paused song's notification shows) showed black while it loaded again. Now the picture stays until the page has drawn again: through a slow wake, through the reload after the 5 s watchdog, and through the reload after Android ended the page or the app. Taps still reach the page under it on a plain return. New emulator tests sample the screen from the moment you return and fail on any black frame, for a page slow to wake, one that never wakes, and one whose renderer ended while away.
## 0.12.194 - 2026-12-21

- CI only, no change to the app: Python shard weights refreshed from measured runs (owner-approved, question 42). The weights dated from 2026-12-14. Tests added since then had no weight, so each counted as the median, and the packer could stack several of them on one shard: in run 50608192195 of #359, shard 4 of 8 took 28 of its 30 minutes. `tests/ci/pytest-shard-weights.json` now comes from `tests/py/pytest_shards.py` over five complete runs: 50591244234, 50586849493, 50496017855, 50489204101 and #359's latest head, 50608192195. Two older #359 runs were left out because they measured its problematic-file detail test on older, slower code. On main's tests the longest shard's test step is projected at 9.1 minutes. With #359's tests it is 11.1 minutes, held by that one 663-second test. The layout stays at 8 shards of 3 workers. No test, budget or timeout changed.

## 0.12.189 - 2026-12-21

- The Artists tree no longer recounts the whole library when it loads while the library is being updated. After an edit or scan, and while the artist relations rebuild after start-up, the tree used to count every file's albums again for each request (about 2 seconds on a library of about 15,000 albums, longer on larger ones), which slowed the gallery opened at the same time. It now shows its last published list at once, the same one the gallery shows, and updates in place once the rebuild has published the rest, without a reload and without reading the tree again while the rebuild runs. In a library whose gallery has never been published, the tree keeps the artists it already shows, which stay clickable, with placeholder rows below them, and fills in once the gallery is published, asking for it once rather than on every status check, even if you open an artist meanwhile. The All artists row at the top of the tree now stays in place while the artists below it change, so a click on it is never lost while the tree fills in or scrolls (migration 0416).

## 0.12.186 - 2026-12-21

- CI and test harness only, no change to the app: the Playwright wrapper could kill processes that were never the app's. Windows keeps a dead parent's PID in a process's parent field, so when the app's PID matched one a boot-time system process still named as its parent, the wrapper's process-tree walk reached services.exe and everything it started while the app ran. In run 50511889567 that ended a PostgreSQL backend under the other functional lane, whose connections all dropped into crash recovery (FTC-COVERS-028), and the wrapper itself failed with exit 2 when sppsvc refused its kill. The walk now follows a parent link only to a process created no earlier than its parent, and never lists or walks a process whose start time it can't read. It never stops smss, csrss, wininit, winlogon, services, lsass or svchost, and logs a `[process-tree-protected]` line instead. It also no longer runs `taskkill /T`, which does its own parent-PID walk: it stops each checked process by PID, leaves first, and only while it still has the creation identity the snapshot read. No case, budget, timeout or assertion changed.

## 0.12.183 - 2026-12-19

- Background worker, slice 5: with `ALBUM_HAVEN_BACKGROUND_MODE=worker`, the library watcher, its catch-up and its folder check run in the worker instead of the web server. The default in-process mode is unchanged. One worker watches each library (a Postgres session lock); another worker takes over when it stops or dies. Web keeps the reconciles a user waits on: Album Details Re-scan, root changes saved in Settings and media-write reconciles. The worker skips a file whose stored size and modified time already match the disk, so the app's own saves, which store these before releasing their write lock, are not read twice; a failed save is read as before. Web still refreshes the gallery, caches, covers and MusicBrainz after each worker publication, shows folder-check progress, and returns /health 503 `library_watcher` when the worker's watcher cannot restart. Readers that decide whether a worker runs now ignore rows of processes that stopped heartbeating, so a row left by a killed process never counts as a running worker. The watcher's assembly moved from the web start-up code to `music_app/services/library_watch_host.py`.

## 0.12.182 - 2026-12-19

- CI only, no change to the app: Android Auto Stable, which decides after each release whether it needs a new stable APK, failed on every release since v0.12.130. It asked GitHub's compare API which files changed since the last stable promotion, and that API lists files on its first page only: past 100 commits, a later page had no file list and the check stopped with a TypeError. It now checks out the full history and compares the stable tag's commit with the pull request's head using `git diff`, which has no page or 300-file limit and names both paths of a rename. When the clone lacks the stable tag or the head, the run fails with a message naming it, never skipping the promotion silently. None of the failed checks missed a stable APK: nothing that goes into the APK changed since `android/stable/27`.

## 0.12.177 - 2026-12-19

- CI only, no change to the app: functional E2E (P9-CI-041, owner-approved) now runs as 40 shards, two side by side on each of 20 Windows runners instead of 9 shards on 9 runners. Each pair puts a long shard with a short one, so every runner's longer lane takes about 12 minutes. Each lane has its own process, temp root, fixture copies, ports and PostgreSQL server: lane 1 uses the runner's service, and lane 2 uses a base backup of it, taken before either lane provisions, that listens on localhost. Every setup step is bounded and nothing is retried. A lane whose setup fails fails its job, and every lane's log is printed in the job log. Blob and debug artifacts are still named by shard. The Cloud Verification Gate also checks that the run's functional matrix contained all 20 jobs. No case, budget, timeout or assertion changed. AGENTS.md now gives the account's GitHub Pro limit of 40 concurrent hosted jobs.

## 0.12.176 - 2026-12-19

- Background worker, slice 2b: with `ALBUM_HAVEN_BACKGROUND_MODE=worker`, the folder file count backfill (migration 0362) and the Last.fm retry run in the worker instead of the web server. The backfill is a job on the worker's scan lane, so a sandbox on a database copy, which runs no scan lane, never walks the library; its progress is read from the job row by `/status` and the Delete dialog. A Last.fm Submit or reconnection becomes one job with one attempt: a failure is shown and never retried on its own. The page reads the account's latest Submit job through a new index (migration 0383, one index on `ops.background_jobs`, no rows changed). The status, Submit and reconnect routes now do their job reads and writes off the event loop. The default in-process mode is unchanged.
## 0.12.172 - 2026-12-19

- After a tag edit that moves an album to another artist, the Artist Tree no longer counts that album twice for a moment. The tree kept adding the save's change to every tree the server sent until the save flow ended, including trees that already held the saved album. The change now stops once the server confirms the save, and a tree read after the save was stored no longer gets it again.

## 0.12.169 - 2026-12-19

- Tests only, no change to the app: the phone-layout E2E fixture app now serves on the Selector event loop, as deployments do, instead of Windows' default Proactor loop. On the Proactor loop a client that resets a connection mid-accept (WinError 64), as the fixture's own readiness probe can, stops the accept loop for good. The app then never answers again, and in PR #457's run every later phone test failed. A forced repro of 300 resets per trial left the Proactor server dead in 5 of 5 trials and the Selector server answering in 5 of 5. A new unit test fails if the fixture app goes back to the Proactor loop; no budget or assertion changed.

## 0.12.166 - 2026-12-19

- Tests only, no change to the app: after a clean stop, a leftover process that refuses its kill (Windows refuses to terminate a process that is already exiting) no longer fails the run by itself. The runner logs its image and its parent's, waits for it within the existing 15 s bound, and fails only if that same process is still running.

## 0.12.165 - 2026-12-19

- Tests only, no change to the app: the automatic cover deadline test builds the shared SSL context before it starts its 3 s budget, so the budget measures the request and not the process's first CA bundle load, which took over 3 s on a Windows runner and failed the test whenever it was the first in its worker to need the context.

## 0.12.163 - 2026-12-18

- Tests only, no change to the app: the E2E runner now stops its test app cleanly. It asks the app to shut down, so the app's own shutdown and cleanup run, and waits for its process to exit, instead of force-killing the process tree after several PowerShell identity reads. One process snapshot then shows that nothing the app started is still running, and the app and provider ports are checked for reuse at the same time under the same rule. An app that does not stop within the existing 15 seconds is still stopped by the identity-checked forced kill. After a clean stop with exit code 0, the runner no longer starts a separate process to release the database lock, which the app has already released; the test provider server notices its stop within 50 ms instead of up to half a second. Each stop now logs its time, and the app logs each step of its own shutdown. When stopping the app fails, the runner now logs the error's message, with URLs, paths and credential values replaced, and the functions it came from, instead of only the error's name. After a clean stop, the runner stops only the app's descendants created while it ran: Windows can list an older process (a boot-time system process whose dead parent's PID the app reused) as the app's child, and stopping it failed the run.

## 0.12.161 - 2026-12-18

- CI diagnostics only, no change to the app as users run it: the Performance jobs now log what holds a server that stops answering. A gallery request on PR Gates (FTC-GALLERY-NAV-032) once waited 3.07 s before its handler ran, with nothing in the server log. On GitHub runners the app now checks its event loop and worker threads every 100 ms and logs any wait over 300 ms with every thread's stack, taken while the wait is still on, plus garbage-collector passes over 100 ms. The job also prints the Postgres server's checkpoint and error lines. The next repeat will name the cause. No budget, timeout or assertion changed, and no test was added.

## 0.12.160 - 2026-12-18

- Tests only, no change to the app: the MusicBrainz link check (FTC-MBID-003) no longer depends on musicbrainz.org being up. It now checks that the new tab asks for exactly the expected MusicBrainz address and has no handle back to the app, instead of waiting for the outside page to load.

## 0.12.157 - 2026-12-17

- Stopping the app now waits, for up to 5 seconds, for a library watcher reconciliation that is already saving, before it closes the shared background pools. Before, such a reconciliation could save its changes after the pools closed, lose its follow-up work (projection invalidation and the Problematic Files maintenance pass), and record a false `reconciliation_failed` watcher problem. That false problem blocked removing missing albums on that library folder until a full rescan. A reconciliation that outlasts the bound is logged, and the stop goes on as before.

## 0.12.154 - 2026-12-17

- Flaky checks on main fixed at their cause; no retry, skip, longer timeout or relaxed budget:
  - After a pending tag edit finishes in the background, the gallery now refreshes in place instead of briefly hiding behind the library loader and losing its scroll position (FTC-TAGS-043).
  - An open Problematic Files list no longer redraws the artwork of unchanged rows when it re-reads the index: rows the list mounted while scrolling now record what they show, as rendered rows already did (FTC-UTIL-PROBLEMS-007).
  - Gallery covers carry the browser's paint timing, and the gallery-artwork performance check now judges when the browser painted the first visible cover rather than when the test noticed it. The 1000 ms budget is unchanged (FTC-GALLERY-NAV-036).
  - Tests only: the playback hand-over check waits for the tab's own heartbeat read (FTC-PLAYBACK-TAKEOVER-006), and the playback-start check no longer counts the heartbeat's claim renewal as a second claim (FTC-PLAYER-026). The breached-password redirect check now answers the redirect in memory instead of through a loopback server under a one-second deadline, which a loaded test machine could miss. The album reopen check waits until the gallery has applied the previous save's library revision before opening the album again, so that save's refresh can no longer cause a second check (FTC-ALBUM-DETAILS-045).
  - Test tooling only: the Playwright runner no longer blocks on its Windows process snapshot when tests finish; the E2E database lock's owner record can no longer be read half written; a locked Chrome log no longer hides a test's real error. The test browsers again use Playwright's screenshot capture (`CDPScreenshotNewSurface`); the project's own `--enable-features` switch had silently replaced it. Chrome closing mid-screenshot (FTC-ANCHOR-JOIN-001/-002) is not explained by this and is still open; its failure diagnostics now tell "none found" from a query that failed.

## 0.12.153 - 2026-12-17

- A dismissed "Some library changes may have been missed" warning now stays dismissed while the same problem continues. A library folder that stays unavailable was recorded again on every failed catch-up as a new warning, so the warning came back moments after you dismissed it. The same problem recorded again now keeps its identity; the warning comes back only when the problem changes, or when the folder recovers and then fails again.

## 0.12.147 - 2026-12-16

- The sign-in page's stylesheets, scripts and logo now carry the current asset version (`?v=`), so browsers keep them until the next deploy instead of downloading them on every visit. The logo in the app bar carries it too. The logo is now part of the asset version, so replacing it changes the version; an interim or missing version is never cached.

## 0.12.146 - 2026-12-16

- The Android app no longer opens the Gallery with the Sources of an older visit. When the app starts, it shows the page it kept from your last visit at once, and that page held the Sources chosen when it was kept, such as New Arrivals alone, even after you had turned all three back on. Once the server answers, the app now reads your saved choices again and shows the Sources you saved, unless the address names its own. The gallery then loads those Sources at once, even when reconnecting has already started a refresh for the kept ones.

## 0.12.144 - 2026-12-16

- Tests only, no change to the app: the test client's event-loop watchdog no longer charges its own stack sampling to a request. Its sampler used to read source lines for every stack it caught, competing with the request for the interpreter on every pass while the loop was overdue; it now records frames only and reads lines just for a stall it reports. Its garbage-collection self-test now ends the request's own block once the sampler has collected, so a loaded runner no longer stretches it past the limit. The 250 ms limit and every assertion are unchanged.
## 0.12.142 - 2026-12-16

- Gallery: scrolling up from a page the gallery opened at (after a reload, or a jump to an artist) no longer skips or repeats albums. A previous page used to be cut a page length back and rounded to whole artists, so it could end before or after the page below it. Its cursor now carries where that page begins, and the server returns exactly the albums in between. Cursors that do not match their page boundary are refused.

## 0.12.141 - 2026-12-16

- Fewer database reads, no visible change. Saving or choosing a single album cover reads the album once instead of twice. A write that records a library change now adds its pending event row only on the transaction's first change; before, every later write in the transaction checked that row again (migration 0382). Saved-loop delete and reorder no longer read extra rows as they write.

## 0.12.137 - 2026-12-16

- The root page's HTML response budget is now 150 ms with 50 ms grace (200 ms ceiling), down from 1000 ms with 400 ms grace, on both the local and the CI contract: since no request hashes the static asset tree any more, the page answers in about 55 to 140 ms on hosted runners, depending on the runner. No change to the app.

## 0.12.136 - 2026-12-16

- Cover search: Stop on a cover search that has just finished no longer marks it "Canceling...". The server now decides each cancel against the search's own state. A search that already ended stays as it ended, and you see "This search had already finished." A cancel that reaches a running search always ends it as Canceled, never as completed. The FTC-COVERS-012 check now keeps its search running until the cancel arrives. New check FTC-COVERS-074 lets the search finish first and confirms the finished answer.
## 0.12.135 - 2026-12-16

- Playback: pressing Play on a paused song just after the page reloads now plays it from where it was paused. If Play came before the reloaded page had finished reopening that song, the player showed Pause but nothing sounded (hosted FTC-PLAYER-031). The song now starts at its saved place. This also applies inside the Android app, through its web layer, with no change to the app itself. New check FTC-PLAYER-038 delays the reopening on purpose and presses Play during it.
## 0.12.133 - 2026-12-16

- A Settings tab now shows its own search text as soon as you select it. The tabs share one search box; before, it kept the previous tab's text until the new tab's content loaded, and a render that landed late could put the saved text back while you typed, doubling what you typed (for example "??" instead of "?").

## 0.12.132 - 2026-12-16

- Tests only, no change to the app: the cover viewer check (FTC-COVERS-030) now reads the recovered full-size cover only after the viewer has swapped it in. After Retry the viewer still shows the preview while it loads the full-size picture, and a read that started on the preview could be cut off by the swap, failing with an image-decode error. No assertion, budget or timeout changed.

## 0.12.131 - 2026-12-16

- CI only, no change to the app: the functional E2E shard packer is now stable. Adding or removing a case moves no other case and no shard is renamed; moving cases takes an explicit rebalance or full repack. Its timing weights are re-measured from five recent green main runs, so each shard's estimate now matches its measured time within about a minute and a half (it was about 10 to 14 minutes too high). The shard assignment itself is unchanged.

## 0.12.130 - 2026-12-16

- Background work out of the server process, slice 4 (part 1), off by default: with `ALBUM_HAVEN_BACKGROUND_MODE=worker`, a library scan, a root change's rescan and the scan cancel run in the worker process, which reports the scan's progress to web as it runs; web keeps its own copy of the library for now. The default (`inprocess`) mode is unchanged.

## 0.12.129 - 2026-12-16

- CI only, no change to the app: Heavy Regression Gates can now repeat a diagnosis run inside one job. With `--repeat N` (1 to 10), the focused gate runs its cases and targets N times, each in its own process with its own results, and the new `android-update` gate repeats the Android update test on one emulator; `--installed <ref>` picks the build it updates from. Any failed repetition fails the job. Repeats now go through the dispatch helper and its run cap instead of push-triggered workflow files.

## 0.12.128 - 2026-12-16

- Tests only, no change to the app: the expired-session check (FTC-PERMISSIONS-007) now leaves the signed-in gallery before it expires the session. The open gallery's status poll could get the 401 first and send the page to the login screen, cancelling the test's own request for the account page. No assertion, budget or timeout changed.

## 0.12.127 - 2026-12-16

- Tests only, no change to the app: the slow-test report test now asks a quarter second past the 60-second threshold. A start time plus 60 s minus that start time can round to just under 60 s, so the report sometimes came back empty and the test failed for nothing.

- Tests only, no change to the app: the bounded-interaction filesystem counter no longer charges the slow-test watchdog's work to the interaction it measures. Once a test ran for 60 s, the watchdog printed its stack, which stats every source file in it, and two production-size contracts counted those stats: 16 and 13 of them on the watchdog thread, on a machine where the tests take 99 s and 120 s. The counter already ignored the event-loop watchdog this way. No budget changed.

## 0.12.120 - 2026-12-15

- A seek while the network is gone now moves the song to the new place even if the song was still waiting to reopen at an earlier place. Before, if the connection dropped while a song was starting and you then paused and sought far ahead, the head showed the new place, but when the network came back and you pressed Play, the song reopened at the old place or stayed silent. Now the waiting song opens at the place you sought to. Preparing a new connection also no longer drops a song that is waiting for it.

## 0.12.118 - 2026-12-15

- Cover lookups no longer rebuild their HTTPS certificate settings for every request: each app process loads the certificate bundle once and every cover provider request and remote image download reuses it. Loading it took 0.1-0.5 s per request on a CI runner and up to 2 s on Windows. Certificate checks are unchanged: the same certificate bundle, host-name check and verification mode.

## 0.12.117 - 2026-12-15

- Gallery cards that overlap while you pinch to change their size now pass behind or over one another whole. Before, the problem alert, source icons and release year of a card behind could show through the card in front of it, and pieces of two cards looked cut into each other. A card whose alert is expanded still comes in front of its neighbours.

## 0.12.116 - 2026-12-15

- The Android app no longer keeps showing the previous build's pages after a deploy. It still opens its saved copy at once, but when the server's first data names a newer build, the app drops pages saved under older builds and reloads the screen once from the server, which saves the new page. Before, the Home page the app opens on a start was replaced only once it was a week old, so a deploy could stay invisible in the app for up to seven days, even after force-stopping it.

## 0.12.115 - 2026-12-15

- On a phone, the Hoard and New Arrival badges on Album Details sit on the cover's top-left corner, as they do on the web, instead of its bottom-left.

## 0.12.112 - 2026-12-15

- Tests only, no change to the app: each pytest process now freezes what test collection leaves alive (about 525,000 objects) before the first test, so full garbage collections no longer rescan them. On a three-worker CI shard those collections paused a worker for up to 1.5 s, and up to 2.9 s within three seconds, inside tests with tight time budgets; the cover lookup test that checks a request uses its remaining 3-second budget failed once that way. With the freeze the longest pause fell to 0.7 s, and the time tests spent paused by about two thirds. No budget, timeout or assertion changed.

## 0.12.111 - 2026-12-15

- A library scan now splits a track artist tag into separate artists by the same rule a tag edit and the track display already use. "Transatlantic; Neal Morse" on a Transatlantic album credits Transatlantic and Neal Morse, not one artist named "Transatlantic; Neal Morse"; "Owner feat. Guest" and "Owner / Guest" split only when Owner is the album artist; repeated names are credited once. A tag with several separate values keeps them in order. Albums already in the library change only when their files are read again (a changed file, an artist tag edit, or a Full Rescan); nothing is rewritten on update.

## 0.12.106 - 2026-12-15

- Two background checks no longer look past this library's own database on its Postgres server. A waiting Ignore no longer stays unstarted while some other database on the same server holds a lock with the same key; the "stuck" clock starts as soon as this library is free. Loose Tracks no longer re-reads tracks at the next start because a transaction was open in another database while the store was built. Production keeps one Album Haven database per server, so this mattered on servers that hold more than one database, such as test servers or a production copy kept beside production.

## 0.12.105 - 2026-12-15

- Tests only, no change to the app: the selected-artist performance test that counts gallery requests during an artist selection now waits, when the app's start-up work is still running, until it finishes and then loads the library again before it starts. It shares its app with the stale-projection test before it. When that test failed early, it skipped its own wait for the projection rebuild, so the rebuild was still running here, and the gallery refresh that follows a rebuild landed in the measured selection as a second request.

## 0.12.101 - 2026-12-15

- CI only, no change to the app: the pull-request pipeline runs the Python tests in eight shards of three parallel pytest workers each, instead of twelve one-at-a-time shards, so the suite can grow without adding shards. Each worker after the first has a Postgres server of its own (a copy of the job's migrated databases on its own port) and its own cluster for the dedicated empty-database tests, because locks, the snapshot horizon and autovacuum are shared across a server. Measured on run 49520644147, the slowest job took 10.0 minutes. Every test still runs exactly once, none runs serially, and no timeout or time budget changed. A test still running after 60 seconds is now named with its stack by a report that cannot crash the test process, in place of faulthandler's timed every-thread dump; faulthandler still reports real crashes.

## 0.12.100 - 2026-12-15

- Tests only, no change to the app: the Album Details test that marks an album as a version now waits after enlarging the window until the gallery has finished re-laying out its cards before it right-clicks a card. That re-layout happens a moment after the window changes size and shifts the gallery's scroll position, and any scroll closes an open context menu. When the test was faster than the re-layout, the menu it had just opened closed again, and the test failed after waiting three minutes for "Mark as a version".

## 0.12.99 - 2026-12-15

- Tests only, no change to the app: the Android shell's handshake smoke test now keeps only the app's answer to its own handshake. Before, a playback or update event that the app sent right after the answer could replace it before the test read it, so the test failed now and then with "No value for ok".

## 0.12.98 - 2026-12-15

- Searching for an artist while a scan runs no longer stalls the page as long. Each search used to copy the whole Artist Tree twice, once when the search started and again when it was cleared, so the browser had to clean up several megabytes of copies, sometimes in the middle of the next search. On a library with about 6,300 artists, each search allocated about 1.3 MB instead of about 0.5 MB. The search now keeps the tree it saved and gives it back as it was. A search that ends on an artist missing from that tree still puts the artist at the top of the restored tree.

## 0.12.97 - 2026-12-15

- Tests only, no change to the app: the phone tests' shared wheel-scroll step now waits until the gallery, album or cover area has actually scrolled and come to rest before the test reads its position. Before, the test could read the position before the browser had applied the scroll. That made the Artist Tree Back test fail now and then with a scroll position of 0.

## 0.12.96 - 2026-12-15

- Showing a search result no longer lays out the gallery an extra time. When the gallery reappeared at the top of a new result, it laid out the whole page a third time to keep the top card in place, even though at the top there is nothing above that card to shift. That extra pass cost about 40 ms each time on a slow computer, more during a scan. Resizing the window while scrolled down still keeps the card you were looking at in place.

## 0.12.95 - 2026-12-15

- The cover lookup's artist-website step now uses the configured MusicBrainz address (`MUSICBRAINZ_BASE_URL`) and web-search addresses (`BING_SEARCH_BASE_URL`, `DUCKDUCKGO_SEARCH_BASE_URL`), the same ones the other cover providers already use. Genius album discovery does too. Before, these steps always called musicbrainz.org, bing.com and duckduckgo.com, ignoring a self-hosted MusicBrainz mirror. With the default settings nothing changes.

## 0.12.94 - 2026-12-14

- Android: playing a long or hi-res track no longer holds it in the app's memory. Audio as it arrives is written to the device's track cache and read back a little at a time, for seeks inside it and for replays, instead of being held whole in memory (up to 64 MB per track, plus copies to cache and replay it), which could run the app out of memory on phones with smaller limits. Seeking, quality switches, offline playback and track changes work as before.

## 0.12.93 - 2026-12-14

- CI (Android): before the API 29 tests, the emulator's heap is checked and logged. One emulator boot gave every process a 16 MB heap instead of 512 MB, and PlaybackNotificationTest ran out of memory. The check reads the heap setting and the heap a started process actually received. If either is wrong, it restarts the emulator's framework with the right setting; if that does not fix it, the step fails with a clear message.

## 0.12.91 - 2026-12-15

- CI only, no change to the app: the Python test job now copies its second, pristine test database from the first one instead of running every migration again. The copy takes 2–4 seconds instead of 32–39. The copy must carry exactly this checkout's migration ledger, and it passes the same privilege probes. Before switching, a proof run compared a copied database with a fully migrated one: schema, privileges, default privileges, owners, sequences and row counts matched on every shard, and the migration-owned rows differed only in the time each migration ran.

## 0.12.90 - 2026-12-14

- Phone: going Back from an album to the gallery now returns to exactly the place you left. Occasionally it came back about 50 pixels off and stayed that way until you scrolled.

## 0.12.89 - 2026-12-14

- CI only, no change to the app: the pull-request pipeline runs the Python tests in twelve shards instead of ten, so no shard's job reaches the 15-minute limit. One shard on main took 15 min 15 s after the move to ten shards. Each test file's weight is now its slowest time across eleven measured runs, so each shard holds about 9.8 minutes of tests plus at most 3.3 minutes of setup. Every test still runs on exactly one shard, and no timeout or time budget changed.

## 0.12.88 - 2026-12-14

- Diagnostics only, no change to how saves behave: the Edit Tags save-timings log line now also reports garbage-collector pauses (full passes and their milliseconds) during the save and in the step they fell in, so the slow first save after start (FTC-TAGS-031P) can be traced to its cause.

## 0.12.87 - 2026-12-14

- Tests only, no change to the app: the album-source cases (FTC-ALBUM-DETAILS-023 and the other cases in that file) no longer time out at random while they wait for the cover pass after a full rescan. The test marks every other album as recently searched, so the rescan searches only the case's own albums. The test app's start-up seed now keeps those marks; this change writes them once the app has started, and also marks the albums the rescan adds from files already on disk, keyed from their files with the app's own reader. Before, the rescan searched those albums at the test provider's pace of about 3 seconds each. After each rescan, the case fails and names any other album the cover pass searched. The wait time is unchanged.

## 0.12.86 - 2026-12-14

- Artist relations: a quick scan that ends while another part of the app is rebuilding the artist relations no longer reports the relations step as finished. The scan used to overwrite that step's progress and mark the relations ready, so the Library status page could show them done while the rebuild was still running, and the open page could miss the refresh when the rebuild did finish. The scan now leaves the step to the rebuild, including when the relations were set aside for a rebuild while the scan was still running.

## 0.12.84 - 2026-12-13

- The first tag save after the app starts is no longer slower than the ones after it. That save used to load the readers for every audio format while it wrote the files; the app now loads them in its start-up warm-up. The consecutive-saves timing test FTC-TAGS-032P also waits for that warm-up to finish before its first save, so the first save is not measured against start-up work.

## 0.12.83 - 2026-12-14

- CI: the Python tests in PR Gates run on ten shards instead of five. Each test file is weighed by its slowest of six measured runs (several files run at one of two speeds from run to run), and any test whose median passes two minutes (today, the 15,000-album journal replay, one production-size gallery refresh and one library-scale file-name search) is placed on its own instead of with its whole file. Only shard 1 collects and checks the test inventory, which is the same on every shard; if it differs, shard 1 fails and so does the run. No test, timeout or budget changed.

## 0.12.81 - 2026-12-14

- Android app: coming back to the app no longer flashes a black screen before the library. Android throws away what the page has drawn while the app is in the background, so until the page drew again the screen showed the app's black background. The app now shows the page as you left it for that moment, and the live page replaces it as soon as it draws, within a second at most. Taps go straight to the page underneath, so nothing waits on the picture.

## 0.12.80 - 2026-12-14

- Tests only, no change to the app: the check that scrolling loads every page of the All artists gallery (FTC-GALLERY-STARTUP-006) no longer waits 30 seconds after a scroll that stopped short. It scrolls to the bottom once room appears below, but that room can appear before the page just loaded is drawn. The page is then drawn under the scroll, which ends a whole page above the bottom, too far for the next page to be due, and the test used to wait without scrolling again. On PR #388's run the gallery stood at Mastodon, the end of the third page, with the fourth already loaded below. While no new page arrives, the test now keeps scrolling to the bottom, as a user would; at the bottom it does not scroll, so a gallery that loads nothing there still fails. A timeout now also reports the scroll position, the last artist drawn, and the last page requested.

## 0.12.76 - 2026-12-14

- Tests (Android): the plain "Paused" notification test now binds only a playback service that read the test's paused-player setting when it started. On the API 29 emulator, Media3 could create the service again from the previous test's last start request, just before this test switched the setting on. The test then bound that copy, which never posted the plain notification, and timed out after 75 seconds. A service started under another setting is now stopped and a new one bound.

## 0.12.71 - 2026-12-13

- Playback: a song this browser was asked to play just before another browser's Play here took playback from it no longer starts afterwards. That press used to go on loading in silence after it lost. Play here in this browser already silences such a song before it sounds (0.12.33); now the song never starts at all.

## 0.12.65 - 2026-12-13

- Deleting a pasted cover right after Save, before the save finishes, now removes it for good. When you reopened Cover Look Up while the save was still running, the lookup sometimes knew the album by a different internal name than the save did, so the delete went out at once instead of waiting for the save. The server could not find the file that was not written yet, the delete failed, and the deleted card came back. A delete now always waits for that album's save, whichever way the lookup was reopened. This fixes the intermittent FTC-COVERS-028 failure (an extra cover.jpg card after the delete).
- Deleting a pasted cover before its save finishes, when that save then fails, no longer brings the pasted card back. The delete waits for the save; after the failure there is no cover.jpg to delete, so the server answers "not found". The lookup used to put back the list from the moment you clicked Delete, pending pasted card included, and selected it again. Now "not found" means the delete stands: the card stays gone, the fallback card stays selected, and no delete error appears (you still see the save's own error). Any other delete failure brings back only the card of the file that is really there, in its old place, and selects it again only then; if the lookup does not know that file, it reads the folder once. The same "not found" rule applies to any delete of a file that is already gone: the card leaves and no error shows.
- A deleted card no longer reappears while its delete is still waiting for the server. A folder listing that no longer named the file made the lookup forget the deletion, so a later listing that still named it (the folder index can lag) showed the card again. The lookup now forgets a deletion only once no delete of that file is waiting for its answer.

## 0.12.52 - 2026-12-13

- Gallery: selecting another artist in the sidebar now shows that artist's gallery from the top in its very first frame. When the gallery was hidden for a moment during the switch, the reset to the top did nothing, so the new gallery first appeared at the previous artist's place (for example, at the bottom, under a family member's heading) and jumped to the top a fraction of a second later. The reset now waits for the gallery's first laid-out frame and applies before that frame is drawn.
- Gallery: the header names the selected artist from the new gallery's first frame. Selecting an artist with a family briefly showed one of its members (for example "Control Signal Lead · 10 albums") before the header changed to "Control Signal Partner family"; it now shows the family header at once.

## 0.12.43 - 2026-12-13

- Tests: when the wait for an idle scan and cover refresh, or for a finished incremental scan, times out, the failure now shows the last server status. It used to print the source code of the function meant to build that message (FTC-ALBUM-DETAILS-023).

## 0.12.33 - 2026-12-13

- Multi-root follow-on fixes from the Sandbox1 acceptance:
  - Search: reloading the page during a search keeps its results on screen and never opens Loose Tracks. While a search lists artists, the Artists tree buttons carry the search dot, drawn in the player's main colour in every theme. Every indicator dot on a button (search matches, info, the Problematic Files filter) is one shared ActionButton dot, the same size and place on every button.
  - Contributors: a CSS ownership check (`npm run check:component-css-ownership`) and a Claude Code edit hook stop page stylesheets from restyling shared components.
  - Gallery: folding or unfolding the side panel keeps a scrolled gallery still. Cards keep their row height, covers stay sharp, labels keep their indent, and nothing jumps when the fold ends. The fold starts from where the settled gallery is scrolled and checks its first frame, so the cards stay still at the click, also near the gallery's end. Folding and unfolding many times in a row keeps the same top card in place, also when the panel is folded back mid-motion. Section headings that have not changed stay in place while the gallery measures its cards.
  - Cover Look Up: a saved cover carries its art quality into the open Album Details, and after an ordered save the gallery card shows the new picture without downloading it again.
  - Album Details: a library change that arrives while Album Details shows its kept copy only checks whether the album changed.
  - Problematic Files: a later page of the list joins an album whose details a search already loaded.
  - Album Details: the second artbox stores, stacks and browses up to three ordered covers of its own, through the same Cover Look Up as the first. Stepping one artbox never changes the other, and both show their front art at one size. A second artbox saved with no cover stays, empty, and the cover stack never blanks or reloads after a shuffle or a save.
  - Problematic Files: a CUE sheet whose audio has no album is listed, with its path; owners can open its folder.
  - Gallery: a resize that keeps the column count (even by one pixel) keeps a deep gallery on the card it shows.
  - Player: after a reload, the restored song waits for the browser's decoder check before it streams, so it never stops on an unplayable format.
  - Utility Loops: reopening the Loops tab right after a loop is saved shows the saved loops instead of staying on "Loading loops...".
  - Gallery: the long-scroll memory test folds the Artist Tree first; slow requests (over 1 s to first byte) log where they waited.
  - Player: Play here ends a press still waiting for its answer, so a song switched to during a takeover never sounds after it.
  - Album Details: after a second-artbox save, the redraw keeps the second artbox's cover instead of reloading it.
  - Saves: each track file's system identity is stored when it is indexed, and media writes hold Postgres reservations that check that identity before writing. A whole-root reservation holds a bounded number of locks.

## 0.12.32 - 2026-12-13

- Problematic Files: an album you exclude from Problems stays gone even when the server applies the exclusion a moment later. If the library was busy when you clicked Create Exception, the server kept the exclusion and applied it afterwards. Until the list was updated, reloading or searching brought the album back with the excluded problem. The page now keeps your exclusion over those reads, as it already does for tag edits.
- Tests only: when the Problematic Files exclusion test (FTC-UTIL-PROBLEMS-001) times out waiting for "Nothing found.", its error now names the checks that failed and shows the page's search state.

## 0.12.30 - 2026-12-13

- Tests only, no change to the app: the phone check that the Admin page opens within 1 second (FTC-SETTINGS-NAV-002) no longer starts its clock while the "Just a sec" start-up screen is still on screen. It used to tap Settings and Admin as soon as Home existed under that screen, so the time it reported included the end of start-up, and once, when start-up ran long, it reported 1.6 seconds. It now waits until the start-up screen is gone, as the owner does, before it taps. The 1 second target and 1.4 second limit are unchanged.

## 0.12.29 - 2026-12-13

- Problematic Files: an album the library watcher adds while the list is open now always appears in it without a reload. The list refreshed as soon as the library changed, but if the background pass that checks the new album was still running at that moment, the list was read without it and, when that pass started and finished between two status checks, nothing read the list again. The index now keeps a revision that moves each time it checks albums; the status check reports it, and the open page reads the list again only when it moved since the page last read it, so a long scan that leaves changes waiting causes no extra reads.

## 0.12.28 - 2026-12-13

- Tests only, no change to the app: the check that an album rename reads the same amount at 2,001 and 6,001 albums no longer fails at random. The test now cleans up (vacuums) its seeded albums itself, as Postgres's background cleanup would. Before, that background cleanup ran at an unpredictable moment, before one measured save and not the other, so the two saves were measured against differently prepared tables. The 25-row limit is unchanged.

## 0.12.22 - 2026-12-13

- Problematic Files no longer jumps back to the old album when you open a track you just moved to another album while the save is still running. Right after a save, the list can still show the old album's entry from before the move, with the moved track still in it. The album you opened now stays listed and selected until the save is done, and an old entry like that no longer decides which album a track belongs to. This fixes the intermittent FTC-TAGS-020 failure ("Студийные записи5" showed "Студийные записи").

## 0.12.16 - 2026-12-12

- Tests only, no change to the app: the Cover Look Up test FTC-COVERS-028 no longer misses a reopen that appears at once. Its frame recorders now wait for one more painted frame before they stop, so a screen drawn from cached results is still checked.

## 0.12.15 - 2026-12-12

- Tests only, no change to the app: the Artist Family test (FTC-ARTIST-FAMILY-019) no longer gives up on a visible album right after opening an artist. The gallery scroll helper now decides whether the gallery is already at its top or bottom from the same layout it measured the album in. It used to check a later one, after the gallery had jumped back to the top.

## 0.12.14 - 2026-12-12

- Tests only, no change to the app: the long loop test (FTC-UTIL-LOOPS-021) measures the bottom player and the saved-loop buttons only after their animations end, and it deletes the loops it saved even when it fails, so a retry starts from an empty Loops tab.

## 0.12.13 - 2026-12-11

- Cover Look Up: after the library watcher finds a new album and looks up its cover automatically, the first Cover Look Up opening shows the found cover's card from the image the lookup already downloaded, instead of downloading it from the provider again. This also makes the browser test FTC-COVERS-018 stable.
- Player: a song you start and then leave right away (reload or close the page) is still restored when you come back.
- Edit Tags: while the editor opens, its title names the album you are opening, never the one it showed last.

## 0.12.12 - 2026-12-11

- Tests only, no change to the app: two browser tests that failed now and then are stable. The Problematic Files exclusion test (FTC-UTIL-PROBLEMS-001) no longer waits forever for a "saving" state that can end before the test looks. The cover lookup test (FTC-COVERS-007) waits for a cancel to be accepted before it lets the held provider answer.

## 0.12.11 - 2026-12-11

- Android app: after an in-app update, the app still reopens, or shows its "updated" notification, when Android drops its update broadcast or stops the app's own follow-up jobs during the install.

## 0.12.9 - 2026-12-09

- Android app: a page that does not wake within 5 seconds after you return to the app loads again from the phone's copy of the library, as a start does, instead of skipping the copy for the "Connecting" screen and a full reload from the server. The phone's log now records whether the page's script ran after the return and how long a healthy page took to answer.
- Android app on Samsung phones: after a pause, the "Paused" notification now stays for 24 hours instead of 6. While it shows, the app keeps running in the foreground, so Android does not freeze it for a day after a pause.

## 0.12.8 - 2026-12-08

- Phone: pinching a track table with two fingers (Album Details, Loose Tracks) resizes it smoothly, from today's size up to 1.6 times. Titles end in "…" as rows grow, and the row under your fingers stays put. Each account's phone layout remembers the size, like the gallery's column count.
- Phone sign-in: the login and password fields and the Sign in button move up above the keyboard, so typing never hides them (in the Android app and in phone browsers).
- Edit Tags: the first merge after a split no longer waits behind the gallery preparation that runs at start-up.
- Server: database connections work with psycopg-pool 3.3.4. Its release on December 8 stopped every first connection from opening (30-second timeouts), so 3.3.3 was pinned for a few hours; the pin is lifted and 3.3.4 or newer is now required.

## 0.12.7 - 2026-12-06

Freeze-guard candidate: whole-library work removed from requests, saves and scans; file-backed app data retired and guarded.

- Search: duplicate warnings come from stored results without per-search index upkeep; a search's Loose Tracks read uses the store's indexes and is skipped when the search found none; every request and save reads artist aliases by key through a bounded per-publication cache instead of loading the whole alias map (guard BI-18).
- Gallery: headers that fall behind catch up album by album from a change log, live, with progress, also after a database restore; the end of a quick scan no longer rebuilds whole gallery scopes.
- Full Rescan writes only the artist-relation rows that changed (one changed track: 51,395 rows to 21); an unchanged rescan writes none.
- The gallery update after a save reads only the changed albums, also before table statistics exist (statistics are gathered after a full seed).
- Browser storage: every device storage key is registered with a bounded class; unsaved tag edits are capped at 500 and never dropped.
- Relations: a scan hands stale or missing artist relations to their owner instead of rebuilding them inline; a failed start-up retries in the background (5 attempts) with progress; a parked projection is rebuilt in the background.
- News opens from the Postgres library like Home, and start-up no longer builds the whole library's artist groups; Home no longer returns the unused recently played rows.
- During a scan, Home and News read the Postgres library instead of rebuilding the whole library in memory on every request (47-65 s each on a production copy).
- Adding or removing a library root replays the change journal inside the root-change reconciliation, so its publication is no longer racy and reads fewer statements.
- Start-up connection warm-up waits for connections still opening and counts only open warmed ones.
- Start-up: fewer boot layout passes, and the root fetches its artist tree after the first screen (#248). The first gallery artwork no longer waits for Chrome to build its font list: buttons inherit the page font and the info icon is an SVG (#276).
- A source switched on the phone keeps the Sources menu open while the artist tree follows.
- Saves no longer create temporary tables (no catalog writes per save).
- Cover provider cache: expired answers are pruned in bounded batches; the finished cover cache and attestation status-list start-up imports are removed.
- Guards: structured file stores in runtime code (BI-16), per-entity bounds on new jsonb migrations, no structured data files left by functional shards; the old whole-projection rewrite function is retired.
- Migrations: 0340 (cover provider cache expiry), 0341 (alias names by folded identity), 0344 (gallery membership change log), 0347 (artist search projection diffs), 0349 (statistics after a full gallery seed).

## 0.12.6 - 2026-12-06

- The server now catches up on library changes it missed while it was stopped or its folder watcher was not running, such as tags edited in another player. At startup, after the watcher restarts and every 15 minutes, it reads Windows' change journal of each library drive and re-checks only the folders that changed. When the journal cannot say what changed (a folder renamed, moved or deleted, a reset journal, or more than 2,000 changed folders), it starts one quick scan. A drive whose journal Windows does not let the server read (C: without administrator rights) is re-checked at startup and after a watcher restart.
- A watcher that stops is restarted, and if it cannot be restarted, the server reports itself unhealthy so the health watchdog restarts it. A new "Automatic recovery" switch under Server settings › Library watcher turns this off; it is on by default.
- A file-tag album rating of 0 now counts as "not rated", the way foobar and other taggers store it. Those albums (27 in production) are no longer counted as failed rating imports, and an album tagged 0 no longer shows a file-tag rating.
- Library settings no longer has the Album ratings section with its Import ratings button. Every scan and every watcher update already copies file-tag ratings into albums without an app rating, so the button had nothing left to do.

## 0.12.5 - 2026-12-05

- Android: the media card on the lock screen and in Samsung's notification shade keeps the song's cover after Next. The notification and the card ask for the same cover, and one of them giving up its request no longer takes the picture away from the other.

## 0.12.4 - 2026-12-05

- Phone search: a search leaves the field open with its query. Tapping that field again now puts the cursor after the query, wherever the finger lands, instead of sometimes at its start. Once the field is focused, a tap still places the cursor where you touch.

## 0.12.3 - 2026-12-05

- Android: a song no longer stops at its end and waits until you tap when the next song is already stored on the phone. The next song now starts by itself, as later songs did.
- On Android on Samsung phones, a paused song stays in the notifications. One UI hides a paused media player about a minute after the pause, from the shade, the Now Bar and the lock screen. Album Haven now replaces it then with an ordinary "Paused" notification showing the song, artist and cover, with Play and Next. Play resumes and brings the full player back. The notification is silent, stays at the top of the list, and goes away after 6 hours of one pause. Other phones keep the paused player as before.
- On Android 13 and later, the first song played asks once to allow notifications, which the Paused notification needs. If Android no longer shows that question, a one-time message offers a button to the app's notification settings.
- Android: after an update, the app loads once. One UI reopens it on the page you were on, and the app opens itself only on phones where the system does not.
- Test and CI only: the stable APK is built automatically after a release whose PR changed the Android app; device tests that the player bar and track row follow the phone's player and that Album Details survives One UI's relaunch after an update; heavy regression gate runs are named by their gates and commit, and agents start one per commit.

## 0.12.2 - 2026-12-04

- Operations only: migration 0348 lets the strict release migrator accept a database whose ledger history was explained once and then changed by later merges (production after 0.12.1: four migrations renumbered after they ran, branch versions of 0108-0111, and 2026-11-15 attestations made stale by files that have since arrived). A second reviewed reconciliation retires the stale attestations and records new ones; nothing in the ledger is rewritten. The app does not read these tables. On `album_haven_core`, the ledger tool's second reconciliation applies 0348 together with its attestations and retirements in one transaction.

## 0.12.1 - 2026-12-04

- First start after an upgrade from 0.11.x: when a 0.11 build kept writing its own artist relations after the Multi Root migrations (production: 14,918 changed albums and a library-wide change), the start-up now rebuilds the relations once from the library, with progress in the relations step, instead of replaying the changes for about 14 minutes and then refusing ("Legacy publication differs from the scoped source rebuild; journal retained.") on every start. Tag edits work again afterwards. No migration.

## 0.12.0 - 2026-11-29

Multi Root: a library can span several root folders (Main Library, Hoard, New Arrivals), with the owner's acceptance fixes from rounds 1–18.

- Library roots: Settings › Integrations › Library manages Main Library, Hoard and New Arrivals folders; the gallery and Album Details mark each album's source, and duplicates across roots are marked on both copies, also right after a rescan.
- Loose Tracks: a per-artist store kept current per track, built once at start-up with "Preparing Loose Tracks… N%" progress. Only tracks Problematic Files lists show "!", the hover names the real problem and opens its entry. A search that matches only loose tracks opens Loose Tracks with the track highlighted. Section headers drop the total length; rows are a little more compact.
- Tag edits redraw at once: a new Album Artist or track artist appears in the tree, gallery and Album Details the moment you save; a moved album appears in its sorted place, a merged-back track's album keeps its full track list, and an artist left with no albums leaves the tree. The gallery keeps its place when a save overlaps loading more albums.
- No request rebuilds the whole library; the home gallery only reads stored duplicate results, and the first search after a page load is no longer held up by the background totals refresh.
- Problematic Files: a fixed album leaves the list without selecting another or moving the list; an entry shows one Paths section; the watcher's newly found album appears in an open list.
- Cover Look Up: opens at once from a notification card (a split album goes straight to its release chooser); pasted images are kept per user for 7 days (10 per album, 32 MB each) and leave PASTED IMAGES once saved as the cover; a pasted copy of a picture already shown scrolls to it instead of adding a card; old lookups no longer stay "running"; rescans ask providers again for missing or poor art.
- Settings › Integrations: ALL-CAPS section headings with a divider, golden Library subsections with their action on the same line, a darker gold in light themes, and Last.FM status under SCROBBLING.
- UI: one shared spinner; dropdowns join their buttons with clean square corners; artist header labels stop before the buttons; Edit Tags always shows on desktop; Home closes Problematic Files and Album Details on the phone; the Admin menu opens on the first tap.
- Privacy: a member who may not read library paths receives none. Each track arrives as its opaque track reference (the same ones 0203 stores), which plays, opens its album and records listens; folders and other paths are left out.
- Startup: the database connection pool is warmed on its own thread so the first actions after a restart are fast.
- Migrations: 0300 (Loose Tracks rows by artist), 0301 (remote cover previews), 0309 (pasted images), 0310 (Problematic Files items by track path, Loose Tracks build progress), 0311 (album cover size index), 0312 (retire the library-wide relation views copy), 0313 (remote cover previews by age), 0314 (New Arrivals auto-removal lookups), 0315 (revoke the unused copy-retirement function), 0316 (library root activity journaled by album), 0317 (Problematic Files track-path index without a pending list, so Loose Tracks' "!" lookups stay fast after a rebuild), 0318 (indexed loose-track search text, so a search knows whether a loose track matches without reading the whole Loose Tracks store), 0319 (album cover path index, so an older album's gallery cover is versioned by its file hash like Cover Look Up), 0320 (exception-override intents, so an override saved while a scan publishes is kept and applied after it instead of deadlocking on the publication lock), 0321 (track-file triggers once per statement, so a rescan that marks a removed root's files missing journals each album once), 0322 (accepted order of cover saves, so the newest accepted pick of an album or a shared cover file wins and a cover chosen during a scan survives it). Apply them as the migrator, then run `scripts/prepare_duplicate_results.py` before starting the app.
- Test and CI only: tighter timing limits for 18 measured interactions, the FTC-TAGS-015 gallery timing measured inside the page, and stale unit stubs brought up to date.

## 0.11.70 - 2026-12-04

- A cover save no longer fails when Windows briefly refuses to replace the old cover.jpg because another program has it open for a moment. The save retries for about two seconds. If it is still refused, the log names the program holding the file. In production 19 of 32 cover saves to formerly read-only files failed this way.

## 0.11.69 - 2026-12-03

- On Android, after an app update the app reopens the page you had open, Album Details included, even when Samsung One UI relaunches the app a moment later from its home-screen icon: for two minutes after the updated app first shows your page, a new launch returns to that page instead of Home.
- On a phone or a desktop with high display scaling, the cover in Album Details is now sharp: once it shows, a 1000-pixel version replaces the 480-pixel one wherever the screen would enlarge it. The 1000-pixel version is made the first time it is needed and kept. Gallery tiles keep their 480-pixel previews.
- In Cover Look Up, keyboard focus stays on the task card you were on when the drawer redraws.
- After you pick a cover in Cover Look Up, the open Album Details cover waits until the new picture has loaded before swapping it in, instead of briefly showing a blank image.
- Opening Album Details is faster on large libraries: the compact player no longer forces the browser to lay out the whole gallery on every open (it measured the navigation rail even when it was not docked).
- Correcting a misspelled artist in Edit Tags to the artist it is grouped with no longer rebuilds the whole library's artist relations (about 25 seconds of work that slowed everything else); only that artist group is recounted.
- The first sign-in page after the server starts no longer pauses every other request: the server now prepares its sign-in checks, including a deliberately slow password hash, in the background instead of on the thread that answers requests.

## 0.11.68 - 2026-12-03

- The automatic cover lookup asks Bandcamp only through addresses MusicBrainz links to the artist or label, and finds the album through the links on that Bandcamp page. It no longer guesses Bandcamp addresses from names: about 4% of guessed album pages existed, no guessed result had ever been saved, and the misses made Bandcamp answer "too many requests". Bandcamp requests are also spaced one second apart. A cover lookup you start yourself still searches Bandcamp more widely.
- Saving a cover or editing tags now works on files marked read-only in Windows (common for files copied from CDs or archives). The app clears the read-only mark on exactly the file it is writing, at the moment it writes; no other file changes.

## 0.11.67 - 2026-12-02

- On Android, the player bar and the track list follow the song the phone plays again after Samsung relaunches the app (for example right after an update). Before, the page stopped hearing the phone: the bar kept showing an earlier song with Pause, the track list sat at 0:00, and neither moved to the next song until you pressed Pause.
- On Android, a paused media card stays in the notifications and on the lock screen with a working Play button even after the app is swiped away from Recents.
- An Android CI test that swipes the app away from Recents is now reliable (it closes the card with its Close action instead of a fling that the launcher sometimes ignored).
- Searching or looking up covers while Edit Tags saves no longer stalls for up to a second: the server keeps its long-lived library data out of Python's full garbage-collection passes once it has warmed up.

## 0.11.66 - 2026-12-02

- The cover lookup no longer stops partway with "Targeted cover persistence did not update the complete selected album inventory." A folder of loose tracks that belong to no album (a personal mix folder, for example) cannot hold an album cover; that folder now fails on its own and the lookup goes on with the rest of the queue.
- The automatic cover lookup no longer searches folders that are not one album: loose tracks, custom collections and other non-album tracks, and folders whose songs carry three or more different album names (disc names like "CD 1" or "Disc 2" count as the same album). A cover lookup you start yourself still works on any folder.
- The cover lookup keeps using the local MusicBrainz copy when one of its answers is slow. Before, a single request that ran out of time made the app treat the local copy as down for five minutes and send every Bandcamp search to the public MusicBrainz service, where nearly all of them failed.

## 0.11.65 - 2026-12-02

- The first song you play after opening the page starts sooner: for an MP3, the server now reads its sample rate from the frame map it already keeps instead of starting FFmpeg to report it.
- A song's waveform now starts building once the server has answered the song's request to play, instead of at the moment you press Play. Built from the press, it competed with the song's own start for the server's CPU; it still appears with playback.
- On Android, after an app update the app reopens on the page you had open, instead of sometimes landing on Home, and when it may not open on top it shows the "Album Haven updated" notification. This now also works when Android briefly relaunches the old version during the install.
- "Play here" takes over reliably: a press waits up to 30 seconds for a busy server instead of giving up after 10 (when it used to give up, playback stopped everywhere), continues the song actually being heard even during the other device's song switch, and an explicit press always wins over the other device claiming a song at the same moment.
- A page shown from the device copy while the server gives no answer arrives with its "Offline" line already shown, so it no longer depends on a script loading; the line goes away within a few seconds of the server answering again. A script missing from the copy now gives up after 10 seconds instead of waiting forever.
- On Android, the media notification card keeps showing the song's cover: a cover that failed to load once no longer leaves the card black for the rest of the song. The app keeps the playing song's cover itself, retries a failed load, and no longer lets a system browse request push the playing cover out.
- The gallery's Sources filter shows a blue dot on its button while any source is off (only once its menu is closed). Artists with no albums in the selected sources disappear from the artist list at once; the page you are on stays on its artist with "No albums in the selected sources" and a Show all sources button, and turning the source back on brings the artist back, selected.
- Cancelling a scan right after it starts now leaves the library idle with Full Rescan offered. Before, a cover lookup the scan had just queued still ran after the cancel, so the status menu offered Go to Library Status Page instead.

## 0.11.64 - 2026-12-02

- The automatic cover lookup now runs during a library scan instead of waiting until the scan finishes, so covers start improving right away. A cover saved while the scan runs is kept: the scan takes in the newer cover when it saves, instead of throwing away everything it read. After the scan saves, the lookup runs once more for the albums the scan just found.
- Cancelling a scan also stops the cover lookup that started with it, so the library is idle right away and Full Rescan is offered again. A cover lookup you started yourself keeps going, and a cancelled lookup no longer starts again by itself.
- The automatic cover lookup after a scan works through albums much faster and starts with the worst covers: albums with no cover, then tiny covers, then covers under the goal size. It no longer opens every cover image to plan the queue (the sizes are already stored), skips albums whose recent search found nothing, asks Apple, Deezer, YouTube Music and Spotify at the same time, and searches three albums at once, with each provider's searches paced so none of them is overloaded.
- An album waiting for its turn with Apple no longer runs out of lookup time while it waits, so a busy queue no longer makes every album time out without being searched. A lookup you start yourself never waits in that line.
- When the local MusicBrainz copy is down, cover searches use the public MusicBrainz service instead of waiting for the local copy on every request. Before, the Bandcamp search timed out for every album, so a "not found" result was never remembered and every scan searched the same albums again.
- Folders of loose tracks whose songs belong to several albums are no longer queued for a cover search and reported as failed. Each of those albums is still searched through its own album folder.

## 0.11.63 - 2026-12-01

- On Android, the track list and the mini player now follow the song the phone plays. When the next song started, the page could stay on the first song at 0:00 while the phone played on; now every playback update from the phone moves the page to that song, unless a song you just pressed is still starting.
- On Android, each time playback stalls the app logs one line with how long it stalled and how much audio arrived meanwhile, so a link that delivered nothing can be told apart from a phone that did not play what it had.

## 0.11.62 - 2026-12-01

- The app no longer sends song file paths to anyone who may not read them. Every answer names a song by its opaque ID, together with its file name, format and an opaque folder ID, and the web player, the waveform, album details, Edit Tags, Problematic Files, moving albums and "Open folder" all ask for songs by that ID; the server turns it back into the file. A path the app cannot name is left out rather than sent, and an answer it cannot name at all is refused instead of sent with paths.
- Owners who may read library paths still see them where they need them: the full path in Problematic Files, Move Album, ignored problems, the Edit Tags folder files and the Edit Tags folder label and row tooltips, and the current scan file and cover folder in the status tooltip. Everyone else sees only the current file or folder name there.
- Listeners see the file name in the Loose Tracks "File path" column instead of its folder path.
- The device copy (Android app and browsers) never keeps those owner-only paths; it stores a placeholder in their place.
- A queue saved by an earlier version keeps playing: the server still accepts the paths it holds, and the next album load names its songs by ID.
- CI now also runs the Android device tests when a change touches the server code they test against, not only the Android app.
- New Android device tests check media keys, a Bluetooth device's Next and Previous, headphones coming out, swiping the app away while a song plays, and a media key with the app closed.
- On the phone, pinch with two fingers to zoom the full-size cover in and out, before or after a double tap, and drag it while zoomed. On every screen, zooming out brings a far-panned picture back to the centre step by step instead of leaving an empty overlay.
- Listening history keeps every part of a song that played, on the web and in the Android app: switching songs mid-play no longer drops the part that was playing, and a play cut off by closing the app keeps the part played so far. This is what a future "most-listened parts of a song" view will be built from.
- A listen heard while offline is kept on the device (web and Android) and sent once when the network returns, with its original time, instead of being lost; signing in as another account never sends it.
- Settings > Integrations > Playback statistics shows Full plays (plays that reached half the song or 4 minutes, the Last.fm rule) and Partial plays, and they refresh together with the Scrobbled count.

## 0.11.61 - 2026-12-01

- A library scan running while the watcher is on now finishes and saves. On Windows with file access times turned on, the scan reading each file made the watcher think the file had changed; the flood of changes started a catch-up of whole library folders, and the scan then threw away everything it had read and reported "cancelled". The watcher now ignores a file being read and still reacts to files being written, added, renamed or deleted.
- A cancelled scan now says why in the log.

## 0.11.60 - 2026-12-01

- On Android, losing the network no longer stops playback with "Playback could not connect.": the player waits, shown as buffering with "Waiting for connection" on the media card, and plays on once the network returns. Reconnects retry at once, then after 0.5, 1, 2, 4, 8 and 15 seconds, then every 30 seconds; a returning network, a Play or a seek retries at once. Audio that runs out while offline waits silently where it stopped instead of moving the bar over silence. Only refusals (sign-in, forbidden, missing media) still stop with an error.

## 0.11.59 - 2026-12-01

- On Android, returning to the app no longer reloads a page that is still waiting on a slow server ("Loading selection"): a page that draws counts as alive, so the app keeps it instead of showing a black screen and then Connecting. A request to a server that stops answering already gives itself up after a few seconds.
- Songs now carry an opaque ID next to their file path in the app's answers, and the player, the waveform and album details can name a song by that ID instead of its path. Each library's songs get IDs once; new songs get one when the app first shows them.

## 0.11.58 - 2026-12-01

- A cover you chose for an album whose file path was lost comes back when the album is saved again (by a library scan or a watcher update), as long as the album's recorded cover matches that file. Nothing else is guessed: an album whose recorded cover does not match keeps no cover.
- Opening album details no longer makes the view reload again and again. The library watcher checks covers about once a minute, and each check used to refresh the open view even when it changed nothing; now the view refreshes only when a cover check changed or failed something.
- The watcher's cover check waits for a running scan to finish instead of skipping newly added folders.
- The watcher saves folders whose tags contain NUL characters, or whose album is held by another identity, instead of failing on them.

## 0.11.57 - 2026-11-30

- Opening a Problematic Files detail whose separate-release key matches no album no longer reads the whole library's duplicate index on that request; it reads no duplicate candidates, so the detail opens without the library-wide read.

## 0.11.56 - 2026-11-30

- The web player keeps playing through a network switch. A song that had fully arrived plays on to its end; a song still arriving plays the audio already received up to a whole frame, and the rest joins it there from the next connection with no gap, skip or repeat. Reconnects retry while audio plays, and once it runs out the player waits silently where it is, however long the outage lasts, and plays on from there when the network returns. A paused player keeps the audio it received when the connection drops too. Seeking while offline plays at once inside the received audio; past it, the head moves to the target and waits there silently, paused if it was paused. A player that had to stop keeps its place: a seek moves it, and Play while still offline no longer resets it to the start. Losing the network no longer stops playback at all: the player keeps its playback claim through the outage, retrying every 2 seconds, and renews it when the network returns, even past the claim's 30-second lease. The server now accepts that renewal until another device has claimed playback, so only another device taking over stops it, and Play after reconnecting or after a long pause no longer shows "Playback unavailable". Pausing offline shows Play at once, keeps the claim's token when its give-back cannot reach the server so the next Play offline goes on instead of locking the player in "Playback unavailable", and no longer shows "Listening history could not be saved" for a save the network never carried (the listen stays open and is saved later). Turning Wi-Fi off no longer leaves the player waiting on a connection that has gone silent without closing: the moment the browser reports it is offline, the player lets that connection go, so a seek past the received audio stays playing in silence at its target and plays on by itself when Wi-Fi returns, and one Play press continues a paused one. The player no longer needs the browser to report going offline, which a laptop with a VPN or virtual network adapter never does: the server sends the web player a small heartbeat four times a second, and a connection that hears nothing at all for 5 seconds, or for under a second while a seek past the received audio waits on it, is gone. How long the server takes to answer no longer counts, so a busy machine (the CPU at 100%) is waited on instead of being taken for a lost connection. A seek past the received audio in an outage shows its place at once with one click, the old audio stops at once, the waveform stays on the seekbar, the head waits silently at the place with the button still on Pause, and the song plays on from there by itself once the network returns. The next connection is tried every 2 seconds at most; one that is only slow to open is given twice as long each time, up to 16 seconds. A start sent on a connection that died without closing goes again on a new one, however many presses follow it, and a start whose playback claim gets no answer plays on while the claim is asked again every 2 seconds, so one press always starts the song; only another device holding playback stops it. A connection lost under a song whose received audio cannot play on (a seek or start still waiting for the server, or a stream with no seek table) no longer stops the player and sends the head back to the start: the head stays where it was, the button stays on Pause, and the song plays on from there once the server answers again, however many attempts fail first, including the minute a Cloudflare tunnel answers with a 530 error page after the network returns. A song chosen while the network or the server is still away starts with one press as soon as the server answers. After a network that froze and came back, playback resumes within about 3 seconds of the server answering again, instead of waiting out a reconnect attempt of up to 16 seconds. A song pressed while the server answered errors (a tunnel coming back) starts within about 2 seconds of the server answering again: refused attempts are retried every second, and the playback claim asks again the moment the connection is back. A seek no longer sometimes stops playback, sends the head back to the start and leaves Play greyed out: the audio player dropped the next piece of the song the seek had just replaced and treated it as an error.
- While another device or tab plays, the player shows "Playing in another tab" centred over the whole player, dimmed most behind the text and less toward the edges, with the other device's song still visible underneath. Play stays above the dimming, bright and pressable, on the web and on the phone. Pressing it moves playback here: the other device's song continues on this one from where it was, and the other device stops and shows "Playing in another tab" in turn. Web and Android now report where their song is each time they renew playback, so it continues within a second or two of the right place. Starting a song from a track list while another device plays still shows "Playback is active in another tab". The "Playing in another tab" status is larger and in the same golden shade as "Nothing is playing", and hovering Play over it says "Play in this tab instead". Closing a tab while it plays no longer blocks playback elsewhere: one Play press in another tab or browser right after plays at once, instead of being refused for up to 30 seconds with "Playback unavailable". A reload of the closed tab that comes back first still continues its song. The same holds after opening another page of the app while a song plays: the tab keeps its playback identity across the page load, so the first Play press there plays at once instead of being refused for up to 30 seconds, even when the leaving page could not tell the server it left. A browser that closed or crashed without a word no longer holds playback: once its connection to the server is gone, other devices see nothing playing and the first Play press anywhere else plays at once. While another browser really plays, pressing a song shows "Playing in another tab" with Play here at once, instead of starting the song and stopping it a moment later. Pressing Play on another song no longer makes the player flick back to the song that was playing before showing the new one.
- A pause gives playback back as soon as its listening history is saved, on the web and on the phone, so other devices see nothing playing and a song pressed on one of them starts without waiting; Play after Pause asks the server first. Closing or leaving a paused tab gives playback back at once, so other devices never wait for it.
- Play here no longer starts a song at or past its end. When the other device has stopped reporting, the song continues from where it was last heard instead of from where it would be had it played on; a song that ended starts from its beginning.
- What a closed tab or a device that stopped reporting last played is kept as its song and the place it was last heard, so Play here can still continue it; signing out clears it.
- Instant return in ordinary browsers (HTTPS or localhost): the library loads from the server as before, and a copy of the last view kept in the browser appears instead when the server cannot be reached or fails at its gateway (as when the tunnel loses its server), covers and images included. A slow connection that still reaches the server waits for it as before and never shows the Offline notice; the notice appears only when the device is offline or the server cannot answer. When a page gets no answer at all for 10 seconds (a tunnel holding requests for its stopped server), the saved library shows with the Offline line while the server is still waited for, and goes live in place once it answers. Every stylesheet and script of the page is kept, so Settings and Account are styled offline too, and so are the images those stylesheets draw (the close X and other icons), also in views never opened online. That view is read-only and updates in place once the server answers. A browser still running the worker of an earlier build replaces it after one more load. Signing in installs the copy, so the library page that follows is kept as it arrives and a connection lost at once still leaves it for a new tab; a first visit without signing in is kept as soon as the page starts, without waiting for every image to load, also on a busy computer. Each save also keeps the scripts and styles of the build it saved, so the copy opens after the server is rebuilt. Private windows and plain-HTTP addresses other than localhost behave as before.
- When Album Haven cannot be reached (the device offline, or the server down behind its tunnel), an artist or view that cannot load shows its name and "Offline. Can't load <artist>, check your network or try again later" instead of leaving another view on screen, with no second notice above it; this also applies to an address never kept, opened or reloaded offline. Album Details stop loading and say "Offline. Can't load the details, check your network or try again later" beside a crossed-out cloud, and the end of a kept gallery that cannot load more says the same about more albums and stays until more load. Once Album Haven answers again (checked every few seconds and at once when the browser comes back online), each of them loads again by itself within seconds, without a reload; a request a tunnel holds no longer delays that. In Album Details and a gallery view, the message is centered, with "Offline" set larger and bold beside a small crossed-out cloud. These messages and the kept-library line ("Offline. Showing your library as last seen, changes are off until Album Haven can be reached") are plain text with a muted crossed-out cloud, without a colored alert box.
- The device copy (Android app and browsers) keeps covers by the server's cover reference, is never shown past the end of the signing-in session, cannot be brought back by a save that finishes after signing out, answers pages before writing the copy, and never breaks a page when storage is full. Copies kept by the previous version are deleted once.
- `ALBUM_HAVEN_APP_COPY=off` switches the device copy off: pages stop loading it and installed copies delete themselves.
- Play here no longer clicks or waits: the other tab fades its sound out over a few milliseconds instead of cutting it, and answers as soon as its output is silent, so the song starts here within the time the server takes to pass the answer on, instead of after about 1.5 seconds of silence.
- In the Android app, a phone whose playback another device or tab has just taken shows "Playing in another tab" at once, instead of a few seconds later.

## 0.11.55 - 2026-11-29

- The unused library cache and library roots file settings (`MUSIC_CACHE_PATH`, `MUSIC_LIBRARY_ROOTS_PATH`) are removed; the app has kept that data in the database for several releases. `MUSIC_COVER_CACHE_PATH` stays for the one-time cover cache import.
- The legacy JSON-to-Postgres import script (`scripts/migrate_app_data_to_postgres.py`) is retired. Upgrade through an earlier release first if you still have pre-Postgres JSON data.
- Test and CI only: resetting an isolated test database first waits for background work the test queued, so a queued gallery refresh can no longer deadlock the cleanup.

## 0.11.54 - 2026-11-29

- Saving a cover no longer does work across the whole library: the gallery, Problematic Files and the rules list update only the saved album, the gallery skips its rebuild check when it is already current, and the in-memory library state changes only the saved album's entries. A cover save on a large library no longer stalls the next Cover Look Up or Problematic Files open.
- After a restart, an MP3's first play no longer reads the whole file again to find its frames: frame maps are kept in the database, one row per file, valid while the file's size and modified time are unchanged. Preparing a queue reads the whole batch's maps at once. Nothing is filled at start-up; any database failure falls back to scanning the file, so playback never depends on the table.
- Start-up logs the time each stage took, from imports to the background warm-up steps.
- Scrolling the gallery right after a restart no longer gets stuck when an album was deleted since the gallery was last published: until the startup rebuild finishes, pages skip albums that no longer exist instead of failing in a loop.
- A gallery scroll that was still in progress while the page was busy merging new results now keeps its position: the gesture is treated as settled only after queued input has been handled.
- The playing song's waveform builds first, at the same priority as playback, even when the computer is busy: it stops any build for the next queued song, splits a long song into parallel parts, and is shared by repeated requests for the same song. Seeking no longer makes the waveform disappear.
- Test and CI only: the freeze guard lets an entry name work it must never reach (`forbiddenWork`), and cover saves are measured at two library sizes.

## 0.11.53 - 2026-11-25

- Android key attestation reads revoked certificate serials from indexed database rows instead of reading the configured status list file on every attestation. A server with a configured status list imports that file once at start-up, with logged progress, and never reads it again; until the import finishes, attestation answers "attestation unavailable" without spending the challenge. `scripts/android_attestation_revocations.py` refreshes the list (`import`) and adds or removes the operator's own revocations (`add`, `remove`).

## 0.11.52 - 2026-11-24

- Cover provider answers (cover searches, MusicBrainz release lists, Cover Art Archive results) are kept in indexed database rows instead of one JSON file that every refresh loaded and every new answer rewrote. An app that may write imports an existing file once, after start-up readiness, with logged progress; the file stays on disk. Cover refreshes in one process share one answer store per database, so a provider miss is not searched again by the next refresh; answers a browse-only app cannot store are kept in memory, capped at 4096.
- Saved loops keep waiting for their waveform while the server builds waveforms one at a time, so a fifth loop no longer stays blank.
- Album Details keeps the current cover on screen while a changed cover loads, instead of showing an empty image; a cover just picked in Cover Look Up, already loaded on the page, shows at once.
- Opening an artist right after a restart no longer waits for the whole-library sidebar to be rebuilt: the artist's gallery shows at once and the sidebar loads on its own.
- Test and CI only: library-size performance targets run on the published production-calibration fixture.

## 0.11.51 - 2026-11-24

- Signing in no longer gets stuck on the login page when the page was left open too long or another tab opened the login page. The app quietly gets a fresh sign-in token and signs you in with what you typed; if it still can't, it asks you to sign in again.
- When a track moved back into its album while another album split from it still shared the folder, the album's cover could vanish for a few seconds. Every album in a split folder now keeps the folder's cover through the next library pass. Covers you chose yourself are never touched.
- A startup response set aside because a cover or tag save happened meanwhile is now asked for again, so the page finishes its first refresh instead of keeping a partial view.
- Search, browsing and Problematic Files details share the cached artist alias maps instead of copying them on every request.
- Browser history entries hold only their place in the app's navigation, not a copy of the view: a view is named by its address. Entries saved earlier keep only that place when the page loads again, and a tag save that moves the current view replaces the address the same way.
- Test and CI only: local tests and test runners refuse the installed Postgres server's port outside GitHub Actions, and the Android in-app update test rides out dropped device connections.

## 0.11.50 - 2026-11-23

- One cache policy for private answers: they are not stored by browser or proxy caches unless a route deliberately allows it, stored covers carry no library file names, and the on-device app copy keeps only pages that fit it. Copies saved in the earlier format are replaced.
- Problematic Files no longer loads its full list twice when opened right after the page loads: the first status check takes the folder watcher's health as its starting point instead of a change.
- Test and CI only: the freeze guard reads an f-string as one SQL text and follows callbacks handed over inside unpacked options, a failed functional gate shard uploads its trace, the startup hydration contract stubs its history scope lookup, and a Cover Lookup timing failure names the longest animation frames and their scripts.

## 0.11.49 - 2026-11-23

- Albums the watcher finds now appear in the Artist Tree without another navigation: a gallery answered before the library change was published is fetched again after 3, 6, 12, 24, 48 and 96 seconds, six times at most.

## 0.11.48 - 2026-11-22

- Scrolling the gallery while its next page loads no longer leaves that scroll unfinished: the page added after the scroll settles now counts as rendered for it.
- Test and CI only: three end-to-end and live database tests no longer race the app's own background work, and the required check reads the Python shards' results from every attempt of a run.

## 0.11.47 - 2026-11-22

- Fixed waveforms and server-side audio conversion on Windows deployments: starting FFmpeg failed on the event loop those servers use. FFmpeg now starts and streams through a shared process helper that works on that loop and stops the process when playback or a waveform is cancelled.

## 0.11.46 - 2026-11-22

- Fixed a 0.11.45 regression: one failed attempt to open another database connection could make requests fail even though working connections were free. Requests now fail fast only when no working connection exists, a slow first connection is waited for, and the app reconnects within seconds after Postgres returns.
- Fixed a second 0.11.45 regression: a database setting made by one task could carry over to the next one, so a later change could be saved only partly if it failed. Every borrowed connection now starts with standard settings, Edit Tags locks use connections nothing else reuses, and the freeze guard rejects session state on shared connections.

## 0.11.45 - 2026-11-22

- Every request and background check now borrows a database connection from a shared pool instead of opening a new one, and the freeze guard rejects any new code that opens its own. If the database is unreachable, requests fail at once instead of waiting 30 seconds.
- Going back, Home, or a Settings or Discovery tab no longer reloads a view that is already on screen; the guard checks this for every such navigation.
- After a tag save, the gallery no longer briefly drops the artist on screen when that artist shares an album with an artist further up.

## 0.11.44 - 2026-11-21

- Clearing a search is faster. The X only empties the box; clicking the search button, or clicking outside the box on desktop, applies the clear. The full gallery then appears straight from memory, as Home does, when the library hasn't changed, and a late search answer can no longer replace it. An artist the search selected stays selected.

## 0.11.43 - 2026-11-21

- Test-only: the bounded-interaction freeze guard now performs every request-capture interaction twice and fails when the repeat sends an identical request more often than the first pass, or sends more requests in total. This catches leaked listeners and duplicated fetches that a single pass misses.

## 0.11.42 - 2026-11-19

- Docs-only: contributor guidance now says that rerunning a failing gate to diagnose it or to verify a fix is expected; only rerunning unchanged code for a lucky pass is ruled out.

## 0.11.41 - 2026-11-19

- Test-only: the Python test suite runs as three parallel CI jobs, so its results arrive in about 14 minutes instead of 33, and four tests no longer wait out a 30-second database timeout.

## 0.11.40 - 2026-11-19

- Right after the library's gallery data is rebuilt (for example on the first start after an update), opening an artist's gallery no longer stalls: the first page loads in well under a second instead of up to 20 seconds.

## 0.11.39 - 2026-11-18

- Test-only: the large-library performance check now records how long the first artist page and Home take even when they pass, so before/after comparisons no longer need a failing run.

## 0.11.38 - 2026-11-18

- The app page itself loads faster: the server reads your saved layout preferences over its already-open database connection instead of opening a new one each time. On the hosted test runner the page response dropped from about 110-170 ms to about 55-75 ms on first load, and from about 75-95 ms to about 45-55 ms after browsing.

## 0.11.37 - 2026-11-18

- Large data responses (artist pages, search, gallery pages, Problematic Files) are now sent compressed to browsers that accept it. Selecting an artist on a large library downloads about 40 KB instead of about 1 MB, and search about 22 KB instead of about 275 KB, which makes these steps faster over a network (about 0.3 s faster for an artist page at 20 Mbps). Audio, streaming, partial (Range) and small responses are unchanged.

## 0.11.36 - 2026-11-18

- A new early CI gate, the bounded-interaction freeze guard, fails any change that makes a click, request or background step do work that grows with the whole library: whole-library loops, repeated identical requests, or blocking file and database work on the server's event loop. It measures each registered interaction at a small and a large size and fails when the counts outgrow their budget.
- Covers are never cleared when a library drive is offline or a chosen cover file is missing. Cover Refresh skips albums on an unreachable drive and reports them as "library root unavailable"; a missing cover file is reported instead of being removed. App startup and the album cover integrity repair keep recorded choices too.
- Last.fm scrobbles that failed to send are retried with no limit on attempts, with holds kept per account, and are checked 30 minutes later: a scrobble counts as confirmed when its time matches and either its artist or its title does. One Last.fm entry confirms only one listen.
- After saving tags, the gallery stays where it was: the artists above no longer drop out, and a jump from the artist bar is immediate again.
- Artist relationships now update when the watcher finds a change while they are being rebuilt; that change could be lost before.
- Cover fetching, the MusicBrainz review status and other large reads no longer freeze the server for other requests.

## 0.11.35 - 2026-11-18

- The hosted Problematic Files regression gate runs its end-to-end cases again; since 0.11.34 it failed before running them.

## 0.11.34 - 2026-11-18

- Hosted regression gates can run just the named end-to-end cases or measured targets (`gates=focused`), so one failure is reproduced or checked in minutes instead of a full gate run.

## 0.11.33 - 2026-11-18

- The player's waveform no longer goes missing when another waveform is still being built. The server builds one waveform at a time and answers "busy" meanwhile; the player gave up after about 1.5 s and showed no waveform for that track. It now keeps waiting, every 2 s, for as long as the track stays loaded.
- The next song is no longer silently skipped when the browser's track cache stops answering. The player looked for the next song in the cache before fetching it ahead, and a cache read that never returned left it waiting with nothing fetched, so playback stopped at the end of the current song. Like the start of a song, it now waits at most 0.5 s for the cache and then streams the next song from the server.

## 0.11.31 - 2026-11-17

- Android: the app keeps playing through a network outage of any length. Losing Wi-Fi no longer stops playback at once with "Playback unavailable": the received audio plays on, reconnects retry with a growing delay of up to 5 seconds, and when the network returns the rest of the song continues from exactly where it was. Pausing while offline keeps the received audio, and Play while still offline plays it on while the app keeps asking the server for playback every 2 seconds, instead of failing with "Playback ownership is unavailable". Only another device taking over playback stops it. Offline, a seek into the audio already received plays there at once, playing or paused; a seek past it puts the head where it was placed, makes no sound and does not advance (Play keeps it there), and when the network is back it plays from there. A paused seek offline no longer unloads the song. The server now renews a claim past its 30-second lease for the device that held it, until another device claims playback, so a phone that played on offline keeps playing when it reconnects.

## 0.11.30 - 2026-11-17

- Hovering Play no longer slides the loop scissors out when the player cannot cut a loop: with no track loaded, while another tab holds playback ("Playing in another tab"), or when playback is unavailable. The scissors stay folded beside Play. If playback is lost while they are open, they fold at once.

## 0.11.27 - 2026-11-17

- The server sends JavaScript, CSS and other text files gzip-compressed to browsers that accept it, so a first visit downloads about 0.6 MB of scripts and styles instead of about 2.9 MB. Images and audio are sent as before.

## 0.11.26 - 2026-11-17

- The server no longer freezes while it builds the library home view (`/home-data`, opened by the phone layout's library home and by the Android app). It read the library root settings from the database twice for every loose or non-album track; it now reads them once per build, and the home, News and file-backed album-detail payloads are built off the server's event loop, so other requests keep being answered meanwhile.

## 0.11.25 - 2026-11-17

- Opening an album from a gallery card no longer shows the "This album was split" chooser; it appears only from a notification about a split album. If an album opened from the gallery changed elsewhere, the gallery refreshes in place, Album Details closes, and a toast says "This album changed—choose it again in the gallery." An album you just split yourself opens the matching release.

## 0.11.24 - 2026-11-17

- Android app: the library offers once to set Battery to Unrestricted, so battery saving stops closing the app in the background and reloading the library on return; any answer is final.

## 0.11.23 - 2026-11-17

- CI only, no application change: adding or removing a Playwright component test now needs only its entry in `tests/ci/test-data-matrix.json`. The foundation gate compares the component job's discovered cases with the matrix's component entries instead of a hard-coded 229, and the inventory and ownership checks derive their totals from the matrix. A missing or extra test still fails by name.

## 0.11.22 - 2026-11-17

- Playback no longer stalls when the browser's kept-track cache is slow to answer: a track's start waits at most half a second for it and otherwise streams from the server.

## 0.11.21 - 2026-11-17

- Test-only: the gallery overlap tests (FTC-GALLERY-NAV-035) wait for the deferred continuation and the settled query before asserting, so they no longer fail intermittently.

## 0.11.20 - 2026-11-17

- Agents can run the search, Problematic Files, HTML reload, Edit Tags and bounded-interaction regression gates on GitHub-hosted runners with the on-demand Heavy Regression Gates workflow, instead of queueing for the owner's machine. Real-library and full-size-library checks stay local.

## 0.11.19 - 2026-11-17

- Test-only: the album credits test (FTC-ALBUM-DETAILS-006) scrolls the gallery with the mouse wheel before clicking an album after a tag save, so the gallery no longer undoes its scroll and the test no longer fails intermittently.

## 0.11.18 - 2026-11-17

- Test-only: the Transatlantic search heading check (FTC-SEARCH-NAV-028) waits until the gallery has finished loading before it counts artist headings, so it no longer fails intermittently.

## 0.11.17 - 2026-11-17

- Cover previews kept in app data no longer restart the preview relocation worker. Before, every such preview started a full relocation pass that rescanned all previews and copied the preview into the album folder, which slowed gallery loading and artist jumps.

## 0.11.16 - 2026-11-17

- The Android app says "Not enough storage" (Free up space on this phone, then try again) when a full phone stops an update, instead of the generic "Update failed. Try again".

## 0.11.15 - 2026-11-16

- Settings choice lists (the Android app's sandbox server picker and Library settings' path choices) are at least as wide as their button and grow to fit their longest choice, up to the screen width, so no choice such as "sandbox10" is cut off.

## 0.11.14 - 2026-11-16

- Release only, no application change: carries 0.11.12 to the stable Android channel. 0.11.13 was merged before its pipeline's final gate ran, and that gate cannot run after a merge, so this release merges only once its complete pipeline has passed.

## 0.11.13 - 2026-11-16

- Release only, no application change: carries 0.11.12 to the stable Android channel. The stable promotion needs a commit whose complete PR pipeline passed; 0.11.12's pipeline could not finish after its admin merge.

## 0.11.12 - 2026-11-15

- Gapless playback: when an album plays on into its next track, the near-silent MP3 decoder padding at the end of one track and the start of the next (MP3s without encoder gapless metadata) is removed, so the transition no longer pauses. Only edges at most 64 ms long, below -40 dBFS and at least 20 dB under the neighbouring audio are trimmed; seeks, loops, skips and moves into another album keep every sample. Web and Android behave the same.

## 0.11.11 - 2026-11-15

- Android Sandbox app: Update offers the build each sandbox serves. One waiting build installs at once, switching to its sandbox (and signing in there) when it belongs to another; two or more open a build sheet. An older build is rebuilt under a newer version code by the owner's one-tap rebuild, so no uninstall is needed. Sandbox promotions now name their sandbox, branch and label; a `test_build` pull request names its sandbox with one `sandbox<N>` label. The Stable app is unchanged.

## 0.11.10 - 2026-11-15

- Covers are addressed by opaque references (`/cover/<reference>`): no page or payload carries a local cover file path or the music folder any more. Migration 0200 stores the references and 0201 names every stored cover without changing any cover choice.
- Only images the library names as covers can be fetched; the legacy `/cover?path=` route no longer serves other files under a library root and will be removed in a later release.
- Cover responses are cached privately by the viewer's browser only.

## 0.11.9 - 2026-11-15

- Added the append-only migration attestation table (migration 0210) used to reconcile the production migration ledger with the repository without rewriting its history. Fresh databases need no attestations; production applies it only through the owner-approved reconciliation plan.

## 0.11.8 - 2026-11-14

- A same-name person and band that MusicBrainz links as "member of band" are now separate artists with their own MBIDs, split album by album like other same-name artists; a re-check clears the earlier person-plus-band link. Migration 0178's column is kept and no longer written.

## 0.11.7 - 2026-11-14

- Contributor rules: development uses restored copies of the production database with media writes disabled, migration numbers come from a shared reservation ledger, and migrations declare dependencies and reach shared databases only from main.

## 0.11.6 - 2026-11-14

- Serialized shared MusicBrainz artist projection writes by MBID so concurrent matches for differently spelled local artists cannot collide while replacing aliases, country, and genre labels.

## 0.11.5 - 2026-11-13

- Expanded real-browser regression coverage for MusicBrainz artist identities, info links, country and genre labels, split identities, and first-page repair filters.
- Refreshed accepted MusicBrainz matches with the complete current artist projection, including Discogs links, aliases, names, type, disambiguation, country and genres, without replacing owner decisions or album identities.
- Kept an open artist information panel visible while Gallery position restoration settles after a MusicBrainz refresh.

## 0.11.4 - 2026-11-12

- Kept known appearance settings when a newer client stored fields this build does not recognize.
- Made the unsaved and recovery appearance solid black with library-source outlines enabled.
- Recovered an unresponsive Android page after returning to the app while preserving native playback, queue, and position.
- Kept first web playback responsive while browser decoder verification finishes in the background.

## 0.11.3 - 2026-11-12

- Improved MusicBrainz matching across localized, original-script, alternate, split, re-release and compilation titles, with bounded typo and mojibake handling and exact track evidence.
- Kept evidence honest when MusicBrainz track lengths are missing or releases disagree, and gave split-artist albums enough matching attempts.
- Linked a same-name person and band when MusicBrainz records the membership, while keeping differently named collaborations separate; migration 0178 stores the associated artist identities.

## 0.11.2 - 2026-11-12

- Added MusicBrainz artist identity for album artists: each artist is matched on album evidence (titles, track titles, track counts and lengths), never on a name alone, and an album that certainly matches one MusicBrainz artist gives that artist its identity. The tags themselves never change.
- Shown matched artists with their MusicBrainz name, links to MusicBrainz and Discogs, country and genres in the Gallery and the artist info panel. Artists matched under another name say how they are tagged, and a name shared by several MusicBrainz artists lists each one with its albums.
- Added MusicBrainz artist repairs to Problematic Files ("MBID: Unconfirmed match", "Multiple matches", "Not found", "Metadata pending") with suggested artists, owner confirmation, and filters available from the first page.
- Imported file ratings when the watcher publishes an album, flagged "File rating mismatch" in Problematic Files, and showed a bonus disc's own rating on its disc heading.
- Retired album rows that a track move or rescan leaves empty, carrying ratings and other owner decisions to the album that replaces them.
- Fixed album details occasionally failing on the first open after a search, and sped up Problematic Files first-page loading and duplicate checks.
- Added Android release promotion tooling and builds on the image with NDK 27.3, and made hosted reviews opt-in for trusted pull requests.

## 0.11.1 - 2026-11-10

- The song cache keeps a song once it is heard, not when it was only fetched ahead and then skipped (web and Android).
- Fixed an intermittent Cover Lookup candidate image failure after a cover save.
- Immediately completed Edit Tags saves remain visible until dismissed, including while opening Status.
- Closing the artwork lightbox restores focus after Problematic Files refreshes its detail panel.
- Migrations may be numbered and applied out of order but never share a number; a CI check enforces it, and only code merged to main migrates shared or production databases.

## 0.11.0 - 2026-11-09

- Added the Android app's native playback: compressed streaming decoded on the phone, gapless queues, loops, a media card with the album year, Bluetooth and lock-screen controls, playback resumption after reboot, and recently played songs kept on the device.
- Playback starts and resumes at once, seeks inside already downloaded audio without the server, keeps playing through a Wi-Fi to mobile-data switch with no gap, and keeps a paused card so Android does not freeze the app.
- Added one-press in-app updates for the Android app: download, verify and install from the cogwheel menu, which stays open to show progress, then reopen on the same page ("Appear on top") or offer a notification.
- The Android app opens instantly from a copy of the last library view after Android ends it in the background, then refreshes in place; the copy and every cover cache store no file paths and are cleared on sign-out, account or sandbox switch.
- The web player gained the same shared behavior: seeking inside received audio, socket keepalive, instant start and resume, and a browser song cache.
- Songs started part-way down an album start faster: the server prepares the started song first and reads each MP3 once.
- Added an Android suite to the pull-request pipeline that runs only when the Android app changes: build, lint, unit tests, decoder conformance on Linux, and on-device tests for network changes, the paused card, in-app updates, the media card and leaving for Settings.

## 0.10.0 - 2026-10-25

- Added multi-root library support with source provenance, source-aware Gallery and Artist Tree filtering, duplicate-album ownership, and reconciliation across Hoard, New Arrivals, and other configured roots.
- Reworked Gallery loading around bounded PostgreSQL projections, cursor pagination, artist-tree and card virtualization, retained cards, and earlier page fetching so search, tree selection, scroll jumps, and long browsing sessions stay responsive.
- Stabilized album navigation across search, direct links, notifications, mobile Home, source changes, and browser history while preserving the selected album, artist identity, visible content boundary, and scroll position.
- Repaired Edit Tags loading, repeated saves, partial edits, folder expansion, failure recovery, optimistic updates, corrected-artist reselection, and post-save browsing without leaving stale alerts or incomplete album details.
- Improved Cover Lookup provider deadlines, composite-artist matching, remote MusicBrainz fallback, nested and root-level album discovery, candidate persistence, notification lifecycle, and artwork save recovery.
- Added paginated and virtualized notification history with an independent exact count, bounded active-task polling, retained terminal outcomes, and recovery for orphaned cover-lookups.
- Added owner-only generated-preview storage settings with album-folder or centralized server paths, restart-safe relocation, checksum verification, recovery, and exclusion of internal previews from Cover Lookup candidates.
- Kept existing library data browseable during scans, corrected watcher and scan completion state, reduced redundant gallery refreshes, and strengthened Problematic Files loading and identity handling.
- Expanded isolated PostgreSQL, JavaScript, component, functional, and measured performance coverage for search, scrolling, artwork, Edit Tags, notifications, preview relocation, source filtering, and cold application startup.

## 0.9.50 - 2026-10-08

- Made Settings, Edit Tags, and album-details dismissal respond immediately while slower cleanup and data loading continue in the background.
- Cut Problematic Files startup work with bounded initial loading, reusable projections, cache-aware diagnostics, and complete background hydration without weakening search results.
- Improved Problematic Files suggestion dragging and changed inactive suggestion labels to a neutral outline so selected labels remain clearly green.
- Prevented collaboration albums with multiple Cyrillic artists from being reduced to an incorrect single-artist suggestion.
- Smoothed and lengthened the startup progress bar, centered its percentage below the bar, and added player-color glow to both elements.
- Kept Problematic Files performance reporting aligned with the 1,000 ms target and 1,200 ms hard ceiling.

## 0.9.49 - 2026-10-07

- Kept notifications clear of transparent waveform seek controls so pointer
  interaction remains available.
- Improved authenticated startup with bounded initial gallery loading, accurate
  global artist and album totals, and the complete artist sidebar.
- Added a PostgreSQL gallery summary with transaction-based invalidation, stable
  ordering and cursors, bounded page hydration, and an accurate fallback when
  the summary is absent or stale.
- Kept artist ordering stable after search and clearing, expanded folder-derived
  artist families, and prevented stale search responses from replacing newer views.
- Replaced previous gallery results with a compact Searching indicator while a
  submitted search is pending.
- Removed the redundant search-preview request so complete search results no
  longer wait for a second response; retained Searching feedback and timing limits.
- Unified selection, search, and scan loading indicators through the same compact
  spinner component.
- Added persistent album-adjacent cover previews, throttled preview backfill,
  and full-size artwork preloading when album details open.
- Displayed linked album editions immediately using the shared tabs on desktop
  and mobile, and retained filtered mobile artist navigation after search.
- Improved Problematic Files layout, year visibility, truncation, suggestion
  selection feedback, and continuous drag selection across displayed suggestions.
- Corrected MP3 gapless boundaries using encoder metadata while preserving
  intentional silence, and reused successful decoder compatibility checks to
  reduce repeated seek preparation.
- Improved mobile artwork navigation and playback seeking, and prevented stray
  text carets outside focused editable controls.
- Made horizontal drags near the thin player's playhead take precedence over
  adjacent Play-button hits while preserving normal taps and cancelled gestures.
- Prevented late Problematic Files responses from replacing playback controls
  in another active utility tab, and refreshed Last.fm log history after failed
  connection attempts.

- Preserved the released 0.9.48 mobile layout and Admin capability behavior while
  reconciling the approved desktop Gallery, player, and appearance presentation.
- Resumed deferred Gallery cover loading only after cached Scan Page navigation
  finishes rendering its replacement view.
- Preserved decoded album-card artwork ahead of pending virtual-window placeholders
  and kept loop action pods from shrinking in constrained layouts.
- Corrected scan-performance database identity propagation and retained focused
  regression coverage for production locators, provider labels, and navigation.
- Added a database-owned normalized artist-search projection with
  revision/readiness checks and the existing live-query fallback, preserving
  multi-alias, raw-metadata, path-derived, active, stale, and category-filtered
  results.
- Preserved ready relation metadata when confirmed missing-album cleanup deletes
  stale inventory, while still advancing the inventory mutation revision.
- Added safe nontransactional migration handling for the concurrent
  artist-search index: validate before ledgering, remove only the named invalid
  index after failure, and leave the next startup able to retry.
- Added explicit Devin and Neal Morse submit-to-first-visible performance budgets
  without treating their still-uncollected baseline and range as zero
  milliseconds.
- Replaced the production-search database's reversible unsalted identity digest
  with a versioned, domain-separated HMAC proof that exposes neither database
  identifiers nor authentication secrets.

## 0.9.48 - 2026-09-30

- Added responsive mobile navigation and Home, with shared account and Settings
  navigation that preserves desktop controls and restores parent routes and scroll.
- Saved client layout preferences per account and device, including Artist Tree
  collapse state and mobile Gallery columns, with reload and save-completion coverage.
- Kept artwork, Gallery, player, and nested menus usable through touch input,
  responsive layout changes, and dismissal of the actual dimmed backdrop.
- Combined mobile Admin presentation with named roles, capability prerequisites,
  protected-owner restrictions, and revision-safe repeated account updates.
- Preserved native clipboard paste, exact Problematic Files identity and rendering
  checks, retained Gallery chrome, and connected-menu paint and calendar coverage.

## 0.9.47 - 2026-09-30

This release includes the unreleased 0.9.46 changes below.

- Added user and access administration with separate Viewer, Listener, Musician,
  Owner, and Admin roles, combined roles, and individual capability grants.
  Existing grants remain intact on ordinary saves; administrators can choose
  to replace individual grants with the selected roles.
- Enforced capability prerequisites and shared UI and server restrictions for
  playback, editing, covers, loops, repair tools, and administration. Preserved
  access to owned practice-loop audio and artwork without full-library playback.
- Restricted TV artwork selection to provider candidates. Mobile and TV block
  tag editing, deletion, and loop creation; TV also blocks practice and
  administration.
- Disabled the unimplemented Move music setting while preserving stored grants.
- Improved Admin navigation, disabled controls, switch and checkbox feedback,
  and light-theme alerts. Connected menus now match their originating content
  surface, including cream content with dark Parchment & Pine chrome.
- Added real-user browser coverage for role and capability boundaries, denied
  controls, client restrictions, and assignment persistence against the real
  application and PostgreSQL. Added isolated demo provisioning for manual tests.
- Kept Artist Tree selection visible after unfolding and refreshed Artist Family
  controls without rebuilding retained gallery cards or rewriting unchanged labels.
- Corrected cover-provider labels and cover-only result counts, and recovered
  artwork loading after detached gallery consumers were canceled.
- Kept Problematic Files selection and details stable across virtual scrolling
  and resize, and restored saved-loop range and hover feedback.
- Strengthened regression coverage and fixture cleanup for native clipboard paste,
  notification delivery, folded-tree persistence, and saved appearance preferences.
- Included the Cover Look Up redesign, Library Status Page, player and gallery
  improvements, account-scoped device appearance storage, and Problematic Files
  virtualization recorded under 0.9.46.

## 0.9.46 - 2026-09-23

- Reworked Cover Look Up and album artwork controls with shared components,
  staged paste/drop/file inputs, source previews, and failure recovery.
- Added a Library Status Page with scan phases, cancellation, failure reporting,
  and access to the library during scans.
- Preserved gallery position and playback while folding the Artist Tree, and
  refined docked, sidebar, and floating player layouts and appearance controls.
- Added account-scoped device appearance storage while keeping Mobile and TV
  editing disabled and preserving their saved compatibility values.
- Unified modal Escape handling, notification actions, connected menus, and
  Edit Tags selection and reorder behavior.
- Virtualized the Problematic Files list while preserving search, filtering,
  selection, and navigation. Cold-load performance optimization remains Phase 9
  debt under an owner-approved temporary timing exception.
- Expanded focused browser and component coverage for these interactions and
  adopted the published v1.0.25 test fixtures.

## 0.9.45 - 2026-09-21

- Reworked Settings around shared navigation, search, rules, suggestions,
  integrations, log history, appearance, and responsive component contracts.
- Moved saved-loop ordering and waveform peaks into account-scoped PostgreSQL
  storage, with migration coverage and cache reuse across later loop playback.
- Loaded saved-loop waveforms immediately, brightened played peaks, dimmed
  upcoming peaks, removed interaction outlines, and limited playback to one loop.
- Added account-scoped Last.fm configuration, retry and status reporting, manual
  scrobble submission, measured-listen accounting, and provider boundary tests.
- Refined the Artist Family panel with fixed geometry, reusable filter pills,
  optional artwork, neutral dropdown motion, and a primary-artist divider.
- Preserved collaboration identities while rendering their visible album-credit
  groups, including the IR8 / Sexoturica split release in Devin Townsend results.
- Kept replacement playback, gallery scroll restoration, warnings, search state,
  album metadata, and responsive layouts stable through interaction races.
- Expanded production-path functional, component, performance, and regression
  coverage for Settings, loops, playback, gallery, search, and artist families.

## 0.9.44 - 2026-09-12

- Reworked the Gallery bar, artist-family selection, album-type controls, and
  artist information panels; kept selection, search, and direct navigation in sync.
- Balanced gallery card widths and cover-only layouts, added hover years with
  a border opening, and restored startup totals, recent searches, and cover sizing.
- Hid Artist Family controls at the library root and removed the notification
  information hover outline while preserving keyboard focus and card controls.
- Excluded guest-only album appearances from related Artist Family sections
  while retaining owned and genuinely shared releases, including during search.
- Labelled additional track artists as featured guests when the track credits
  include the album artists, while preserving distinct primary artist credits.
- Shared album headers, track tables, playback icons, and problem labels with
  loose tracks; preserved version-tab identity and loaded tracks on first open.
- Refined saved-loop controls and the combined waveform, retained regular seeking
  while waveform data loads, and allowed failed waveform requests to recover.
- Kept player controls and highlights stable during pointer interactions and
  limited sticky appearance previews to the player while preserving saved colors.
- Applied saved Appearance colors to the new Artist Family panel and preserved
  related-artist albums when search results refresh after a sidebar selection.
- Migrated the appearance constraint so default and custom panel outlines can be
  saved while preserving existing preferences and color validation.
- Kept Interview and Non-album rarity tracks out of gallery and startup album
  cards while preserving scanned and overridden exceptions in Loose Tracks.
- Corrected soundtrack totals for tracks credited to multiple artists, including
  the 14-track Mulan soundtrack, without merging equal-duration tracks.
- Added account-scoped warning dismissal backed by Postgres. Library/Scan keeps
  unresolved watcher health visible, and new warning events restore the alert.
- Preserved track playback and text selection during double-click and drag actions,
  and kept album identity and artwork fixed while scrolling modal tracks.
- Preserved enabled library sources across search and kept loose-track actions
  scoped to those sources while refreshed results load.
- Loaded paused saved-loop waveforms without evicting pending requests and kept
  their Play controls visibly focused for keyboard users.
- Reused startup asset digests and preserved the gallery scroll position when
  returning from Scan, while preserving the approved account-menu hover styling.
- Expanded isolated real-application regression coverage. PR2 uses the owner's
  hosted-review waiver; all required test suites must pass before publication.

## 0.9.43 - 2026-09-10

- Preserved new watcher failures after recovery when the system clock reports
  the same timestamp, while continuing to discard delayed older warnings.
- Kept status requests responsive while startup pages build their PostgreSQL
  bootstrap payloads.
- Kept pointer-driven player layout changes free of stale focus highlights while
  preserving keyboard and responsive focus transfer.
- Registered the complete component inventory and preserved exact displayed-cover
  byte evidence across navigation and the production image cache.
- Added independent `skip_reviews` and `skip_tests` pipeline labels. PR1 uses an
  owner-approved review waiver; complete passing tests remain required to release.

- Preserved untouched native player components when saving partial appearance
  edits, without reinterpreting existing custom styles; kept duration text opaque.
- Serialized reset-mail claims with account changes, retained newer watcher
  failures during concurrent writes, and refreshed warnings independently of
  inventory updates.
- Restored responsive-test appearance changes, isolated both private-fixture
  environment inputs, rejected malformed Text Tools columns, and corrected
  runnable testing-guide examples.
- Scoped test-runner ownership locks to the actual database so independent
  fixture databases do not block each other during startup.
- Retained encrypted review diagnostics for private failure investigation, with
  run and review-unit binding and no plaintext log upload.
- Reported fixed CI review failure categories without exposing console text or
  private usage data, while retaining complete review and test gates.
- Retried due welcome messages through a bounded background worker when delivery
  is enabled, preserving uncertain delivery outcomes without automatic resend.
- Restored separate main and bonus track durations inside the shared album
  summary and covered saved motion preferences independently of OS settings.
- Scoped missing-album aggregation to the selected artist and preserved complete
  release dates and retained-track years during targeted reconciliation.
- Reported native watcher callback failures, bounded watcher shutdown, and
  reserved descendant track paths during subtree reconciliation.
- Closed expired-throttle cleanup races in password-reset and administrator
  mail actions, and isolated SMTP test doubles between delivery scenarios.
- Preserved legacy selection accents during appearance upgrades and refreshed
  the saved appearance baseline after concurrent changes in another client.
  Kept unsaved colors inside previews while editor controls retain saved colors.
- Enforced administrator body limits while streaming, kept account mutations
  within the current library, and closed authentication cleanup and mail-expiry
  races without changing credential limits.
- Preserved release identity and automatic cover selection during targeted
  scans, kept published inventory revisions monotonic, and retained fixture
  evidence when database cleanup fails.
- Kept pending track edits authoritative over late hydration responses and
  displayed compact-player artwork whose path contains an apostrophe.
- Bounded breached-password network work through worker cleanup, refreshed
  invitation lifetimes after lock waits, and cleared dismissed reauthentication
  passwords from the administrator roster.
- Kept missing albums searchable by canonical and alias artist names, preserved
  alias-folder loose tracks, and respected filesystem case when identifying
  successfully observed library roots.
- Corrected intermediate-width appearance layouts, retained swatch colors during
  interaction, cleared superseded background errors, and respected user scrolling
  after focused-track navigation. Restored Album Details appearance fixtures.
- Covered queued playback cancellation and search classification, corrected
  Windows scheduled-backup path quoting, and aligned focused-CI documentation
  with the default local-verification-to-complete-pipeline process.
- Checked that both local E2E ports can bind before fixture startup, avoiding
  Windows-reserved port ranges even when no process is listening.
- Revalidated the administrator's live session during account creation, checked
  pre-authentication token expiry after row locks, and rejected oversized body
  chunks before copying them into the JSON buffer.
- Preserved later navigation and unrelated album dialogs when missing-album
  removal completes, recovered virtualized albums above the viewport, and kept
  player mode changes working when browser storage access is denied.
- Compared listener capabilities independently of ordering, applied independent
  interaction colors without a palette, and kept invalid waveform drafts visible
  through validation guidance when switching seekbar modes.
- Drained fixture control requests before database cleanup and retained the
  unsaved-appearance confirmation when closing Utilities with its close button.
- Retained complete album credits and root provenance across targeted scans,
  included matching missing albums in exact-artist search, and treated failed
  file-stat observations as incomplete scans instead of missing-file evidence.
- Retained watcher restart intent after failed root replacement, preserved
  directory identity during reconciliation, and refreshed old album credits
  when retagged tracks move to another album.
- Refreshed open album details after a removal conflict and preserved an
  explicitly edited album artist when splitting compilation tracks.
- Kept keyboard focus in the active player when switching layouts, including
  responsive expansion while playback controls are disabled.
- Rejected oversized JSON numbers and excessive nesting in bounded administrator
  requests, kept account enable/disable actions aligned with their labels, and
  limited invitation and reset controls to accounts with current library access.
- Rechecked session expiry after lock waits, retained later authentication
  cooldown deadlines, and allowed expired throttle cleanup to finish without
  breaking in-flight password verification. Preserved valid invitation cookies
  when external invalid or replayed links temporarily withhold them.
- Resolved default appearance editor colors, restored shared footer styles on
  exit, applied saved navigation interaction colors, and cleared replaced
  waveform validation errors when choosing a complete player style.
- Classified whole-PR review changes from the merge base, corrected provider
  port allocation, and preserved scan startup errors and process ownership
  when cleanup fails. Fixed Foobar backup containment and literal TSV quotes.
- Rechecked administrator sessions under mutation locks, shared credential
  attempt and hashing limits across password entry points, and preserved lock
  order and expiry checks during concurrent authentication operations.
- Made external invitation links work with Strict transaction cookies through
  a token-free continuation page. Rejected breached-password redirects and
  preserved request credentials and same-origin CSRF behavior.
- Preserved appearance fields and first-save defaults in Postgres, corrected
  player contrast and background previews, and blocked invalid color saves.
- Preserved current navigation and album-detail state across asynchronous
  refreshes, whole-library counts after removal, and mobile track-table layout.
- Restored appearance fixtures after unfiltered functional runs and stopped
  subsequent tests when restoration or process cleanup could not be proven.
  Tightened focused case selection and bounded application readiness probes.
- Added local authentication and account administration, including secure owner
  bootstrap, sessions, password recovery, invitations, audit records, and
  policy enforcement for private routes and media.
- Expanded the shared application UI with account navigation, appearance
  controls, compact and expanded player layouts, reusable buttons, album
  details, track tables, alerts, and search and navigation refinements.
- Added targeted library filesystem watching, reconciliation, health reporting,
  and transactional missing-album removal backed by Postgres.
- Surfaced Windows native overflow and unexpected watcher emitter or startup
  failures through library health reporting.
- Disabled native filesystem watching on Linux for this release. Linux users
  retain manual rescans and confirmed missing-album removal.
- Protected missing-album removal with pending watcher health, kept missing
  albums in canonical artist groups and search, and made settings saves
  responsive while preserving serialized root replacement.
- Bounded HTTPS shutdown behavior and expanded the JavaScript, Python,
  component, functional, authentication, and performance release gates.
- Applied configured password limits consistently, bounded appearance JSON
  mutations, persisted missed watcher-write health, and made stale bearer-mail
  claims terminal rather than retrying an uncertain delivery. Preserved
  Problematic Files selection and scroll after terminal mutation rendering.
  Preserved recreated tracks across a single watcher debounce window and made
  confirmed missing-album removal round-trip slash and percent-bearing keys.
  Preserved replacement tracks when a move follows a destination deletion,
  canceled stale directory deletions when live descendants arrive, and applied
  watcher health to every root involved in cross-root moves. Rejected invitation
  token exchange on non-loopback plaintext HTTP, surfaced failed targeted
  reconciliation as persistent watcher health, and corrected delayed Problematic
  Files navigation so its active album remains visible after the sidebar opens.
- Kept the required hosted AI review gate compatible with its pinned action's
  Chat Completions request contract and the available per-minute token budget.
- Added complete Codex review assignments with bounded parallel batches,
  explicit file-section and image coverage, an integration review, and private
  per-review usage reporting. Incomplete reviews and findings hold test jobs.
- Serialized watcher flush publication so rapid delete-and-recreate events keep
  their observed order, and moved watcher-health reads and synchronous mail
  delivery callbacks off the ASGI event loop.
- Made focused Phase 7 CI select exact FTC cases before expanding to the related
  suite, kept the authoritative cloud gate fail-closed when classification
  fails, and finalized generated pytest temp cleanup after plugin shutdown.
- Preserved album-wide artist associations when a watcher event changes one disc,
  using the same album-container rules as normal scanning for Main Library,
  Hoard, and New Arrivals. Prevented stale health writes from replacing newer
  warnings and coalesced events received during a running watcher flush.
- Isolated mutating functional cases with the existing Postgres and media
  checkpoints, including after a failed case, while keeping read-only cases
  grouped. Separated reset-link replay cookies from the active reset browser.
  Kept the loaded Problematic Files list visible during background refreshes
  so completed repairs preserve sidebar scroll.
- Restored exact local verification followed by full CI as the normal repair
  workflow; retained case and area selectors for difficult CI-only diagnosis.
- Preserved an existing valid password-reset transaction when an unrelated or
  replayed reset link fails, while keeping invalid-link pages and stale-cookie
  cleanup intact.
- Preserved valid invitation transactions when an invitation link is revisited.
- Redirected malformed reset links to a clean invalid page and moved synchronous
  reset-delivery callbacks off the ASGI event loop.
- Initialized private media policy before the first request, handled malformed
  loop references through the existing private identifier path, and rechecked
  reset and invitation expiry after final transaction locks. Kept SMTP
  disconnects during submission as unknown delivery outcomes to prevent retries
  after an unconfirmed acceptance.
- Restored the browser history position when unsaved appearance changes cancel
  Settings navigation.
- Persisted player-color resets through the account preference store and kept
  Solid player previews consistent. Prevented concurrent invitation rotations
  from copying stale links and retained compact-player geometry when Settings
  hides the library. Corrected duplicate-source track totals, preserved pending
  optimistic edits during refresh, and restored the mobile Editorial album layout.
- Preserved every rapid compact-player queue advance while streaming starts,
  and restored the playing position when the latest selection fails.
- Bounded retained watcher paths and moves within directory groups, and checked
  expanded album tracks for stable writes before parsing or publishing a mutation.
- Shared watcher stability sampling intervals across pending files and moves,
  preventing a delay per file during large batches.
- Preserved live tracks when files or directories move away and back within a
  watcher debounce window, regardless of folder publication order. Directory
  enumeration failures now stop mutation publication.
- Applied gallery categories and search constraints to missing albums, preserved
  whole-album missing-state classification, and corrected sidebar artist counts
  when an artist has both active and missing albums.
- Kept Codex and PR Agent as the hosted reviewers, held tests on review findings,
  and added encrypted usage records with private local reporting.

## 0.9.42 - 2026-08-30

- Reworked the repository landing page around what Album Haven offers users
  today.
- Added concise summaries of the project's main goals and longer-term roadmap.
- Kept current capabilities separate from planned features and retained the
  existing installation, policy, and licensing guidance.

## 0.9.41 - 2026-08-29

- Established a sanitized Album Haven application baseline from the reviewed
  `0.9.40` main tree while keeping the repository private.
- Moved internal planning history into a separate private repository and
  removed owner-specific paths, raw cover fixtures, and real-library seed data
  from the application repository.
- Added public installation, contribution, security, and licensing guidance.
- Included the cloud verification work merged through pull request 48 before
  the public cutover.

Earlier development history and release notes remain in the private archive.
No public source release was made.
