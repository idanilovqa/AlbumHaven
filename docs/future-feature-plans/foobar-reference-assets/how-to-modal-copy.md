# Foobar2000 Setup Help

## Which file to choose

- **metadb.sqlite** is all most people need. It holds play counts, exact play times and star ratings.
- **customdb_sqlite.db** adds loved songs, and plays from before a song was renamed or retagged. Choose it together with metadb.sqlite.
- **A playback statistics file** is for what the database no longer has: an older XML or text export, or the file from foobar2000 1.x. If you give both, a play in both is counted once.

You find the two databases here:

1. Open foobar2000 and choose `File → Preferences`.
2. Portable installation: they are in the same folder as `foobar2000.exe`.
3. Normal installation: paste `%APPDATA%\foobar2000-v2` into the address bar of File Explorer.

## Import

1. Press the folder button beside **Database** and choose the file.
2. Add a playback statistics file if you have one.
3. Album Haven reads each file as soon as you choose it. Nothing changes yet.
4. Look at the numbers, then press **Import**.

## Keep both in step

- **Sync** adds what foobar2000 has and Album Haven lacks. What you set in Album Haven always wins. It needs the file on the computer Album Haven runs on.
- **Backward sync** writes your Album Haven plays into foobar2000 while it is closed, after saving a copy of its database.

## Make a text export

Only needed if you cannot use the database.

1. In foobar2000 open `File → Preferences → Tools → Text Tools`.
2. Copy the Header and the Body from the [standard preset](/utilities/integrations/foobar/assets/text-tools-standard-preset) into their fields and leave Footer empty.
3. If you use Enhanced Playback Statistics, take the [enhanced preset](/utilities/integrations/foobar/assets/text-tools-enhanced-preset) instead: it also exports the exact play times.
4. Press **Apply** and select your songs in a playlist.
5. Right-click them, choose `Legacy commands → Save Text...` and save the file.

## Make an XML export

1. In foobar2000 choose `Library → Playback Statistics → Export statistics to XML...`.
2. Choose metadb.sqlite as well when you import it: the XML names songs by number only.

## foobar2000 1.x

Its statistics are in the `index-data` folder, in the file named `C653739F-14B3-4EF2-819B-A3E2883230AE`. Choose it as playback statistics, together with a metadb.sqlite that knows the same songs.

## Back up foobar2000

1. Close foobar2000.
2. Run the [backup script](/utilities/integrations/foobar/assets/backup-foobar-db-script) with your foobar2000 folder and a folder for the copies.
3. To do it on a schedule, use the [scheduled task script](/utilities/integrations/foobar/assets/register-foobar-db-task-script).

Read a script before you run it. Album Haven never runs them itself.
